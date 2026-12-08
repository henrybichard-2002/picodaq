"""Qt-free rate binning shared by PicoDAQ and PicoRate.

The engine keeps a 10 ms time histogram (triggers seen, live time, valid pulses and ROI pulses per channel) that is
independent of the capture batch size, so a rate bin of any width (a multiple of 10 ms) is just a sum of fine bins.

Running cumulative sums of every fine-bin series make rebinning, rolling windows and the headline readout
O(points returned) instead of O(run length).

Every result dict carries the raw sums (`seen`, `pulses`, `roi`, `live`) and the wall width of each point (`width`,
and `roi_width` for the ROI part), so a caller can form N / wall time or N / live time itself:

    rate  = N / (live - seen * rearm)   error = sqrt(N) / (live - seen * rearm)   variance = error**2
"""
import numpy as np

MAXCH = 4


class _CumSum:
    """Append-only cumulative sum with amortised O(1) append; cs[0] = 0, cs[i] = sum of the first i values."""

    def __init__(self):
        self.buf = np.zeros(1024)
        self.n = 0

    def extend(self, values):
        values = np.asarray(values, float)
        m = len(values)
        if m == 0:
            return
        need = self.n + m + 1
        if need > len(self.buf):
            nb = np.zeros(max(need, 2 * len(self.buf)))
            nb[:self.n + 1] = self.buf[:self.n + 1]
            self.buf = nb
        self.buf[self.n + 1:self.n + m + 1] = self.buf[self.n] + np.cumsum(values)
        self.n += m

    @property
    def cs(self):
        return self.buf[:self.n + 1]

    def total(self):
        return float(self.buf[self.n])


_KEYS = ("t", "t_mid", "width", "rate", "err", "roi_rate", "roi_err", "dead", "seen", "pulses", "roi", "live",
         "roi_width", "roi_live")


def _empty():
    z = np.zeros(0)
    return {k: z for k in _KEYS}


def _ratio(num, den, floor):
    """num / den where den > floor, else NaN (vectorised)."""
    ok = den > floor
    safe = np.where(ok, den, 1.0)
    return np.where(ok, num / safe, np.nan), np.where(ok, np.sqrt(num) / safe, np.nan)


