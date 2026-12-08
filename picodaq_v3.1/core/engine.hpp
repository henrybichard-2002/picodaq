#pragma once
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstring>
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

// Region of interest: mode 0 off, 1 pulse height [plo,phi) mV, 2 ToT [tlo,thi) ns, 3 polygon in (PH mV, ToT ns)
struct RoiSpec {
    int mode = 0;
    double plo = 0, phi = 0, tlo = 0, thi = 0;
    std::vector<double> poly;  // x0,y0,x1,y1,...
    bool hit(float h, float t) const {
        if (mode == 1) return phi > plo && h >= plo && h < phi;
        if (mode == 2) return thi > tlo && t >= tlo && t < thi;
        if (mode == 3) {
            const size_t n = poly.size() / 2;
            if (n < 3) return false;
            bool in = false;
            for (size_t i = 0, j = n - 1; i < n; j = i++) {
                const double xi = poly[2 * i], yi = poly[2 * i + 1], xj = poly[2 * j], yj = poly[2 * j + 1];
                if (((yi > t) != (yj > t)) && (h < (xj - xi) * (t - yi) / (yj - yi) + xi)) in = !in;
            }
            return in;
        }
        return false;
    }
};

struct Config {
    bool ch_enabled[MAX_CH] = {true, false, false, false};
    int ch_range[MAX_CH] = {7, 7, 7, 7};  // PicoScope range enum (7 = 2 V)
    int ch_coupling[MAX_CH] = {pico::DC, pico::DC, pico::DC, pico::DC};
    int resolution = 1;                   // 0=8bit 1=12bit 2=14bit 3=15bit 4=16bit
    double target_dt_ns = 16.0;
    double pre_ns = 1000.0, post_ns = 4000.0;
    int trigger_channel = 0;
    bool ch_trig[MAX_CH] = {false, false, false, false};  // channels that fire the hardware trigger (OR); none = trigger_channel
    double ch_pre_ns[MAX_CH] = {0, 0, 0, 0}, ch_post_ns[MAX_CH] = {0, 0, 0, 0};  // per-channel analysis window; 0 = global
    double ch_merge_ns[MAX_CH] = {-1, -1, -1, -1};                                // per-channel tail merge; <0 = global
    int roi_mode[MAX_CH] = {-1, -1, -1, -1};  // -1 = legacy (derive from roi_lo/hi), 0 off, 1 PH, 2 ToT, 3 polygon
    double roi_t_lo_ns[MAX_CH] = {0, 0, 0, 0}, roi_t_hi_ns[MAX_CH] = {0, 0, 0, 0};
    std::vector<double> roi_poly[MAX_CH];
    bool multi_trigger = false;           // hardware OR-trigger over all enabled channels (each with its own threshold/edge)
    double ch_thr_mv[MAX_CH] = {40.0, 40.0, 40.0, 40.0};   // per-channel threshold magnitude; sign follows the edge
    bool ch_rising[MAX_CH] = {true, true, true, true};
    double roi_lo_mv[MAX_CH] = {0, 0, 0, 0}, roi_hi_mv[MAX_CH] = {0, 0, 0, 0};  // ROI on pulse height; hi <= lo = off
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
    double merge_ns = 100.0;              // dips shorter than this stay inside one pulse; re-triggers on a tail are vetoed
    int poll_ms = 10;                     // how often the armed scope is polled for a live trigger count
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
    uint64_t seen = 0, vetoed = 0, pileup = 0;  // triggers seen by the scope / vetoed re-triggers / flagged pileup pulses
    double rearm_s = 0;                   // scope re-arm time per trigger (pre+post window)
    double tot_mean_ns = 0;
    bool multi_trigger_active = false;
    double t_runblock_s = 0, t_getvalues_s = 0, t_copy_s = 0, t_poll_s = 0, readout_s = 0;
    std::string error;
};

struct Batch {
    std::vector<int16_t> data;     // [ch][seg][sample]
    std::vector<int64_t> trig_ns;  // per capture, ns since run start
    int ncap = 0;
    int64_t wm_ns = 0;             // every trigger earlier than this has been delivered (rate-histogram watermark)
};

struct TimeHist {
    double bin_s = 0.01;
    size_t start = 0;
    std::vector<uint32_t> seen, pul[MAX_CH], roi[MAX_CH];
    std::vector<double> live_s;
};

class Engine {
public:
    ~Engine() { stop(); }

