"""Rate page: the rate-vs-time plot (total + ROI with Poisson error bars), its toolbar and the all-channel table.

Three rate modes (``rate_mode``):

0. Runtime bins: the whole run, one point per ``rate_bin_s``.
1. Rolling live window: only the last ``live_window_s`` seconds, as ``rate_bin_s`` bins, plus the mean rate over
   that window (dashed line with its +-sqrt(N) band) - the "rolling average" the window is named after.
2. Full run (auto-rebin): the whole run, rebinned to a round width so there are never more than
   ``AUTO_TARGET_POINTS`` points. Counts are summed, so the error of a merged point is sqrt(sum N) / live time.
"""
import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from . import settings as S
from .ratebin import RateBinner
from .widgets import BLUE, RED, ErrBars, make_widget

SCALES = [1.0, 1e-3, 1e-6]
UNITS = ["Hz", "kHz", "MHz"]
AUTO_TARGET_POINTS = 120
# round bin widths (s) the auto-rebin mode chooses from
AUTO_WIDTHS = (0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600, 900, 1800, 3600)


def auto_bin_width(span_s, min_s, target=AUTO_TARGET_POINTS):
    """Smallest round width >= `min_s` that puts a run of `span_s` seconds into at most `target` points."""
    for w in AUTO_WIDTHS:
        if w + 1e-9 >= min_s and span_s / w <= target:
            return float(w)
    return float(max(AUTO_WIDTHS[-1], min_s))


def _rates_from(b, d):
    """(rate, err, roi_rate, roi_err) in Hz for a RateBinner result according to the rate settings in `d`.

    Live-time corrected: N / (live - seen * rearm). Otherwise: N / wall time of the point. `rate_of` 1 uses the
    triggers seen by the scope instead of the valid pulses of the channel.
    """
    n = len(b["width"])
    if n == 0:
        z = np.zeros(0)
        return z, z, z, z
    num = b["seen"] if d["rate_of"] == 1 else b["pulses"]
    if d["deadtime_corrected"]:
        den, rden = b["live"], b["roi_live"]
    else:
        den, rden = b["width"], b["roi_width"]
    ok = den > 0.02 * b["width"]
    safe = np.where(ok, den, 1.0)
    r = np.where(ok, num / safe, np.nan)
    e = np.where(ok, np.sqrt(num) / safe, np.nan)
    rok = (b["roi_width"] > 0) & (rden > 0.02 * np.maximum(b["roi_width"], 1e-9))
    rsafe = np.where(rok, rden, 1.0)
    rr = np.where(rok, b["roi"] / rsafe, np.nan)
    re = np.where(rok, np.sqrt(b["roi"]) / rsafe, np.nan)
    return r, e, rr, re


def plot_bin_width(binner, d):
    """Bin width (s) of the points the rate plot shows in the current mode."""
    if d["rate_mode"] == 2:
        return auto_bin_width(binner.span_s, d["rate_bin_s"])
    return float(d["rate_bin_s"])


def rate_arrays(binner, d, ch, roi_t0):
    """(bins, rate, err, roi_rate, roi_err) for channel `ch` (Hz), points at the bin centre; the ROI figures start
    at the last ROI change. Modes 0 and 1 use `rate_bin_s` bins of the whole run (mode 1 is cut to the live
    window when drawn); mode 2 uses the auto-rebin width and keeps the partial tail bin with its own width."""
    if d["rate_mode"] == 2:
        b = binner.bins(auto_bin_width(binner.span_s, d["rate_bin_s"]), ch, final=True, roi_start_s=roi_t0)
    else:
        b = binner.bins(d["rate_bin_s"], ch, roi_start_s=roi_t0)
    r, e, rr, re = _rates_from(b, d)
    return b, r, e, rr, re


def window_rates(binner, d, ch, roi_t0, window_s):
    """Scalar (rate, err, roi_rate, roi_err, width) over the trailing `window_s` seconds, same formulas as the plot."""
    w = binner.window(window_s, ch, roi_t0)
    if not w["width"] > 0:
        return np.nan, np.nan, np.nan, np.nan, 0.0
    b = {k: np.array([v]) for k, v in w.items()}
    r, e, rr, re = _rates_from(b, d)
    return float(r[0]), float(e[0]), float(rr[0]), float(re[0]), w["width"]


