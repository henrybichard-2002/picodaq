// Compact binary run format (.pdaq)
//   header : "PDAQ1\0\0\0" u32 json_len json
//   blocks : u8 type, u32 count, u32 payload_len, payload   (self-delimiting)
//     type 1 pulses    : per pulse  varint d_event, varint d_time_ns, u8 ch, varint height (1/4 ADC LSB of the
//                        channel's range; format 1 files used 0.01 mV), f32 area,
//                        zigzag t_cross1*10, t_peak*10, t_cross2*10 (ns)
//     type 3 packed    : u8 word_bits (16/32/64), u8 ch, u8 flags (bit0 = timestamps present), u8 reserved,
//                        then `count` little-endian words (layout in README / decode.py), then, if timestamps,
//                        per word varint d_event, varint d_time_ns (deltas run per channel)
//     type 2 waveforms : varint nsamples, then per wf varint d_event, u8 ch, zigzag delta-coded ADC samples
//     type 255 footer  : JSON run summary
#pragma once
#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <fstream>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace daq {

constexpr uint8_t BLK_PULSES = 1, BLK_WAVES = 2, BLK_PACKED = 3, BLK_FOOTER = 255;

inline void put_word(std::vector<uint8_t>& b, uint64_t w, int nbytes) {
    for (int i = 0; i < nbytes; ++i) b.push_back(static_cast<uint8_t>(w >> (8 * i)));
}

inline void put_varint(std::vector<uint8_t>& b, uint64_t v) {
    while (v >= 0x80) { b.push_back(static_cast<uint8_t>(v | 0x80)); v >>= 7; }
    b.push_back(static_cast<uint8_t>(v));
}
inline uint64_t zz(int64_t v) { return (static_cast<uint64_t>(v) << 1) ^ static_cast<uint64_t>(v >> 63); }
inline int64_t unzz(uint64_t v) { return static_cast<int64_t>(v >> 1) ^ -static_cast<int64_t>(v & 1); }
inline void put_zz(std::vector<uint8_t>& b, int64_t v) { put_varint(b, zz(v)); }
inline void put_f32(std::vector<uint8_t>& b, float f) {
    uint8_t t[4]; std::memcpy(t, &f, 4); b.insert(b.end(), t, t + 4);
}

struct Cursor {
    const uint8_t* p; const uint8_t* end;
    bool ok() const { return p < end; }
    uint64_t varint() {
        uint64_t v = 0; int s = 0;
        while (p < end) { uint8_t c = *p++; v |= static_cast<uint64_t>(c & 0x7f) << s; if (!(c & 0x80)) break; s += 7; }
        return v;
    }
    int64_t zzv() { return unzz(varint()); }
    uint8_t u8() { return p < end ? *p++ : 0; }
    float f32() { float f = 0; if (end - p >= 4) { std::memcpy(&f, p, 4); p += 4; } else p = end; return f; }
};

class Writer {
public:
    ~Writer() { close(""); }

    bool open(const std::string& path, const std::string& header_json) {
        f_.open(path, std::ios::binary);
        if (!f_) return false;
        const char magic[8] = {'P', 'D', 'A', 'Q', '1', 0, 0, 0};
        f_.write(magic, 8);
        uint32_t n = static_cast<uint32_t>(header_json.size());
        f_.write(reinterpret_cast<char*>(&n), 4);
        f_.write(header_json.data(), n);
        bytes_ = 12 + n;
        stop_ = false;
        th_ = std::thread([this] { loop(); });
        return true;
    }

    void submit(uint8_t type, uint32_t count, std::vector<uint8_t>&& payload) {
        if (!th_.joinable() || payload.empty()) return;
        std::lock_guard<std::mutex> lk(m_);
        q_.push_back({type, count, std::move(payload)});
        cv_.notify_one();
    }

    void close(const std::string& footer_json) {
        if (!th_.joinable()) return;
        if (!footer_json.empty())
            submit(BLK_FOOTER, 1, std::vector<uint8_t>(footer_json.begin(), footer_json.end()));
        { std::lock_guard<std::mutex> lk(m_); stop_ = true; }
        cv_.notify_one();
        th_.join();
        f_.close();
    }

    uint64_t bytes() const { return bytes_; }
    size_t pending() { std::lock_guard<std::mutex> lk(m_); return q_.size(); }

private:
    struct Item { uint8_t type; uint32_t count; std::vector<uint8_t> data; };

    void loop() {
        for (;;) {
            Item it;
            {
                std::unique_lock<std::mutex> lk(m_);
                cv_.wait(lk, [&] { return stop_ || !q_.empty(); });
                if (q_.empty()) return;
                it = std::move(q_.front());
                q_.pop_front();
            }
            uint32_t len = static_cast<uint32_t>(it.data.size());
            f_.put(static_cast<char>(it.type));
            f_.write(reinterpret_cast<char*>(&it.count), 4);
            f_.write(reinterpret_cast<char*>(&len), 4);
            f_.write(reinterpret_cast<char*>(it.data.data()), len);
            bytes_ += 9 + len;
        }
    }

