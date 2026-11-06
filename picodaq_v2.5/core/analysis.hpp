#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <vector>

namespace daq {

enum class Filter : int { None = 0, Integrate = 1, Differentiate = 2, CrRc = 3 };

struct PulseResult {
    bool valid = false;
    bool pileup = false;  // another threshold crossing after the first pulse, or window starts above threshold
    bool tail = false;    // the window already starts above threshold
    bool retrig = false;  // re-trigger on the noisy tail of the previous pulse (gap shorter than merge_ns): not a new pulse
    float height = 0;      // mV, magnitude
    float tot = 0;        // ns
    float area = 0;       // mV*ns above threshold
    float t_cross1 = 0;   // ns relative to trigger
    float t_peak = 0;
    float t_cross2 = 0;
};

struct AnalysisParams {
    double adc_to_mv = 1.0;
    double dt_ns = 1.0;
    int pre_samples = 0;
    double threshold_mv = 0;  // signed: negative for falling edge
    bool positive = true;
    Filter filter = Filter::None;
    double int_tau_ns = 50, diff_tau_ns = 200;
    double merge_ns = 0;  // dips below threshold shorter than this do not end a pulse (noisy tails)
};

// raw ADC -> conditioned mV in `out` (resized to n)
inline void condition(const int16_t* raw, int n, const AnalysisParams& p, std::vector<float>& out) {
    out.resize(n);
    const float s = static_cast<float>(p.adc_to_mv);
    for (int i = 0; i < n; ++i) out[i] = raw[i] * s;
    if (p.filter == Filter::None) return;
    if (p.filter == Filter::Differentiate || p.filter == Filter::CrRc) {
        const float a = static_cast<float>(p.diff_tau_ns / (p.diff_tau_ns + p.dt_ns));
        float prev_in = out[0], prev_out = 0;
        out[0] = 0;
        for (int i = 1; i < n; ++i) {
            const float in = out[i];
            prev_out = a * (prev_out + in - prev_in);
            prev_in = in;
            out[i] = prev_out;
        }
    }
    if (p.filter == Filter::Integrate || p.filter == Filter::CrRc) {
        const float a = static_cast<float>(p.dt_ns / (p.int_tau_ns + p.dt_ns));
        for (int i = 1; i < n; ++i) out[i] = a * out[i] + (1.f - a) * out[i - 1];
    }
}

inline PulseResult analyze(const float* sig, int n, const AnalysisParams& p) {
    PulseResult r;
    const float thr = static_cast<float>(p.threshold_mv);
    auto over = [&](int i) { return p.positive ? sig[i] >= thr : sig[i] <= thr; };
    auto tns = [&](int i) { return static_cast<float>((i - p.pre_samples) * p.dt_ns); };
    auto cross = [&](int i) {  // linear interpolation between i and i+1
        const float v0 = sig[i], v1 = sig[i + 1];
        const float f = (v1 != v0) ? (thr - v0) / (v1 - v0) : 0.f;
        return tns(i) + f * static_cast<float>(p.dt_ns);
    };

    int idx1 = -1;
    for (int i = 0; i + 1 < n; ++i)
        if (!over(i) && over(i + 1)) { idx1 = i; break; }
    if (idx1 < 0) return r;

    const int mg = std::max(0, static_cast<int>(std::lround(p.merge_ns / p.dt_ns)));
    int idx2 = -1;
    for (int i = idx1 + 1; i + 1 < n; ++i) {
        if (!(over(i) && !over(i + 1))) continue;
        int k = i + 1;
        const int lim = std::min(n - 1, i + 1 + mg);
        while (k <= lim && !over(k)) ++k;
        if (k > lim) { idx2 = i; break; }
        i = k - 1;  // re-crossed quickly: same pulse, keep going
    }

    r.t_cross1 = cross(idx1);
    int slice_end;
    if (idx2 >= 0) { r.t_cross2 = cross(idx2); slice_end = idx2 + 1; }
    else { r.t_cross2 = tns(n - 1); slice_end = n; }
    r.tot = r.t_cross2 - r.t_cross1;

    r.tail = over(0);
    r.pileup = r.tail;
    for (int i = idx1; i >= 0; --i)
        if (over(i)) { r.retrig = (idx1 - i) * p.dt_ns <= p.merge_ns; r.pileup = true; break; }
    for (int i = (idx2 >= 0 ? idx2 + 1 : n); i + 1 < n; ++i)
        if (!over(i) && over(i + 1)) { r.pileup = true; break; }

    const int s0 = idx1 + 1;
    if (slice_end <= s0) return r;

    int pk = s0;
    for (int i = s0; i < slice_end; ++i)
        if (p.positive ? sig[i] > sig[pk] : sig[i] < sig[pk]) pk = i;
    r.height = std::fabs(sig[pk]);
    r.t_peak = tns(pk);

    // trapezoid of |v - thr| over [t_cross1, samples..., t_cross2] with zero end points
    double area = 0;
    float tp = r.t_cross1, vp = 0.f;
    for (int i = s0; i < slice_end; ++i) {
        const float t = tns(i), v = std::fabs(sig[i] - thr);
        area += 0.5 * (vp + v) * (t - tp);
        tp = t; vp = v;
    }
    area += 0.5 * vp * (r.t_cross2 - tp);
    r.area = static_cast<float>(area);
    r.valid = true;
    return r;
}

}  // namespace daq
