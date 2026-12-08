"""Qt-free rate binning shared by PicoDAQ and PicoRate.

The engine keeps a 10 ms time histogram (triggers seen, live time, valid pulses and ROI pulses per channel) that is
independent of the capture batch size, so a rate bin of any width (a multiple of 10 ms) is just a sum of fine bins.
That removes the batch-cadence oscillation that sampling cumulative counters produced.

rate = N / (live - seen * rearm)      error = sqrt(N) / (live - seen * rearm)      variance = error**2
"""
import numpy as np

MAXCH = 4


class RateBinner:
    def __init__(self, engine, rearm_s=0.0):
        self.eng = engine
        self.rearm_s = rearm_s
        self.fine_s = 0.01
        self.reset()

    def reset(self):
        self.seen = np.zeros(0)
        self.live = np.zeros(0)
        self.pul = [np.zeros(0) for _ in range(MAXCH)]
        self.roi = [np.zeros(0) for _ in range(MAXCH)]

    def update(self, partial=False):
        """Pull complete fine bins from the engine (including the trailing partial bin if `partial`)."""
        h = self.eng.time_hist(len(self.seen), partial)
        self.fine_s = h["bin_s"]
        if not len(h["seen"]):
            return 0
        self.seen = np.concatenate([self.seen, h["seen"]])
        self.live = np.concatenate([self.live, h["live_s"]])
        for c in range(MAXCH):
            self.pul[c] = np.concatenate([self.pul[c], h["pulses"][c]])
            self.roi[c] = np.concatenate([self.roi[c], h["roi"][c]])
        return len(h["seen"])

    @property
    def span_s(self):
        return len(self.seen) * self.fine_s

    def bins(self, width_s, ch, final=False):
        """Rebinned arrays for channel `ch`. Only complete bins unless `final` (then the tail keeps its own width)."""
        k = max(1, int(round(width_s / self.fine_s)))
        n = len(self.seen)
        ng = n // k + (1 if final and n % k else 0)
        if ng == 0:
            z = np.zeros(0)
            return dict(t_mid=z, width=z, rate=z, err=z, roi_rate=z, roi_err=z, dead=z, seen=z, pulses=z, roi=z)
        edges = np.minimum(np.arange(ng + 1) * k, n)

        def grp(a):
            cs = np.concatenate([[0.0], np.cumsum(a)])
            return cs[edges[1:]] - cs[edges[:-1]]

        nb = (edges[1:] - edges[:-1]) * self.fine_s
        seen, live, pul, roi = grp(self.seen), grp(self.live), grp(self.pul[ch]), grp(self.roi[ch])
        leff = live - seen * self.rearm_s
        ok = leff > 0.02 * nb
        safe = np.where(ok, leff, 1.0)
        rate = np.where(ok, pul / safe, np.nan)
        err = np.where(ok, np.sqrt(pul) / safe, np.nan)
        rr = np.where(ok, roi / safe, np.nan)
        re = np.where(ok, np.sqrt(roi) / safe, np.nan)
        dead = np.clip(1.0 - np.maximum(leff, 0.0) / nb, 0.0, 1.0)
        t0 = edges[:-1] * self.fine_s
        return dict(t_mid=t0 + nb / 2, width=nb, rate=rate, err=err, roi_rate=rr, roi_err=re, dead=dead,
                    seen=seen, pulses=pul, roi=roi)

    def rolling_live(self, window_s, ch):
        """Point-wise rolling rates over the most recent wall-clock window (seconds)."""
        n = len(self.seen)
        if n == 0:
            z = np.zeros(0)
            return dict(t_mid=z, width=z, rate=z, err=z, roi_rate=z, roi_err=z, dead=z, seen=z, pulses=z, roi=z)
        t_mid = (np.arange(n) + 0.5) * self.fine_s
        width = np.full(n, self.fine_s, float)
        seen = self.seen.astype(float)
        pul = self.pul[ch].astype(float)
        roi = self.roi[ch].astype(float)
        live = self.live.astype(float)
        leff = live - seen * self.rearm_s
        cs_l = np.concatenate([[0.0], np.cumsum(np.maximum(leff, 0.0))])
        cs_s = np.concatenate([[0.0], np.cumsum(seen)])
        cs_p = np.concatenate([[0.0], np.cumsum(pul)])
        cs_r = np.concatenate([[0.0], np.cumsum(roi)])
        i0 = np.zeros(n, int)
        j = 0
        for i in range(n):
            window_start = t_mid[i] - window_s
            while j < i and (j + 1) * self.fine_s <= window_start:
                j += 1
            i0[i] = j + 1
        l = cs_l[np.arange(1, n + 1)] - cs_l[i0]
        s = cs_s[np.arange(1, n + 1)] - cs_s[i0]
        p = cs_p[np.arange(1, n + 1)] - cs_p[i0]
        r = cs_r[np.arange(1, n + 1)] - cs_r[i0]
        ok = l > 0.05 * np.maximum(width, self.fine_s)
        safe = np.where(ok, l, 1.0)
        rate = np.where(ok, p / safe, np.nan)
        err = np.where(ok, np.sqrt(p) / safe, np.nan)
        rr = np.where(ok, r / safe, np.nan)
        re = np.where(ok, np.sqrt(r) / safe, np.nan)
        dead = np.clip(1.0 - np.maximum(l, 0.0) / np.maximum((np.arange(n) - i0 + 1) * self.fine_s, self.fine_s), 0, 1)
        return dict(t_mid=t_mid, width=width, rate=rate, err=err, roi_rate=rr, roi_err=re, dead=dead, seen=s, pulses=p, roi=r)

    @staticmethod
    def rolling(t_mid, width, values, window_s):
        """mean / std (over bins) of `values` in the last `window_s` seconds."""
        if not len(t_mid):
            return 0.0, 0.0, 0
        t_end = t_mid[-1] + width[-1] / 2
        v = values[t_mid >= t_end - window_s]
        v = v[np.isfinite(v)]
        if not len(v):
            return 0.0, 0.0, 0
        return float(v.mean()), (float(v.std(ddof=1)) if len(v) > 1 else 0.0), len(v)
