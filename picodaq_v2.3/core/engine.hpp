#pragma once
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <deque>
#include <memory>
#include <mutex>
#include <random>
#include <string>
#include <thread>
#include <vector>

#include "analysis.hpp"
#include "ps5000a_dyn.hpp"
#include "storage.hpp"

namespace daq {

using Clock = std::chrono::steady_clock;
constexpr int MAX_CH = 4;
constexpr int HIST_BINS_DEFAULT = 256;

struct Config {
    bool ch_enabled[MAX_CH] = {true, false, false, false};
    int ch_range[MAX_CH] = {7, 7, 7, 7};  // PicoScope range enum (7 = 2 V)
    int coupling = pico::DC;
    int resolution = 1;                   // 0=8bit 1=12bit 2=14bit 3=15bit 4=16bit
    double target_dt_ns = 16.0;
    double pre_ns = 1000.0, post_ns = 4000.0;
    int trigger_channel = 0;
    double threshold_mv = 40.0;           // magnitude; sign follows the edge
    bool rising = true;
    int auto_trigger_ms = 0;              // 0 = wait forever
    int batch = 1000;                     // captures per rapid-block batch
    int max_batch_ms = 200;               // flush partial batches so the rate stays live
    int filter = 0;
    double int_tau_ns = 50.0, diff_tau_ns = 200.0;
    int ph_bins = 2048, tot_bins = 512;   // 2D PH x ToT histogram; PH axis spans 0..channel range
    int save_waveforms = 0;               // 0 none, 1 all, 2 only captures with a valid pulse
    int save_waveform_every = 1;
    int waveform_ring = 32;
    bool simulate = false;
    double sim_rate_hz = 5000.0;
    int encoding = 0;                     // 0 legacy varint, 1 = 64-bit word, 2 = 32-bit word, 3 = 16-bit word
    bool store_timestamps = true;         // packed modes: append per-pulse event/time deltas
    std::string output_path;              // empty = do not record
    std::string meta_json = "{}";
};

struct Stats {
    bool running = false;
    double elapsed_s = 0, live_s = 0;
    uint64_t triggers = 0, batches = 0, file_bytes = 0, writer_pending = 0;
    uint64_t pulses[MAX_CH] = {0, 0, 0, 0};
    double dt_ns = 0;
    int pre_samples = 0, n_samples = 0;
    double adc_to_mv[MAX_CH] = {0, 0, 0, 0};
    uint64_t waveform_gen = 0;
    double acq_wait_s = 0;                // time acquisition was blocked waiting for a free buffer (backpressure)
    double ana_busy_s = 0;                // time the analysis thread spent processing
    int full_depth = 0, free_depth = 0;   // batches queued for analysis / free
    uint64_t waves_dropped = 0, partial_batches = 0;
    int enc_bits = 0, max_adc_spec = 0, amp_shift = 0;
    std::string error;
};

struct Batch {
    std::vector<int16_t> data;     // [ch][seg][sample]
    std::vector<int64_t> trig_ns;  // per capture, ns since run start
    int ncap = 0;
};

class Engine {
public:
    ~Engine() { stop(); }

    // Returns empty string on success, else an error message.
    std::string start(const Config& cfg) {
        stop();
        cfg_ = cfg;
        err_.clear();
        std::string e = cfg_.simulate ? setup_sim() : setup_hw();
        if (!e.empty()) return e;

        n_samples_ = pre_samples_ + post_samples_;
        cfg_.ph_bins = std::max(8, cfg_.ph_bins);
        cfg_.tot_bins = std::max(8, cfg_.tot_bins);
        for (int c = 0; c < MAX_CH; ++c) {
            hist2d_[c].assign(static_cast<size_t>(cfg_.ph_bins) * cfg_.tot_bins, 0);
            hist_hmax_[c] = pico::range_mv(cfg_.ch_range[c]);
            pulses_[c] = 0;
            ring_[c].clear(); ring_res_[c].clear();
        }
        tot_max_ = (cfg_.pre_ns + cfg_.post_ns);
        stopped_elapsed_ = 0;
        triggers_ = 0; batches_ = 0; live_ns_ = 0; wave_gen_ = 0; cap_t0_ = -1;
        wait_ns_ = 0; busy_ns_ = 0; waves_dropped_ = 0; partial_ = 0;
        setup_encoding();
        for (int c = 0; c < MAX_CH; ++c) { pk_prev_ev_[c] = 0; pk_prev_t_[c] = 0; }
        thr_mv_ = cfg_.threshold_mv; thr_dirty_ = false;
        wf_valid_only_ = false;

        nch_ = 0;
        for (int c = 0; c < MAX_CH; ++c) if (cfg_.ch_enabled[c]) ch_idx_[nch_++] = c;
        const size_t seg = static_cast<size_t>(nseg_) * n_samples_ * nch_;
        for (auto& b : pool_) { b.data.assign(seg, 0); b.trig_ns.assign(nseg_, 0); b.ncap = 0; free_.push_back(&b); }

        if (!cfg_.output_path.empty()) {
            if (!writer_.open(cfg_.output_path, header_json())) {
                close_hw();
                return "cannot open output file " + cfg_.output_path;
            }
        }
        t_start_ = Clock::now();
        running_ = true;
        acq_th_ = std::thread([this] { cfg_.simulate ? sim_loop() : acq_loop(); });
        ana_th_ = std::thread([this] { ana_loop(); });
        return "";
    }

