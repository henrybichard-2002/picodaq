"""Waveform (scope) panel: latest capture, overlay of recent captures, draggable threshold, trigger and markers."""
import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets


class ScopePanel(QtWidgets.QWidget):
    thresholdDragged = QtCore.pyqtSignal(float)  # magnitude in mV

    def __init__(self):
        super().__init__()
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.gl = pg.GraphicsLayoutWidget()
        v.addWidget(self.gl)
        self.p = self.gl.addPlot(title="Waveforms  (drag the red line to set the threshold)")
        self.p.setLabel("bottom", "Time relative to trigger (ns)")
        self.p.setLabel("left", "Voltage (mV)")
        for ax in ("bottom", "left"):
            self.p.getAxis(ax).enableAutoSIPrefix(False)
        self.p.showGrid(x=True, y=True, alpha=0.5)
        self.p.getAxis("left").setWidth(70)
        self.overlay = self.p.plot(pen=pg.mkPen(color=(80, 80, 200, 70), width=1), connect="finite")
        self.latest = self.p.plot(pen=pg.mkPen("k", width=1.5))
        self.thr_line = pg.InfiniteLine(angle=0, movable=True, pen=pg.mkPen("r", width=2, style=QtCore.Qt.DashLine),
                                        label="threshold {value:.1f} mV", labelOpts={"position": 0.95, "color": "r"})
        self.trig_line = pg.InfiniteLine(pos=0, angle=90, pen=pg.mkPen("g", width=2, style=QtCore.Qt.DashLine),
                                         label="trigger", labelOpts={"position": 0.95, "color": "g"})
        self.p.addItem(self.thr_line)
        self.p.addItem(self.trig_line)
        self.thr_line.sigPositionChangeFinished.connect(lambda: self.thresholdDragged.emit(abs(self.thr_line.value())))
        self.markers = pg.ScatterPlotItem(size=10, pen="k")
        self.p.addItem(self.markers)
        self.last_gen = -1
        self.edge = 0

    def set_range(self, range_mv):
        self.p.setYRange(-range_mv, range_mv, padding=0)

    def set_threshold(self, thr_mv, edge):
        self.edge = edge
        # setValue emits only sigPositionChanged (which refreshes the label); the drag signal is not emitted
        self.thr_line.setValue(abs(thr_mv) if edge == 0 else -abs(thr_mv))

    def invalidate(self):
        self.last_gen = -1

    def update(self, engine, stats, ch, overlay):
        if stats["waveform_gen"] == self.last_gen:
            return
        self.last_gen = stats["waveform_gen"]
        wf, res = engine.waveforms(ch)
        if len(wf) == 0:
            return
        n = stats["n_samples"]
        tx = (np.arange(n) - stats["pre_samples"]) * stats["dt_ns"]
        old = wf[-overlay:-1]
        if len(old):
            gap = np.full((len(old), 1), np.nan, dtype=np.float32)
            self.overlay.setData(np.tile(np.append(tx, np.nan), len(old)),
                                 np.hstack([np.asarray(old, np.float32), gap]).ravel())
        else:
            self.overlay.setData([], [])
        self.latest.setData(tx, wf[-1])
        r = res[-1]
        if r[0] > 0:
            thr = self.thr_line.value()
            sign = 1.0 if self.edge == 0 else -1.0
            self.markers.setData(x=[r[3], r[4], r[5]], y=[thr, sign * r[1], thr],
                                 brush=[pg.mkBrush("orange"), pg.mkBrush("m"), pg.mkBrush("c")])
        else:
            self.markers.setData([], [])