    // Returns empty string on success, else an error message.
    std::string start(const Config& cfg) {
        stop();
        cfg_ = cfg;
        err_.clear();
        recount();
        {
            double mp = 0, mo = 0;
            for (int c = 0; c < MAX_CH; ++c) {
                res_pre_[c] = cfg_.ch_pre_ns[c] > 0 ? cfg_.ch_pre_ns[c] : cfg_.pre_ns;
                res_post_[c] = cfg_.ch_post_ns[c] > 0 ? cfg_.ch_post_ns[c] : cfg_.post_ns;
                res_merge_[c] = cfg_.ch_merge_ns[c] >= 0 ? cfg_.ch_merge_ns[c] : cfg_.merge_ns;
                if (cfg_.ch_enabled[c]) { mp = std::max(mp, res_pre_[c]); mo = std::max(mo, res_post_[c]); }
            }
            if (nch_ > 0) { cfg_.pre_ns = mp; cfg_.post_ns = mo; }
        }
        std::string e = cfg_.simulate ? setup_sim() : setup_hw();
        if (!e.empty()) return e;

        n_samples_ = pre_samples_ + post_samples_;
        cfg_.ph_bins = std::max(8, cfg_.ph_bins);
        cfg_.tot_bins = std::max(8, cfg_.tot_bins);
        setup_geometry();
        for (int c = 0; c < MAX_CH; ++c) {
            hist2d_[c].assign(static_cast<size_t>(nph_c_[c]) * nt_c_[c], 0);
            hist_hmax_[c] = nph_c_[c] * ph_base_[c] * ph_g_[c];
            pulses_[c] = 0;
            ring_[c].clear(); ring_res_[c].clear();
        }
        tot_max_ = (cfg_.pre_ns + cfg_.post_ns);
        stopped_elapsed_ = 0;
        triggers_ = 0; batches_ = 0; live_ns_ = 0; wave_gen_ = 0; cap_t0_ = -1;
        seen_done_ = 0; seen_cur_ = 0; vetoed_ = 0; pileup_n_ = 0; tot_cnt_ = 0; tot_sum_ns_ = 0;
        t_rb_ns_ = 0; t_gv_ns_ = 0; t_cp_ns_ = 0; t_poll_ns_ = 0; readout_ns_ = 0;
        wait_ns_ = 0; busy_ns_ = 0; waves_dropped_ = 0; partial_ = 0;
        setup_encoding();
        for (int c = 0; c < MAX_CH; ++c) { pk_prev_ev_[c] = 0; pk_prev_t_[c] = 0; }
        for (int c = 0; c < MAX_CH; ++c) {
            thr_mv_[c] = cfg_.ch_thr_mv[c];
        }
        {
            std::lock_guard<std::mutex> lk(roi_m_);
            for (int c = 0; c < MAX_CH; ++c) {
                RoiSpec& r = roi_[c];
                r = RoiSpec{};
                r.plo = cfg_.roi_lo_mv[c]; r.phi = cfg_.roi_hi_mv[c];
                r.tlo = cfg_.roi_t_lo_ns[c]; r.thi = cfg_.roi_t_hi_ns[c];
                r.poly = cfg_.roi_poly[c];
                r.mode = cfg_.roi_mode[c] >= 0 ? cfg_.roi_mode[c] : (r.phi > r.plo ? 1 : 0);
            }
        }
        thr_dirty_ = false; seen_wm_ = 0; ana_wm_ = 0; pushed_ = 0; ana_done_ = 0;
        {
            std::lock_guard<std::mutex> lk(th_m_);
            th_seen_.clear(); th_live_.clear();
            for (int c = 0; c < MAX_CH; ++c) { th_pul_[c].clear(); th_roi_[c].clear(); }
        }
        wf_valid_only_ = false;

        nch_ = 0;
        for (int c = 0; c < MAX_CH; ++c) if (cfg_.ch_enabled[c]) ch_idx_[nch_++] = c;
        const size_t seg = static_cast<size_t>(nseg_) * n_samples_ * nch_;
        if (cfg_.simulate) multi_active_ = ntrig_ > 1;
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
        s.seen = std::max<uint64_t>(seen_done_, 0) + seen_cur_; s.seen = std::max<uint64_t>(s.seen, triggers_);
        s.vetoed = vetoed_; s.pileup = pileup_n_; s.rearm_s = n_samples_ * dt_ns_ * 1e-9;
        s.multi_trigger_active = multi_active_;
        s.tot_mean_ns = tot_cnt_ ? tot_sum_ns_.load() / tot_cnt_ : 0.0;
        s.t_runblock_s = t_rb_ns_ * 1e-9; s.t_getvalues_s = t_gv_ns_ * 1e-9; s.t_copy_s = t_cp_ns_ * 1e-9;
        s.t_poll_s = t_poll_ns_ * 1e-9; s.readout_s = readout_ns_ * 1e-9;
        s.enc_bits = enc_bits_; s.max_adc_spec = spec_max_; s.amp_shift = amp_shift_;
        { std::lock_guard<std::mutex> lk(qm_); s.full_depth = static_cast<int>(full_.size()); s.free_depth = static_cast<int>(free_.size()); }
        { std::lock_guard<std::mutex> lk(em_); s.error = err_; }
        if (!running_ && s.error.empty()) s.error = "";
        return s;
    }

    void set_threshold(int ch, double mv) { if (ch >= 0 && ch < MAX_CH) { thr_mv_[ch] = mv; thr_dirty_ = true; } }
    void set_roi(int ch, double lo, double hi) {
        if (ch < 0 || ch >= MAX_CH) return;
        std::lock_guard<std::mutex> lk(roi_m_);
        roi_[ch].plo = lo; roi_[ch].phi = hi; roi_[ch].mode = hi > lo ? 1 : 0;
    }
    void set_roi_ex(int ch, int mode, double plo, double phi, double tlo, double thi, const std::vector<double>& poly) {
        if (ch < 0 || ch >= MAX_CH) return;
        std::lock_guard<std::mutex> lk(roi_m_);
        RoiSpec& r = roi_[ch];
        r.mode = mode; r.plo = plo; r.phi = phi; r.tlo = tlo; r.thi = thi; r.poly = poly;
    }