    void stop() {
        if (!running_ && !acq_th_.joinable()) return;
        running_ = false;
        { std::lock_guard<std::mutex> lk(qm_); }
        cv_free_.notify_all();
        if (acq_th_.joinable()) acq_th_.join();
        { std::lock_guard<std::mutex> lk(qm_); done_ = true; }
        cv_full_.notify_all();
        if (ana_th_.joinable()) ana_th_.join();
        done_ = false;
        free_.clear(); full_.clear();
        close_hw();
        writer_.close(footer_json());
    }

    Stats stats() {
        Stats s;
        s.running = running_;
        s.elapsed_s = std::chrono::duration<double>(Clock::now() - t_start_).count();
        if (!running_ && stopped_elapsed_ > 0) s.elapsed_s = stopped_elapsed_;
        {
            // include the capture currently in progress so live time isn't lumpy between batches
            const int64_t c0 = cap_t0_;
            s.live_s = live_ns_ * 1e-9;
            if (running_ && c0 >= 0) s.live_s += std::max<int64_t>(0, now_ns() - c0) * 1e-9;
            s.live_s = std::min(s.live_s, s.elapsed_s);
        }
        s.triggers = triggers_; s.batches = batches_;
        s.file_bytes = writer_.bytes(); s.writer_pending = writer_.pending();
        for (int c = 0; c < MAX_CH; ++c) { s.pulses[c] = pulses_[c]; s.adc_to_mv[c] = adc_to_mv_[c]; }
        s.dt_ns = dt_ns_; s.pre_samples = pre_samples_; s.n_samples = n_samples_;
        s.waveform_gen = wave_gen_;
        s.acq_wait_s = wait_ns_ * 1e-9; s.ana_busy_s = busy_ns_ * 1e-9;
        s.waves_dropped = waves_dropped_; s.partial_batches = partial_;
        s.enc_bits = enc_bits_; s.max_adc_spec = spec_max_; s.amp_shift = amp_shift_;
        { std::lock_guard<std::mutex> lk(qm_); s.full_depth = static_cast<int>(full_.size()); s.free_depth = static_cast<int>(free_.size()); }
        { std::lock_guard<std::mutex> lk(em_); s.error = err_; }
        if (!running_ && s.error.empty()) s.error = "";
        return s;
    }

    void set_threshold(double mv) { thr_mv_ = mv; thr_dirty_ = true; }
    void set_waveform_valid_only(bool v) { wf_valid_only_ = v; }

    // Row-major [ph_bin][tot_bin]; PH axis 0..ph_max (mV), ToT axis 0..tot_max (ns)
    std::vector<uint32_t> histogram2d(int ch, double& ph_max, double& tot_max, int& nph, int& nt) {
        std::lock_guard<std::mutex> lk(hm_);
        ph_max = hist_hmax_[ch]; tot_max = tot_max_;
        nph = cfg_.ph_bins; nt = cfg_.tot_bins;
        return hist2d_[ch];
    }
    void clear_histograms() {
        std::lock_guard<std::mutex> lk(hm_);
        for (int c = 0; c < MAX_CH; ++c) std::fill(hist2d_[c].begin(), hist2d_[c].end(), 0u);
    }

    // Latest waveforms (mV, unfiltered) and their pulse metrics
    void waveforms(int ch, std::vector<float>& mv, std::vector<PulseResult>& res, int& n) {
        std::lock_guard<std::mutex> lk(wm_);
        n = n_samples_;
        mv.clear(); res = ring_res_[ch];
        const float s = static_cast<float>(adc_to_mv_[ch]);
        for (auto& w : ring_[ch]) for (int16_t v : w) mv.push_back(v * s);
    }

private:
    Config cfg_;
    pico::Api api_;
    int16_t h_ = 0;
    bool hw_open_ = false;
    int nseg_ = 1, nch_ = 0, ch_idx_[MAX_CH] = {0, 0, 0, 0};
    int pre_samples_ = 0, post_samples_ = 0, n_samples_ = 0;
    uint32_t timebase_ = 0;
    double dt_ns_ = 0, adc_to_mv_[MAX_CH] = {0, 0, 0, 0};
    int16_t max_adc_ = 32767;