    std::ofstream f_;
    std::thread th_;
    std::mutex m_;
    std::condition_variable cv_;
    std::deque<Item> q_;
    bool stop_ = false;
    std::atomic<uint64_t> bytes_{0};
};

struct RunData {
    std::string header_json, footer_json;
    std::vector<uint32_t> p_event; std::vector<uint64_t> p_time_ns; std::vector<uint8_t> p_ch;
    std::vector<uint32_t> p_height_q;
    std::vector<float> p_area, p_t1, p_tpk, p_t2;
    std::vector<uint64_t> pk_word, pk_time_ns; std::vector<uint32_t> pk_event; std::vector<uint8_t> pk_ch;
    uint32_t pk_bits = 0;
    std::vector<uint32_t> w_event; std::vector<uint8_t> w_ch;
    std::vector<int16_t> w_samples; uint32_t w_n = 0;
};

inline bool read_run(const std::string& path, RunData& d) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    char magic[8]; f.read(magic, 8);
    if (std::memcmp(magic, "PDAQ1", 5) != 0) return false;
    uint32_t n = 0; f.read(reinterpret_cast<char*>(&n), 4);
    d.header_json.resize(n); f.read(&d.header_json[0], n);
    uint32_t ev = 0; uint64_t tn = 0;  // running sums across blocks
    uint32_t wev = 0;
    uint32_t pev[256] = {0}; uint64_t ptn[256] = {0};  // per-channel running sums for packed blocks
    for (;;) {
        uint8_t type; uint32_t count, len;
        if (!f.read(reinterpret_cast<char*>(&type), 1)) break;
        f.read(reinterpret_cast<char*>(&count), 4);
        f.read(reinterpret_cast<char*>(&len), 4);
        std::vector<uint8_t> buf(len);
        f.read(reinterpret_cast<char*>(buf.data()), len);
        if (!f) break;  // truncated tail from a crash: keep what we have
        Cursor c{buf.data(), buf.data() + len};
        if (type == BLK_PULSES) {
            for (uint32_t i = 0; i < count && c.ok(); ++i) {
                ev += static_cast<uint32_t>(c.varint());
                tn += c.varint();
                d.p_event.push_back(ev); d.p_time_ns.push_back(tn);
                d.p_ch.push_back(c.u8());
                d.p_height_q.push_back(static_cast<uint32_t>(c.varint()));
                d.p_area.push_back(c.f32());
                d.p_t1.push_back(static_cast<float>(c.zzv()) / 10.f);
                d.p_tpk.push_back(static_cast<float>(c.zzv()) / 10.f);
                d.p_t2.push_back(static_cast<float>(c.zzv()) / 10.f);
            }
        } else if (type == BLK_PACKED) {
            const uint32_t bits = c.u8(); const uint8_t ch = c.u8(); const uint8_t flags = c.u8(); c.u8();
            const size_t nb = bits / 8;
            if (nb == 0 || static_cast<size_t>(c.end - c.p) < static_cast<size_t>(count) * nb) continue;
            d.pk_bits = bits;
            const uint8_t* wp = c.p;
            c.p += static_cast<size_t>(count) * nb;
            for (uint32_t i = 0; i < count; ++i) {
                uint64_t w = 0;
                for (size_t k = 0; k < nb; ++k) w |= static_cast<uint64_t>(wp[i * nb + k]) << (8 * k);
                d.pk_word.push_back(w); d.pk_ch.push_back(ch);
                if (flags & 1) {
                    pev[ch] += static_cast<uint32_t>(c.varint());
                    ptn[ch] += c.varint();
                    d.pk_event.push_back(pev[ch]); d.pk_time_ns.push_back(ptn[ch]);
                } else {
                    d.pk_event.push_back(0); d.pk_time_ns.push_back(0);
                }
            }
        } else if (type == BLK_WAVES) {
            const uint32_t ns = static_cast<uint32_t>(c.varint());
            d.w_n = ns;
            for (uint32_t i = 0; i < count && c.ok(); ++i) {
                wev += static_cast<uint32_t>(c.varint());
                d.w_event.push_back(wev);
                d.w_ch.push_back(c.u8());
                int64_t prev = 0;
                for (uint32_t k = 0; k < ns; ++k) { prev += c.zzv(); d.w_samples.push_back(static_cast<int16_t>(prev)); }
            }
        } else if (type == BLK_FOOTER) {
            d.footer_json.assign(buf.begin(), buf.end());
        }
    }
    return true;
}

}  // namespace daq
