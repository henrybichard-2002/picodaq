"""Header strip (Start/Stop, channel + page buttons, the big rate readouts, run clock) and the health panel."""
import time
from datetime import datetime

import numpy as np
from pyqtgraph.Qt import QtCore, QtWidgets

from .rateview import SCALES, UNITS
from .widgets import BLUE, GREY, RED, ChannelBar, PageBar, Readout, fmt_rate

START_STYLE = ("QPushButton { font-size: 20px; font-weight: bold; color: white; background: #2ca02c; "
               "border-radius: 8px; padding: 8px 24px; } QPushButton:disabled { background: #aaaaaa; }")
STOP_STYLE = START_STYLE.replace("#2ca02c", "#d62728")


def hms(seconds):
    s = int(max(seconds, 0))
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


class HeaderBar(QtWidgets.QFrame):
    startClicked = QtCore.pyqtSignal()
    settingsToggled = QtCore.pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        h = QtWidgets.QHBoxLayout(self)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(12)
        self.btn = QtWidgets.QPushButton("START")
        self.btn.setMinimumSize(130, 64)
        self.btn.setStyleSheet(START_STYLE)
        self.btn.clicked.connect(self.startClicked.emit)
        h.addWidget(self.btn)
        self.channels = ChannelBar()
        h.addWidget(self.channels)
        self.pages = PageBar()
        h.addWidget(self.pages)
        self.total = Readout("TOTAL RATE", BLUE)
        self.roi = Readout("ROI RATE", RED)
        h.addWidget(self.total, 3)
        h.addWidget(self.roi, 3)
        self.clock = Readout("RUN TIME", GREY, size=22)
        self.live = Readout("LIVE", GREY, size=22)
        h.addWidget(self.clock, 2)
        h.addWidget(self.live, 2)
        h.addStretch(1)
        right = QtWidgets.QVBoxLayout()
        self.wall = QtWidgets.QLabel("")
        self.wall.setStyleSheet(f"font-size: 13px; color: {GREY};")
        self.state = QtWidgets.QLabel("Idle")
        self.state.setStyleSheet("font-size: 13px; font-weight: bold;")
        right.addWidget(self.state)
        right.addWidget(self.wall)
        h.addLayout(right)
        self.gear = QtWidgets.QToolButton()
        self.gear.setText("⚙")
        self.gear.setCheckable(True)
        self.gear.setChecked(True)
        self.gear.setMinimumSize(36, 36)
        self.gear.setToolTip("Show / hide the settings column (F9)")
        self.gear.setStyleSheet("QToolButton { font-size: 20px; border: 1px solid #bbbbbb; border-radius: 6px; }"
                                "QToolButton:checked { background: #e8e8e8; }")
        self.gear.toggled.connect(self.settingsToggled.emit)
        h.addWidget(self.gear)

    def set_running(self, running):
        self.btn.setText("STOP" if running else "START")
        self.btn.setStyleSheet(STOP_STYLE if running else START_STYLE)

    def update(self, head, sd, d, stats, running, roi_on):
        k, unit = SCALES[d["rate_scale"]], UNITS[d["rate_scale"]]
        win = d["rolling_window_s"]
        v, sub = fmt_rate(head["rate"], head["err"], k, unit)
        if sub:
            sub += " stat."
            if np.isfinite(sd):
                dec = 0 if head["rate"] * k >= 1000 else 1 if head["rate"] * k >= 10 else 3
                sub += f"   σ bins {sd * k:,.{dec}f} {unit}"
            sub += f"   last {win:g} s"
        else:
            sub = f"last {win:g} s"
        self.total.set(v, sub)
        if roi_on and np.isfinite(head["roi_rate"]):
            v, sub = fmt_rate(head["roi_rate"], head["roi_err"], k, unit)
            frac = f"   {100 * head['frac']:.1f} % of total" if np.isfinite(head["frac"]) else ""
            short = f"   last {head['roi_span']:.1f} s" if head["roi_span"] < head["span"] - 0.02 else ""
            self.roi.set(v, sub + frac + short)
        else:
            self.roi.set("-", "ROI off" if not roi_on else "")
        self.clock.set(hms(stats["elapsed_s"]), f"{stats['elapsed_s']:.1f} s")
        if stats["elapsed_s"] > 0:
            live_pct = 100.0 * stats["live_s"] / stats["elapsed_s"]
            self.live.set(f"{live_pct:.1f} %", f"dead {100 - live_pct:.1f} % (run average)")
        else:
            self.live.set("-", "")
        self.wall.setText(datetime.now().astimezone().strftime("%Y-%m-%d  %H:%M:%S"))
        self.state.setText("RUNNING" if running else "Stopped" if stats["elapsed_s"] > 0 else "Idle")
        self.state.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {'#2ca02c' if running else GREY};")