    std::atomic<bool> running_{false};
    std::atomic<double> thr_mv_{0};
    std::atomic<bool> thr_dirty_{false}, wf_valid_only_{false};
    std::atomic<uint64_t> triggers_{0}, batches_{0}, live_ns_{0}, wave_gen_{0}, pulses_[MAX_CH];
    std::atomic<int64_t> cap_t0_{-1};  // start (ns since run start) of the capture in progress, -1 if none
    std::atomic<uint64_t> wait_ns_{0}, busy_ns_{0}, waves_dropped_{0}, partial_{0};
    int enc_bits_ = 0, spec_max_ = 2047, amp_shift_ = 0, amp_bits_ = 0;
    uint64_t pk_prev_ev_[MAX_CH] = {0, 0, 0, 0}; int64_t pk_prev_t_[MAX_CH] = {0, 0, 0, 0};
    double stopped_elapsed_ = 0;
    Clock::time_point t_start_;

    static int bitlen(uint32_t v) { int n = 0; while (v) { ++n; v >>= 1; } return n; }

    // Encoding parameters; spec_max_ is the nominal ADC maximum for the selected resolution (127/2047/8191/16383/32767)
    void setup_encoding() {
        static const int mx[5] = {127, 2047, 8191, 16383, 32767};
        spec_max_ = mx[std::max(0, std::min(4, cfg_.resolution))];
        enc_bits_ = cfg_.encoding == 1 ? 64 : cfg_.encoding == 2 ? 32 : cfg_.encoding == 3 ? 16 : 0;
        amp_bits_ = enc_bits_ == 64 ? 16 : enc_bits_ == 32 ? 11 : enc_bits_ == 16 ? 7 : 0;
        amp_shift_ = (enc_bits_ == 64 || enc_bits_ == 0) ? 0 : std::max(0, bitlen(static_cast<uint32_t>(spec_max_)) - amp_bits_);
        if (enc_bits_ == 32 && cfg_.resolution == 1) amp_shift_ = 1;  // 12-bit: >>1 per spec
    }

    uint64_t pack_word(const PulseResult& r, int c) const {
        const double range = pico::range_mv(cfg_.ch_range[c]);
        int64_t raw = static_cast<int64_t>(r.height / range * spec_max_);
        raw = std::max<int64_t>(0, std::min<int64_t>(spec_max_, raw));
        const double pre_ns = pre_samples_ * dt_ns_;
        int64_t rise = static_cast<int64_t>((r.t_cross1 + pre_ns) / dt_ns_);
        rise = std::max<int64_t>(0, rise);
        int64_t tot = static_cast<int64_t>(r.tot / dt_ns_);
        tot = std::max<int64_t>(0, tot);
        const uint64_t pu = r.pileup ? 1 : 0;
        if (enc_bits_ == 64)
            return (pu << 63) | (static_cast<uint64_t>(raw & 0xFFFF) << 47) |
                   (static_cast<uint64_t>(std::min<int64_t>(rise, 0x7FFFFFFF)) << 16) |
                   static_cast<uint64_t>(std::min<int64_t>(tot, 0xFFFF));
        if (enc_bits_ == 32)
            return (pu << 31) | (static_cast<uint64_t>(std::min<int64_t>(raw >> amp_shift_, 0x7FF)) << 20) |
                   (static_cast<uint64_t>(std::min<int64_t>(rise, 0xFFF)) << 8) |
                   static_cast<uint64_t>(std::min<int64_t>(tot, 255));
        const int coarse = static_cast<int>(std::min<int64_t>(15, rise * 16 / std::max(1, n_samples_)));
        const int cat = std::min(15, bitlen(static_cast<uint32_t>(tot)));
        return (pu << 15) | (static_cast<uint64_t>(std::min<int64_t>(raw >> amp_shift_, 0x7F)) << 8) |
               (static_cast<uint64_t>(coarse) << 4) | static_cast<uint64_t>(cat);
    }

    Batch pool_[2];
    std::deque<Batch*> free_, full_;
    std::mutex qm_;
    std::condition_variable cv_free_, cv_full_;
    bool done_ = false;
    std::thread acq_th_, ana_th_;

    std::mutex hm_, wm_, em_;
    std::vector<uint32_t> hist2d_[MAX_CH];
    double hist_hmax_[MAX_CH] = {2000, 2000, 2000, 2000}, tot_max_ = 5000;
    std::deque<std::vector<int16_t>> ring_[MAX_CH];
    std::vector<PulseResult> ring_res_[MAX_CH];
    Writer writer_;
    std::string err_;

