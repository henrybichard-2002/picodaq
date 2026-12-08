"""Spectra panel: pulse-height spectrum (with draggable ROI), PH x ToT heatmap with ToT marginal, area spectrum."""
import math

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from . import settings as S
from .widgets import RED, make_widget


def iris_lut():
    """cblind 'iris' colour-blind-safe map (registered in matplotlib as 'cb.iris'); viridis-like fallback."""
    try:
        import cblind  # noqa: F401
        import matplotlib
        cm = matplotlib.colormaps["cb.iris"]
        return (cm(np.linspace(0, 1, 256))[:, :3] * 255).astype(np.uint8)
    except Exception:
        return pg.ColorMap([0, .25, .5, .75, 1], [(68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98),
                                                  (253, 231, 37)]).getLookupTable(0, 1, 256)


def roi_mask(c, phc, tc):
    """Boolean [nph, nt] mask of the ROI of channel settings `c` on bin centres phc (mV) and tc (ns)."""
    if not c["roi_enabled"]:
        return np.ones((phc.size, tc.size), bool)
    mode = int(c["roi_mode"])
    if mode == 0:
        lo, hi = sorted((c["roi_lo_mv"], c["roi_hi_mv"]))
        return np.broadcast_to((phc[:, None] >= lo) & (phc[:, None] < hi), (phc.size, tc.size))
    if mode == 1:
        lo, hi = sorted((c["roi_tlo_ns"], c["roi_thi_ns"]))
        return np.broadcast_to((tc[None, :] >= lo) & (tc[None, :] < hi), (phc.size, tc.size))
    tri = np.asarray(c["roi_tri"], float).reshape(3, 2)
    x = phc[:, None].repeat(tc.size, axis=1)
    y = tc[None, :].repeat(phc.size, axis=0)
    p0, p1, p2 = tri
    den = (p1[1] - p2[1]) * (p0[0] - p2[0]) + (p2[0] - p1[0]) * (p0[1] - p2[1])
    if abs(den) < 1e-9:
        return np.ones((phc.size, tc.size), bool)
    a = ((p1[1] - p2[1]) * (x - p2[0]) + (p2[0] - p1[0]) * (y - p2[1])) / den
    b = ((p2[1] - p0[1]) * (x - p2[0]) + (p0[0] - p2[0]) * (y - p2[1])) / den
    return (a >= 0) & (b >= 0) & (1.0 - a - b >= 0)