def headline(binner, d, ch, roi_t0):
    """Scalars for the header readouts: rate over the trailing `rolling_window_s` (Hz), errors, ROI fraction."""
    w = binner.window(d["rolling_window_s"], ch, roi_t0)
    out = dict(rate=np.nan, err=np.nan, roi_rate=np.nan, roi_err=np.nan, frac=np.nan, dead=w["dead"],
               span=w["width"], roi_span=w["roi_width"])
    if not w["width"] > 0:
        return out
    b = {k: np.array([v]) for k, v in w.items()}
    r, e, rr, re = _rates_from(b, d)
    out.update(rate=float(r[0]), err=float(e[0]), roi_rate=float(rr[0]), roi_err=float(re[0]))
    if np.isfinite(rr[0]):
        _, _, pul_roi_part, _ = binner._sums(binner.bin_of(max(roi_t0, binner.span_s - w["width"])), binner.n, ch)
        out["frac"] = w["roi"] / pul_roi_part if pul_roi_part > 0 else np.nan
    return out


def spread(binner, d, ch):
    """Standard deviation (and count) of the runtime-bin rates inside the readout window: the bin-to-bin scatter,
    to compare with the statistical +- sqrt(N) error."""
    b = binner.bins(d["rate_bin_s"], ch)
    r, _, _, _ = _rates_from(b, d)
    if not len(r):
        return np.nan, 0
    sel = r[b["t_mid"] >= binner.span_s - d["rolling_window_s"]]
    sel = sel[np.isfinite(sel)]
    return (float(sel.std(ddof=1)) if len(sel) > 1 else np.nan), len(sel)


