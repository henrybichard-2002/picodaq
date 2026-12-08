"""Rate page: the rate-vs-time plot (total + ROI with Poisson error bars), its toolbar and the all-channel table."""
import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from . import settings as S
from .ratebin import RateBinner
from .widgets import BLUE, RED, ErrBars, make_widget

SCALES = [1.0, 1e-3, 1e-6]
UNITS = ["Hz", "kHz", "MHz"]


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


def rate_arrays(binner, d, ch, roi_t0):
    """(bins, rate, err, roi_rate, roi_err) for channel `ch` (Hz). Points are at the bin centre (runtime bins) or
    at the centre of the trailing window (rolling live); the ROI starts at the last ROI change."""
    if d["rate_mode"] == 1:
        b = binner.rolling_live(d["live_window_s"], ch, roi_t0)
    else:
        b = binner.bins(d["rate_bin_s"], ch, roi_start_s=roi_t0)
    r, e, rr, re = _rates_from(b, d)
    return b, r, e, rr, re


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
        # rolling-live mode: shaded +-sqrt(N) band instead of thousands of bars
        self.band_lo, self.band_hi = pg.PlotDataItem(), pg.PlotDataItem()
        self.band = pg.FillBetweenItem(self.band_lo, self.band_hi, brush=pg.mkBrush(31, 119, 180, 60))
        self.roi_band_lo, self.roi_band_hi = pg.PlotDataItem(), pg.PlotDataItem()
        self.roi_band = pg.FillBetweenItem(self.roi_band_lo, self.roi_band_hi, brush=pg.mkBrush(214, 39, 40, 60))
        self.p.addItem(self.band)
        self.p.addItem(self.roi_band)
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
        self.last = None  # (bins, r, e, rr, re) of the last draw, used for the run json

    def reset(self):
        for c in (self.curve, self.roi_curve, self.band_lo, self.band_hi, self.roi_band_lo, self.roi_band_hi):
            c.setData([], [])
        self.err.setData()
        self.roi_err.setData()
        self.manual = False
        self.last = None

    def autoscale(self):
        self.manual = False
        self.p.enableAutoRange()
        self.p.vb.enableAutoRange(axis=pg.ViewBox.XAxis, enable=False)

    def draw(self, binner, d, ch, roi_on, roi_t0, elapsed_s, running):
        """Redraw the plot for channel `ch`."""
        b, r, e, rr, re = rate_arrays(binner, d, ch, roi_t0)
        self.last = (b, r, e, rr, re)
        k = SCALES[d["rate_scale"]]
        rolling = d["rate_mode"] == 1
        t = b["t"]
        ok = np.isfinite(r)
        ok2 = np.isfinite(rr) & roi_on
        self.curve.setData(t[ok], r[ok] * k, symbol=None if rolling else "o")
        self.roi_curve.setData(t[ok2], rr[ok2] * k, symbol=None if rolling else "s")
        if rolling:
            self.err.setData()
            self.roi_err.setData()
            self.band_lo.setData(t[ok], (r[ok] - e[ok]) * k)
            self.band_hi.setData(t[ok], (r[ok] + e[ok]) * k)
            self.roi_band_lo.setData(t[ok2], (rr[ok2] - re[ok2]) * k)
            self.roi_band_hi.setData(t[ok2], (rr[ok2] + re[ok2]) * k)
        else:
            self.err.setData(x=t[ok], y=r[ok] * k, top=e[ok] * k, bottom=e[ok] * k)
            self.roi_err.setData(x=t[ok2], y=rr[ok2] * k, top=re[ok2] * k, bottom=re[ok2] * k)
            for item in (self.band_lo, self.band_hi, self.roi_band_lo, self.roi_band_hi):
                item.setData([], [])
        self.band.setVisible(rolling)
        self.roi_band.setVisible(rolling and roi_on)
        self.roi_curve.setVisible(roi_on)
        self.roi_err.setVisible(roi_on and not rolling)
        self.legend.items[0][1].setText("Total  (band: ±√N)" if rolling else "Total  (bars: ±√N)")
        mode = ("rolling %g s window" % d["live_window_s"]) if d["rate_mode"] == 1 else ("%g s bins" % d["rate_bin_s"])
        what = "triggers" if d["rate_of"] == 1 else f"valid pulses, channel {S.CH_NAMES[ch]}"
        corr = ", live-time corrected" if d["deadtime_corrected"] else ""
        self.p.setTitle(f"Rate vs run time  —  {what}, {mode}{corr}", size="14pt")
        self.p.setLabel("left", f"Rate ({UNITS[d['rate_scale']]})")
        self.p.setLogMode(y=bool(d["rate_log"]))
        if running and not self.manual:
            self.p.setXRange(0, max(elapsed_s, d["rate_bin_s"]), padding=0.02)

    def rolling_summary(self, d):
        """v2.7 style mean/std over bins in the readout window of the last drawn arrays (for the run json)."""
        if self.last is None:
            return {}
        b, r, e, rr, re = self.last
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