    void set_error(const std::string& e) { std::lock_guard<std::mutex> lk(em_); if (err_.empty()) err_ = e; }

    double thr_signed() const {
        const double m = std::fabs(thr_mv_.load());
        return cfg_.rising ? m : -m;
    }

    static std::string esc(const std::string& s) { return s; }

    std::string header_json() {
        char b[1024];
        std::string ch, sc, rg;
        for (int i = 0; i < nch_; ++i) {
            ch += (i ? "," : "") + std::to_string(ch_idx_[i]);
            std::snprintf(b, sizeof b, "%s%.9g", i ? "," : "", adc_to_mv_[ch_idx_[i]]);
            sc += b;
            std::snprintf(b, sizeof b, "%s%.9g", i ? "," : "", pico::range_mv(cfg_.ch_range[ch_idx_[i]]));
            rg += b;
        }
        std::snprintf(b, sizeof b,
            "{\"format\":2,\"height_quanta_per_lsb\":4,\"dt_ns\":%.9g,\"pre_samples\":%d,\"n_samples\":%d,\"threshold_mv\":%.9g,"
            "\"rising\":%s,\"trigger_channel\":%d,\"simulated\":%s,\"encoding_bits\":%d,\"max_adc\":%d,\"amp_shift\":%d,"
            "\"pre_trig_ns\":%.9g,\"timestamps\":%s,\"start_unix\":%lld,",
            dt_ns_, pre_samples_, n_samples_, cfg_.threshold_mv, cfg_.rising ? "true" : "false",
            cfg_.trigger_channel, cfg_.simulate ? "true" : "false",
            enc_bits_, spec_max_, amp_shift_, pre_samples_ * dt_ns_, cfg_.store_timestamps ? "true" : "false",
            static_cast<long long>(std::chrono::duration_cast<std::chrono::seconds>(
                std::chrono::system_clock::now().time_since_epoch()).count()));
        return std::string(b) + "\"channels\":[" + ch + "],\"adc_to_mv\":[" + sc + "],\"range_mv\":[" + rg +
               "],\"meta\":" + cfg_.meta_json + "}";
    }

    std::string footer_json() {
        char b[512];
        std::snprintf(b, sizeof b,
            "{\"triggers\":%llu,\"pulses\":[%llu,%llu,%llu,%llu],\"elapsed_s\":%.6f,\"live_s\":%.6f}",
            (unsigned long long)triggers_.load(), (unsigned long long)pulses_[0].load(),
            (unsigned long long)pulses_[1].load(), (unsigned long long)pulses_[2].load(),
            (unsigned long long)pulses_[3].load(), stopped_elapsed_, live_ns_ * 1e-9);
        return b;
    }

    // ----------------------------------------------------------------- hardware
    std::string setup_hw() {
        std::string e;
        if (!api_.init(e)) return e;
        pico::STATUS st = api_.OpenUnit(&h_, nullptr, cfg_.resolution);
        if (st == pico::DEVICE_IN_USE) {
            for (int16_t h = 16384; h < 16392; ++h) api_.CloseUnit(h);
            Sleep(500);
            st = api_.OpenUnit(&h_, nullptr, cfg_.resolution);
        }
        bool usb = false;
        if (st == pico::POWER_NOT_CONNECTED || st == pico::USB3_ON_NON_USB3) {
            const pico::STATUS ps = api_.ChangePowerSource(h_, st);
            if (ps != 0) { api_.CloseUnit(h_); return "ChangePowerSource failed: " + std::to_string(ps); }
            usb = true;
        } else if (st != 0) {
            if (h_ > 0) api_.CloseUnit(h_);
            return "OpenUnit failed: status " + std::to_string(st);
        }
        hw_open_ = true;

        const int navail = usb ? 2 : 4;
        for (int c = 0; c < navail; ++c) {
            const bool en = cfg_.ch_enabled[c];
            st = api_.SetChannel(h_, c, en, cfg_.coupling, en ? cfg_.ch_range[c] : 7, 0.f);
            if (st) return fail_hw("SetChannel", st);
        }
        for (int c = navail; c < MAX_CH; ++c) cfg_.ch_enabled[c] = false;
        if (!cfg_.ch_enabled[cfg_.trigger_channel]) return fail_hw_msg("trigger channel is not enabled");

        st = api_.MaximumValue(h_, &max_adc_);
        if (st) return fail_hw("MaximumValue", st);
        for (int c = 0; c < MAX_CH; ++c) adc_to_mv_[c] = pico::range_mv(cfg_.ch_range[c]) / max_adc_;

        st = api_.SetSimpleTrigger(h_, 1, cfg_.trigger_channel, thr_adc(), cfg_.rising ? pico::RISING : pico::FALLING,
                                   0, static_cast<int16_t>(cfg_.auto_trigger_ms));
        if (st) return fail_hw("SetSimpleTrigger", st);

        nseg_ = std::max(1, cfg_.batch);
        const int est = std::max(20, static_cast<int>((cfg_.pre_ns + cfg_.post_ns) / cfg_.target_dt_ns));
        int32_t max_s = 0;
        for (;;) {
            st = api_.MemorySegments(h_, nseg_, &max_s);
            if (st == 0 && max_s >= est) break;
            if (nseg_ == 1) return fail_hw_msg("segment memory too small for the requested window");
            nseg_ = std::max(1, nseg_ / 2);
        }
        float dt = 0; int32_t ms = 0; bool found = false;
        const int pre_est = std::max(10, static_cast<int>(std::lround(cfg_.pre_ns / cfg_.target_dt_ns)));
        const int post_est = std::max(10, static_cast<int>(std::lround(cfg_.post_ns / cfg_.target_dt_ns)));
        for (uint32_t tb = 0; tb < 500; ++tb) {
            if (api_.GetTimebase2(h_, tb, pre_est + post_est, &dt, &ms, 0) == 0 && dt >= cfg_.target_dt_ns) {
                timebase_ = tb; dt_ns_ = dt; found = true; break;
            }
        }
        if (!found) return fail_hw_msg("no valid timebase for the requested sampling interval");
        pre_samples_ = std::max(10, static_cast<int>(std::lround(cfg_.pre_ns / dt_ns_)));
        post_samples_ = std::max(10, static_cast<int>(std::lround(cfg_.post_ns / dt_ns_)));
        st = api_.SetNoOfCaptures(h_, nseg_);
        if (st) return fail_hw("SetNoOfCaptures", st);
        return "";
    }

