"""Rate panel: the rate-vs-time plot (total + ROI with Poisson error bars), its toolbar and the all-channel table."""
import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from . import settings as S
from .ratebin import RateBinner
from .widgets import BLUE, RED, ErrBars, make_widget

SCALES = [1.0, 1e-3, 1e-6]
UNITS = ["Hz", "kHz", "MHz"]


def rate_arrays(binner, d, ch, roi_t0):
    """(bins, rate, err, roi_rate, roi_err) for channel `ch` according to the rate settings in `d` (Hz)."""
    if d["rate_mode"] == 1:
        b = binner.rolling_live(d["live_window_s"], ch)
    else:
        b = binner.bins(d["rate_bin_s"], ch)
    w = b["width"]
    n = len(w)
    if d["deadtime_corrected"]:
        r, e, rr, re = b["rate"], b["err"], b["roi_rate"], b["roi_err"]
    else:
        r, e = (b["pulses"] / w, np.sqrt(b["pulses"]) / w) if n else (w, w)
        rr, re = (b["roi"] / w, np.sqrt(b["roi"]) / w) if n else (w, w)
    if d["rate_of"] == 1 and n:
        r, e = b["seen"] / w, np.sqrt(b["seen"]) / w
    if n:
        rr = np.where(b["t_mid"] - w / 2 >= roi_t0 - 1e-9, rr, np.nan)
    return b, r, e, rr, re


def headline(binner, d, ch, roi_t0):
    """Scalars for the header readouts: rate over the trailing `rolling_window_s` (Hz), errors, ROI fraction."""
    w = binner.window(d["rolling_window_s"], ch, roi_t0)
    span, live = w["span"], w["live"]
    if span <= 0:
        return dict(rate=np.nan, err=np.nan, roi_rate=np.nan, roi_err=np.nan, frac=np.nan, dead=0.0, span=0.0,
                    roi_span=0.0)
    corrected = bool(d["deadtime_corrected"])
    den = live if corrected else span
    n = w["seen"] if d["rate_of"] == 1 else w["pulses"]
    ok = den > 0.02 * span
    rate = n / den if ok else np.nan
    err = np.sqrt(n) / den if ok else np.nan
    rspan = w["roi_span"]
    rden = w["roi_live"] if corrected else rspan
    roi_ok = rspan > 0 and rden > 0.02 * rspan
    rr = w["roi"] / rden if roi_ok else np.nan
    re = np.sqrt(w["roi"]) / rden if roi_ok else np.nan
    frac = w["roi"] / w["roi_pulses"] if roi_ok and w["roi_pulses"] > 0 else np.nan
    return dict(rate=rate, err=err, roi_rate=rr, roi_err=re, frac=frac, dead=w["dead"], span=span, roi_span=rspan)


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
        self.p = self.gl.addPlot(title="Rate vs run time   (blue: total, red: ROI, bars: ±√N)")
        self.p.setLabel("bottom", "Run time (s)")
        self.p.setLabel("left", "Rate (Hz)")
        for ax in ("bottom", "left"):
            self.p.getAxis(ax).enableAutoSIPrefix(False)
        self.p.showGrid(x=True, y=True, alpha=0.4)
        self.p.getAxis("left").setWidth(70)
        self.curve = self.p.plot(pen=pg.mkPen(BLUE, width=1.6), symbol="o", symbolSize=5, symbolBrush=BLUE,
                                 symbolPen=None)
        self.err = ErrBars(BLUE)
        self.p.addItem(self.err)
        self.roi_curve = self.p.plot(pen=pg.mkPen(RED, width=1.6), symbol="s", symbolSize=5, symbolBrush=RED,
                                     symbolPen=None)
        self.roi_err = ErrBars(RED)
        self.p.addItem(self.roi_err)
        self.manual = False
        self.p.vb.sigRangeChangedManually.connect(lambda *_: setattr(self, "manual", True))

        self.table = QtWidgets.QTableWidget(4, 6)
        self.table.setHorizontalHeaderLabels(["Channel", "Enabled", "Total", "ROI", "Pulses", "Live %"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMaximumHeight(150)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setVisible(False)
        v.addWidget(self.table)
        self.widgets["show_all_channels"].toggled.connect(self.table.setVisible)
        self.last = None  # (bins, r, e, rr, re) of the last draw, used for the run json

    def reset(self):
        for c in (self.curve, self.roi_curve):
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
        t = b["t_mid"]
        ok = np.isfinite(r)
        self.curve.setData(t[ok], r[ok] * k)
        self.err.setData(x=t[ok], y=r[ok] * k, top=e[ok] * k, bottom=e[ok] * k)
        ok2 = np.isfinite(rr) & roi_on
        self.roi_curve.setData(t[ok2], rr[ok2] * k)
        self.roi_err.setData(x=t[ok2], y=rr[ok2] * k, top=re[ok2] * k, bottom=re[ok2] * k)
        self.roi_curve.setVisible(roi_on)
        self.roi_err.setVisible(roi_on)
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
            vals = [letter, "Yes" if en else "No", "-", "-", "-", "-"]
            if en and binner.n:
                h = headline(binner, d, ch, roi_t0s[ch])
                vals[2] = f"{h['rate']:,.1f} Hz" if np.isfinite(h["rate"]) else "-"
                vals[3] = f"{h['roi_rate']:,.1f} Hz" if np.isfinite(h["roi_rate"]) else "-"
                vals[4] = f"{int(stats['pulses'][ch]):,}"
                vals[5] = f"{100 * (1 - h['dead']):.1f}%"
            for col, value in enumerate(vals):
                it = self.table.item(ch, col)
                if it is None:
                    it = QtWidgets.QTableWidgetItem()
                    self.table.setItem(ch, col, it)
                it.setText(value)