class RateBinner:
    def __init__(self, engine, rearm_s=0.0):
        self.eng = engine
        self.rearm_s = rearm_s
        self.fine_s = 0.01
        self.reset()

    def reset(self):
        self._seen = _CumSum()
        self._live = _CumSum()
        self._pul = [_CumSum() for _ in range(MAXCH)]
        self._roi = [_CumSum() for _ in range(MAXCH)]

    # ------------------------------------------------------------------ input
    def update(self, partial=False):
        """Pull complete fine bins from the engine (including the trailing partial bin if `partial`). Returns #new."""
        h = self.eng.time_hist(self.n, partial)
        self.fine_s = h["bin_s"]
        m = len(h["seen"])
        if not m:
            return 0
        self.add_fine(h["seen"], h["live_s"], h["pulses"], h["roi"])
        return m

    def add_fine(self, seen, live_s, pulses, roi):
        """Feed fine bins directly (tests, offline use). pulses/roi: sequences of MAXCH arrays."""
        self._seen.extend(seen)
        self._live.extend(live_s)
        for c in range(MAXCH):
            self._pul[c].extend(pulses[c])
            self._roi[c].extend(roi[c])

    @property
    def n(self):
        return self._seen.n

    @property
    def span_s(self):
        return self.n * self.fine_s

    def bin_of(self, t_s):
        """First fine bin that starts at or after time t_s (clipped to [0, n])."""
        return int(min(max(int(np.ceil(t_s / self.fine_s - 1e-9)), 0), self.n))

    # ----------------------------------------------------------------- output
    def _sums(self, i0, i1, ch):
        d = lambda cs: cs[i1] - cs[i0]  # noqa: E731
        seen, live = d(self._seen.cs), d(self._live.cs)
        return seen, live - seen * self.rearm_s, d(self._pul[ch].cs), d(self._roi[ch].cs)

    def _result(self, i0, i1, j0, ch, t_end, width):
        """Rates over [i0, i1) with ROI over [j0, i1); width = wall seconds of [i0, i1)."""
        seen, leff, pul, _ = self._sums(i0, i1, ch)
        _, rleff, _, roi = self._sums(j0, i1, ch)
        rwidth = (i1 - j0) * self.fine_s
        rate, err = _ratio(pul, leff, 0.02 * width)
        rr, re = _ratio(roi, rleff, 0.02 * np.maximum(rwidth, self.fine_s))
        rr = np.where(rwidth > 0, rr, np.nan)
        re = np.where(rwidth > 0, re, np.nan)
        dead = np.clip(1.0 - np.maximum(leff, 0.0) / width, 0.0, 1.0)
        return dict(t=t_end - width / 2, t_mid=t_end - width / 2, width=width, rate=rate, err=err, roi_rate=rr,
                    roi_err=re, dead=dead, seen=seen, pulses=pul, roi=roi, live=leff, roi_width=rwidth,
                    roi_live=rleff)

    def bins(self, width_s, ch, final=False, roi_start_s=0.0):
        """Rebinned arrays for channel `ch`. Only complete bins unless `final` (then the tail keeps its own width).

        Bins that start before `roi_start_s` have the ROI figures clipped to the part after it (NaN if none).
        """
        k = max(1, int(round(width_s / self.fine_s)))
        n = self.n
        ng = n // k + (1 if final and n % k else 0)
        if ng == 0:
            return _empty()
        edges = np.minimum(np.arange(ng + 1) * k, n)
        i0, i1 = edges[:-1], edges[1:]
        j0 = np.minimum(np.maximum(i0, self.bin_of(roi_start_s)), i1)
        width = (i1 - i0) * self.fine_s
        return self._result(i0, i1, j0, ch, i1 * self.fine_s, width)

    def rolling_live(self, window_s, ch, roi_start_s=0.0, max_points=4000):
        """Trailing-window rates at (at most) max_points times; each point is the rate over the `window_s` seconds
        ending at `t` (shorter at the start of the run). `width` is the window actually covered, `t_mid` its centre."""
        n = self.n
        if n == 0:
            return _empty()
        k = max(1, int(round(window_s / self.fine_s)))
        step = max(1, int(np.ceil(n / max_points)))
        i1 = np.arange(n, 0, -step)[::-1]  # always includes the latest bin
        i0 = np.maximum(i1 - k, 0)
        j0 = np.minimum(np.maximum(i0, self.bin_of(roi_start_s)), i1)
        width = (i1 - i0) * self.fine_s
        out = self._result(i0, i1, j0, ch, i1 * self.fine_s, width)
        out["t"] = i1 * self.fine_s  # a rolling value is known at the END of its window: plot it there
        return out

    def window(self, window_s, ch, roi_start_s=0.0):
        """Counts and rates over the trailing window as scalars: the headline readout. The ROI figures use only the
        part of the window after `roi_start_s` (the moment the ROI was last changed); `roi_width` is that part."""
        n = self.n
        if n == 0:
            return {k: (0.0 if k in ("seen", "pulses", "roi", "live", "width", "roi_width", "roi_live", "dead")
                        else np.nan) for k in _KEYS}
        k = max(1, int(round(window_s / self.fine_s)))
        i0 = max(n - k, 0)
        j0 = min(max(i0, self.bin_of(roi_start_s)), n)
        r = self._result(np.array([i0]), np.array([n]), np.array([j0]), ch, np.array([n * self.fine_s]),
                         np.array([(n - i0) * self.fine_s]))
        return {key: float(v[0]) for key, v in r.items()}

    def totals(self, ch):
        return dict(seen=self._seen.total(), live=self._live.total(), pulses=self._pul[ch].total(),
                    roi=self._roi[ch].total())

    @staticmethod
    def rolling(t_mid, width, values, window_s):
        """mean / std (over bins) of `values` in the last `window_s` seconds (v2.7 readout, kept for the run json)."""
        if not len(t_mid):
            return 0.0, 0.0, 0
        t_end = t_mid[-1] + width[-1] / 2
        v = values[t_mid >= t_end - window_s]
        v = v[np.isfinite(v)]
        if not len(v):
            return 0.0, 0.0, 0
        return float(v.mean()), (float(v.std(ddof=1)) if len(v) > 1 else 0.0), len(v)
