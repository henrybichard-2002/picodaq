"""PicoRate GUI: per-channel threshold/ROI setup and live rate (total + ROI, with error bars) for up to 4 channels.

Writes only the rate-vs-time CSV (see PicoRate_settings.txt).
"""
import sys
import time

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from .widgets import ErrBars
from .ratecore import LETTERS, RANGES_MV, RateRun

BIG = "font-size: 18px; font-weight: bold;"
COLORS = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd"]


def spin(lo, hi, val, dec=1, step=1.0, suffix=""):
    w = QtWidgets.QDoubleSpinBox()
    w.setRange(lo, hi); w.setDecimals(dec); w.setSingleStep(step); w.setValue(val); w.setSuffix(suffix)
    return w


class ChannelPanel(QtWidgets.QWidget):
    def __init__(self, idx):
        super().__init__()
        self.idx = idx
        f = QtWidgets.QFormLayout(self)
        self.enabled = QtWidgets.QCheckBox("Enable channel " + LETTERS[idx]); self.enabled.setChecked(idx == 0)
        self.rng = QtWidgets.QComboBox(); self.rng.addItems([f"{r} mV" for r in RANGES_MV])
        self.rng.setCurrentIndex(RANGES_MV.index(2000))
        self.ac = QtWidgets.QCheckBox("AC coupling")
        self.falling = QtWidgets.QCheckBox("Negative pulses (falling edge)")
        self.thr = spin(0.1, 20000, 40.0, 1, 1.0, " mV")
        self.roi_on = QtWidgets.QCheckBox("Enable ROI")
        self.roi_lo = spin(0, 20000, 200.0, 1, 5.0, " mV"); self.roi_hi = spin(0, 20000, 600.0, 1, 5.0, " mV")
        for lab, w in (("", self.enabled), ("Range", self.rng), ("", self.ac), ("", self.falling),
                       ("Threshold", self.thr), ("", self.roi_on), ("ROI low", self.roi_lo), ("ROI high", self.roi_hi)):
            f.addRow(lab, w) if lab else f.addRow(w)
        self.fixed = [self.enabled, self.rng, self.ac, self.falling]

    def settings(self):
        roi = self.roi_on.isChecked()
        lo, hi = sorted((self.roi_lo.value(), self.roi_hi.value()))
        return dict(enabled=self.enabled.isChecked(), range_mv=RANGES_MV[self.rng.currentIndex()], ac=self.ac.isChecked(),
                    falling=self.falling.isChecked(), threshold_mv=self.thr.value(),
                    roi_lo=lo if roi else 0.0, roi_hi=hi if roi else 0.0)


class RateWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PicoRate")
        self.resize(1300, 800)
        self.run = None
        pg.setConfigOptions(antialias=False, background="w", foreground="k")

        side = QtWidgets.QWidget(); sl = QtWidgets.QVBoxLayout(side)
        self.sim = QtWidgets.QCheckBox("Simulate (no scope)")
        self.sim_rate = spin(100, 500000, 50000, 0, 1000, " Hz")
        self.bin = spin(0.01, 60, 0.25, 2, 0.05, " s")
        self.win = spin(0.5, 3600, 10.0, 1, 1.0, " s")
        self.pre = spin(20, 5000, 300, 0, 50, " ns"); self.post = spin(200, 20000, 3500, 0, 100, " ns")
        self.merge = spin(0, 2000, 100, 0, 10, " ns")
        self.outdir = QtWidgets.QLineEdit("runs"); self.name = QtWidgets.QLineEdit("rate")
        self.btn = QtWidgets.QPushButton("Start"); self.btn.setStyleSheet("font-size: 16px; padding: 8px;")
        self.btn.clicked.connect(self.toggle)
        g = QtWidgets.QFormLayout()
        for lab, w in (("", self.sim), ("Sim rate", self.sim_rate), ("Rate bin", self.bin), ("Rolling window", self.win),
                       ("Pre", self.pre), ("Post", self.post), ("Re-trigger veto gap", self.merge),
                       ("Folder", self.outdir), ("Run name", self.name)):
            g.addRow(lab, w) if lab else g.addRow(w)
        sl.addLayout(g)
        self.panels = [ChannelPanel(i) for i in range(4)]
        self.tabs = QtWidgets.QTabWidget()
        for i, p in enumerate(self.panels):
            self.tabs.addTab(p, "Ch " + LETTERS[i])
        sl.addWidget(self.tabs)
        sl.addWidget(self.btn)
        self.big = []
        bl = QtWidgets.QFormLayout()
        for i in range(4):
            a, b = QtWidgets.QLabel("-"), QtWidgets.QLabel("-")
            a.setStyleSheet(BIG + f"color: {COLORS[i]};"); b.setStyleSheet(BIG + f"color: {COLORS[i]};")
            bl.addRow(f"{LETTERS[i]} rate", a); bl.addRow(f"{LETTERS[i]} ROI rate", b)
            self.big.append((a, b))
        sl.addLayout(bl)
        self.fixed = [self.sim, self.sim_rate, self.pre, self.post, self.merge, self.outdir, self.name, self.bin]

        self.diag = QtWidgets.QLabel("Idle"); self.diag.setStyleSheet("font-family: Consolas; font-size: 12px;")
        self.gl = pg.GraphicsLayoutWidget()
        self.p_rate = self.gl.addPlot(row=0, col=0, title="Rate vs run time (solid: total, dashed: ROI)")
        self.p_rate.setLabel("bottom", "Run time (s)"); self.p_rate.setLabel("left", "Rate (Hz)")
        self.p_rate.showGrid(x=True, y=True, alpha=0.3); self.p_rate.addLegend()
        self.c_rate, self.e_rate, self.c_roi, self.e_roi = [], [], [], []
        for i in range(4):
            col = COLORS[i]
            self.c_rate.append(self.p_rate.plot(pen=pg.mkPen(col, width=1.5), symbol="o", symbolSize=4, symbolBrush=col,
                                                name=f"{LETTERS[i]} total"))
            self.e_rate.append(ErrBars(col)); self.p_rate.addItem(self.e_rate[-1])
            self.c_roi.append(self.p_rate.plot(pen=pg.mkPen(col, width=1.5, style=QtCore.Qt.DashLine), symbol="s",
                                               symbolSize=4, symbolBrush=col, name=f"{LETTERS[i]} ROI"))
            self.e_roi.append(ErrBars(col)); self.p_rate.addItem(self.e_roi[-1])
        self.p_ph = self.gl.addPlot(row=1, col=0, title="Pulse-height spectrum (selected channel)")
        self.p_ph.setLabel("bottom", "Pulse height (mV)"); self.p_ph.setLabel("left", "Counts")
        self.p_ph.showGrid(x=True, y=True, alpha=0.3); self.p_ph.setLogMode(y=True)
        self.c_ph = self.p_ph.plot(pen=pg.mkPen("k"), stepMode="center")
        self.thr_line = pg.InfiniteLine(40, angle=90, movable=True, pen=pg.mkPen("g", width=2), label="threshold")
        self.roi_region = pg.LinearRegionItem((200, 600), brush=(255, 0, 0, 40))
        self.p_ph.addItem(self.thr_line); self.p_ph.addItem(self.roi_region)
        self.gl.ci.layout.setRowStretchFactor(0, 3); self.gl.ci.layout.setRowStretchFactor(1, 2)
        right = QtWidgets.QWidget(); rl = QtWidgets.QVBoxLayout(right)
        rl.addWidget(self.gl, 1); rl.addWidget(self.diag)
        split = QtWidgets.QSplitter(); split.addWidget(side); split.addWidget(right); split.setStretchFactor(1, 1)
        self.setCentralWidget(split)

        for i, p in enumerate(self.panels):
            p.thr.valueChanged.connect(lambda v, i=i: self.on_thr(i, v))
            for w in (p.roi_lo, p.roi_hi):
                w.valueChanged.connect(lambda _v, i=i: self.on_roi(i))
            p.roi_on.stateChanged.connect(lambda _s, i=i: self.on_roi(i))
            p.falling.stateChanged.connect(lambda _s, i=i: self.sync_overlays())
        self.tabs.currentChanged.connect(lambda _i: self.sync_overlays())
        self.thr_line.sigPositionChanged.connect(self.on_line)
        self.roi_region.sigRegionChanged.connect(self.on_region)
        self.timer = QtCore.QTimer(self); self.timer.timeout.connect(self.tick); self.timer.start(20)
        self._last_draw = 0.0
        self.sync_overlays()

    @property
    def cur(self):
        return self.tabs.currentIndex()

    def params(self):
        return dict(channels={LETTERS[i]: p.settings() for i, p in enumerate(self.panels)},
                    pre_ns=self.pre.value(), post_ns=self.post.value(), merge_ns=self.merge.value(),
                    simulate=self.sim.isChecked(), sim_rate=self.sim_rate.value(), bin=self.bin.value(),
                    window=self.win.value(), out=self.outdir.text() or "runs", name=self.name.text() or "rate")

    def toggle(self):
        if self.run and self.run.running:
            self.stop()
            return
        self.run = RateRun(self.params())
        err = self.run.start()
        if err:
            QtWidgets.QMessageBox.critical(self, "Start failed", err)
            self.run = None
            return
        for i in range(4):
            self.c_rate[i].setData([], []); self.e_rate[i].setData(); self.c_roi[i].setData([], []); self.e_roi[i].setData()
        self.btn.setText("Stop")
        for w in self.fixed + [w for p in self.panels for w in p.fixed]:
            w.setEnabled(False)

    def stop(self):
        if self.run and self.run.running:
            self.run.stop()
            self.diag.setText(self.diag.text() + f"\nSaved: {self.run.csv_path}")
        self.btn.setText("Start")
        for w in self.fixed + [w for p in self.panels for w in p.fixed]:
            w.setEnabled(True)

    # ---------------------------------------------------------------- overlays
    def sync_overlays(self):
        p = self.panels[self.cur]
        self.thr_line.blockSignals(True); self.roi_region.blockSignals(True)
        self.thr_line.setValue(-p.thr.value() if p.falling.isChecked() else p.thr.value())
        self.roi_region.setRegion(sorted((p.roi_lo.value(), p.roi_hi.value())))
        self.roi_region.setVisible(p.roi_on.isChecked())
        self.thr_line.blockSignals(False); self.roi_region.blockSignals(False)
        self.p_ph.setTitle(f"Pulse-height spectrum (channel {LETTERS[self.cur]})")

    def on_thr(self, i, v):
        if i == self.cur:
            self.sync_overlays()
        if self.run and self.run.running:
            self.run.set_threshold(i, v)

    def on_roi(self, i):
        p = self.panels[i]
        if i == self.cur:
            self.sync_overlays()
        if self.run and self.run.running:
            s = p.settings()
            self.run.set_roi(i, s["roi_lo"], s["roi_hi"])

    def on_line(self):
        p = self.panels[self.cur]
        p.thr.setValue(abs(self.thr_line.value()))

    def on_region(self):
        p = self.panels[self.cur]
        lo, hi = self.roi_region.getRegion()
        for w, v in ((p.roi_lo, lo), (p.roi_hi, hi)):
            w.blockSignals(True); w.setValue(max(v, 0)); w.blockSignals(False)
        self.on_roi(self.cur)

    # -------------------------------------------------------------------- tick
    def tick(self):
        r = self.run
        if r is None or not r.running:
            return
        r.poll()
        if r.error:
            self.stop()
            QtWidgets.QMessageBox.critical(self, "Acquisition error", r.error)
            return
        now = time.monotonic()
        if now - self._last_draw < 0.1:
            return
        self._last_draw = now
        s = r.s
        for c in range(4):
            if c not in r.channels:
                self.big[c][0].setText("-"); self.big[c][1].setText("-")
                continue
            b = r.bins(c)
            t = b["t_mid"]
            self.c_rate[c].setData(t, b["rate"]); self.e_rate[c].setData(x=t, y=b["rate"], top=b["err"], bottom=b["err"])
            m, sd, _ = r.rolling(c)
            self.big[c][0].setText(f"{m:,.1f} ± {sd:,.1f} Hz")
            if r.roi_on(c):
                self.c_roi[c].setData(t, b["roi_rate"])
                self.e_roi[c].setData(x=t, y=b["roi_rate"], top=b["roi_err"], bottom=b["roi_err"])
                m2, sd2, _ = r.rolling(c, roi=True)
                self.big[c][1].setText(f"{m2:,.1f} ± {sd2:,.1f} Hz")
            else:
                self.c_roi[c].setData([], []); self.e_roi[c].setData()
                self.big[c][1].setText("-")
        if self.cur in r.channels:
            h2, phmax, _, phoff = r.eng.histogram2d(self.cur)
            ph = h2.sum(1)
            if ph.any():
                x = np.linspace(0, phmax, len(ph) + 1) + phoff
                self.c_ph.setData(x, np.maximum(ph, 0.5).astype(float))
        b0 = r.bins(r.channels[0])
        dead = 100 * b0["dead"][-1] if len(b0["dead"]) else 0.0
        warn = "  <-- BUFFER BACKLOG" if s["full_depth"] >= 2 else ""
        self.diag.setText(
            f"t {s['elapsed_s']:.1f}s   triggers seen {s['seen']:,}   pulses {sum(s['pulses']):,}   "
            f"vetoed re-triggers {s['vetoed']:,}   pileup-flagged {s['pileup']:,}\n"
            f"dead (last bin) {dead:.1f}%   buffer {s['full_depth']}/2{warn}   "
            f"OR-trigger {'on' if s.get('multi_trigger_active') else 'off'}   csv {r.csv_path}")

    def closeEvent(self, e):
        self.stop()
        e.accept()


def main():
    app = QtWidgets.QApplication(sys.argv)
    w = RateWindow()
    w.show()
    sys.exit(app.exec_() if hasattr(app, "exec_") else app.exec())


if __name__ == "__main__":
    main()
