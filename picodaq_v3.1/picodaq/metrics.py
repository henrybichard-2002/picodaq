"""Detail page extras: detector-metric tiles and the live-fraction / ROI-share trend plot."""
import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtWidgets

from . import settings as S
from .rateview import rate_arrays
from .widgets import BLUE, GREY, RED


def fmt_num(x, dec=1, unit=""):
    if x is None or not np.isfinite(x):
        return "-"
    return f"{x:,.{dec}f}{unit}"


class Tile(QtWidgets.QFrame):
    def __init__(self, caption, tip="", color="#222222"):
        super().__init__()
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self.setStyleSheet("QFrame { border: 1px solid #dddddd; border-radius: 5px; background: #fafafa; }"
                           "QLabel { border: none; background: transparent; }")
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(8, 3, 8, 4)
        v.setSpacing(0)
        cap = QtWidgets.QLabel(caption)
        cap.setStyleSheet(f"font-size: 10px; font-weight: bold; color: {GREY}; letter-spacing: 1px;")
        self.val = QtWidgets.QLabel("-")
        self.val.setStyleSheet(f"font-size: 17px; font-weight: bold; color: {color};")
        self.sub = QtWidgets.QLabel("")
        self.sub.setStyleSheet(f"font-size: 11px; color: {GREY};")
        v.addWidget(cap)
        v.addWidget(self.val)
        v.addWidget(self.sub)
        if tip:
            self.setToolTip(tip)

    def set(self, value, sub=""):
        self.val.setText(value)
        self.sub.setText(sub)