class HealthPanel(QtWidgets.QGroupBox):
    """Dead time / saturation monitor (v2.7 'Dead time / saturation' box)."""

    def __init__(self):
        super().__init__("Acquisition health")
        f = QtWidgets.QFormLayout(self)
        self.bars = {}
        for key, lbl, tip in (("dead", "Dead time", "Fraction of the last second the scope was not armed"),
                              ("backlog", "Analysis backlog", "Captured batches waiting for analysis (2 = full)"),
                              ("busy", "Analysis load", "Share of wall time the analysis thread is busy"),
                              ("writer", "Writer queue", "Blocks waiting to be written to disk"),
                              ("wait", "Acq. blocked", "Share of time acquisition waited for a free buffer")):
            b = QtWidgets.QProgressBar()
            b.setRange(0, 100)
            b.setTextVisible(True)
            b.setFormat("%p%")
            b.setToolTip(tip)
            self.bars[key] = b
            f.addRow(lbl, b)
        self.info = QtWidgets.QLabel("-")
        self.info.setWordWrap(True)
        f.addRow(self.info)
        self._prev = None
        self._w = (0.0, 0.0, 0.0, 0.0)

    def reset(self):
        self._prev = None

    @property
    def mbps(self):
        return self._w[0]

    def update(self, s):
        el = max(s["elapsed_s"], 1e-9)
        now = time.monotonic()
        prev = self._prev
        if prev is None or now - prev[0] >= 1.0 or not s["running"]:
            self._prev = (now, s["file_bytes"], s["acq_wait_s"], s["ana_busy_s"], s["elapsed_s"], s["live_s"])
            if prev and s["running"] and s["elapsed_s"] > prev[4]:
                de = s["elapsed_s"] - prev[4]
                self._w = ((s["file_bytes"] - prev[1]) / max(now - prev[0], 1e-9) / 1e6,
                           (s["acq_wait_s"] - prev[2]) / de, (s["ana_busy_s"] - prev[3]) / de,
                           1 - (s["live_s"] - prev[5]) / de)
            elif not s["running"] or prev is None:
                self._w = (0.0, s["acq_wait_s"] / el, s["ana_busy_s"] / el, 1 - s["live_s"] / el)
        mbps, wait, busy, dead = self._w
        vals = {"dead": dead, "backlog": s["full_depth"] / 2.0, "busy": busy, "writer": s["writer_pending"] / 512.0,
                "wait": wait}
        for k, v in vals.items():
            v = min(max(v, 0.0), 1.0)
            b = self.bars[k]
            b.setValue(int(round(100 * v)))
            col = "#2ca02c" if v < 0.3 else "#ff7f0e" if v < 0.7 else "#d62728"
            b.setStyleSheet(f"QProgressBar::chunk {{ background: {col}; }}")
        sat = vals["backlog"] >= 1.0 or vals["wait"] > 0.1 or vals["writer"] > 0.8
        self.info.setText(
            f"Run-average dead time {100 * (1 - s['live_s'] / el):.1f}% | write {mbps:.2f} MB/s | "
            f"waveforms dropped {s['waves_dropped']} | partial batches {s['partial_batches']}"
            + ("\nBUFFER SATURATED: analysis/disk cannot keep up" if sat and s["running"] else ""))
        self.info.setStyleSheet("color: #d62728; font-weight: bold;" if sat and s["running"] else "")
