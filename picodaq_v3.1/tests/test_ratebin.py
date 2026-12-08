"""RateBinner (incremental cumsums) must reproduce the v2.7 reference arithmetic."""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from picodaq.ratebin import RateBinner  # noqa: E402


class FakeEngine:
    """Serves fine bins in chunks like daqcore.Engine.time_hist."""

    def __init__(self, seen, live, pul, roi, chunk=37):
        self.seen, self.live, self.pul, self.roi, self.chunk = seen, live, pul, roi, chunk
        self.served = 0

    def time_hist(self, frm, partial):
        end = min(len(self.seen), self.served + self.chunk)
        self.served = end
        return dict(bin_s=0.01, start=frm, seen=self.seen[frm:end], live_s=self.live[frm:end],
                    pulses=[p[frm:end] for p in self.pul], roi=[r[frm:end] for r in self.roi])


def reference_bins(seen, live, pul, roi, rearm, width, fine=0.01, final=False):
    """v2.7 RateBinner.bins, verbatim arithmetic."""
    k = max(1, int(round(width / fine)))
    n = len(seen)
    ng = n // k + (1 if final and n % k else 0)
    edges = np.minimum(np.arange(ng + 1) * k, n)

    def grp(a):
        cs = np.concatenate([[0.0], np.cumsum(a)])
        return cs[edges[1:]] - cs[edges[:-1]]

    nb = (edges[1:] - edges[:-1]) * fine
    s, l, p, r = grp(seen), grp(live), grp(pul), grp(roi)
    leff = l - s * rearm
    ok = leff > 0.02 * nb
    safe = np.where(ok, leff, 1.0)
    return dict(t_mid=edges[:-1] * fine + nb / 2, width=nb, rate=np.where(ok, p / safe, np.nan),
                err=np.where(ok, np.sqrt(p) / safe, np.nan), roi_rate=np.where(ok, r / safe, np.nan),
                dead=np.clip(1.0 - np.maximum(leff, 0.0) / nb, 0.0, 1.0), pulses=p, seen=s, roi=r)


def make(n=1000, seed=1):
    rng = np.random.default_rng(seed)
    seen = rng.poisson(12.0, n).astype(float)
    live = np.clip(0.01 - seen * 1e-5 + rng.normal(0, 1e-4, n), 0, 0.01)
    live[100:105] = 0.0  # a dead gap
    pul = [rng.poisson(10.0, n).astype(float) if c < 2 else np.zeros(n) for c in range(4)]
    roi = [np.minimum(pul[c], rng.poisson(3.0, n)).astype(float) for c in range(4)]
    return seen, live, pul, roi


def test_bins_match_reference_incrementally():
    seen, live, pul, roi = make()
    rb = RateBinner(FakeEngine(seen, live, pul, roi), rearm_s=4.5e-6)
    while rb.update():
        for width in (0.01, 0.25, 1.0):
            for ch in (0, 1):
                got = rb.bins(width, ch)
                ref = reference_bins(seen[:rb.n], live[:rb.n], pul[ch][:rb.n], roi[ch][:rb.n], 4.5e-6, width)
                for k in ("t_mid", "width", "rate", "err", "roi_rate", "dead", "pulses", "seen", "roi"):
                    np.testing.assert_allclose(got[k], ref[k], rtol=1e-12, atol=1e-12, equal_nan=True, err_msg=k)
    got = rb.bins(0.25, 0, final=True)
    ref = reference_bins(seen, live, pul[0], roi[0], 4.5e-6, 0.25, final=True)
    np.testing.assert_allclose(got["rate"], ref["rate"], equal_nan=True)
    assert len(got["t_mid"]) == 40 and rb.span_s == 10.0