class SpectraPanel(QtWidgets.QWidget):
    """Toolbar (display settings + Clear) and the four spectrum plots. Settings widgets are in `self.widgets`."""

    roiDragged = QtCore.pyqtSignal(float, float)
    clearRequested = QtCore.pyqtSignal()

    def __init__(self):
        super().__init__()
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        self.widgets = {}
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(6)
        for key in ("log_scale", "ph_bin_group", "tot_bin_group", "show_waveforms", "overlay", "valid_only"):
            spec = S.BY_KEY[key]
            w = make_widget(spec)
            self.widgets[key] = w
            if spec.kind != "bool":
                bar.addWidget(QtWidgets.QLabel(spec.label))
            bar.addWidget(w)
        clear = QtWidgets.QPushButton("Clear spectra")
        clear.setToolTip("Reset the spectra (the rate history of the run is kept)")
        clear.clicked.connect(self.clearRequested.emit)
        bar.addWidget(clear)
        bar.addStretch(1)
        v.addLayout(bar)

        self.gl = pg.GraphicsLayoutWidget()
        v.addWidget(self.gl, 1)
        self.p_ph = self.gl.addPlot(row=0, col=0, title="Pulse height  (red: inside ROI)")
        self.p_ph.setLabel("left", "Counts")
        self.p_hm = self.gl.addPlot(row=1, col=0)
        self.p_hm.setLabel("bottom", "Pulse height (mV)")
        self.p_hm.setLabel("left", "ToT (ns)")
        self.p_tot = self.gl.addPlot(row=1, col=1)
        self.p_tot.setLabel("bottom", "Counts")
        self.p_area = self.gl.addPlot(row=0, col=1, title="Area over threshold = 0.5 x ToT x (PH - thr)")
        self.p_area.setLabel("bottom", "Area (mV ns)")
        self.p_area.setLabel("left", "Counts")
        for p in (self.p_ph, self.p_hm, self.p_tot, self.p_area):
            for ax in ("bottom", "left"):
                p.getAxis(ax).enableAutoSIPrefix(False)
        self.p_ph.setXLink(self.p_hm)
        self.p_tot.setYLink(self.p_hm)
        self.img = pg.ImageItem()
        self.p_hm.addItem(self.img)
        self.ph_curve = self.p_ph.plot(stepMode="center", fillLevel=0, brush=(43, 92, 143, 160), pen="k")
        self.ph_roi_curve = self.p_ph.plot(stepMode="center", pen=pg.mkPen(RED, width=1.5))
        self.tot_curve = self.p_tot.plot(pen=pg.mkPen((200, 90, 40), width=1.5))
        self.tot_roi_curve = self.p_tot.plot(pen=pg.mkPen(RED, width=1.5))
        self.area_curve = self.p_area.plot(stepMode="center", fillLevel=0, brush=(60, 150, 70, 160), pen="k")
        thr_pen = pg.mkPen("r", width=2, style=QtCore.Qt.DashLine)
        self.ph_thr = pg.InfiniteLine(angle=90, pen=thr_pen, label="thr", labelOpts={"position": 0.9, "color": "r"})
        self.hm_thr = pg.InfiniteLine(angle=90, pen=thr_pen)
        self.p_ph.addItem(self.ph_thr, ignoreBounds=True)
        self.p_hm.addItem(self.hm_thr, ignoreBounds=True)
        self.region = pg.LinearRegionItem([100, 300], brush=(214, 39, 40, 40), pen=pg.mkPen(RED))
        self.region.setToolTip("Pulse-height ROI: drag the edges")
        self.p_ph.addItem(self.region, ignoreBounds=True)
        self.region.sigRegionChangeFinished.connect(self._region_done)
        self.tri = pg.PlotCurveItem(pen=pg.mkPen(RED, width=2))
        self.p_hm.addItem(self.tri)
        self.tot_band = pg.LinearRegionItem([200, 1200], orientation="horizontal", brush=(214, 39, 40, 30),
                                            pen=pg.mkPen(RED), movable=False)
        self.p_hm.addItem(self.tot_band, ignoreBounds=True)
        self.tot_band.setVisible(False)
        self.lut = iris_lut()
        for p in (self.p_ph, self.p_hm, self.p_tot, self.p_area):
            p.showGrid(x=True, y=True, alpha=0.5)
        for p in (self.p_hm, self.p_tot):
            p.getAxis("bottom").setHeight(46)
        for p in (self.p_ph, self.p_hm, self.p_area):
            p.getAxis("left").setWidth(62)
        self.p_tot.getAxis("left").setStyle(showValues=False)
        self.p_tot.getAxis("left").setWidth(10)
        self.p_ph.getAxis("bottom").setStyle(showValues=False)
        self.p_ph.getAxis("bottom").setHeight(10)
        lay = self.gl.ci.layout
        lay.setColumnStretchFactor(0, 5)
        lay.setColumnStretchFactor(1, 3)
        lay.setRowStretchFactor(0, 2)
        lay.setRowStretchFactor(1, 4)
        self._sig = None

    def autoscale(self):
        for p in (self.p_ph, self.p_hm, self.p_tot, self.p_area):
            p.enableAutoRange()

    def _region_done(self):
        lo, hi = self.region.getRegion()
        self.roiDragged.emit(max(lo, 0.0), max(hi, 0.0))

    def set_overlays(self, c):
        """Threshold line and ROI graphics for channel settings `c`."""
        thr = abs(float(c["threshold_mv"]))
        self.ph_thr.setValue(thr)
        self.hm_thr.setValue(thr)
        on, mode = bool(c["roi_enabled"]), int(c["roi_mode"])
        self.region.blockSignals(True)
        self.region.setRegion(tuple(sorted((c["roi_lo_mv"], c["roi_hi_mv"]))))
        self.region.blockSignals(False)
        self.region.setVisible(on and mode == 0)
        self.tot_band.setRegion(tuple(sorted((c["roi_tlo_ns"], c["roi_thi_ns"]))))
        self.tot_band.setVisible(on and mode == 1)
        if on and mode == 2:
            tri = np.asarray(c["roi_tri"], float).reshape(3, 2)
            self.tri.setData(np.append(tri[:, 0], tri[0, 0]), np.append(tri[:, 1], tri[0, 1]))
        else:
            self.tri.setData([], [])
        self._sig = None

    def invalidate(self):
        self._sig = None

    def update(self, engine, stats, ch, c, d):
        """Redraw if anything changed (counts, channel, display settings or ROI)."""
        sig = (stats["triggers"], tuple(stats["pulses"]), ch, d["log_scale"], d["ph_bin_group"], d["tot_bin_group"],
               c["threshold_mv"], c["roi_enabled"], c["roi_mode"], c["roi_lo_mv"], c["roi_hi_mv"], c["roi_tlo_ns"],
               c["roi_thi_ns"], tuple(c["roi_tri"]))
        if sig == self._sig:
            return False
        self._sig = sig
        self._draw(engine, ch, c, d)
        return True

    def _draw(self, engine, ch, c, d):
        log = bool(d["log_scale"])
        h2, phmax, tmax, phoff = engine.histogram2d(ch)
        nph, nt = h2.shape
        g1, g2 = int(S.GROUPS[d["ph_bin_group"]]), int(S.GROUPS[d["tot_bin_group"]])
        g1 = math.gcd(g1, nph) if nph else 1
        g2 = math.gcd(g2, nt) if nt else 1
        if g1 > 1 or g2 > 1:
            h2 = h2.reshape(nph // g1, g1, nt // g2, g2).sum(axis=(1, 3), dtype=np.uint64)
            nph, nt = h2.shape
        thr = abs(float(c["threshold_mv"]))
        for p in (self.p_ph, self.p_area):
            p.setLogMode(y=log)
        self.p_tot.setLogMode(x=log)
        php, tp = h2.sum(1), h2.sum(0)
        if not php.any():
            self.img.clear()
            self.ph_curve.setData([0, 1], [0])
            self.ph_roi_curve.setData([0, 1], [0])
            self.area_curve.setData([0, 1], [0])
            self.tot_curve.setData([0, 0], [0, 1])
            self.tot_roi_curve.setData([0, 0], [0, 1])
            return
        dph, dt = phmax / nph, tmax / nt
        i = np.flatnonzero(php)
        j = np.flatnonzero(tp)
        i0, i1 = max(i[0] - 2, 0), min(i[-1] + 3, nph)
        j0, j1 = max(j[0] - 2, 0), min(j[-1] + 3, nt)
        sub = h2[i0:i1, j0:j1]
        mx = float(sub.max())
        v = np.log10(np.maximum(sub, 1)) / max(np.log10(mx), 1e-9) if log else sub / mx
        idx = 1 + np.clip(v * 254, 0, 254).astype(np.uint8)
        rgba = np.zeros(sub.shape + (4,), np.uint8)
        nz = sub > 0
        rgba[nz, :3] = self.lut[idx[nz]]
        rgba[nz, 3] = 255
        self.img.setImage(rgba, autoLevels=False)
        self.img.setRect(QtCore.QRectF(i0 * dph + phoff, j0 * dt, (i1 - i0) * dph, (j1 - j0) * dt))

        floor = 0.5 if log else 0
        xe = (i0 + np.arange(i1 - i0 + 1)) * dph + phoff
        self.ph_curve.setData(xe, np.maximum(sub.sum(1), floor).astype(float))
        ye = (j0 + np.arange(j1 - j0 + 1)) * dt
        self.tot_curve.setData(np.repeat(np.maximum(sub.sum(0), floor).astype(float), 2), np.repeat(ye, 2)[1:-1])
        phc = (i0 + np.arange(i1 - i0) + 0.5) * dph + phoff
        tc = (j0 + np.arange(j1 - j0) + 0.5) * dt
        roi_sub = np.where(roi_mask(c, phc, tc), sub, 0) if c["roi_enabled"] else np.zeros_like(sub)
        self.ph_roi_curve.setData(xe, np.maximum(roi_sub.sum(1), floor).astype(float))
        self.tot_roi_curve.setData(np.repeat(np.maximum(roi_sub.sum(0), floor).astype(float), 2),
                                   np.repeat(ye, 2)[1:-1])
        self.ph_roi_curve.setVisible(bool(c["roi_enabled"]))
        self.tot_roi_curve.setVisible(bool(c["roi_enabled"]))
        area = 0.5 * tc[None, :] * np.maximum(phc - thr, 0)[:, None]
        w, a = sub[nz], area[nz]
        if a.max() > a.min():
            cnt, edges = np.histogram(a, bins=200, weights=w)
        else:
            cnt, edges = np.histogram(a, bins=3, range=(a.min() - 1, a.max() + 1), weights=w)
        self.area_curve.setData(edges, np.maximum(cnt, floor).astype(float))