    int16_t thr_adc() const {
        const double rng = pico::range_mv(cfg_.ch_range[cfg_.trigger_channel]);
        const double v = std::max(-1.0, std::min(1.0, thr_signed() / rng)) * max_adc_;
        return static_cast<int16_t>(v);
    }
    std::string fail_hw(const char* what, pico::STATUS st) {
        close_hw();
        return std::string(what) + " failed: status " + std::to_string(st);
    }
    std::string fail_hw_msg(const std::string& m) { close_hw(); return m; }
    void close_hw() {
        if (hw_open_) { api_.Stop(h_); api_.CloseUnit(h_); hw_open_ = false; }
    }

    Batch* take_free() {
        std::unique_lock<std::mutex> lk(qm_);
        if (free_.empty() && running_) {
            const auto w0 = Clock::now();
            cv_free_.wait(lk, [&] { return !free_.empty() || !running_; });
            wait_ns_ += static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - w0).count());
        }
        if (!running_ || free_.empty()) return nullptr;
        Batch* b = free_.front(); free_.pop_front();
        return b;
    }
    void push_full(Batch* b) {
        { std::lock_guard<std::mutex> lk(qm_); full_.push_back(b); }
        cv_full_.notify_one();
    }
    int64_t now_ns() const { return std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - t_start_).count(); }

    void acq_loop() {
        // 1 ms timer resolution so short sleeps don't overshoot (default tick is ~15 ms)
        using TimePeriod = unsigned (__stdcall *)(unsigned);
        HMODULE winmm = LoadLibraryA("winmm.dll");
        TimePeriod tbp = winmm ? reinterpret_cast<TimePeriod>(GetProcAddress(winmm, "timeBeginPeriod")) : nullptr;
        TimePeriod tep = winmm ? reinterpret_cast<TimePeriod>(GetProcAddress(winmm, "timeEndPeriod")) : nullptr;
        if (tbp) tbp(1);
        acq_loop_body();
        if (tep) tep(1);
    }

    void acq_loop_body() {
        std::vector<int16_t> overflow(nseg_);
        std::vector<int64_t> toff(nseg_);
        std::vector<int> tunits(nseg_);
        const size_t per_ch = static_cast<size_t>(nseg_) * n_samples_;
        while (running_) {
            Batch* b = take_free();
            if (!b) break;
            if (thr_dirty_.exchange(false)) {
                api_.SetSimpleTrigger(h_, 1, cfg_.trigger_channel, thr_adc(),
                                      cfg_.rising ? pico::RISING : pico::FALLING, 0,
                                      static_cast<int16_t>(cfg_.auto_trigger_ms));
            }
            int32_t indisp = 0;
            const int64_t t0 = now_ns();
            cap_t0_ = t0;
            pico::STATUS st = api_.RunBlock(h_, pre_samples_, post_samples_, timebase_, &indisp, 0, nullptr, nullptr);
            if (st) { set_error("RunBlock failed: status " + std::to_string(st)); break; }
            // buffers are registered while the scope is already capturing, so this driver work adds no dead time
            for (int k = 0; k < nch_; ++k)
                for (int s = 0; s < nseg_; ++s)
                    api_.SetDataBuffer(h_, ch_idx_[k], b->data.data() + k * per_ch + static_cast<size_t>(s) * n_samples_,
                                       n_samples_, s, 0);
            int16_t ready = 0;
            bool timed_out = false;
            int spins = 0;
            while (running_) {
                api_.IsReady(h_, &ready);
                if (ready) break;
                if ((now_ns() - t0) > static_cast<int64_t>(cfg_.max_batch_ms) * 1000000) { timed_out = true; break; }
                if (++spins < 2000) std::this_thread::yield(); else std::this_thread::sleep_for(std::chrono::microseconds(100));
            }
            api_.Stop(h_);
            const int64_t t1 = now_ns();
            cap_t0_ = -1;
            live_ns_ += static_cast<uint64_t>(t1 - t0);
            if (!running_) { return_free(b); break; }
            uint32_t ncap = 0;
            if (ready) ncap = nseg_;
            else if (timed_out) { api_.GetNoOfCaptures(h_, &ncap); ++partial_; }
            if (ncap == 0) { return_free(b); continue; }
            uint32_t ns = n_samples_;
            st = api_.GetValuesBulk(h_, &ns, 0, ncap - 1, 1, 0, overflow.data());
            if (st) { set_error("GetValuesBulk failed: status " + std::to_string(st)); return_free(b); break; }
            api_.GetTriggerTimeBulk64(h_, toff.data(), tunits.data(), 0, ncap - 1);
            b->ncap = static_cast<int>(ncap);
            static const double to_ns[] = {1e-6, 1e-3, 1.0, 1e3, 1e6, 1e9};
            for (uint32_t i = 0; i < ncap; ++i) {
                const int u = (tunits[i] >= 0 && tunits[i] < 6) ? tunits[i] : 2;
                b->trig_ns[i] = t0 + static_cast<int64_t>(toff[i] * to_ns[u]);
            }
            push_full(b);
        }
        running_ = false;
        cv_full_.notify_all();
    }

    void return_free(Batch* b) {
        { std::lock_guard<std::mutex> lk(qm_); free_.push_back(b); }
        cv_free_.notify_one();
    }

    // ---------------------------------------------------------------- simulator
    std::string setup_sim() {
        dt_ns_ = cfg_.target_dt_ns;
        pre_samples_ = std::max(10, static_cast<int>(std::lround(cfg_.pre_ns / dt_ns_)));
        post_samples_ = std::max(10, static_cast<int>(std::lround(cfg_.post_ns / dt_ns_)));
        max_adc_ = 32512;  // 12-bit scaled like the 5000A series
        for (int c = 0; c < MAX_CH; ++c) adc_to_mv_[c] = pico::range_mv(cfg_.ch_range[c]) / max_adc_;
        nseg_ = std::max(1, cfg_.batch);
        if (!cfg_.ch_enabled[cfg_.trigger_channel]) return "trigger channel is not enabled";
        return "";
    }

    void sim_loop() {
        std::mt19937_64 rng(std::random_device{}());
        std::normal_distribution<double> noise(0.0, 2.0);
        std::exponential_distribution<double> amp_dist(1.0 / 150.0);
        std::uniform_real_distribution<double> uni(0.0, 1.0);
        const double tr = 8.0, tf = 60.0;
        const double tpk = tr * tf / (tf - tr) * std::log(tf / tr);
        const double norm = 1.0 / (std::exp(-tpk / tf) - std::exp(-tpk / tr));
        const size_t per_ch = static_cast<size_t>(nseg_) * n_samples_;
        auto last = Clock::now();
        std::vector<double> shape(n_samples_);

        while (running_) {
            Batch* b = take_free();
            if (!b) break;
            int ncap = 0;
            auto t0 = Clock::now();
            cap_t0_ = std::chrono::duration_cast<std::chrono::nanoseconds>(t0 - t_start_).count();
            while (running_ && ncap == 0) {
                std::this_thread::sleep_for(std::chrono::milliseconds(20));
                const double dt_s = std::chrono::duration<double>(Clock::now() - last).count();
                last = Clock::now();
                std::poisson_distribution<int> pd(std::max(1e-9, cfg_.sim_rate_hz * dt_s));
                ncap = std::min(pd(rng), nseg_);
            }
            if (!running_) { return_free(b); break; }
            const int64_t base = std::chrono::duration_cast<std::chrono::nanoseconds>(t0 - t_start_).count();
            const int64_t span = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - t0).count();
            const double thr = thr_signed(), sgn = cfg_.rising ? 1.0 : -1.0;
            for (int i = 0; i < ncap; ++i) {
                b->trig_ns[i] = base + static_cast<int64_t>(uni(rng) * span);
                const double a0 = std::fabs(thr) + amp_dist(rng);
                const double jitter = uni(rng);
                for (int k = 0; k < nch_; ++k) {
                    const int c = ch_idx_[k];
                    const double rngmv = pico::range_mv(cfg_.ch_range[c]);
                    double amp = std::min(a0 * (c == cfg_.trigger_channel ? 1.0 : 0.5 + 0.5 * uni(rng)), 0.95 * rngmv);
                    int16_t* w = b->data.data() + k * per_ch + static_cast<size_t>(i) * n_samples_;
                    for (int s = 0; s < n_samples_; ++s) {
                        const double t = (s + jitter) * dt_ns_;
                        shape[s] = amp * norm * (std::exp(-t / tf) - std::exp(-t / tr));
                    }
                    int kc = 0;
                    while (kc < n_samples_ - 1 && shape[kc] < std::fabs(thr)) ++kc;
                    const int shift = pre_samples_ - kc;
                    for (int s = 0; s < n_samples_; ++s) {
                        const int src = s - shift;
                        const double v = (src >= 0 && src < n_samples_) ? shape[src] * sgn : 0.0;
                        const double q = (v + noise(rng)) / adc_to_mv_[c];
                        w[s] = static_cast<int16_t>(std::max(-32767.0, std::min(32767.0, q)));
                    }
                }
            }
            // the simulated scope has no readout dead time: waveform synthesis counts as live
            cap_t0_ = -1;
            live_ns_ += static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - t0).count());
            b->ncap = ncap;
            push_full(b);
        }
        running_ = false;
        cv_full_.notify_all();
    }

    // ----------------------------------------------------------------- analysis
    void ana_loop() {
        const size_t per_ch = static_cast<size_t>(nseg_) * n_samples_;
        std::vector<float> sig, raw_mv;
        std::vector<uint32_t> lidx[MAX_CH];
        std::vector<uint8_t> valid;
        std::vector<PulseResult> results;
        uint64_t next_event = 0, prev_event = 0, wprev_event = 0, wcount = 0;
        int64_t prev_time = 0;
        const int nph = cfg_.ph_bins, nt = cfg_.tot_bins;

        for (;;) {
            Batch* b;
            {
                std::unique_lock<std::mutex> lk(qm_);
                cv_full_.wait(lk, [&] { return done_ || !full_.empty(); });
                if (full_.empty()) break;
                b = full_.front(); full_.pop_front();
            }
            const auto busy0 = Clock::now();
            AnalysisParams p;
            p.dt_ns = dt_ns_; p.pre_samples = pre_samples_;
            p.threshold_mv = thr_signed(); p.positive = cfg_.rising;
            p.filter = static_cast<Filter>(cfg_.filter);
            p.int_tau_ns = cfg_.int_tau_ns; p.diff_tau_ns = cfg_.diff_tau_ns;
            const bool want_wave = cfg_.save_waveforms != 0 && writer_.pending() < 512;
            const bool packed = enc_bits_ != 0;
            std::vector<uint8_t> pbuf, wbuf;
            std::vector<uint8_t> kbuf[MAX_CH], tbuf[MAX_CH];  // packed words / timestamp varints per channel
            uint32_t kcount[MAX_CH] = {0, 0, 0, 0};
            uint32_t pcount = 0, wn = 0;
            if (want_wave) put_varint(wbuf, n_samples_);
            valid.assign(static_cast<size_t>(nch_) * b->ncap, 0);
            results.assign(static_cast<size_t>(nch_) * b->ncap, PulseResult{});
            for (int c = 0; c < MAX_CH; ++c) lidx[c].clear();

            for (int i = 0; i < b->ncap; ++i) {
                const uint64_t ev = next_event++;
                int64_t t_ns = std::max<int64_t>(prev_time, b->trig_ns[i]);
                bool time_written = false;
                for (int k = 0; k < nch_; ++k) {
                    const int c = ch_idx_[k];
                    const int16_t* w = b->data.data() + k * per_ch + static_cast<size_t>(i) * n_samples_;
                    p.adc_to_mv = adc_to_mv_[c];
                    condition(w, n_samples_, p, sig);
                    PulseResult r = analyze(sig.data(), n_samples_, p);
                    results[static_cast<size_t>(k) * b->ncap + i] = r;
                    if (r.valid) {
                        valid[static_cast<size_t>(k) * b->ncap + i] = 1;
                        ++pulses_[c];
                        const int hb = std::max(0, std::min(nph - 1, static_cast<int>(r.height / hist_hmax_[c] * nph)));
                        const int tb = std::max(0, std::min(nt - 1, static_cast<int>(r.tot / tot_max_ * nt)));
                        lidx[c].push_back(static_cast<uint32_t>(hb) * nt + tb);
                        if (packed) {
                            put_word(kbuf[c], pack_word(r, c), enc_bits_ / 8);
                            if (cfg_.store_timestamps) {
                                put_varint(tbuf[c], ev - pk_prev_ev_[c]); pk_prev_ev_[c] = ev;
                                put_varint(tbuf[c], static_cast<uint64_t>(std::max<int64_t>(0, t_ns - pk_prev_t_[c])));
                                pk_prev_t_[c] = std::max(pk_prev_t_[c], t_ns);
                            }
                            ++kcount[c]; ++pcount;
                        } else {
                        put_varint(pbuf, ev - prev_event); prev_event = ev;
                        put_varint(pbuf, time_written ? 0 : static_cast<uint64_t>(t_ns - prev_time));
                        if (!time_written) { prev_time = t_ns; time_written = true; }
                        pbuf.push_back(static_cast<uint8_t>(c));
                        // height in 1/4 ADC LSB of this channel's range (see header height_quanta_per_lsb)
                        put_varint(pbuf, static_cast<uint64_t>(std::llround(r.height / (adc_to_mv_[c] / 4.0))));
                        put_f32(pbuf, r.area);
                        put_zz(pbuf, std::lround(r.t_cross1 * 10.f));
                        put_zz(pbuf, std::lround(r.t_peak * 10.f));
                        put_zz(pbuf, std::lround(r.t_cross2 * 10.f));
                        ++pcount;
                        }
                    }
                    if (want_wave && (cfg_.save_waveforms == 1 || r.valid) &&
                        (wcount++ % std::max(1, cfg_.save_waveform_every)) == 0) {
                        put_varint(wbuf, ev - wprev_event); wprev_event = ev;
                        wbuf.push_back(static_cast<uint8_t>(c));
                        int64_t prev = 0;
                        for (int s = 0; s < n_samples_; ++s) { put_zz(wbuf, w[s] - prev); prev = w[s]; }
                        ++wn;
                    }
                }
            }
            triggers_ += b->ncap;
            ++batches_;
            update_ring(b, per_ch, valid, results);
            {
                std::lock_guard<std::mutex> lk(hm_);
                for (int c = 0; c < MAX_CH; ++c)
                    for (uint32_t i : lidx[c]) ++hist2d_[c][i];
            }
            if (cfg_.save_waveforms != 0 && !want_wave) waves_dropped_ += b->ncap * nch_;
            if (packed) {
                for (int c = 0; c < MAX_CH; ++c) {
                    if (!kcount[c]) continue;
                    std::vector<uint8_t> blk;
                    blk.push_back(static_cast<uint8_t>(enc_bits_)); blk.push_back(static_cast<uint8_t>(c));
                    blk.push_back(cfg_.store_timestamps ? 1 : 0); blk.push_back(0);
                    blk.insert(blk.end(), kbuf[c].begin(), kbuf[c].end());
                    blk.insert(blk.end(), tbuf[c].begin(), tbuf[c].end());
                    writer_.submit(BLK_PACKED, kcount[c], std::move(blk));
                }
            } else if (pcount) writer_.submit(BLK_PULSES, pcount, std::move(pbuf));
            if (wn) writer_.submit(BLK_WAVES, wn, std::move(wbuf));
            return_free(b);
            busy_ns_ += static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - busy0).count());
        }
        stopped_elapsed_ = std::chrono::duration<double>(Clock::now() - t_start_).count();
    }

    void update_ring(Batch* b, size_t per_ch, const std::vector<uint8_t>& valid, const std::vector<PulseResult>& res) {
        const bool vonly = wf_valid_only_;
        const int K = std::max(1, cfg_.waveform_ring);
        std::lock_guard<std::mutex> lk(wm_);
        for (int k = 0; k < nch_; ++k) {
            const int c = ch_idx_[k];
            std::deque<std::vector<int16_t>> nr;
            std::vector<PulseResult> nres;
            for (int i = b->ncap - 1; i >= 0 && static_cast<int>(nr.size()) < K; --i) {
                const size_t vi = static_cast<size_t>(k) * b->ncap + i;
                if (vonly && !valid[vi]) continue;
                const int16_t* w = b->data.data() + k * per_ch + static_cast<size_t>(i) * n_samples_;
                nr.emplace_front(w, w + n_samples_);
                nres.insert(nres.begin(), res[vi]);
            }
            if (!nr.empty()) { ring_[c] = std::move(nr); ring_res_[c] = std::move(nres); }
        }
        ++wave_gen_;
    }
};

}  // namespace daq