    // Complete 10 ms bins from `from` on. A bin is complete when every capture that belongs to it has been analysed.
    // After the run has stopped (or with partial=true) the trailing partial bin is included too.
    TimeHist time_hist(size_t from, bool partial = false) {
        const int64_t wm = watermark();
        size_t nb = static_cast<size_t>(std::max<int64_t>(0, wm) / TH_NS);
        if (partial || !running_) nb = static_cast<size_t>((std::max<int64_t>(0, wm) + TH_NS - 1) / TH_NS);
        TimeHist o;
        o.bin_s = TH_NS * 1e-9; o.start = from;
        std::lock_guard<std::mutex> lk(th_m_);
        th_ensure(nb);
        nb = std::min(nb, th_seen_.size());
        if (from >= nb) return o;
        o.seen.assign(th_seen_.begin() + from, th_seen_.begin() + nb);
        o.live_s.assign(th_live_.begin() + from, th_live_.begin() + nb);
        for (int c = 0; c < MAX_CH; ++c) {
            o.pul[c].assign(th_pul_[c].begin() + from, th_pul_[c].begin() + nb);
            o.roi[c].assign(th_roi_[c].begin() + from, th_roi_[c].begin() + nb);
        }
        return o;
    }
    void set_waveform_valid_only(bool v) { wf_valid_only_ = v; }