class RatePanel(QtWidgets.QWidget):
    """Toolbar (rate settings) + rate plot + optional all-channel table. Settings widgets are in `self.widgets`."""

    autoscaleRequested = QtCore.pyqtSignal()

    def __init__(self):
        super().__init__()
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        self.widgets = {}
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(6)
        for key in ("rate_mode", "rate_bin_s", "live_window_s", "rolling_window_s", "rate_of", "deadtime_corrected",
                    "rate_scale", "rate_log", "show_all_channels"):
            spec = S.BY_KEY[key]
            w = make_widget(spec)
            self.widgets[key] = w
            if spec.kind != "bool":
                bar.addWidget(QtWidgets.QLabel(spec.label))
            bar.addWidget(w)
        self.auto_btn = QtWidgets.QPushButton("Auto-scale")
        self.auto_btn.setToolTip("Re-enable autoscaling of all plots after zooming or panning")
        self.auto_btn.clicked.connect(self.autoscaleRequested.emit)
        bar.addWidget(self.auto_btn)
        bar.addStretch(1)
        v.addLayout(bar)

        self.gl = pg.GraphicsLayoutWidget()
        v.addWidget(self.gl, 1)
        self.p = self.gl.addPlot()
        self.p.setTitle("Rate vs run time", size="14pt")
        self.p.setLabel("bottom", "Run time (s)")
        self.p.setLabel("left", "Rate (Hz)")
        for ax in ("bottom", "left"):
            self.p.getAxis(ax).enableAutoSIPrefix(False)
            self.p.getAxis(ax).setStyle(tickFont=pg.QtGui.QFont("Segoe UI", 10))
        self.p.showGrid(x=True, y=True, alpha=0.4)
        self.p.getAxis("left").setWidth(80)
        self.legend = self.p.addLegend(offset=(10, 10))
        self.curve = self.p.plot(pen=pg.mkPen(BLUE, width=1.8), symbol="o", symbolSize=6, symbolBrush=BLUE,
                                 symbolPen=None, name="Total  (bars: ±√N)")
        self.err = ErrBars(BLUE)
        self.p.addItem(self.err)
        self.roi_curve = self.p.plot(pen=pg.mkPen(RED, width=1.8), symbol="s", symbolSize=6, symbolBrush=RED,
                                     symbolPen=None, name="ROI")
        self.roi_err = ErrBars(RED)
        self.p.addItem(self.roi_err)
        # rolling-live mode: mean over the live window as a dashed line with its +-sqrt(N) band
        dash = QtCore.Qt.DashLine
        self.mean_line = pg.PlotDataItem(pen=pg.mkPen(BLUE, width=2, style=dash))
        self.roi_mean_line = pg.PlotDataItem(pen=pg.mkPen(RED, width=2, style=dash))
        self.band_lo, self.band_hi = pg.PlotDataItem(), pg.PlotDataItem()
        self.band = pg.FillBetweenItem(self.band_lo, self.band_hi, brush=pg.mkBrush(31, 119, 180, 50))
        self.roi_band_lo, self.roi_band_hi = pg.PlotDataItem(), pg.PlotDataItem()
        self.roi_band = pg.FillBetweenItem(self.roi_band_lo, self.roi_band_hi, brush=pg.mkBrush(214, 39, 40, 50))
        for item in (self.band, self.roi_band, self.mean_line, self.roi_mean_line):
            self.p.addItem(item)
        self._mean_legend = False
        self.manual = False
        self.p.vb.sigRangeChangedManually.connect(lambda *_: setattr(self, "manual", True))

        self.table = QtWidgets.QTableWidget(4, 7)
        self.table.setHorizontalHeaderLabels(["Channel", "Enabled", "Total", "ROI", "ROI share", "Pulses", "Live %"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMaximumHeight(150)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setVisible(False)
        v.addWidget(self.table)
        self.widgets["show_all_channels"].toggled.connect(self.table.setVisible)
        self.last = None  # (bins, r, e, rr, re) of the last draw
        self.window_mean = None  # rolling mode: (rate, err, roi_rate, roi_err, width) over the live window

    def reset(self):
        for c in (self.curve, self.roi_curve, self.band_lo, self.band_hi, self.roi_band_lo, self.roi_band_hi,
                  self.mean_line, self.roi_mean_line):
            c.setData([], [])
        self.err.setData()
        self.roi_err.setData()
        self.manual = False
        self.last = None
        self.window_mean = None

    def autoscale(self):
        self.manual = False
        self.p.enableAutoRange()
        self.p.vb.enableAutoRange(axis=pg.ViewBox.XAxis, enable=False)

    def _show_mean_legend(self, on):
        if on == self._mean_legend:
            return
        self._mean_legend = on
        if on:
            self.legend.addItem(self.mean_line, "Window mean  (band: ±√N)")
        else:
            self.legend.removeItem(self.mean_line)

    def draw(self, binner, d, ch, roi_on, roi_t0, elapsed_s, running):
        """Redraw the plot for channel `ch`."""
        b, r, e, rr, re = rate_arrays(binner, d, ch, roi_t0)
        self.last = (b, r, e, rr, re)
        k = SCALES[d["rate_scale"]]
        mode = d["rate_mode"]
        rolling = mode == 1
        span = binner.span_s
        win = float(d["live_window_s"])
        t = b["t"]
        ok = np.isfinite(r)
        ok2 = np.isfinite(rr) & roi_on
        if rolling:  # only the bins that overlap the trailing live window
            inside = t + b["width"] / 2 > span - win + 1e-9
            ok &= inside
            ok2 &= inside
        self.curve.setData(t[ok], r[ok] * k)
        self.roi_curve.setData(t[ok2], rr[ok2] * k)
        self.err.setData(x=t[ok], y=r[ok] * k, top=e[ok] * k, bottom=e[ok] * k)
        self.roi_err.setData(x=t[ok2], y=rr[ok2] * k, top=re[ok2] * k, bottom=re[ok2] * k)

        self.window_mean = None
        if rolling and span > 0:
            mr, me, mrr, mre, mw = window_rates(binner, d, ch, roi_t0, win)
            self.window_mean = (mr, me, mrr, mre, mw)
            x0, x1 = span - mw, span
            xs = np.array([x0, x1])
            if np.isfinite(mr):
                self.mean_line.setData(xs, np.array([mr, mr]) * k)
                self.band_lo.setData(xs, np.array([mr - me, mr - me]) * k)
                self.band_hi.setData(xs, np.array([mr + me, mr + me]) * k)
            else:
                for item in (self.mean_line, self.band_lo, self.band_hi):
                    item.setData([], [])
            if roi_on and np.isfinite(mrr):
                xr = np.array([max(x0, roi_t0), x1])
                self.roi_mean_line.setData(xr, np.array([mrr, mrr]) * k)
                self.roi_band_lo.setData(xr, np.array([mrr - mre, mrr - mre]) * k)
                self.roi_band_hi.setData(xr, np.array([mrr + mre, mrr + mre]) * k)
            else:
                for item in (self.roi_mean_line, self.roi_band_lo, self.roi_band_hi):
                    item.setData([], [])
        else:
            for item in (self.mean_line, self.roi_mean_line, self.band_lo, self.band_hi, self.roi_band_lo,
                         self.roi_band_hi):
                item.setData([], [])
        for item in (self.mean_line, self.band):
            item.setVisible(rolling)
        for item in (self.roi_mean_line, self.roi_band):
            item.setVisible(rolling and roi_on)
        self._show_mean_legend(rolling)
        self.roi_curve.setVisible(roi_on)
        self.roi_err.setVisible(roi_on)

        width = plot_bin_width(binner, d)
        if rolling:
            desc = f"last {win:g} s in {d['rate_bin_s']:g} s bins"
        elif mode == 2:
            desc = f"auto {width:g} s bins"
        else:
            desc = f"{d['rate_bin_s']:g} s bins"
        what = "triggers" if d["rate_of"] == 1 else f"valid pulses, channel {S.CH_NAMES[ch]}"
        corr = ", live-time corrected" if d["deadtime_corrected"] else ""
        self.p.setTitle(f"Rate vs run time  —  {what}, {desc}{corr}", size="14pt")
        self.p.setLabel("left", f"Rate ({UNITS[d['rate_scale']]})")
        self.p.setLogMode(y=bool(d["rate_log"]))
        # the band edges are not plot items (only the fill is), so the log transform has to be applied to them here
        for item in (self.band_lo, self.band_hi, self.roi_band_lo, self.roi_band_hi):
            item.setLogMode(False, bool(d["rate_log"]))
        if not self.manual:
            if rolling:
                x1 = max(span, elapsed_s if running else 0.0, win)
                self.p.setXRange(x1 - win, x1, padding=0.02)
            elif running:
                self.p.setXRange(0, max(elapsed_s, width), padding=0.02)

    def rolling_summary(self, binner, d, ch, roi_t0):
        """v2.7 style mean/std over `rate_bin_s` bins in the readout window (for the run json)."""
        b = binner.bins(d["rate_bin_s"], ch, roi_start_s=roi_t0)
        r, _, rr, _ = _rates_from(b, d)
        out = {}
        for key, arr in (("rolling_rate_hz", r), ("rolling_roi_rate_hz", rr)):
            m, sd, n = RateBinner.rolling(b["t_mid"], b["width"], arr, d["rolling_window_s"])
            out[key] = {"window_s": d["rolling_window_s"], "mean": round(m, 3), "std": round(sd, 3), "bins": n}
        return out

    def update_table(self, binner, d, stats, roi_t0s):
        if not self.table.isVisible():
            return
        for ch, letter in enumerate(S.CH_NAMES):
            en = d[S.ch_key(ch, "enabled")]
            vals = [letter, "Yes" if en else "No", "-", "-", "-", "-", "-"]
            if en and binner.n:
                h = headline(binner, d, ch, roi_t0s[ch])
                vals[2] = f"{h['rate']:,.1f} Hz" if np.isfinite(h["rate"]) else "-"
                vals[3] = f"{h['roi_rate']:,.1f} Hz" if np.isfinite(h["roi_rate"]) else "-"
                vals[4] = f"{100 * h['frac']:.1f} %" if np.isfinite(h["frac"]) else "-"
                vals[5] = f"{int(stats['pulses'][ch]):,}"
                vals[6] = f"{100 * (1 - h['dead']):.1f}%"
            for col, value in enumerate(vals):
                it = self.table.item(ch, col)
                if it is None:
                    it = QtWidgets.QTableWidgetItem()
                    self.table.setItem(ch, col, it)
                it.setText(value)