class MetricsPanel(QtWidgets.QWidget):
    """Two rows of tiles. Window figures use the readout window; spectrum figures use the current spectra."""

    def __init__(self):
        super().__init__()
        g = QtWidgets.QGridLayout(self)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(4)
        self.t = {}
        spec = [
            ("trig", "TRIGGER RATE", "Triggers seen by the scope in the readout window / wall time", BLUE),
            ("valid", "VALID PULSE RATE", "Pulses that pass the threshold analysis (this channel), same window", BLUE),
            ("roi", "ROI SHARE", "ROI pulses / valid pulses in the readout window", RED),
            ("dead", "DEAD TIME", "Fraction of the readout window the scope was not armed (re-arm + readout)", "#222"),
            ("pileup", "PILE-UP", "Pulses flagged with a second crossing in the window (trigger channel), whole run",
             "#222"),
            ("veto", "RE-TRIGGER VETO", "Triggers vetoed as the tail of the previous pulse / triggers seen, whole run",
             "#222"),
            ("ph", "PULSE HEIGHT", "Peak (mode), mean and median of the displayed PH spectrum", "#222"),
            ("fwhm", "PEAK FWHM", "Full width at half maximum of the highest PH peak above threshold", "#222"),
            ("clip", "CLIPPED", "Pulses within 2 % of the input range: raise the range if this is not ~0", "#222"),
            ("tot", "TIME OVER THRESHOLD", "Mean and median ToT of the displayed spectrum", "#222"),
            ("counts", "PULSES / CHANNEL", "Valid pulses per channel since start", "#222"),
            ("io", "DATA", "File size, write speed and samples per capture", "#222"),
        ]
        for i, (key, cap, tip, col) in enumerate(spec):
            t = Tile(cap, tip, col)
            self.t[key] = t
            g.addWidget(t, i // 6, i % 6)

    def update(self, stats, binner, d, ch, head, hist, mbps):
        win = d["rolling_window_s"]
        w = binner.window(win, ch)
        span = w["width"]
        if span > 0:
            self.t["trig"].set(fmt_num(w["seen"] / span, 1, " Hz"), f"last {win:g} s")
            self.t["valid"].set(fmt_num(head["rate"], 1, " Hz"), f"± {fmt_num(head['err'], 1)} Hz")
            self.t["dead"].set(fmt_num(100 * w["dead"], 2, " %"),
                               f"run average {100 * (1 - stats['live_s'] / max(stats['elapsed_s'], 1e-9)):.2f} %")
        else:
            for k in ("trig", "valid", "dead"):
                self.t[k].set("-")
        self.t["roi"].set(fmt_num(100 * head["frac"], 1, " %") if np.isfinite(head["frac"]) else "-",
                          fmt_num(head["roi_rate"], 1, " Hz") if np.isfinite(head["roi_rate"]) else "ROI off / no data")
        ptrig = stats["pulses"][S.effective_trigger_channel(d)]
        self.t["pileup"].set(fmt_num(100 * stats["pileup"] / ptrig, 2, " %") if ptrig else "-",
                             f"{stats['pileup']:,} of {ptrig:,} pulses")
        seen = stats["seen"]
        self.t["veto"].set(fmt_num(100 * stats["vetoed"] / seen, 2, " %") if seen else "-",
                           f"{stats['vetoed']:,} of {seen:,} triggers")
        if hist and hist.get("n", 0) > 0:
            self.t["ph"].set(f"{hist['mode']:,.0f} mV", f"mean {hist['mean']:,.0f}, median {hist['median']:,.0f} mV")
            self.t["fwhm"].set(fmt_num(hist["fwhm"], 0, " mV") if np.isfinite(hist["fwhm"]) else "-",
                               f"{100 * hist['fwhm'] / hist['mode']:.1f} % of peak" if np.isfinite(hist["fwhm"])
                               and hist["mode"] > 0 else "")
            clip = 100 * hist["clip"]
            self.t["clip"].set(f"{clip:.2f} %", "OK" if clip < 0.5 else "RAISE THE RANGE")
            self.t["clip"].val.setStyleSheet(f"font-size: 17px; font-weight: bold; color: "
                                             f"{'#222222' if clip < 0.5 else RED};")
            self.t["tot"].set(f"{hist['tot_mean']:,.0f} ns", f"median {hist['tot_median']:,.0f} ns")
        else:
            for k in ("ph", "fwhm", "clip", "tot"):
                self.t[k].set("-")
        en = S.enabled_channels(d)
        self.t["counts"].set("  ".join(f"{S.CH_NAMES[c]} {int(stats['pulses'][c]):,}" for c in en) or "-",
                             f"{stats['triggers']:,} triggers analysed")
        self.t["io"].set(f"{stats['file_bytes'] / 1e6:,.1f} MB", f"{mbps:.2f} MB/s, queue {stats['writer_pending']}, "
                         f"{stats['n_samples']} x {stats['dt_ns']:g} ns per capture")


class TrendPanel(QtWidgets.QWidget):
    """Live fraction and ROI share (both in %) versus run time, in the rate bins."""

    def __init__(self):
        super().__init__()
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.gl = pg.GraphicsLayoutWidget()
        v.addWidget(self.gl)
        self.p = self.gl.addPlot(title="Live fraction and ROI share")
        self.p.setLabel("bottom", "Run time (s)")
        self.p.setLabel("left", "%")
        for ax in ("bottom", "left"):
            self.p.getAxis(ax).enableAutoSIPrefix(False)
        self.p.showGrid(x=True, y=True, alpha=0.4)
        self.p.addLegend(offset=(10, 10))
        self.live = self.p.plot(pen=pg.mkPen("#2ca02c", width=1.5), name="live %")
        self.share = self.p.plot(pen=pg.mkPen(RED, width=1.5), name="ROI share %")
        self.p.setYRange(0, 100, padding=0.02)

    def draw(self, binner, d, ch, roi_t0, elapsed_s, running):
        b, r, e, rr, re = rate_arrays(binner, {**d, "rate_mode": 0}, ch, roi_t0)
        t = b["t"]
        self.live.setData(t, 100 * (1 - b["dead"]))
        share = np.where(b["pulses"] > 0, 100 * b["roi"] / np.maximum(b["pulses"], 1), np.nan)
        ok = np.isfinite(share) & np.isfinite(rr)
        self.share.setData(t[ok], share[ok])
        if running:
            self.p.setXRange(0, max(elapsed_s, d["rate_bin_s"]), padding=0.02)