def test_window_and_rolling_live():
    seen, live, pul, roi = make()
    rb = RateBinner(FakeEngine(seen, live, pul, roi, chunk=10 ** 6), rearm_s=0.0)
    rb.update()
    w = rb.window(2.0, 0)
    exp_p, exp_l = pul[0][-200:].sum(), live[-200:].sum()
    assert abs(w["rate"] - exp_p / exp_l) < 1e-9 and abs(w["err"] - np.sqrt(exp_p) / exp_l) < 1e-9
    assert w["width"] == 2.0 and w["pulses"] == exp_p and abs(w["live"] - exp_l) < 1e-12
    w2 = rb.window(2.0, 0, roi_start_s=rb.span_s - 0.5)  # ROI redefined 0.5 s ago: ROI uses the last 50 bins only
    assert abs(w2["roi_width"] - 0.5) < 1e-9 and w2["width"] == 2.0 and w2["rate"] == w["rate"]
    np.testing.assert_allclose(w2["roi_rate"], roi[0][-50:].sum() / live[-50:].sum())
    assert np.isnan(rb.window(2.0, 0, roi_start_s=rb.span_s + 1)["roi_rate"])
    r = rb.rolling_live(1.0, 1, max_points=10 ** 6)
    assert len(r["t_mid"]) == rb.n
    i = 500
    np.testing.assert_allclose(r["rate"][i], pul[1][i - 99:i + 1].sum() / live[i - 99:i + 1].sum())
    # the point sits at the centre of the window it covers and `width` is the covered span (1 s here),
    # so pulses / width is the plain wall-time rate: the v2.7 / v3.0 bug divided window counts by one 10 ms bin
    assert abs(r["width"][i] - 1.0) < 1e-12 and abs(r["t_mid"][i] + 0.5 - (i + 1) * 0.01) < 1e-9
    assert abs(r["t"][i] - (i + 1) * 0.01) < 1e-9 and abs(r["t"][-1] - rb.span_s) < 1e-9
    np.testing.assert_allclose(r["pulses"][i] / r["width"][i], pul[1][i - 99:i + 1].sum() / 1.0)
    assert abs(r["width"][0] - 0.01) < 1e-12  # first point covers one bin only
    r2 = rb.rolling_live(1.0, 1, max_points=100)
    assert len(r2["t_mid"]) <= 100 and r2["t_mid"][-1] == r["t_mid"][-1]
    # ROI clipped to the last 0.3 s inside a 1 s window
    r3 = rb.rolling_live(1.0, 0, roi_start_s=rb.span_s - 0.3, max_points=10 ** 6)
    assert abs(r3["roi_width"][-1] - 0.3) < 1e-9 and np.isnan(r3["roi_rate"][-50])
    np.testing.assert_allclose(r3["roi"][-1] / r3["roi_width"][-1], roi[0][-30:].sum() / 0.3)
    assert rb.window(5.0, 3)["pulses"] == 0.0 and np.isnan(RateBinner(FakeEngine(*make(0)), 0).window(1, 0)["rate"])


def test_long_run_stays_fast():
    n = 360_000  # one hour of 10 ms bins
    rng = np.random.default_rng(0)
    seen = rng.poisson(5.0, n).astype(float)
    live = np.full(n, 0.0099)
    pul = [seen, np.zeros(n), np.zeros(n), np.zeros(n)]
    roi = [seen * 0.3, np.zeros(n), np.zeros(n), np.zeros(n)]
    rb = RateBinner(FakeEngine(seen, live, pul, roi, chunk=50), 0.0)
    t0 = time.perf_counter()
    while rb.update():  # a whole hour of 50-bin updates
        pass
    t_up = time.perf_counter() - t0
    t0 = time.perf_counter()
    for _ in range(20):
        rb.bins(0.25, 0)
        rb.rolling_live(60.0, 0)
        rb.window(10.0, 0)
    t_draw = (time.perf_counter() - t0) / 20
    assert rb.n == n and t_draw < 0.02, t_draw  # a refresh costs well under one GUI tick
    print(f"  updates {t_up:.2f}s total, one refresh {1e3 * t_draw:.1f} ms")




def test_auto_bin_width():
    from picodaq.rateview import AUTO_TARGET_POINTS, auto_bin_width
    assert auto_bin_width(3.0, 0.25) == 0.25          # short run: the configured bin is fine
    assert auto_bin_width(100.0, 0.25) == 1.0         # 100 s / 120 -> 0.83 -> next round width
    assert auto_bin_width(3600.0, 0.25) == 30.0       # 1 h -> 120 points of 30 s
    assert auto_bin_width(10.0, 2.0) == 2.0           # never finer than the configured bin
    assert auto_bin_width(24 * 3600.0, 0.25) == 900.0
    for span in (5, 60, 777, 3600, 36000):
        assert span / auto_bin_width(span, 0.25) <= AUTO_TARGET_POINTS


def test_auto_rebin_combines_counts():
    """Auto-rebinned points are sums of the fine bins: rate = sum N / width, err = sqrt(sum N) / width."""
    from picodaq.rateview import plot_bin_width, rate_arrays
    rng = np.random.default_rng(3)
    rb = RateBinner(None, rearm_s=0.0)
    n = 360000  # 1 h
    pul = rng.poisson(5.0, n).astype(float)
    rb.add_fine(np.ones(n), np.full(n, 0.01), [pul, pul, pul, pul], [pul / 2, pul / 2, pul / 2, pul / 2])
    rb.fine_s = 0.01
    d = {"rate_mode": 2, "rate_bin_s": 0.25, "rate_of": 0, "deadtime_corrected": False}
    assert plot_bin_width(rb, d) == 30.0
    b, r, e, rr, re = rate_arrays(rb, d, 0, 0.0)
    assert len(r) == 120 and np.all(b["width"] == 30.0)
    exp = pul[:3000].sum()
    assert abs(r[0] - exp / 30.0) < 1e-9 and abs(e[0] - np.sqrt(exp) / 30.0) < 1e-9
    assert abs(rr[0] - exp / 60.0) < 1e-9


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
