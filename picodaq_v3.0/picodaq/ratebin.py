"""Qt-free rate binning shared by PicoDAQ and PicoRate.

The engine keeps a 10 ms time histogram (triggers seen, live time, valid pulses and ROI pulses per channel) that is
independent of the capture batch size, so a rate bin of any width (a multiple of 10 ms) is just a sum of fine bins.

v3.0 keeps running cumulative sums of every fine-bin series, so rebinning, rolling windows and the headline readout
cost O(points returned) instead of O(run length): a multi-hour run redraws as fast as the first second.

rate = N / (live - seen * rearm)      error = sqrt(N) / (live - seen * rearm)      variance = error**2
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


def _empty():
    z = np.zeros(0)
    return dict(t_mid=z, width=z, rate=z, err=z, roi_rate=z, roi_err=z, dead=z, seen=z, pulses=z, roi=z)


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
        self._seen.extend(h["seen"])
        self._live.extend(h["live_s"])
        for c in range(MAXCH):
            self._pul[c].extend(h["pulses"][c])
            self._roi[c].extend(h["roi"][c])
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

    # ----------------------------------------------------------------- output
    def _rates(self, i0, i1, ch, nb):
        """Rates for fine-bin index ranges [i0, i1) with wall widths nb (s)."""
        d = lambda cs: cs[i1] - cs[i0]  # noqa: E731
        seen, live = d(self._seen.cs), d(self._live.cs)
        pul, roi = d(self._pul[ch].cs), d(self._roi[ch].cs)
        leff = live - seen * self.rearm_s
        ok = leff > 0.02 * nb
        safe = np.where(ok, leff, 1.0)
        rate = np.where(ok, pul / safe, np.nan)
        err = np.where(ok, np.sqrt(pul) / safe, np.nan)
        rr = np.where(ok, roi / safe, np.nan)
        re = np.where(ok, np.sqrt(roi) / safe, np.nan)
        dead = np.clip(1.0 - np.maximum(leff, 0.0) / nb, 0.0, 1.0)
        return dict(rate=rate, err=err, roi_rate=rr, roi_err=re, dead=dead, seen=seen, pulses=pul, roi=roi, live=leff)

    def bins(self, width_s, ch, final=False):
        """Rebinned arrays for channel `ch`. Only complete bins unless `final` (then the tail keeps its own width)."""
        k = max(1, int(round(width_s / self.fine_s)))
        n = self.n
        ng = n // k + (1 if final and n % k else 0)
        if ng == 0:
            return _empty()
        edges = np.minimum(np.arange(ng + 1) * k, n)
        nb = (edges[1:] - edges[:-1]) * self.fine_s
        out = self._rates(edges[:-1], edges[1:], ch, nb)
        t0 = edges[:-1] * self.fine_s
        out.update(t_mid=t0 + nb / 2, width=nb)
        return out

    def rolling_live(self, window_s, ch, max_points=4000):
        """Point-wise rolling rates over the trailing wall-clock window (s), evaluated at (at most) max_points bins."""
        n = self.n
        if n == 0:
            return _empty()
        k = max(1, int(round(window_s / self.fine_s)))
        step = max(1, int(np.ceil(n / max_points)))
        i1 = np.arange(n, 0, -step)[::-1]  # always includes the latest bin
        i0 = np.maximum(i1 - k, 0)
        nb = (i1 - i0) * self.fine_s
        out = self._rates(i0, i1, ch, nb)
        out.update(t_mid=(i1 - 0.5) * self.fine_s, width=np.full(len(i1), self.fine_s))
        return out

    def window(self, window_s, ch, roi_start_s=0.0):
        """Counts and rates over the trailing window: the headline readout. Returns a dict of scalars.

        The ROI figures use only the part of the window after `roi_start_s` (the moment the ROI was last changed),
        so a redefined ROI shows its new rate immediately instead of after a full window; `roi_span` is that part.
        """
        n = self.n
        if n == 0:
            return dict(rate=np.nan, err=np.nan, roi_rate=np.nan, roi_err=np.nan, pulses=0.0, roi=0.0, seen=0.0,
                        live=0.0, span=0.0, dead=0.0, roi_span=0.0, roi_live=0.0, roi_pulses=0.0)
        k = max(1, int(round(window_s / self.fine_s)))
        i0 = max(n - k, 0)
        j0 = min(max(i0, int(np.ceil(roi_start_s / self.fine_s - 1e-9))), n)
        nb = np.array([(n - i0) * self.fine_s, (n - j0) * self.fine_s])
        r = self._rates(np.array([i0, j0]), np.array([n, n]), ch, np.maximum(nb, self.fine_s))
        return dict(rate=float(r["rate"][0]), err=float(r["err"][0]),
                    roi_rate=float(r["roi_rate"][1]) if nb[1] > 0 else np.nan,
                    roi_err=float(r["roi_err"][1]) if nb[1] > 0 else np.nan,
                    pulses=float(r["pulses"][0]), roi=float(r["roi"][1]), seen=float(r["seen"][0]),
                    live=float(r["live"][0]), span=float(nb[0]), dead=float(r["dead"][0]),
                    roi_span=float(nb[1]), roi_live=float(r["live"][1]), roi_pulses=float(r["pulses"][1]))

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
