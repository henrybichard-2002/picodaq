"""PicoRate GUI: simple window to set the threshold, define a pulse-height ROI and watch rate + diagnostics."""
import sys
import time
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from .gui import ErrBars
from .ratecore import ENC, RANGES_MV, RES_BITS, RateRun

BIG = "font-size: 22px; font-weight: bold;"


def spin(lo, hi, val, dec=1, step=1.0, suffix=""):
    w = QtWidgets.QDoubleSpinBox()
    w.setRange(lo, hi); w.setDecimals(dec); w.setSingleStep(step); w.setValue(val); w.setSuffix(suffix)
    return w


class RateWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PicoRate")
        self.resize(1200, 760)
        self.run = None
        pg.setConfigOptions(antialias=False, background="w", foreground="k")

        side = QtWidgets.QWidget(); form = QtWidgets.QFormLayout(side)
        self.sim = QtWidgets.QCheckBox("Simulate (no scope)")
        self.sim_rate = spin(100, 500000, 50000, 0, 1000, " Hz")
        self.rng = QtWidgets.QComboBox(); self.rng.addItems([f"{r} mV" for r in RANGES_MV]); self.rng.setCurrentIndex(RANGES_MV.index(2000))
        self.falling = QtWidgets.QCheckBox("Negative pulses (falling edge)")
        self.thr = spin(0.1, 20000, 40.0, 1, 1.0, " mV")
        self.roi_on = QtWidgets.QCheckBox("Enable ROI")
        self.roi_lo = spin(0, 20000, 200.0, 1, 5.0, " mV"); self.roi_hi = spin(0, 20000, 600.0, 1, 5.0, " mV")
        self.bin = spin(0.05, 60, 0.25, 2, 0.05, " s")
        self.win = spin(0.5, 3600, 10.0, 1, 1.0, " s")
        self.pre = spin(20, 5000, 300, 0, 50, " ns"); self.post = spin(200, 20000, 3500, 0, 100, " ns")
        self.merge = spin(0, 2000, 100, 0, 10, " ns")
        self.record = QtWidgets.QCheckBox("Write pulse file (.pdaq)"); self.record.setChecked(True)
        self.outdir = QtWidgets.QLineEdit("runs"); self.name = QtWidgets.QLineEdit("rate")
        self.notes = QtWidgets.QPlainTextEdit(); self.notes.setMaximumHeight(60)
        self.btn = QtWidgets.QPushButton("Start"); self.btn.setStyleSheet("font-size: 16px; padding: 8px;")
        self.btn.clicked.connect(self.toggle)
        for lab, w in (("", self.sim), ("Sim rate", self.sim_rate), ("Range", self.rng), ("", self.falling),
                       ("Threshold", self.thr), ("", self.roi_on), ("ROI low", self.roi_lo), ("ROI high", self.roi_hi),
                       ("Rate bin", self.bin), ("Rolling window", self.win), ("Pre", self.pre), ("Post", self.post),
                       ("Re-trigger veto gap", self.merge), ("", self.record), ("Folder", self.outdir),
                       ("Run name", self.name), ("Notes", self.notes), ("", self.btn)):
            form.addRow(lab, w) if lab else form.addRow(w)
        self.fixed = [self.sim, self.sim_rate, self.rng, self.falling, self.pre, self.post, self.merge, self.record,
                      self.outdir, self.name, self.bin]

        self.big_rate = QtWidgets.QLabel("-"); self.big_roi = QtWidgets.QLabel("-"); self.big_corr = QtWidgets.QLabel("-")
        for l in (self.big_rate, self.big_roi, self.big_corr):
            l.setStyleSheet(BIG)
        self.diag = QtWidgets.QLabel("Idle"); self.diag.setStyleSheet("font-family: Consolas; font-size: 12px;")
        self.diag.setAlignment(QtCore.Qt.AlignTop)
        form.addRow("Rate (rolling)", self.big_rate); form.addRow("ROI rate (rolling)", self.big_roi)
        form.addRow("Dead-time corrected", self.big_corr)

        self.gl = pg.GraphicsLayoutWidget()
        self.p_rate = self.gl.addPlot(row=0, col=0, title="Rate vs run time")
        self.p_rate.setLabel("bottom", "Run time (s)"); self.p_rate.setLabel("left", "Rate (Hz)")
        self.p_rate.showGrid(x=True, y=True, alpha=0.3); self.p_rate.addLegend()
        self.c_rate = self.p_rate.plot(pen=pg.mkPen("b", width=1.5), symbol="o", symbolSize=4, symbolBrush="b", name="All triggers")
        self.e_rate = ErrBars("b"); self.p_rate.addItem(self.e_rate)
        self.c_roi = self.p_rate.plot(pen=pg.mkPen("r", width=1.5), symbol="s", symbolSize=4, symbolBrush="r", name="ROI")
        self.e_roi = ErrBars("r"); self.p_rate.addItem(self.e_roi)
        self.p_ph = self.gl.addPlot(row=1, col=0, title="Pulse-height spectrum")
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

        self.thr.valueChanged.connect(self.on_thr)
        self.thr_line.sigPositionChanged.connect(lambda: self.thr.setValue(abs(self.thr_line.value())))
        self.roi_lo.valueChanged.connect(self.on_roi); self.roi_hi.valueChanged.connect(self.on_roi)
        self.roi_on.stateChanged.connect(self.on_roi)
        self.roi_region.sigRegionChanged.connect(self.on_region)
        self.timer = QtCore.QTimer(self); self.timer.timeout.connect(self.tick); self.timer.start(20)
        self._last_draw = 0.0
        self.on_roi()

    # ------------------------------------------------------------------ slots
    def params(self):
        return dict(range_mv=RANGES_MV[self.rng.currentIndex()], threshold_mv=self.thr.value(),
                    falling=self.falling.isChecked(), pre_ns=self.pre.value(), post_ns=self.post.value(),
                    merge_ns=self.merge.value(), simulate=self.sim.isChecked(), sim_rate=self.sim_rate.value(),
                    no_pulses=not self.record.isChecked(), bin=self.bin.value(), window=self.win.value(),
                    out=self.outdir.text() or "runs", name=self.name.text() or "rate",
                    notes=self.notes.toPlainText(), roi_lo=self.roi_lo.value() if self.roi_on.isChecked() else 0.0,
                    roi_hi=self.roi_hi.value() if self.roi_on.isChecked() else 0.0)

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
        self.c_rate.setData([], []); self.e_rate.setData(); self.c_roi.setData([], []); self.e_roi.setData()
        self.btn.setText("Stop")
        for w in self.fixed:
            w.setEnabled(False)

    def stop(self):
        if self.run and self.run.running:
            self.run.stop()
            self.diag.setText(self.diag.text() + f"\nSaved: {self.run.base}_summary.json / _rate.csv")
        self.btn.setText("Start")
        for w in self.fixed:
            w.setEnabled(True)

    def on_thr(self, v):
        self.thr_line.blockSignals(True)
        self.thr_line.setValue(-v if self.falling.isChecked() else v)
        self.thr_line.blockSignals(False)
        if self.run and self.run.running:
            self.run.set_threshold(v)

    def on_roi(self, *_):
        lo, hi = sorted((self.roi_lo.value(), self.roi_hi.value()))
        self.roi_region.blockSignals(True); self.roi_region.setRegion((lo, hi)); self.roi_region.blockSignals(False)
        self.roi_region.setVisible(self.roi_on.isChecked())
        if self.run and self.run.running:
            self.run.set_roi(lo, hi) if self.roi_on.isChecked() else self.run.set_roi(0, 0)

    def on_region(self):
        lo, hi = self.roi_region.getRegion()
        for w, v in ((self.roi_lo, lo), (self.roi_hi, hi)):
            w.blockSignals(True); w.setValue(v); w.blockSignals(False)
        self.on_roi()

    # ------------------------------------------------------------------- tick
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
        rows = r.rows
        if rows:
            t = np.array([x["t_mid_s"] for x in rows]); y = np.array([x["rate_hz"] for x in rows])
            e = np.array([x["rate_err_hz"] for x in rows])
            self.c_rate.setData(t, y); self.e_rate.setData(x=t, y=y, top=e, bottom=e)
            if self.roi_on.isChecked():
                yr = np.array([x["roi_rate_hz"] for x in rows]); er = np.array([x["roi_err_hz"] for x in rows])
                self.c_roi.setData(t, yr); self.e_roi.setData(x=t, y=yr, top=er, bottom=er)
            m, sd, n = r.rolling()
            self.big_rate.setText(f"{m:,.1f} ± {sd:,.1f} Hz")
            if self.roi_on.isChecked():
                m2, sd2, _ = r.rolling(key="roi_rate_hz")
                self.big_roi.setText(f"{m2:,.1f} ± {sd2:,.1f} Hz")
            else:
                self.big_roi.setText("-")
            c, cs, _ = r.rolling(key="corr_rate_hz")
            self.big_corr.setText(f"{c:,.1f} ± {cs:,.1f} Hz")
            last = rows[-1]
            dead = 100 * last["dead_frac"]; rd = 100 * last["dead_readout"]
        else:
            dead = rd = 0.0
        ph, phmax, _, _ = r.spectrum()
        if ph.any():
            self.c_ph.setData(np.linspace(0, phmax, len(ph) + 1), np.maximum(ph, 0.5).astype(float))
        tm = s["t_runblock_s"] + s["t_getvalues_s"] + s["t_copy_s"]
        warn = "  <-- BUFFER BACKLOG" if s["full_depth"] >= 2 else ""
        self.diag.setText(
            f"t {s['elapsed_s']:.1f}s   triggers seen {s['seen']:,}   pulses {sum(s['pulses']):,}   "
            f"vetoed re-triggers {s['vetoed']:,}   pileup-flagged {s['pileup']:,}   mean ToT {s['tot_mean_ns'] / 1000:.2f} us\n"
            f"dead (last bin) {dead:.1f}%  of which readout {rd:.1f}%, re-arm {max(dead - rd, 0):.1f}%   "
            f"buffer {s['full_depth']}/2{warn}   file {s['file_bytes'] / 1e6:.2f} MB\n"
            f"driver time: RunBlock {s['t_runblock_s']:.2f}s  GetValues {s['t_getvalues_s']:.2f}s  copy {s['t_copy_s']:.2f}s  "
            f"(readout {100 * s['readout_s'] / max(s['elapsed_s'], 1e-9):.1f}% of run)")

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