    // Row-major [ph_bin][tot_bin]; PH axis 0..ph_max (mV), ToT axis 0..tot_max (ns)
    // PH bin i covers [(i*g-0.5)*lsb, ((i+1)*g-0.5)*lsb) mV (bins centred on ADC codes, ph_off = -0.5*lsb);
    // ToT bin j covers [j*bw, (j+1)*bw) ns with bw a multiple of the sample interval.
    std::vector<uint32_t> histogram2d(int ch, double& ph_max, double& tot_max, int& nph, int& nt, double& ph_off) {
        std::lock_guard<std::mutex> lk(hm_);
        nph = nph_c_[ch]; nt = nt_c_[ch];
        ph_max = nph * ph_base_[ch] * ph_g_[ch]; tot_max = nt * tot_bw_[ch];
        ph_off = -0.5 * ph_base_[ch];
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
    static constexpr int64_t TH_NS = 10000000;  // rate-histogram resolution: 10 ms
    std::atomic<double> thr_mv_[MAX_CH];
    std::atomic<int64_t> seen_wm_{0}, ana_wm_{0};
    std::atomic<uint64_t> pushed_{0}, ana_done_{0};
    bool multi_active_ = false;
    int ntrig_ = 0; bool trig_[MAX_CH] = {false, false, false, false};
    double res_pre_[MAX_CH] = {}, res_post_[MAX_CH] = {}, res_merge_[MAX_CH] = {};
    int pre_c_[MAX_CH] = {}, post_c_[MAX_CH] = {}, n_c_[MAX_CH] = {}, off_c_[MAX_CH] = {};
    int nph_c_[MAX_CH] = {}, nt_c_[MAX_CH] = {}, ph_g_[MAX_CH] = {1, 1, 1, 1}, adc_step_ = 1;
    double ph_base_[MAX_CH] = {1, 1, 1, 1}, tot_bw_[MAX_CH] = {1, 1, 1, 1};
    std::mutex roi_m_;
    RoiSpec roi_[MAX_CH];
    std::mutex th_m_;
    std::vector<uint32_t> th_seen_, th_pul_[MAX_CH], th_roi_[MAX_CH];
    std::vector<double> th_live_;

    void recount() {
        nch_ = 0;
        for (int c = 0; c < MAX_CH; ++c) if (cfg_.ch_enabled[c]) ch_idx_[nch_++] = c;
        ntrig_ = 0;
        for (int c = 0; c < MAX_CH; ++c) {
            trig_[c] = cfg_.ch_enabled[c] && (cfg_.ch_trig[c] || cfg_.multi_trigger);
            ntrig_ += trig_[c] ? 1 : 0;
        }
        if (ntrig_ == 0 && nch_ > 0) {
            const int t = cfg_.ch_enabled[cfg_.trigger_channel] ? cfg_.trigger_channel : ch_idx_[0];
            trig_[t] = true; ntrig_ = 1;
        }
        if (ntrig_ > 0 && !(cfg_.trigger_channel >= 0 && cfg_.trigger_channel < MAX_CH && trig_[cfg_.trigger_channel]))
            for (int c = 0; c < MAX_CH; ++c) if (trig_[c]) { cfg_.trigger_channel = c; break; }
    }
    void setup_geometry() {
        static const int bits[5] = {8, 12, 14, 15, 16};
        adc_step_ = 1 << (16 - bits[std::max(0, std::min(4, cfg_.resolution))]);
        for (int c = 0; c < MAX_CH; ++c) {
            pre_c_[c] = std::max(2, std::min(pre_samples_, static_cast<int>(std::lround(res_pre_[c] / dt_ns_))));
            post_c_[c] = std::max(2, std::min(post_samples_, static_cast<int>(std::lround(res_post_[c] / dt_ns_))));
            n_c_[c] = pre_c_[c] + post_c_[c];
            off_c_[c] = pre_samples_ - pre_c_[c];
            const double base = std::max(1e-9, adc_to_mv_[c] * adc_step_);
            ph_base_[c] = base;
            const int ncodes = static_cast<int>(std::floor(pico::range_mv(cfg_.ch_range[c]) / base)) + 1;
            int g = 1;
            while ((ncodes + g - 1) / g > cfg_.ph_bins) g *= 2;
            ph_g_[c] = g; nph_c_[c] = (ncodes + g - 1) / g;
            int tg = 1;
            while ((n_c_[c] + tg - 1) / tg > cfg_.tot_bins) tg *= 2;
            tot_bw_[c] = dt_ns_ * tg; nt_c_[c] = (n_c_[c] + tg - 1) / tg;
        }
    }
    int64_t watermark() const {
        const uint64_t p = pushed_.load();
        int64_t s = seen_wm_.load();
        if (p != ana_done_.load()) s = std::min(s, ana_wm_.load());
        return s;
    }
    void th_ensure(size_t n) {  // th_m_ held
        if (th_seen_.size() >= n) return;
        th_seen_.resize(n, 0); th_live_.resize(n, 0.0);
        for (int c = 0; c < MAX_CH; ++c) { th_pul_[c].resize(n, 0); th_roi_[c].resize(n, 0); }
    }
    static size_t th_bin(int64_t t) { return static_cast<size_t>(std::max<int64_t>(0, t) / TH_NS); }
    void th_add_live(int64_t t0, int64_t t1) {
        if (t1 <= t0) return;
        std::lock_guard<std::mutex> lk(th_m_);
        th_ensure(th_bin(t1) + 1);
        for (size_t b = th_bin(t0); b <= th_bin(t1); ++b) {
            const int64_t lo = std::max<int64_t>(t0, static_cast<int64_t>(b) * TH_NS);
            const int64_t hi = std::min<int64_t>(t1, static_cast<int64_t>(b + 1) * TH_NS);
            if (hi > lo) th_live_[b] += (hi - lo) * 1e-9;
        }
    }
    void th_add_seen(const Batch* b) {
        std::lock_guard<std::mutex> lk(th_m_);
        for (int i = 0; i < b->ncap; ++i) {
            const size_t k = th_bin(b->trig_ns[i]);
            th_ensure(k + 1);
            ++th_seen_[k];
        }
    }
    std::atomic<bool> thr_dirty_{false}, wf_valid_only_{false};
    std::atomic<uint64_t> triggers_{0}, batches_{0}, live_ns_{0}, wave_gen_{0}, pulses_[MAX_CH];
    std::atomic<int64_t> cap_t0_{-1};  // start (ns since run start) of the capture in progress, -1 if none
    std::atomic<uint64_t> seen_done_{0}, seen_cur_{0}, vetoed_{0}, pileup_n_{0}, tot_cnt_{0};
    std::atomic<double> tot_sum_ns_{0};
    std::atomic<uint64_t> t_rb_ns_{0}, t_gv_ns_{0}, t_cp_ns_{0}, t_poll_ns_{0}, readout_ns_{0};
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
        const double pre_ns = pre_c_[c] * dt_ns_;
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
        const int coarse = static_cast<int>(std::min<int64_t>(15, rise * 16 / std::max(1, n_c_[c])));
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

    double thr_signed(int c) const {
        const double m = std::fabs(thr_mv_[c].load());
        return cfg_.ch_rising[c] ? m : -m;
    }

    static std::string esc(const std::string& s) { return s; }

    std::string header_json() {
        char b[1024];
        std::string ch, sc, rg, th, ed, cp, pc, nc, mc, tg;
        for (int i = 0; i < nch_; ++i) {
            const int c = ch_idx_[i];
            std::snprintf(b, sizeof b, "%s%.9g", i ? "," : "", cfg_.ch_thr_mv[c]);
            th += b;
            ed += std::string(i ? "," : "") + (cfg_.ch_rising[c] ? "true" : "false");
            cp += std::string(i ? "," : "") + (cfg_.ch_coupling[c] ? "\"DC\"" : "\"AC\"");
            ch += (i ? "," : "") + std::to_string(ch_idx_[i]);
            pc += (i ? "," : "") + std::to_string(pre_c_[c] * dt_ns_);
            nc += (i ? "," : "") + std::to_string(n_c_[c]);
            mc += (i ? "," : "") + std::to_string(res_merge_[c]);
            tg += std::string(i ? "," : "") + (trig_[c] ? "true" : "false");
            std::snprintf(b, sizeof b, "%s%.9g", i ? "," : "", adc_to_mv_[ch_idx_[i]]);
            sc += b;
            std::snprintf(b, sizeof b, "%s%.9g", i ? "," : "", pico::range_mv(cfg_.ch_range[ch_idx_[i]]));
            rg += b;
        }
        std::snprintf(b, sizeof b,
            "{\"format\":2,\"height_quanta_per_lsb\":4,\"dt_ns\":%.9g,\"pre_samples\":%d,\"n_samples\":%d,\"threshold_mv\":%.9g,"
            "\"rising\":%s,\"trigger_channel\":%d,\"simulated\":%s,\"encoding_bits\":%d,\"max_adc\":%d,\"amp_shift\":%d,"
            "\"pre_trig_ns\":%.9g,\"timestamps\":%s,\"start_unix\":%lld,",
            dt_ns_, pre_samples_, n_samples_, cfg_.ch_thr_mv[cfg_.trigger_channel], cfg_.ch_rising[cfg_.trigger_channel] ? "true" : "false",
            cfg_.trigger_channel, cfg_.simulate ? "true" : "false",
            enc_bits_, spec_max_, amp_shift_, pre_samples_ * dt_ns_, cfg_.store_timestamps ? "true" : "false",
            static_cast<long long>(std::chrono::duration_cast<std::chrono::seconds>(
                std::chrono::system_clock::now().time_since_epoch()).count()));
        return std::string(b) + "\"channels\":[" + ch + "],\"adc_to_mv\":[" + sc + "],\"range_mv\":[" + rg +
               "],\"thresholds_mv\":[" + th + "],\"rising_ch\":[" + ed + "],\"coupling\":[" + cp +
               "],\"pre_ns_ch\":[" + pc + "],\"n_samples_ch\":[" + nc + "],\"merge_ns_ch\":[" + mc + "],\"trig_ch\":[" + tg +
               "],\"ph_lsb_mv\":" + std::to_string(adc_to_mv_[ch_idx_[0]] * adc_step_) +
               ",\"multi_trigger\":" + (multi_active_ ? "true" : "false") + ",\"meta\":" + cfg_.meta_json + "}";
    }

    std::string footer_json() {
        char b[512];
        std::snprintf(b, sizeof b,
            "{\"triggers\":%llu,\"pulses\":[%llu,%llu,%llu,%llu],\"elapsed_s\":%.6f,\"live_s\":%.6f,\"seen\":%llu,\"vetoed\":%llu,\"pileup\":%llu,\"rearm_s\":%.9g}",
            (unsigned long long)triggers_.load(), (unsigned long long)pulses_[0].load(),
            (unsigned long long)pulses_[1].load(), (unsigned long long)pulses_[2].load(),
            (unsigned long long)pulses_[3].load(), stopped_elapsed_, live_ns_ * 1e-9,
            (unsigned long long)seen_done_.load(), (unsigned long long)vetoed_.load(), (unsigned long long)pileup_n_.load(),
            n_samples_ * dt_ns_ * 1e-9);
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
            st = api_.SetChannel(h_, c, en, cfg_.ch_coupling[c], en ? cfg_.ch_range[c] : 7, 0.f);
            if (st) return fail_hw("SetChannel", st);
        }
        for (int c = navail; c < MAX_CH; ++c) cfg_.ch_enabled[c] = false;
        recount();
        if (!cfg_.ch_enabled[cfg_.trigger_channel]) return fail_hw_msg("trigger channel is not enabled");

        st = api_.MaximumValue(h_, &max_adc_);
        if (st) return fail_hw("MaximumValue", st);
        for (int c = 0; c < MAX_CH; ++c) adc_to_mv_[c] = pico::range_mv(cfg_.ch_range[c]) / max_adc_;

        { const std::string te = arm_trigger(); if (!te.empty()) return fail_hw_msg(te); }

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

    int16_t thr_adc(int c) const {
        const double rng = pico::range_mv(cfg_.ch_range[c]);
        const double v = std::max(-1.0, std::min(1.0, thr_signed(c) / rng)) * max_adc_;
        return static_cast<int16_t>(v);
    }

    // Hardware trigger: OR over all enabled channels (each with its own level/edge) if requested and supported,
    // otherwise a simple trigger on the trigger channel.
    std::string arm_trigger() {
        const int16_t auto_ms = static_cast<int16_t>(cfg_.auto_trigger_ms);
        multi_active_ = false;
        if (ntrig_ > 1 && api_.SetTrigProps && api_.SetTrigCondV2 && api_.SetTrigDir) {
            pico::TrigProps pr[MAX_CH]; pico::TrigCond cd[MAX_CH]; int dir[MAX_CH]; int n = 0;
            for (int c = 0; c < MAX_CH; ++c) dir[c] = pico::RISING;
            for (int k = 0; k < nch_; ++k) {
                const int c = ch_idx_[k];
                if (!trig_[c]) continue;
                const int16_t t = thr_adc(c);
                pr[n] = pico::TrigProps{t, 0, t, 0, c, 0};
                std::memset(&cd[n], 0, sizeof(pico::TrigCond));
                cd[n].state[c] = 1;
                dir[c] = cfg_.ch_rising[c] ? pico::RISING : pico::FALLING;
                ++n;
            }
            if (api_.SetTrigProps(h_, pr, static_cast<int16_t>(n), 0, auto_ms) == 0 &&
                api_.SetTrigCondV2(h_, cd, static_cast<int16_t>(n), 3) == 0 &&
                api_.SetTrigDir(h_, dir[0], dir[1], dir[2], dir[3], pico::RISING, pico::RISING) == 0) {
                multi_active_ = true;
                return "";
            }
        }
        const int tc = cfg_.trigger_channel;
        for (int c = 0; c < MAX_CH; ++c) trig_[c] = (c == tc);
        ntrig_ = 1;
        const pico::STATUS st = api_.SetSimpleTrigger(h_, 1, tc, thr_adc(tc),
                                                      cfg_.ch_rising[tc] ? pico::RISING : pico::FALLING, 0, auto_ms);
        return st ? "SetSimpleTrigger failed: status " + std::to_string(st) : "";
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
        const size_t per_ch = static_cast<size_t>(nseg_) * n_samples_;
        // scope-side buffers are registered once: re-registering nseg x nch buffers per batch cost far more than the capture
        std::vector<int16_t> sbuf(per_ch * nch_);
        for (int k = 0; k < nch_; ++k)
            for (int s = 0; s < nseg_; ++s)
                api_.SetDataBuffer(h_, ch_idx_[k], sbuf.data() + k * per_ch + static_cast<size_t>(s) * n_samples_,
                                   n_samples_, s, 0);
        double readout_avg_ms = 0;
        auto ns_since = [](Clock::time_point a) {
            return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - a).count());
        };
        while (running_) {
            Batch* b = take_free();
            if (!b) break;
            if (thr_dirty_.exchange(false)) {
                arm_trigger();
            }
            int32_t indisp = 0;
            const auto rb0 = Clock::now();
            const int64_t t0 = now_ns();
            cap_t0_ = t0;
            pico::STATUS st = api_.RunBlock(h_, pre_samples_, post_samples_, timebase_, &indisp, 0, nullptr, nullptr);
            t_rb_ns_ += ns_since(rb0);
            if (st) { set_error("RunBlock failed: status " + std::to_string(st)); break; }
            const int64_t flush_ns = static_cast<int64_t>(
                std::min(1000.0, std::max<double>(cfg_.max_batch_ms, 8.0 * readout_avg_ms)) * 1e6);
            int16_t ready = 0;
            bool timed_out = false;
            int spins = 0;
            int64_t next_poll = t0 + static_cast<int64_t>(cfg_.poll_ms) * 1000000;
            while (running_) {
                api_.IsReady(h_, &ready);
                if (ready) break;
                const int64_t now = now_ns();
                if (now - t0 > flush_ns) { timed_out = true; break; }
                if (cfg_.poll_ms > 0 && now >= next_poll) {  // best effort live count, ignored if the driver refuses
                    const auto p0 = Clock::now();
                    uint32_t n = 0;
                    if (api_.GetNoOfCaptures(h_, &n) == 0 && n <= static_cast<uint32_t>(nseg_)) seen_cur_ = std::max<uint64_t>(seen_cur_, n);
                    t_poll_ns_ += ns_since(p0);
                    next_poll = now_ns() + static_cast<int64_t>(cfg_.poll_ms) * 1000000;
                }
                if (++spins < 2000) std::this_thread::yield(); else std::this_thread::sleep_for(std::chrono::microseconds(100));
            }
            api_.Stop(h_);
            const int64_t t1 = now_ns();
            cap_t0_ = -1;
            live_ns_ += static_cast<uint64_t>(t1 - t0);
            th_add_live(t0, t1);
            if (!running_) { return_free(b); break; }
            uint32_t ncap = 0;
            if (ready) ncap = nseg_;
            else if (timed_out) { api_.GetNoOfCaptures(h_, &ncap); ++partial_; }
            if (ncap > static_cast<uint32_t>(nseg_)) ncap = nseg_;
            if (ncap == 0) { seen_cur_ = 0; seen_wm_ = t1; return_free(b); continue; }
            const auto ro0 = Clock::now();
            uint32_t ns = n_samples_;
            const auto gv0 = Clock::now();
            st = api_.GetValuesBulk(h_, &ns, 0, ncap - 1, 1, 0, overflow.data());
            t_gv_ns_ += ns_since(gv0);
            if (st) { set_error("GetValuesBulk failed: status " + std::to_string(st)); return_free(b); break; }
            const auto cp0 = Clock::now();
            for (int k = 0; k < nch_; ++k)
                std::memcpy(b->data.data() + k * per_ch, sbuf.data() + k * per_ch,
                            static_cast<size_t>(ncap) * n_samples_ * sizeof(int16_t));
            t_cp_ns_ += ns_since(cp0);
            b->ncap = static_cast<int>(ncap);
            // the driver only gives sub-sample offsets, so spread the triggers evenly over the capture window (estimate)
            for (uint32_t i = 0; i < ncap; ++i)
                b->trig_ns[i] = t0 + static_cast<int64_t>((i + 0.5) * static_cast<double>(t1 - t0) / ncap);
            const uint64_t ro = ns_since(ro0);
            readout_ns_ += ro;
            readout_avg_ms = readout_avg_ms == 0 ? ro * 1e-6 : 0.7 * readout_avg_ms + 0.3 * ro * 1e-6;
            seen_done_ += ncap; seen_cur_ = 0;
            b->wm_ns = t1;
            th_add_seen(b);
            ++pushed_;
            push_full(b);
            seen_wm_ = t1;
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

    // Simulated He-3-like detector: Poisson arrivals, full-energy peak plus proton/triton wall-effect continua,
    // 1-3 us pulses with a slow-tail population. Overlapping pulses are superimposed (real pileup) and the simulated
    // scope ignores triggers during its capture + re-arm window, like the hardware.
    struct SimEv { double t, amp, tr, tf, f[MAX_CH]; };  // amp: fraction of the full-energy peak (0.40 x channel range)

    void sim_loop() {
        std::mt19937_64 rng(std::random_device{}());
        std::normal_distribution<double> noise(0.0, 2.0), gauss(0.0, 1.0);
        std::uniform_real_distribution<double> uni(0.0, 1.0);
        const double pre_ns = pre_samples_ * dt_ns_, post_ns = post_samples_ * dt_ns_;
        const size_t per_ch = static_cast<size_t>(nseg_) * n_samples_;
        std::deque<SimEv> evs;
        size_t scan = 0;
        double gen_t = 0, next_free = 0;
        auto ampc = [&](const SimEv& e, int c) { return e.amp * 0.40 * pico::range_mv(cfg_.ch_range[c]) * e.f[c]; };
        std::vector<float> acc(n_samples_);

        auto shape = [&](const SimEv& e, double t) {  // unit-peak pulse
            if (t <= 0) return 0.0;
            const double tpk = e.tr * e.tf / (e.tf - e.tr) * std::log(e.tf / e.tr);
            return (std::exp(-t / e.tf) - std::exp(-t / e.tr)) / (std::exp(-tpk / e.tf) - std::exp(-tpk / e.tr));
        };

        while (running_) {
            Batch* b = take_free();
            if (!b) break;
            const auto t0 = Clock::now();
            const int64_t base = std::chrono::duration_cast<std::chrono::nanoseconds>(t0 - t_start_).count();
            cap_t0_ = base;
            int ncap = 0;
            double thr[MAX_CH];
            for (int c = 0; c < MAX_CH; ++c) thr[c] = std::fabs(thr_signed(c));
            while (running_ && ncap == 0) {
                const double now_t = static_cast<double>(now_ns());
                if (now_t > gen_t) {
                    std::poisson_distribution<int> pd(std::max(1e-12, cfg_.sim_rate_hz * (now_t - gen_t) * 1e-9));
                    const int n = pd(rng);
                    std::vector<double> ts(n);
                    for (auto& t : ts) t = gen_t + uni(rng) * (now_t - gen_t);
                    std::sort(ts.begin(), ts.end());
                    for (double t : ts) {
                        SimEv e;
                        e.t = t;
                        const double u = uni(rng);
                        if (u < 0.55) e.amp = 1.0 + 0.05 * gauss(rng);
                        else if (u < 0.85) e.amp = 0.75 * uni(rng);  // proton wall effect (573/764 keV)
                        else e.amp = 0.25 * uni(rng);                 // triton wall effect (191/764 keV)
                        e.amp = std::max(e.amp, 0.0);
                        e.tr = 100.0 + 200.0 * uni(rng);
                        e.tf = 850.0 * std::exp(0.25 * gauss(rng)) * (uni(rng) < 0.05 ? 2.5 : 1.0);
                        e.tf = std::max(e.tf, e.tr * 1.5);
                        const int hit = ch_idx_[std::min(nch_ - 1, static_cast<int>(uni(rng) * nch_))];
                        for (int c = 0; c < MAX_CH; ++c)
                            e.f[c] = multi_active_ ? (c == hit ? 1.0 : (uni(rng) < 0.3 ? 0.5 + 0.5 * uni(rng) : 0.0))
                                                   : (c == cfg_.trigger_channel ? 1.0 : 0.5 + 0.5 * uni(rng));
                        evs.push_back(e);
                    }
                    gen_t = now_t;
                }
                while (scan < evs.size() && ncap < nseg_) {
                    const SimEv& e = evs[scan];
                    if (e.t < next_free) { ++scan; continue; }
                    // earliest threshold crossing on any triggering channel (superposed neighbours ignored)
                    double tc = 1e30;
                    for (int k = 0; k < nch_; ++k) {
                        const int c = ch_idx_[k];
                        if (!trig_[c]) continue;
                        const double a = ampc(e, c);
                        if (a < thr[c] * 1.05) continue;
                        double tt = 0;
                        while (tt < 6.0 * e.tf && a * shape(e, tt) < thr[c]) tt += 4.0;
                        tc = std::min(tc, tt);
                    }
                    if (tc > 1e29) { ++scan; continue; }
                    const double t_trig = e.t + tc;
                    if (t_trig + post_ns > now_t) break;  // window not complete yet
                    const double w0 = t_trig - pre_ns;
                    for (int k = 0; k < nch_; ++k) {
                        const int c = ch_idx_[k];
                        const double rngmv = pico::range_mv(cfg_.ch_range[c]);
                        std::fill(acc.begin(), acc.end(), 0.f);
                        for (const SimEv& o : evs) {
                            if (o.t > w0 + n_samples_ * dt_ns_) break;
                            if (o.t + 12.0 * o.tf < w0) continue;
                            const double amp = ampc(o, c);
                            int s0 = std::max(0, static_cast<int>(std::ceil((o.t - w0) / dt_ns_)));
                            double t = w0 + s0 * dt_ns_ - o.t;
                            const double tpk = o.tr * o.tf / (o.tf - o.tr) * std::log(o.tf / o.tr);
                            const double nrm = amp / (std::exp(-tpk / o.tf) - std::exp(-tpk / o.tr));
                            double ef = std::exp(-t / o.tf), er = std::exp(-t / o.tr);
                            const double kf = std::exp(-dt_ns_ / o.tf), kr = std::exp(-dt_ns_ / o.tr);
                            for (int s = s0; s < n_samples_; ++s) {
                                acc[s] += static_cast<float>(nrm * (ef - er));
                                ef *= kf; er *= kr;
                            }
                        }
                        int16_t* w = b->data.data() + k * per_ch + static_cast<size_t>(ncap) * n_samples_;
                        for (int s = 0; s < n_samples_; ++s) {
                            const double v = std::min(static_cast<double>(acc[s]), 0.98 * rngmv) * (cfg_.ch_rising[c] ? 1.0 : -1.0);
                            const double q = std::round((v + noise(rng)) / adc_to_mv_[c] / adc_step_) * adc_step_;
                            w[s] = static_cast<int16_t>(std::max(-32767.0, std::min(32767.0, q)));
                        }
                    }
                    b->trig_ns[ncap++] = static_cast<int64_t>(t_trig);
                    next_free = t_trig + post_ns + pre_ns;
                    ++scan;
                }
                while (scan > 0 && !evs.empty() && evs.front().t < now_t - 60000.0) { evs.pop_front(); --scan; }
                if (ncap == 0) std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
            if (!running_) { return_free(b); break; }
            cap_t0_ = -1;
            live_ns_ += static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - t0).count());
            b->ncap = ncap;
            seen_done_ += ncap;
            const int64_t tend = now_ns();
            int64_t wm = tend - static_cast<int64_t>(pre_ns + post_ns + 40000.0);
            if (scan < evs.size()) wm = std::min<int64_t>(wm, static_cast<int64_t>(evs[scan].t));
            wm = std::max<int64_t>(wm, seen_wm_.load());
            b->wm_ns = wm;
            th_add_live(base, tend);
            th_add_seen(b);
            ++pushed_;
            push_full(b);
            seen_wm_ = wm;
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
            p.filter = static_cast<Filter>(cfg_.filter);
            p.int_tau_ns = cfg_.int_tau_ns; p.diff_tau_ns = cfg_.diff_tau_ns; p.merge_ns = cfg_.merge_ns;
            const int64_t batch_wm = b->wm_ns;
            RoiSpec roi[MAX_CH];
            { std::lock_guard<std::mutex> lk(roi_m_); for (int c = 0; c < MAX_CH; ++c) roi[c] = roi_[c]; }
            std::vector<uint32_t> tpul[MAX_CH], troi[MAX_CH];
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
                    p.threshold_mv = thr_signed(c); p.positive = cfg_.ch_rising[c];
                    p.pre_samples = pre_c_[c]; p.merge_ns = res_merge_[c];
                    condition(w + off_c_[c], n_c_[c], p, sig);
                    PulseResult r = analyze(sig.data(), n_c_[c], p);
                    if (r.retrig) {  // same pulse as the previous capture: do not count it twice
                        if (c == cfg_.trigger_channel) ++vetoed_;
                        r.valid = false;
                    }
                    results[static_cast<size_t>(k) * b->ncap + i] = r;
                    if (r.valid) {
                        if (c == cfg_.trigger_channel) {
                            if (r.pileup) ++pileup_n_;
                            tot_sum_ns_.store(tot_sum_ns_.load() + r.tot); ++tot_cnt_;
                        }
                        valid[static_cast<size_t>(k) * b->ncap + i] = 1;
                        ++pulses_[c];
                        {
                            const uint32_t tbin = static_cast<uint32_t>(th_bin(b->trig_ns[i]));
                            tpul[c].push_back(tbin);
                            if (roi[c].hit(r.height, r.tot)) troi[c].push_back(tbin);
                        }
                        const int code = static_cast<int>(std::lround(r.height / ph_base_[c]));
                        const int hb = std::max(0, std::min(nph_c_[c] - 1, code / ph_g_[c]));
                        const int tb = std::max(0, std::min(nt_c_[c] - 1, static_cast<int>(r.tot / tot_bw_[c])));
                        lidx[c].push_back(static_cast<uint32_t>(hb) * nt_c_[c] + tb);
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
            {
                std::lock_guard<std::mutex> lk(th_m_);
                for (int c = 0; c < MAX_CH; ++c) {
                    for (uint32_t k : tpul[c]) { th_ensure(k + 1); ++th_pul_[c][k]; }
                    for (uint32_t k : troi[c]) { th_ensure(k + 1); ++th_roi_[c][k]; }
                }
            }
            ana_wm_ = std::max<int64_t>(ana_wm_.load(), batch_wm);
            ++ana_done_;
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
