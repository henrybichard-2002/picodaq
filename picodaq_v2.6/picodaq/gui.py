"""Live PicoScope DAQ window. All heavy lifting happens in the C++ core (daqcore)."""
import json
import math
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from . import daqcore
from .ratebin import RateBinner

UPDATE_MS = 50
SPECTRA_MS = 200
RANGES_MV = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
SETTINGS_FILE = Path(os.environ.get("APPDATA", Path.home())) / "PicoDAQ" / "settings.json"
RANGES = ["10 mV", "20 mV", "50 mV", "100 mV", "200 mV", "500 mV", "1 V", "2 V", "5 V", "10 V", "20 V"]
RESOLUTIONS = ["8 bit", "12 bit", "14 bit", "15 bit", "16 bit"]
FILTERS = ["None", "Integrate (RC)", "Differentiate (CR)", "CR-RC"]
SAVE_MODES = ["No waveforms", "All triggers", "Only valid pulses"]
ENCODINGS = ["Legacy varint (full precision)", "64-bit word (lossless)", "32-bit word (fast streaming)",
             "16-bit word (extreme compression)"]
GROUPS = ["1", "2", "4", "8", "16", "32", "64"]
CH_NAMES = "ABCD"
ROI_MODES = ["Pulse height (PH)", "ToT", "Triangle in PH x ToT"]


def spin(lo, hi, val, dec=1, step=None, suffix=""):
    s = QtWidgets.QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setValue(val)
    if step:
        s.setSingleStep(step)
    if suffix:
        s.setSuffix(suffix)
    return s


def ispin(lo, hi, val):
    s = QtWidgets.QSpinBox()
    s.setRange(lo, hi)
    s.setValue(val)
    return s


def pair_widget(a, b):
    w = QtWidgets.QWidget()
    h = QtWidgets.QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.addWidget(a)
    h.addWidget(b)
    return w


class ErrBars(pg.PlotDataItem):
    """Vertical error bars as one segment list. (pg.ErrorBarItem reports a huge bounding box that wrecks autoscaling.)"""

    def __init__(self, color):
        super().__init__(pen=pg.mkPen(color, width=1.2), connect="pairs")

    def setData(self, x=(), y=(), top=(), bottom=(), **_):
        x = np.asarray(x, float); y = np.asarray(y, float)
        if x.size == 0:
            super().setData([], [])
            return
        xs = np.repeat(x, 2)
        ys = np.empty(2 * x.size)
        ys[0::2] = y - np.asarray(bottom, float)
        ys[1::2] = y + np.asarray(top, float)
        super().setData(xs, ys)


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PicoDAQ v2.7")
        self.resize(1500, 900)
        self.engine = daqcore.Engine()
        self.chs = [
            dict(coupling=0, edge=0, thr=40.0, trig=True, pre=500.0, post=4000.0, merge=100.0,
                 roi_on=True, roi_mode=0, lo=100.0, hi=300.0, tlo=200.0, thi=1200.0, tri=[100.0, 200.0, 250.0, 900.0, 500.0, 300.0])
            for _ in range(4)
        ]
        self._cur = 0
        self.binner = RateBinner(self.engine, 0.0)
        self._roi_t0 = [0.0] * 4
        self._rate_dirty = True
        self._last_axes = {}
        self._run_dir = None
        self.run_info = None
        self.last_gen = -1
        self.cur_rate = 0.0
        self._rate_manual = False
        self.roi_total = 0
        self.t_wall = 0.0
        self._backup_last_mb = 0.0
        self._backup_files = []
        self._set_process_priority()
        self._build_ui()
        self._register()
        self.load_default_settings()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(UPDATE_MS)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.set_running(False)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        pg.setConfigOptions(antialias=False, background="w", foreground="k")
        split = QtWidgets.QSplitter()
        self.setCentralWidget(split)

        side = QtWidgets.QWidget()
        sv = QtWidgets.QVBoxLayout(side)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(side)
        scroll.setMinimumWidth(330)
        scroll.setMaximumWidth(400)
        split.addWidget(scroll)

        # channels
        g = QtWidgets.QGroupBox("Channels")
        f = QtWidgets.QGridLayout(g)
        self.ch_en, self.ch_rng = [], []
        for i, n in enumerate(CH_NAMES):
            cb = QtWidgets.QCheckBox(n); cb.setChecked(i == 0)
            rc = QtWidgets.QComboBox(); rc.addItems(RANGES); rc.setCurrentIndex(7)
            f.addWidget(cb, i, 0); f.addWidget(rc, i, 1)
            self.ch_en.append(cb); self.ch_rng.append(rc)
        self.resolution = QtWidgets.QComboBox(); self.resolution.addItems(RESOLUTIONS); self.resolution.setCurrentIndex(1)
        f.addWidget(QtWidgets.QLabel("Resolution"), 4, 0); f.addWidget(self.resolution, 4, 1)
        sv.addWidget(g)

        # per-channel settings: the widgets edit the channel chosen in this box (shared with "View ch")
        g = QtWidgets.QGroupBox("Per-channel settings")
        f = QtWidgets.QFormLayout(g)
        self.sel_ch = QtWidgets.QComboBox(); self.sel_ch.addItems(list(CH_NAMES))
        self.coupling = QtWidgets.QComboBox(); self.coupling.addItems(["DC", "AC"])
        self.edge = QtWidgets.QComboBox(); self.edge.addItems(["Rising", "Falling"])
        self.ch_trig = QtWidgets.QCheckBox("Use channel as trigger source")
        self.thr = spin(0, 50000, 40, 1, 1, " mV")
        self.pre_ch = spin(0, 1e6, 500, 0, 100, " ns")
        self.post_ch = spin(0, 1e6, 4000, 0, 100, " ns")
        self.merge_ch = spin(0, 1e5, 100, 0, 10, " ns")
        self.roi_on = QtWidgets.QCheckBox("ROI rate"); self.roi_on.setChecked(True)
        self.roi_mode = QtWidgets.QComboBox(); self.roi_mode.addItems(ROI_MODES)
        self.roi_lo = spin(0, 50000, 100, 1, 5, " mV"); self.roi_hi = spin(0, 50000, 300, 1, 5, " mV")
        self.roi_tlo = spin(0, 1e7, 200, 1, 10, " ns"); self.roi_thi = spin(0, 1e7, 1200, 1, 10, " ns")
        self.tri_p1 = spin(0, 50000, 100, 1, 5, " mV"); self.tri_t1 = spin(0, 1e7, 200, 1, 10, " ns")
        self.tri_p2 = spin(0, 50000, 250, 1, 5, " mV"); self.tri_t2 = spin(0, 1e7, 900, 1, 10, " ns")
        self.tri_p3 = spin(0, 50000, 500, 1, 5, " mV"); self.tri_t3 = spin(0, 1e7, 300, 1, 10, " ns")
        self.multi = QtWidgets.QCheckBox("Multi-channel trigger (OR of enabled channels)")
        self.hist_csv = QtWidgets.QCheckBox("Save histograms + rate as CSV after run"); self.hist_csv.setChecked(True)
        for lbl, w in [("Channel", self.sel_ch), ("Coupling", self.coupling), ("Edge", self.edge),
                       ("Threshold", self.thr), ("", self.ch_trig), ("Pre-trigger (ch)", self.pre_ch),
                       ("Post-trigger (ch)", self.post_ch), ("Retrigger veto (ch)", self.merge_ch),
                       ("", self.roi_on), ("ROI mode", self.roi_mode), ("PH ROI from", self.roi_lo),
                       ("PH ROI to", self.roi_hi), ("ToT ROI from", self.roi_tlo), ("ToT ROI to", self.roi_thi),
                       ("Tri P1 / T1", pair_widget(self.tri_p1, self.tri_t1)),
                       ("Tri P2 / T2", pair_widget(self.tri_p2, self.tri_t2)),
                       ("Tri P3 / T3", pair_widget(self.tri_p3, self.tri_t3))]:
            f.addRow(lbl, w)
        f.addRow(self.multi); f.addRow(self.hist_csv)
        self.thr.valueChanged.connect(self.on_threshold)
        for w in (self.coupling, self.edge, self.roi_mode):
            w.currentIndexChanged.connect(self._store_ch)
        for w in (self.thr, self.pre_ch, self.post_ch, self.merge_ch, self.roi_lo, self.roi_hi, self.roi_tlo,
                  self.roi_thi, self.tri_p1, self.tri_t1, self.tri_p2, self.tri_t2, self.tri_p3, self.tri_t3):
            w.valueChanged.connect(self._store_ch)
        for w in (self.roi_on, self.ch_trig):
            w.toggled.connect(self._store_ch)
        sv.addWidget(g)

        # timing + trigger
        g = QtWidgets.QGroupBox("Timing and trigger")
        f = QtWidgets.QFormLayout(g)
        self.dt = spin(1, 10000, 16, 1, 1, " ns")
        self.pre = spin(0, 1e6, 500, 0, 100, " ns")
        self.post = spin(0, 1e6, 4000, 0, 100, " ns")
        self.trig_ch = QtWidgets.QComboBox(); self.trig_ch.addItems(list(CH_NAMES))
        self.auto = ispin(0, 100000, 0); self.auto.setSuffix(" ms (0 = off)")
        self.batch = ispin(1, 100000, 2000)
        self.batch_ms = ispin(10, 5000, 500); self.batch_ms.setSuffix(" ms")
        for lbl, w in [("Sample interval", self.dt), ("Pre-trigger", self.pre), ("Post-trigger", self.post),
                       ("Trigger channel", self.trig_ch),
                       ("Auto trigger", self.auto), ("Captures / batch", self.batch), ("Max batch wait", self.batch_ms)]:
            f.addRow(lbl, w)
        sv.addWidget(g)

        # analysis
        g = QtWidgets.QGroupBox("Analysis")
        f = QtWidgets.QFormLayout(g)
        self.filter = QtWidgets.QComboBox(); self.filter.addItems(FILTERS)
        self.int_tau = spin(1, 1e5, 50, 0, 10, " ns")
        self.diff_tau = spin(1, 1e5, 200, 0, 10, " ns")
        f.addRow("Filter", self.filter); f.addRow("Integration tau", self.int_tau); f.addRow("Differentiation tau", self.diff_tau)
        sv.addWidget(g)

        # storage
        g = QtWidgets.QGroupBox("Storage (.pdaq, compact binary)")
        f = QtWidgets.QFormLayout(g)
        self.record = QtWidgets.QCheckBox("Record to disk"); self.record.setChecked(True)
        self.outdir = QtWidgets.QLineEdit(str(Path.cwd() / "captures"))
        self.prefix = QtWidgets.QLineEdit("run")
        self.save_mode = QtWidgets.QComboBox(); self.save_mode.addItems(SAVE_MODES)
        self.save_every = ispin(1, 100000, 1); self.save_every.setPrefix("every ")
        self.encoding = QtWidgets.QComboBox(); self.encoding.addItems(ENCODINGS); self.encoding.setCurrentIndex(2)
        self.stamps = QtWidgets.QCheckBox("Store timestamps (event + time deltas)"); self.stamps.setChecked(True)
        self.backup_mb = ispin(10, 10000, 100); self.backup_mb.setSuffix(" MB")
        self.backup_mb.setToolTip("Create a safety copy each time the .pdaq file grows by this much")
        self.notes = QtWidgets.QPlainTextEdit()
        self.notes.setPlaceholderText("Notes for this run (saved to the run .json when it stops)")
        self.notes.setFixedHeight(70)
        f.addRow(self.record); f.addRow("Folder", self.outdir); f.addRow("Prefix", self.prefix)
        f.addRow("Pulse encoding", self.encoding); f.addRow(self.stamps)
        f.addRow("Waveforms", self.save_mode); f.addRow("Decimation", self.save_every)
        f.addRow("Backup file every", self.backup_mb)
        f.addRow("Run notes", self.notes)
        sv.addWidget(g)

        # dead time / saturation monitor
        g = QtWidgets.QGroupBox("Dead time / saturation")
        f = QtWidgets.QFormLayout(g)
        self.bars = {}
        for key, lbl in (("dead", "Dead time"), ("backlog", "Analysis backlog"), ("busy", "Analysis load"),
                         ("writer", "Writer queue"), ("wait", "Acq. blocked")):
            b = QtWidgets.QProgressBar(); b.setRange(0, 100); b.setTextVisible(True); b.setFormat("%p%")
            self.bars[key] = b
            f.addRow(lbl, b)
        self.sat_info = QtWidgets.QLabel("-")
        self.sat_info.setWordWrap(True)
        f.addRow(self.sat_info)
        sv.addWidget(g)

        # simulator
        g = QtWidgets.QGroupBox("Simulator")
        f = QtWidgets.QFormLayout(g)
        self.sim = QtWidgets.QCheckBox("Use simulated pulses (no hardware)")
        self.sim_rate = spin(1, 1e6, 5000, 0, 100, " Hz")
        f.addRow(self.sim); f.addRow("Trigger rate", self.sim_rate)
        sv.addWidget(g)

        self.btn = QtWidgets.QPushButton("Start")
        self.btn.setMinimumHeight(40)
        self.btn.clicked.connect(self.toggle)
        sv.addWidget(self.btn)
        save_btn = QtWidgets.QPushButton("Save settings")
        save_btn.setToolTip("Save current settings to a file (and into the run .json if a run is active)")
        save_btn.clicked.connect(self.save_settings_clicked)
        sv.addWidget(save_btn)
        sv.addStretch(1)

        # right: controls + plots
        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        bar = QtWidgets.QHBoxLayout()
        self.view_ch = QtWidgets.QComboBox(); self.view_ch.addItems(list(CH_NAMES))
        self.rate_mode = QtWidgets.QComboBox(); self.rate_mode.addItems(["Runtime bins", "Rolling live window"])
        self.rate_w = spin(0.05, 3600, 0.25, 2, 0.05, " s")
        self.live_win = spin(1, 3600, 60, 1, 1, " s")
        self.rate_src = QtWidgets.QComboBox(); self.rate_src.addItems(["Triggers", "Valid pulses (view ch)"])
        self.deadtime = QtWidgets.QCheckBox("Live-time (dead-time) corrected")
        self.rate_scale = QtWidgets.QComboBox(); self.rate_scale.addItems(["Linear (Hz)", "kHz", "MHz"])
        self.rate_log = QtWidgets.QCheckBox("Log rate axis")
        self.csv_rate_bin = spin(0.01, 3600, 0.01, 3, 0.01, " s")
        self.csv_rate_bin.setToolTip("CSV export binning; does not change acquisition or .pdaq timing resolution")
        self.show_all = QtWidgets.QCheckBox("All active channels")
        self.show_all.setChecked(False)
        self.show_wf = QtWidgets.QCheckBox("Show waveforms"); self.show_wf.setChecked(True)
        self.overlay = ispin(1, 256, 8)
        self.valid_only = QtWidgets.QCheckBox("Valid pulses only")
        self.logy = QtWidgets.QCheckBox("Log histograms")
        clear = QtWidgets.QPushButton("Clear")
        self.ph_group = QtWidgets.QComboBox(); self.ph_group.addItems(GROUPS); self.ph_group.setCurrentIndex(2)
        self.tot_group = QtWidgets.QComboBox(); self.tot_group.addItems(GROUPS)
        bar2 = QtWidgets.QHBoxLayout()
        for lbl, w in [("PH bin group", self.ph_group), ("ToT bin group", self.tot_group)]:
            bar2.addWidget(QtWidgets.QLabel(lbl)); bar2.addWidget(w)
        bar2.addStretch(1)
        for lbl, w in [("View ch", self.view_ch), ("Rate mode", self.rate_mode), ("Rate bin", self.rate_w),
                       ("Live win", self.live_win), ("Rate of", self.rate_src)]:
            bar.addWidget(QtWidgets.QLabel(lbl)); bar.addWidget(w)
        bar.addWidget(QtWidgets.QLabel("Rate scale")); bar.addWidget(self.rate_scale)
        bar.addWidget(self.rate_log); bar.addWidget(self.deadtime); bar.addWidget(self.show_wf)
        bar.addWidget(QtWidgets.QLabel("CSV rate bin")); bar.addWidget(self.csv_rate_bin)
        bar.addWidget(self.show_all)
        bar.addWidget(QtWidgets.QLabel("Overlay")); bar.addWidget(self.overlay)
        bar.addWidget(self.valid_only); bar.addWidget(self.logy); bar.addWidget(clear); bar.addStretch(1)
        rv.addLayout(bar)
        rv.addLayout(bar2)
        self.roll_w = spin(0.5, 3600, 10.0, 1, 1.0, " s")
        self.merge = spin(0, 2000, 100, 0, 10, " ns")
        self.big_rate = QtWidgets.QLabel("-"); self.big_roi_rate = QtWidgets.QLabel("-")
        self.big_rate.setStyleSheet("font-size: 20px; font-weight: bold; color: #1f77b4;")
        self.big_roi_rate.setStyleSheet("font-size: 20px; font-weight: bold; color: #d62728;")
        auto_btn = QtWidgets.QPushButton("Auto-scale all")
        auto_btn.clicked.connect(self.autoscale_all)
        bar3 = QtWidgets.QHBoxLayout()
        bar3.addWidget(QtWidgets.QLabel("Rolling window")); bar3.addWidget(self.roll_w)
        bar3.addWidget(QtWidgets.QLabel("Rate:")); bar3.addWidget(self.big_rate)
        bar3.addSpacing(20)
        bar3.addWidget(QtWidgets.QLabel("ROI rate:")); bar3.addWidget(self.big_roi_rate)
        bar3.addSpacing(20)
        bar3.addWidget(QtWidgets.QLabel("Re-trigger veto gap")); bar3.addWidget(self.merge)
        bar3.addWidget(auto_btn); bar3.addStretch(1)
        rv.addLayout(bar3)
        time_bar = QtWidgets.QHBoxLayout()
        self.real_time_label = QtWidgets.QLabel("Real time: --")
        self.elapsed_time_label = QtWidgets.QLabel("Elapsed: 0.00 s")
        self.real_time_label.setStyleSheet("font-weight: bold;")
        self.elapsed_time_label.setStyleSheet("font-weight: bold;")
        time_bar.addWidget(self.real_time_label); time_bar.addWidget(self.elapsed_time_label)
        time_bar.addStretch(1)
        rv.addLayout(time_bar)
        self.all_table = QtWidgets.QTableWidget(4, 6)
        self.all_table.setHorizontalHeaderLabels(["Channel", "Enabled", "Total", "ROI", "Pulses", "Live %"])
        self.all_table.verticalHeader().setVisible(False)
        self.all_table.horizontalHeader().setStretchLastSection(True)
        self.all_table.setMaximumHeight(180)
        self.all_table.setVisible(False)
        rv.addWidget(self.all_table)
        clear.clicked.connect(self.clear_all)
        self.roi_on.toggled.connect(self.on_roi_changed)
        self.roi_mode.currentIndexChanged.connect(self.on_roi_changed)
        self.roi_lo.valueChanged.connect(self.on_roi_changed)
        self.roi_hi.valueChanged.connect(self.on_roi_changed)
        self.roi_tlo.valueChanged.connect(self.on_roi_changed)
        self.roi_thi.valueChanged.connect(self.on_roi_changed)
        for w in (self.tri_p1, self.tri_t1, self.tri_p2, self.tri_t2, self.tri_p3, self.tri_t3):
            w.valueChanged.connect(self.on_roi_changed)
        self.valid_only.toggled.connect(lambda v: self.engine.set_waveform_valid_only(v))
        self.rate_mode.currentIndexChanged.connect(self.on_rate_bin)
        self.rate_w.valueChanged.connect(self.on_rate_bin)
        self.live_win.valueChanged.connect(self.on_rate_bin)
        self.show_wf.toggled.connect(self.layout_plots)
        self.view_ch.currentIndexChanged.connect(self._on_view_ch)
        self.sel_ch.currentIndexChanged.connect(self.view_ch.setCurrentIndex)
        self.view_ch.currentIndexChanged.connect(self.sel_ch.setCurrentIndex)
        self.rate_src.currentIndexChanged.connect(self.on_rate_bin)
        self.deadtime.toggled.connect(self.on_rate_bin)
        self.roll_w.valueChanged.connect(self.on_rate_bin)
        self.rate_scale.currentIndexChanged.connect(self.on_rate_bin)
        self.rate_log.toggled.connect(self.on_rate_bin)
        self.show_all.toggled.connect(self.all_table.setVisible)

        self.gl = pg.GraphicsLayoutWidget()
        rv.addWidget(self.gl, 1)
        self.p_rate = self.gl.addPlot(row=0, col=0, title="Rate")
        self.p_rate.setLabel("bottom", "Runtime", "s"); self.p_rate.setLabel("left", "Rate", "Hz")
        self.p_rate.showGrid(x=True, y=True, alpha=0.3)
        self.rate_curve = self.p_rate.plot(pen=pg.mkPen("#1f77b4", width=1.5), symbol="o", symbolSize=5,
                                           symbolBrush="#1f77b4")
        self.rate_err = ErrBars("#1f77b4")
        self.p_rate.addItem(self.rate_err)
        self.roi_curve = self.p_rate.plot(pen=pg.mkPen("#d62728", width=1.5), symbol="s", symbolSize=5,
                                          symbolBrush="#d62728")
        self.roi_err = ErrBars("#d62728")
        self.p_rate.addItem(self.roi_err)
        self.roi_label = pg.TextItem("", color="#d62728", anchor=(1, 0))
        self.p_rate.addItem(self.roi_label, ignoreBounds=True)
        # area over threshold (from PH and ToT)
        self.p_area = self.gl.addPlot(row=1, col=0, title="Area over threshold = 0.5 x ToT x (PH - thr)")
        self.p_area.setLabel("bottom", "Area", "mV ns"); self.p_area.setLabel("left", "Counts")
        self.area_curve = self.p_area.plot(stepMode="center", fillLevel=0, brush=(60, 150, 70, 160), pen="k")

        # PH vs ToT heatmap with PH (top) and ToT (right) marginals
        self.p_ph = self.gl.addPlot(row=0, col=1, title="Pulse height")
        self.p_ph.setLabel("left", "Counts")
        self.p_hm = self.gl.addPlot(row=1, col=1)
        self.p_hm.setLabel("bottom", "Pulse height", "mV"); self.p_hm.setLabel("left", "ToT", "ns")
        self.p_tot = self.gl.addPlot(row=1, col=2)
        self.p_tot.setLabel("bottom", "Counts")
        self.p_ph.setXLink(self.p_hm)
        self.p_tot.setYLink(self.p_hm)
        self.hm_img = pg.ImageItem()
        self.p_hm.addItem(self.hm_img)
        self.ph_curve = self.p_ph.plot(stepMode="center", fillLevel=0, brush=(43, 92, 143, 160), pen="k")
        self.ph_roi_curve = self.p_ph.plot(stepMode="center", pen=pg.mkPen("#d62728", width=1.5))
        self.tot_curve = self.p_tot.plot(pen=pg.mkPen((200, 90, 40), width=1.5))
        self.tot_roi_curve = self.p_tot.plot(pen=pg.mkPen("#d62728", width=1.5))
        thr_pen = pg.mkPen("r", width=2, style=QtCore.Qt.DashLine)
        self.ph_thr = pg.InfiniteLine(angle=90, pen=thr_pen, label="thr", labelOpts={"position": 0.9, "color": "r"})
        self.hm_thr = pg.InfiniteLine(angle=90, pen=thr_pen)
        self.p_ph.addItem(self.ph_thr, ignoreBounds=True)
        self.roi_region = pg.LinearRegionItem([100, 300], brush=(214, 39, 40, 40), pen=pg.mkPen("#d62728"))
        self.p_ph.addItem(self.roi_region, ignoreBounds=True)
        self.roi_region.sigRegionChangeFinished.connect(self.on_region_dragged)
        self.p_hm.addItem(self.hm_thr, ignoreBounds=True)
        self.roi_tri = pg.PlotCurveItem(pen=pg.mkPen("#d62728", width=2))
        self.p_hm.addItem(self.roi_tri)
        self.hm_lut = self._iris_lut()
        for p in (self.p_rate, self.p_area, self.p_ph, self.p_hm, self.p_tot):
            p.showGrid(x=True, y=True, alpha=0.5)
        for p in (self.p_hm, self.p_tot):
            p.getAxis("bottom").setHeight(46)
        for p in (self.p_ph, self.p_hm, self.p_rate, self.p_area):
            p.getAxis("left").setWidth(62)
        self.p_tot.getAxis("left").setStyle(showValues=False)
        self.p_tot.getAxis("left").setWidth(10)
        self.p_tot.getAxis("right").setWidth(0)
        self.p_ph.getAxis("bottom").setStyle(showValues=False)
        self.p_ph.getAxis("bottom").setHeight(10)
        self.p_hm.getAxis("top").setHeight(0); self.p_tot.getAxis("top").setHeight(0)
        self.p_tot.setLabel("top", "")
        self.gl.ci.layout.setColumnStretchFactor(0, 3)
        self.gl.ci.layout.setColumnStretchFactor(1, 4)
        self.gl.ci.layout.setColumnStretchFactor(2, 2)

        self.p_wf = self.gl.addPlot(row=2, col=0, colspan=3, title="Waveforms")
        self.p_wf.setLabel("bottom", "Time relative to trigger", "ns"); self.p_wf.setLabel("left", "Voltage", "mV")
        self.p_wf.showGrid(x=True, y=True, alpha=0.5)
        self.wf_overlay = self.p_wf.plot(pen=pg.mkPen(color=(80, 80, 200, 70), width=1), connect="finite")
        self.wf_latest = self.p_wf.plot(pen=pg.mkPen("k", width=1.5))
        self.thr_line = pg.InfiniteLine(angle=0, movable=True, pen=pg.mkPen("r", width=2, style=QtCore.Qt.DashLine),
                                        label="threshold {value:.1f} mV", labelOpts={"position": 0.95, "color": "r"})
        self.trig_line = pg.InfiniteLine(pos=0, angle=90, pen=pg.mkPen("g", width=2, style=QtCore.Qt.DashLine),
                                         label="trigger", labelOpts={"position": 0.95, "color": "g"})
        self.p_wf.addItem(self.thr_line); self.p_wf.addItem(self.trig_line)
        self.thr_line.sigPositionChangeFinished.connect(self.on_line_dragged)
        self.markers = pg.ScatterPlotItem(size=10, pen="k")
        self.p_wf.addItem(self.markers)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        self.status = QtWidgets.QLabel("Idle")
        self.statusBar().addWidget(self.status)
        menu = self.menuBar().addMenu("&Settings")
        for text, fn in (("Save settings as...", self.save_settings_as), ("Load settings...", self.load_settings_from),
                         ("Save as startup default", self.save_default_settings)):
            menu.addAction(text).triggered.connect(lambda _=False, f=fn: f())
        for w in self.ch_rng:
            w.currentIndexChanged.connect(self.update_scope_range)
        self.view_ch.currentIndexChanged.connect(self.update_scope_range)
        for cb in self.ch_en:
            cb.toggled.connect(self._on_channel_enabled)
        self.layout_plots()
        self.update_scope_range()
        self.p_rate.vb.sigRangeChangedManually.connect(lambda *_: setattr(self, "_rate_manual", True))

    @staticmethod
    def _iris_lut():
        """cblind 'iris' colour-blind-safe map (registered in matplotlib as 'cb.iris'); viridis-like fallback."""
        try:
            import cblind  # noqa: F401
            import matplotlib
            cm = matplotlib.colormaps["cb.iris"]
            return (cm(np.linspace(0, 1, 256))[:, :3] * 255).astype(np.uint8)
        except Exception:
            return pg.ColorMap([0, .25, .5, .75, 1], [(68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98),
                                                      (253, 231, 37)]).getLookupTable(0, 1, 256)

    def update_spectra(self, ch):
        log = self.logy.isChecked()
        h2, phmax, tmax, phoff = self.engine.histogram2d(ch)
        nph, nt = h2.shape
        g1, g2 = int(self.ph_group.currentText()), int(self.tot_group.currentText())
        g1 = math.gcd(g1, nph) if nph else 1
        g2 = math.gcd(g2, nt) if nt else 1
        c = self.chs[ch]
        if g1 > 1 or g2 > 1:
            h2 = h2.reshape(nph // g1, g1, nt // g2, g2).sum(axis=(1, 3), dtype=np.uint64)
            nph, nt = h2.shape
        thr = abs(c["thr"])
        self.ph_thr.setValue(thr); self.hm_thr.setValue(thr)
        for p in (self.p_ph, self.p_area):
            p.setLogMode(y=log)
        self.p_tot.setLogMode(x=log)
        php, tp = h2.sum(1), h2.sum(0)
        if not php.any():
            self.hm_img.clear()
            self.ph_curve.setData([0, 1], [0])
            self.ph_roi_curve.setData([0, 1], [0])
            self.area_curve.setData([0, 1], [0])
            self.tot_curve.setData([0, 0], [0, 1])
            self.tot_roi_curve.setData([0, 0], [0, 1])
            return
        dph, dt = phmax / nph, tmax / nt
        i = np.flatnonzero(php); j = np.flatnonzero(tp)
        i0, i1 = max(i[0] - 2, 0), min(i[-1] + 3, nph)
        j0, j1 = max(j[0] - 2, 0), min(j[-1] + 3, nt)
        sub = h2[i0:i1, j0:j1]

        mx = float(sub.max())
        v = np.log10(np.maximum(sub, 1)) / max(np.log10(mx), 1e-9) if log else sub / mx
        idx = 1 + np.clip(v * 254, 0, 254).astype(np.uint8)
        rgba = np.zeros(sub.shape + (4,), np.uint8)
        nz = sub > 0
        rgba[nz, :3] = self.hm_lut[idx[nz]]
        rgba[nz, 3] = 255
        self.hm_img.setImage(rgba, autoLevels=False)
        self.hm_img.setRect(QtCore.QRectF(i0 * dph + phoff, j0 * dt, (i1 - i0) * dph, (j1 - j0) * dt))

        floor = 0.5 if log else 0
        xe = (i0 + np.arange(i1 - i0 + 1)) * dph + phoff
        self.ph_curve.setData(xe, np.maximum(sub.sum(1), floor).astype(float))
        ye = (j0 + np.arange(j1 - j0 + 1)) * dt
        self.tot_curve.setData(np.repeat(np.maximum(sub.sum(0), floor).astype(float), 2), np.repeat(ye, 2)[1:-1])

        phc = (i0 + np.arange(i1 - i0) + 0.5) * dph + phoff
        tc = (j0 + np.arange(j1 - j0) + 0.5) * dt
        mask = np.ones_like(sub, bool)
        if c["roi_on"]:
            mode = int(c["roi_mode"])
            if mode == 0:
                lo, hi = sorted((c["lo"], c["hi"]))
                mask = (phc[:, None] >= lo) & (phc[:, None] < hi)
            elif mode == 1:
                lo, hi = sorted((c["tlo"], c["thi"]))
                mask = (tc[None, :] >= lo) & (tc[None, :] < hi)
            else:
                tri = np.asarray(c["tri"], float).reshape(3, 2)
                x = phc[:, None].repeat(tc.size, axis=1)
                y = tc[None, :].repeat(phc.size, axis=0)
                p0, p1, p2 = tri
                den = (p1[1] - p2[1]) * (p0[0] - p2[0]) + (p2[0] - p1[0]) * (p0[1] - p2[1])
                if abs(den) > 1e-9:
                    a = ((p1[1] - p2[1]) * (x - p2[0]) + (p2[0] - p1[0]) * (y - p2[1])) / den
                    b = ((p2[1] - p0[1]) * (x - p2[0]) + (p0[0] - p2[0]) * (y - p2[1])) / den
                    c3 = 1.0 - a - b
                    mask = (a >= 0) & (b >= 0) & (c3 >= 0)
        roi_sub = np.where(mask, sub, 0)
        self.ph_roi_curve.setData(xe, np.maximum(roi_sub.sum(1), floor).astype(float))
        self.tot_roi_curve.setData(np.repeat(np.maximum(roi_sub.sum(0), floor).astype(float), 2), np.repeat(ye, 2)[1:-1])

        area = 0.5 * tc[None, :] * np.maximum(phc - thr, 0)[:, None]
        w = sub[nz]
        a = area[nz]
        if a.max() > a.min():
            cnt, edges = np.histogram(a, bins=200, weights=w)
        else:
            cnt, edges = np.histogram(a, bins=3, range=(a.min() - 1, a.max() + 1), weights=w)
        self.area_curve.setData(edges, np.maximum(cnt, floor).astype(float))

    def _store_ch(self, *_):
        self.chs[self._cur].update(
            coupling=self.coupling.currentIndex(),
            edge=self.edge.currentIndex(),
            trig=self.ch_trig.isChecked(),
            thr=self.thr.value(),
            pre=self.pre_ch.value(),
            post=self.post_ch.value(),
            merge=self.merge_ch.value(),
            roi_on=self.roi_on.isChecked(),
            roi_mode=self.roi_mode.currentIndex(),
            lo=self.roi_lo.value(),
            hi=self.roi_hi.value(),
            tlo=self.roi_tlo.value(),
            thi=self.roi_thi.value(),
            tri=[self.tri_p1.value(), self.tri_t1.value(), self.tri_p2.value(), self.tri_t2.value(), self.tri_p3.value(), self.tri_t3.value()],
        )

    def _load_ch(self, i):
        c = self.chs[i]
        pairs = (
            (self.coupling, c["coupling"]), (self.edge, c["edge"]), (self.ch_trig, c["trig"]), (self.thr, c["thr"]),
            (self.pre_ch, c["pre"]), (self.post_ch, c["post"]), (self.merge_ch, c["merge"]),
            (self.roi_on, c["roi_on"]), (self.roi_mode, c["roi_mode"]), (self.roi_lo, c["lo"]), (self.roi_hi, c["hi"]),
            (self.roi_tlo, c["tlo"]), (self.roi_thi, c["thi"]),
            (self.tri_p1, c["tri"][0]), (self.tri_t1, c["tri"][1]), (self.tri_p2, c["tri"][2]),
            (self.tri_t2, c["tri"][3]), (self.tri_p3, c["tri"][4]), (self.tri_t3, c["tri"][5]),
        )
        for w, v in pairs:
            w.blockSignals(True)
            if isinstance(w, QtWidgets.QCheckBox):
                w.setChecked(bool(v))
            elif isinstance(w, QtWidgets.QComboBox):
                w.setCurrentIndex(int(v))
            else:
                w.setValue(float(v))
            w.blockSignals(False)
        self.thr_line.setValue(c["thr"] if c["edge"] == 0 else -c["thr"])
        self.roi_region.blockSignals(True)
        self.roi_region.setRegion(tuple(sorted((c["lo"], c["hi"]))))
        self.roi_region.blockSignals(False)
        self._apply_roi_widgets(c)

    def _on_view_ch(self, i):
        self._cur = i
        self._load_ch(i)
        self.update_scope_range()
        self._spec_sig = None
        self.last_gen = -1
        self._rate_dirty = True

    def _on_channel_enabled(self, *_):
        enabled = [cb.isChecked() for cb in self.ch_en]
        cur = self.view_ch.currentIndex()
        if not enabled[cur]:
            first = next((i for i, on in enumerate(enabled) if on), None)
            if first is not None:
                self.view_ch.setCurrentIndex(first)
        self._rate_dirty = True

    def _push_roi(self, ch):
        c = self.chs[ch]
        if not c["roi_on"]:
            self.engine.set_roi_ex(ch, 0, 0.0, 0.0, 0.0, 0.0, [])
            return
        lo, hi = sorted((c["lo"], c["hi"]))
        tlo, thi = sorted((c["tlo"], c["thi"]))
        self.engine.set_roi_ex(ch, int(c["roi_mode"]) + 1, float(lo), float(hi), float(tlo), float(thi), [float(x) for x in c["tri"]])

    def on_roi_changed(self, *_):
        self._store_ch()
        c = self.chs[self._cur]
        lo, hi = sorted((self.roi_lo.value(), self.roi_hi.value()))
        self.roi_region.blockSignals(True)
        self.roi_region.setRegion((lo, hi))
        self.roi_region.blockSignals(False)
        self._apply_roi_widgets(c)
        self._push_roi(self._cur)
        self._roi_t0[self._cur] = self.binner.span_s
        self._spec_sig = None
        self._rate_dirty = True

    def on_region_dragged(self):
        lo, hi = self.roi_region.getRegion()
        for w, v in ((self.roi_lo, lo), (self.roi_hi, hi)):
            w.blockSignals(True); w.setValue(v); w.blockSignals(False)
        self.roi_mode.blockSignals(True); self.roi_mode.setCurrentIndex(0); self.roi_mode.blockSignals(False)
        self.on_roi_changed()

    def _apply_roi_widgets(self, c):
        mode = int(c["roi_mode"])
        on = bool(c["roi_on"])
        for w in (self.roi_lo, self.roi_hi):
            w.setEnabled(on and mode == 0)
        for w in (self.roi_tlo, self.roi_thi):
            w.setEnabled(on and mode == 1)
        for w in (self.tri_p1, self.tri_t1, self.tri_p2, self.tri_t2, self.tri_p3, self.tri_t3):
            w.setEnabled(on and mode == 2)
        self.roi_region.setVisible(on and mode == 0)
        tri = np.asarray(c["tri"], float).reshape(3, 2)
        if on and mode == 2:
            xs = np.append(tri[:, 0], tri[0, 0]); ys = np.append(tri[:, 1], tri[0, 1])
            self.roi_tri.setData(xs, ys)
        else:
            self.roi_tri.setData([], [])

    def layout_plots(self):
        self.p_wf.setVisible(self.show_wf.isChecked())
        lay = self.gl.ci.layout
        lay.setRowStretchFactor(0, 2)
        lay.setRowStretchFactor(1, 5)
        lay.setRowStretchFactor(2, 4 if self.show_wf.isChecked() else 0)

    def update_scope_range(self):
        r = RANGES_MV[self.ch_rng[self.view_ch.currentIndex()].currentIndex()]
        self.p_wf.setYRange(-r, r, padding=0)

    # --------------------------------------------------------------- settings
    def _register(self):
        reg = {}
        for i, n in enumerate(CH_NAMES):
            reg[f"ch{n}_enabled"] = self.ch_en[i]
            reg[f"ch{n}_range"] = self.ch_rng[i]
        reg.update(resolution=self.resolution, sample_interval_ns=self.dt,
                   pre_ns=self.pre, post_ns=self.post, trigger_channel=self.trig_ch,
                   multi_trigger=self.multi, histogram_csv=self.hist_csv, auto_trigger_ms=self.auto, batch=self.batch, batch_ms=self.batch_ms,
                   filter=self.filter, int_tau_ns=self.int_tau, diff_tau_ns=self.diff_tau, record=self.record,
                   folder=self.outdir, prefix=self.prefix, waveform_mode=self.save_mode,
                   waveform_decimation=self.save_every, simulate=self.sim, sim_rate_hz=self.sim_rate,
                   view_channel=self.view_ch, rate_bin_s=self.rate_w, rate_of=self.rate_src,
                   rate_mode=self.rate_mode, live_window_s=self.live_win,
                   deadtime_corrected=self.deadtime, show_waveforms=self.show_wf, overlay=self.overlay,
                   valid_only=self.valid_only, log_scale=self.logy, encoding=self.encoding,
                   store_timestamps=self.stamps, ph_bin_group=self.ph_group, tot_bin_group=self.tot_group,
                   rolling_window_s=self.roll_w, retrigger_veto_ns=self.merge, backup_mb=self.backup_mb,
                   csv_rate_bin_s=self.csv_rate_bin, rate_scale=self.rate_scale, rate_log=self.rate_log,
                   show_all_channels=self.show_all)
        self.reg = reg

    def get_settings(self):
        out = {}
        for k, w in self.reg.items():
            if isinstance(w, QtWidgets.QCheckBox):
                out[k] = w.isChecked()
            elif isinstance(w, QtWidgets.QComboBox):
                out[k] = w.currentIndex()
            elif isinstance(w, QtWidgets.QLineEdit):
                out[k] = w.text()
            else:
                out[k] = w.value()
        for i, n in enumerate(CH_NAMES):
            c = self.chs[i]
            out.update({
                f"ch{n}_coupling": c["coupling"], f"ch{n}_edge": c["edge"], f"ch{n}_trigger": c["trig"],
                f"ch{n}_threshold_mv": c["thr"], f"ch{n}_pre_ns": c["pre"], f"ch{n}_post_ns": c["post"],
                f"ch{n}_merge_ns": c["merge"], f"ch{n}_roi_enabled": c["roi_on"], f"ch{n}_roi_mode": c["roi_mode"],
                f"ch{n}_roi_lo_mv": c["lo"], f"ch{n}_roi_hi_mv": c["hi"], f"ch{n}_roi_tlo_ns": c["tlo"],
                f"ch{n}_roi_thi_ns": c["thi"], f"ch{n}_roi_tri": c["tri"],
            })
        return out

    CH_KEYS = {"coupling": "coupling", "edge": "edge", "trigger": "trig", "threshold_mv": "thr", "pre_ns": "pre",
               "post_ns": "post", "merge_ns": "merge", "roi_enabled": "roi_on", "roi_mode": "roi_mode",
               "roi_lo_mv": "lo", "roi_hi_mv": "hi", "roi_tlo_ns": "tlo", "roi_thi_ns": "thi", "roi_tri": "tri"}

    def apply_settings(self, d):
        if not isinstance(d, dict):
            raise ValueError("Settings file must contain a JSON object")
        def_bool = lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
        for k, f in self.CH_KEYS.items():
            if k in d:
                for c in self.chs:
                    if f == "tri":
                        tri = [float(x) for x in d[k]]
                        if len(tri) == 6:
                            c[f] = tri
                    else:
                        c[f] = def_bool(d[k]) if isinstance(c[f], bool) else type(c[f])(d[k])
        for i, n in enumerate(CH_NAMES):
            for k, f in self.CH_KEYS.items():
                if f"ch{n}_{k}" in d:
                    try:
                        if f == "tri":
                            tri = [float(x) for x in d[f"ch{n}_{k}"]]
                            if len(tri) == 6:
                                self.chs[i][f] = tri
                        else:
                            self.chs[i][f] = def_bool(d[f"ch{n}_{k}"]) if isinstance(self.chs[i][f], bool) else type(self.chs[i][f])(d[f"ch{n}_{k}"])
                    except (TypeError, ValueError):
                        pass
        for k, v in d.items():
            w = self.reg.get(k)
            if w is None:
                continue
            try:
                if isinstance(w, QtWidgets.QCheckBox):
                    w.setChecked(def_bool(v))
                elif isinstance(w, QtWidgets.QComboBox):
                    if isinstance(v, str):
                        ix = w.findText(v)
                        if ix >= 0:
                            w.setCurrentIndex(ix)
                        else:
                            raise ValueError(f"Unknown option {v!r} for {k}")
                    else:
                        ix = int(v)
                        if 0 <= ix < w.count():
                            w.setCurrentIndex(ix)
                        else:
                            raise ValueError(f"Option index {ix} out of range for {k}")
                elif isinstance(w, QtWidgets.QLineEdit):
                    w.setText(str(v))
                else:
                    w.setValue(v)
            except (TypeError, ValueError) as ex:
                raise ValueError(f"Invalid saved setting '{k}': {ex}") from ex
        self._load_ch(self._cur)
        self.update_scope_range()
        for i in range(4):
            self.engine.set_threshold(i, self.chs[i]["thr"])
            self._push_roi(i)
        self._rate_dirty = True

    def save_settings_as(self):
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save settings", str(Path.cwd() / "settings.json"),
                                                     "JSON (*.json)")
        if p:
            path = Path(p)
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(json.dumps(self.get_settings(), indent=2), encoding="utf-8")
            temp.replace(path)
            self.statusBar().showMessage(f"Settings saved to {p}", 4000)

    def load_settings_from(self):
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load settings", str(Path.cwd()), "JSON (*.json)")
        if p:
            try:
                d = json.loads(Path(p).read_text(encoding="utf-8-sig"))
                self.apply_settings(d)
                self.statusBar().showMessage(f"Settings loaded from {p}", 4000)
            except (OSError, json.JSONDecodeError, ValueError) as ex:
                QtWidgets.QMessageBox.critical(self, "Could not load settings",
                                               f"{p}\n\n{ex}")

    def save_default_settings(self):
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".tmp")
        temp.write_text(json.dumps(self.get_settings(), indent=2), encoding="utf-8")
        temp.replace(SETTINGS_FILE)
        self.statusBar().showMessage(f"Settings saved to {SETTINGS_FILE}", 4000)

    def load_default_settings(self):
        if SETTINGS_FILE.exists():
            try:
                self.apply_settings(json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig")))
            except (OSError, ValueError):
                self.statusBar().showMessage("Startup settings ignored: file is invalid or from an incompatible version", 5000)

    # ---------------------------------------------------------------- control
    @staticmethod
    def _set_process_priority():
        if os.name != "nt":
            return
        try:
            import ctypes
            ABOVE_NORMAL_PRIORITY_CLASS = 0x8000
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),
                                                     ABOVE_NORMAL_PRIORITY_CLASS)
        except Exception:
            pass

    def validate_config(self):
        warnings = []
        enabled = [cb.isChecked() for cb in self.ch_en]
        if not any(enabled):
            warnings.append("No channel is enabled.")
        trig_ch = self.trig_ch.currentIndex()
        if not enabled[trig_ch] and not self.multi.isChecked():
            warnings.append("The hardware trigger channel is disabled. Acquisition will fall back to channel A.")
        if self.multi.isChecked() and not any(enabled):
            warnings.append("Multi-channel trigger has no enabled channel.")
        if self.dt.value() < 4:
            warnings.append("Sample interval is unusually small (below 4 ns).")
        if self.pre.value() + self.post.value() > 1e6:
            warnings.append("Pre-trigger plus post-trigger exceeds 1 ms.")
        if self.batch.value() < 10:
            warnings.append("Capture batch size is very small; CPU usage may be high.")
        if self.batch_ms.value() < 20:
            warnings.append("Maximum batch wait is very short; partial batches may increase load.")
        for i, ch in enumerate(enabled):
            c = self.chs[i]
            if ch:
                rng = RANGES_MV[self.ch_rng[i].currentIndex()]
                if abs(c["thr"]) > rng:
                    warnings.append(f"Channel {CH_NAMES[i]} threshold exceeds its {rng:g} mV range.")
                if c["roi_on"] and c["lo"] > rng:
                    warnings.append(f"Channel {CH_NAMES[i]} PH ROI is outside its voltage range.")
        folder = self.outdir.text().strip()
        prefix = self.prefix.text().strip()
        if not folder:
            warnings.append("The output folder is empty.")
        if not prefix:
            warnings.append("The run prefix is empty.")
        elif any(ch in prefix for ch in '<>:"/\\|?*'):
            warnings.append("The run prefix contains characters that may be invalid in Windows filenames.")
        if self.record.isChecked():
            try:
                Path(folder).mkdir(parents=True, exist_ok=True)
            except OSError as ex:
                warnings.append(f"Output folder cannot be created: {ex}")
        return warnings

    def config(self):
        c = daqcore.Config()
        c.ch_enabled = [cb.isChecked() for cb in self.ch_en]
        c.ch_range = [r.currentIndex() for r in self.ch_rng]
        self._store_ch()
        c.ch_coupling = [1 if x["coupling"] == 0 else 0 for x in self.chs]
        c.ch_trig = [bool(x["trig"]) for x in self.chs]
        c.ch_thr_mv = [float(x["thr"]) for x in self.chs]
        c.ch_rising = [x["edge"] == 0 for x in self.chs]
        c.ch_pre_ns = [float(x["pre"]) for x in self.chs]
        c.ch_post_ns = [float(x["post"]) for x in self.chs]
        c.ch_merge_ns = [float(x["merge"]) for x in self.chs]
        c.roi_lo_mv = [float(min(x["lo"], x["hi"])) if x["roi_on"] else 0.0 for x in self.chs]
        c.roi_hi_mv = [float(max(x["lo"], x["hi"])) if x["roi_on"] else 0.0 for x in self.chs]
        c.roi_mode = [int(x["roi_mode"]) + 1 if x["roi_on"] else 0 for x in self.chs]
        c.roi_t_lo_ns = [float(min(x["tlo"], x["thi"])) if x["roi_on"] else 0.0 for x in self.chs]
        c.roi_t_hi_ns = [float(max(x["tlo"], x["thi"])) if x["roi_on"] else 0.0 for x in self.chs]
        c.roi_poly = [[float(v) for v in x["tri"]] if x["roi_on"] else [] for x in self.chs]
        c.multi_trigger = self.multi.isChecked()
        c.resolution = self.resolution.currentIndex()
        c.target_dt_ns = self.dt.value()
        c.pre_ns, c.post_ns = self.pre.value(), self.post.value()
        enabled = [cb.isChecked() for cb in self.ch_en]
        requested_trigger = self.trig_ch.currentIndex()
        c.trigger_channel = requested_trigger if enabled[requested_trigger] else next(
            (i for i, on in enumerate(enabled) if on), 0)
        c.auto_trigger_ms = self.auto.value()
        c.batch = self.batch.value()
        c.max_batch_ms = self.batch_ms.value()
        c.filter = self.filter.currentIndex()
        c.int_tau_ns, c.diff_tau_ns = self.int_tau.value(), self.diff_tau.value()
        c.save_waveforms = self.save_mode.currentIndex()
        c.save_waveform_every = self.save_every.value()
        c.encoding = self.encoding.currentIndex()
        c.store_timestamps = self.stamps.isChecked()
        c.waveform_ring = 256
        c.merge_ns = self.merge.value()
        c.simulate = self.sim.isChecked()
        c.sim_rate_hz = self.sim_rate.value()
        stamp = self._start_dt.strftime("%Y%m%d_%H%M%S")
        d = Path(self.outdir.text()) / f"{self.prefix.text()}_{stamp}"
        d.mkdir(parents=True, exist_ok=True)
        self._run_dir = d
        self._json_path = d / f"{self.prefix.text()}_{stamp}.json"
        if self.record.isChecked():
            c.output_path = str(d / f"{self.prefix.text()}_{stamp}.pdaq")
            self._backup_data_path = Path(c.output_path)
        else:
            self._backup_data_path = None
        meta = {k: (v if not isinstance(v, Path) else str(v)) for k, v in dict(
            coupling=["DC" if x["coupling"] == 0 else "AC" for x in self.chs],
            thresholds_mv=[x["thr"] for x in self.chs], edges=["rising" if x["edge"] == 0 else "falling" for x in self.chs],
            trigger_ch=[x["trig"] for x in self.chs], pre_ch_ns=[x["pre"] for x in self.chs], post_ch_ns=[x["post"] for x in self.chs],
            merge_ch_ns=[x["merge"] for x in self.chs], roi_mode=[["PH", "ToT", "Triangle"][x["roi_mode"]] if x["roi_on"] else None for x in self.chs],
            roi_mv=[[x["lo"], x["hi"]] if x["roi_on"] else None for x in self.chs], roi_tot_ns=[[x["tlo"], x["thi"]] if x["roi_on"] else None for x in self.chs],
            roi_tri=[x["tri"] if x["roi_on"] else None for x in self.chs],
            multi_trigger=c.multi_trigger, resolution=self.resolution.currentText(),
            ranges=[r.currentText() for r in self.ch_rng], filter=self.filter.currentText(),
            int_tau_ns=c.int_tau_ns, diff_tau_ns=c.diff_tau_ns, auto_trigger_ms=c.auto_trigger_ms,
            batch=c.batch, started=stamp, settings=self.get_settings()).items()}
        c.meta_json = json.dumps(meta)
        return c

    def toggle(self):
        if self.engine.stats()["running"]:
            self.finish_run()
            return
        self.engine.stop()
        warnings = self.validate_config()
        if warnings:
            if QtWidgets.QMessageBox.warning(
                    self, "Check acquisition settings",
                    "\n".join(f"- {w}" for w in warnings)) == QtWidgets.QMessageBox.Cancel:
                return
        self._start_dt = datetime.now().astimezone()
        self._start_perf = time.perf_counter()
        cfg = self.config()
        if not any(cfg.ch_enabled):
            QtWidgets.QMessageBox.warning(self, "Config", "Enable at least one channel.")
            return
        self._backup_last_mb = 0.0
        self._backup_files = []
        err = self.engine.start(cfg)
        if err:
            QtWidgets.QMessageBox.critical(self, "Start failed", err)
            return
        acq_dt = datetime.now().astimezone()
        first_enabled = next((i for i, on in enumerate(cfg.ch_enabled) if on), 0)
        self.view_ch.setCurrentIndex(first_enabled)
        self.clear_all()
        self._rate_manual = False
        self.binner = RateBinner(self.engine, self.engine.stats().get("rearm_s", 0.0))
        self._roi_t0 = [0.0] * 4
        self._reset_rate_plots()
        self.set_running(True)
        self.run_info = {
            "run_name": self._json_path.stem,
            "data_file": cfg.output_path or None,
            "start_time": self._start_dt.isoformat(timespec="milliseconds"),
            "start_unix": self._start_dt.timestamp(),
            "acquisition_start_time": acq_dt.isoformat(timespec="milliseconds"),
            "end_time": None, "runtime_s": None,
            "settings": self.get_settings(),
            "encoding": ENCODINGS[cfg.encoding],
            "config": json.loads(cfg.meta_json),
            "notes": self.notes.toPlainText(),
            "status": "running",
        }
        self._write_run_json()

    def _write_run_json(self):
        try:
            temp = self._json_path.with_name(self._json_path.name + ".tmp")
            temp.write_text(json.dumps(self.run_info, indent=2, default=str), encoding="utf-8")
            temp.replace(self._json_path)
        except OSError as ex:
            self.statusBar().showMessage(f"Could not write run json: {ex}", 5000)

    def save_settings_clicked(self):
        """Save settings to a file; during a run also refresh the settings/notes stored in the run .json."""
        if self.run_info is not None:
            self.run_info["settings"] = self.get_settings()
            self.run_info["notes"] = self.notes.toPlainText()
            self._write_run_json()
        self.save_settings_as()

    def finish_run(self):
        """Stop the engine and write the final run .json (end time, runtime, counters, notes, final settings)."""
        # timestamps are taken at the stop request, before the (slow) engine shutdown
        end = datetime.now().astimezone()
        end_perf = time.perf_counter()
        self.engine.stop()
        self.set_running(False)
        if self.run_info is None:
            return
        s = self.engine.stats()
        info = self.run_info
        info.update({
            "end_time": end.isoformat(timespec="milliseconds"),
            "end_unix": end.timestamp(),
            "runtime_s": round(end_perf - self._start_perf, 3),
            "acquisition_s": round(s["elapsed_s"], 3),
            "live_s": round(s["live_s"], 3),
            "dead_time_fraction": round(1 - s["live_s"] / s["elapsed_s"], 6) if s["elapsed_s"] > 0 else None,
            "triggers": s["triggers"],
            "triggers_seen": s["seen"],
            "retriggers_vetoed": s["vetoed"],
            "pileup_flagged": s["pileup"],
            "pulses_per_channel": list(s["pulses"]),
            "data_bytes": s["file_bytes"],
            "waveforms_dropped": s["waves_dropped"],
            "partial_batches": s["partial_batches"],
            "analysis_busy_s": round(s["ana_busy_s"], 3),
            "acq_blocked_s": round(s["acq_wait_s"], 3),
            "encoding_params": {"word_bits": s["enc_bits"], "max_adc": s["max_adc_spec"], "amp_shift": s["amp_shift"]},
            "backup_files": list(self._backup_files),
            "settings_at_end": self.get_settings(),
            "notes": self.notes.toPlainText(),
            "status": "error: " + s["error"] if s["error"] else "completed",
        })
        self.binner.update(partial=True)
        b = self.binner.bins(self.rate_w.value(), self.view_ch.currentIndex())
        for key, name in (("rolling_rate_hz", "rate"), ("rolling_roi_rate_hz", "roi_rate")):
            m, sd, n = RateBinner.rolling(b["t_mid"], b["width"], b[name], self.roll_w.value())
            info[key] = {"window_s": self.roll_w.value(), "mean": round(m, 3), "std": round(sd, 3), "bins": n,
                         "channel": CH_NAMES[self.view_ch.currentIndex()]}
        info["run_folder"] = str(self._run_dir)
        if self.hist_csv.isChecked():
            try:
                info["csv_files"] = self.export_csv()
            except Exception as ex:  # never lose the run json because of an export problem
                info["csv_error"] = str(ex)
        self._rate_dirty = True
        self._write_run_json()
        self.run_info = None
        self.statusBar().showMessage(f"Run info written to {self._json_path}", 5000)

    def on_rate_bin(self, *_):
        self._rate_dirty = True

    def _reset_rate_plots(self):
        for c in (self.rate_curve, self.roi_curve):
            c.setData([], [])
        self.rate_err.setData(); self.roi_err.setData()
        self.cur_rate = 0.0
        self._rate_dirty = True

    def _rate_arrays(self, ch):
        if self.rate_mode.currentIndex() == 1:
            b = self.binner.rolling_live(self.live_win.value(), ch)
        else:
            b = self.binner.bins(self.rate_w.value(), ch)
        w = b["width"]
        n = len(w)
        if self.deadtime.isChecked():
            r, e, rr, re = b["rate"], b["err"], b["roi_rate"].copy(), b["roi_err"].copy()
        else:
            r, e = (b["pulses"] / w, np.sqrt(b["pulses"]) / w) if n else (w, w)
            rr, re = (b["roi"] / w, np.sqrt(b["roi"]) / w) if n else (w, w)
        if self.rate_src.currentIndex() == 1 and n:
            r, e = b["seen"] / w, np.sqrt(b["seen"]) / w
        if len(w):
            rr = np.where(b["t_mid"] - w / 2 >= self._roi_t0[ch] - 1e-9, rr, np.nan)
        return b, r, e, rr, re

    def _draw_rate(self, ch):
        self._rate_dirty = False
        b, r, e, rr, re = self._rate_arrays(ch)
        scale = [1.0, 1e-3, 1e-6][self.rate_scale.currentIndex()]
        unit = ["Hz", "kHz", "MHz"][self.rate_scale.currentIndex()]
        r, e, rr, re = r * scale, e * scale, rr * scale, re * scale
        t = b["t_mid"]
        ok = np.isfinite(r)
        self.rate_curve.setData(t[ok], r[ok])
        self.rate_err.setData(x=t[ok], y=r[ok], top=e[ok], bottom=e[ok])
        self.cur_rate = float(r[ok][-1] / scale) if ok.any() else 0.0
        show = self.roi_on.isChecked()
        ok2 = np.isfinite(rr) & show
        self.roi_curve.setData(t[ok2], rr[ok2])
        self.roi_err.setData(x=t[ok2], y=rr[ok2], top=re[ok2], bottom=re[ok2])
        self.roi_curve.setVisible(show); self.roi_err.setVisible(show)
        win = self.roll_w.value()
        m, sd, n = RateBinner.rolling(t, b["width"], r, win)
        self.big_rate.setText(f"{m:,.3f} \u00b1 {sd:,.3f} {unit}" if n else "-")
        m, sd, n = RateBinner.rolling(t, b["width"], rr, win)
        self.big_roi_rate.setText(f"{m:,.3f} \u00b1 {sd:,.3f} {unit}" if n and show else "-")
        self.p_rate.setLabel("left", "Rate", unit)
        self.p_rate.setLogMode(y=self.rate_log.isChecked())

    def update_all_channels_table(self, s):
        if not self.show_all.isChecked():
            return
        for ch, letter in enumerate(CH_NAMES):
            enabled = self.ch_en[ch].isChecked()
            b, r, e, rr, re = self._rate_arrays(ch) if enabled else (None, None, None, None, None)
            values = [letter, "Yes" if enabled else "No"]
            if enabled and r is not None and len(r):
                finite = r[np.isfinite(r)]
                total = finite[-1] if len(finite) else 0.0
                roi = rr[np.isfinite(rr)][-1] if np.isfinite(rr).any() else 0.0
                pulses = int(s["pulses"][ch])
                el = max(s["elapsed_s"], 1e-9)
                live_pct = 100.0 * s["live_s"] / el
                values.extend([f"{total:,.1f} Hz", f"{roi:,.1f} Hz", str(pulses), f"{live_pct:.1f}%"])
            else:
                values.extend(["-", "-", "-", "-"])
            for col, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(str(value))
                item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
                self.all_table.setItem(ch, col, item)

    def backup_data_file(self, s):
        threshold = self.backup_mb.value() * 1e6
        size = int(s.get("file_bytes", 0))
        if threshold <= 0 or not self._run_dir or size < threshold:
            return
        current_mb = size / 1e6
        if current_mb - self._backup_last_mb < self.backup_mb.value():
            return
        data_file = getattr(self, "_backup_data_path", None)
        if data_file is None or not data_file.exists():
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dst = data_file.with_name(data_file.stem + f"_backup_{stamp}" + data_file.suffix)
        try:
            shutil.copy2(data_file, dst)
            self._backup_last_mb = current_mb
            self._backup_files.append(str(dst))
            if self.run_info is not None:
                self.run_info["backup_files"] = list(self._backup_files)
                self._write_run_json()
            self.statusBar().showMessage(f"Safety backup: {dst.name}", 5000)
        except OSError as ex:
            self.statusBar().showMessage(f"Safety backup failed: {ex}", 5000)

    def export_csv(self):
        """Write per-channel spectra, 2D PH x ToT matrix, area spectrum and rate-vs-time CSVs into the run folder."""
        d, base = self._run_dir, self._json_path.stem
        files = []
        for ch, n in enumerate(CH_NAMES):
            if not self.ch_en[ch].isChecked():
                continue
            c = self.chs[ch]
            thr = abs(c["thr"])
            h2, phmax, tmax, phoff = self.engine.histogram2d(ch)
            h2 = np.asarray(h2)
            nph, nt = h2.shape
            dph, dt = phmax / nph, tmax / nt
            php, tp = h2.sum(1), h2.sum(0)

            def save(suffix, cols, header, fmt):
                p = d / f"{base}_ch{n}_{suffix}.csv"
                np.savetxt(p, np.column_stack(cols), delimiter=",", header=header, comments="", fmt=fmt)
                files.append(p.name)

            kp = int(np.flatnonzero(php)[-1]) + 1 if php.any() else 1
            kt = int(np.flatnonzero(tp)[-1]) + 1 if tp.any() else 1
            save("ph", [np.arange(kp) * dph + phoff, (np.arange(kp) + 1) * dph + phoff, php[:kp]], "ph_lo_mv,ph_hi_mv,counts",
                 ["%.4f", "%.4f", "%d"])
            save("tot", [np.arange(kt) * dt, (np.arange(kt) + 1) * dt, tp[:kt]], "tot_lo_ns,tot_hi_ns,counts",
                 ["%.4f", "%.4f", "%d"])
            ii, jj = np.nonzero(h2)
            save("ph_tot", [ii * dph + phoff, jj * dt, h2[ii, jj]], "ph_lo_mv,tot_lo_ns,counts", ["%.4f", "%.4f", "%d"])
            if len(ii):
                a = 0.5 * (jj + 0.5) * dt * np.maximum((ii + 0.5) * dph + phoff - thr, 0)
                cnt, edges = np.histogram(a, bins=200, weights=h2[ii, jj].astype(float),
                                          range=(0, max(float(a.max()), 1.0)))
                save("area", [edges[:-1], edges[1:], cnt], "area_lo_mVns,area_hi_mVns,counts", ["%.4f", "%.4f", "%.0f"])
            b = self.binner.bins(self.csv_rate_bin.value(), ch, final=True)
            roi = c["roi_on"]
            nan = np.full(len(b["t_mid"]), np.nan)
            rr = np.where(b["t_mid"] - b["width"] / 2 >= self._roi_t0[ch] - 1e-9, b["roi_rate"], np.nan) if roi else nan
            re = np.where(np.isfinite(rr), b["roi_err"], np.nan) if roi else nan
            save("rate", [b["t_mid"], b["width"], b["rate"], b["err"], b["err"] ** 2, rr, re, re ** 2, b["dead"]],
                 "t_mid_s,bin_s,rate_hz,rate_err_hz,rate_var_hz2,roi_rate_hz,roi_err_hz,roi_var_hz2,dead_frac",
                 ["%.4f"] * 9)
        return files

    def autoscale_all(self):
        self._rate_manual = False
        for p in (self.p_rate, self.p_area, self.p_ph, self.p_hm, self.p_tot):
            p.enableAutoRange()
        self.p_rate.vb.enableAutoRange(axis=pg.ViewBox.XAxis, enable=False)

    def set_running(self, running):
        self.btn.setText("Stop" if running else "Start")
        for w in (self.ch_en + self.ch_rng + [self.coupling, self.resolution, self.dt, self.pre, self.post,
                  self.trig_ch, self.edge, self.ch_trig, self.pre_ch, self.post_ch, self.merge_ch, self.auto, self.batch, self.batch_ms, self.filter, self.int_tau,
                  self.diff_tau, self.record, self.outdir, self.prefix, self.save_mode, self.save_every, self.multi,
                  self.encoding, self.stamps, self.sim, self.sim_rate, self.merge, self.roi_mode, self.roi_tlo, self.roi_thi,
                  self.tri_p1, self.tri_t1, self.tri_p2, self.tri_t2, self.tri_p3, self.tri_t3, self.rate_mode,
                  self.live_win, self.backup_mb, self.csv_rate_bin, self.rate_scale, self.rate_log, self.show_all]):
            w.setEnabled(not running)

    def clear_all(self):
        """Clear the spectra (the rate history spans the whole run and is kept)."""
        self.engine.clear_histograms()
        self.last_gen = -1
        self._spec_sig = None
        self._sat_prev = None

    def on_threshold(self, v):
        self.engine.set_threshold(self._cur, v)
        self.thr_line.setValue(v if self.edge.currentIndex() == 0 else -v)

    def on_line_dragged(self):
        v = abs(self.thr_line.value())
        self.thr.setValue(v)

    # ---------------------------------------------------------------- refresh
    def refresh(self):
        s = self.engine.stats()
        ch = self.view_ch.currentIndex()
        if s["error"] and not getattr(self, "_err_shown", False) and not s["running"]:
            self._err_shown = True
            self.finish_run()
            QtWidgets.QMessageBox.critical(self, "Acquisition error", s["error"])
        elif not s["running"] and self.run_info is not None:
            self.finish_run()
        if s["running"]:
            self._err_shown = False
        c = self.chs[ch]
        sig = (s["triggers"], tuple(s["pulses"]), ch, self.logy.isChecked(), self.ph_group.currentText(),
               self.tot_group.currentText(), c["thr"], c["roi_mode"], c["lo"], c["hi"], c["tlo"], c["thi"], tuple(c["tri"]))
        now = time.monotonic()
        if sig != getattr(self, "_spec_sig", None) and now - getattr(self, "_spec_t", 0.0) >= SPECTRA_MS / 1000.0:
            self._spec_sig, self._spec_t = sig, now
            self.update_spectra(ch)
        if s["running"]:
            if self.binner.update():
                self._rate_dirty = True
            if not self._rate_manual:
                self.p_rate.setXRange(0, max(s["elapsed_s"], self.rate_w.value()), padding=0.02)
        if self._rate_dirty:
            self._draw_rate(ch)
        self.real_time_label.setText("Real time: " + datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S"))
        self.elapsed_time_label.setText(f"Elapsed: {s['elapsed_s']:.2f} s")
        self.update_all_channels_table(s)
        if s["running"]:
            self.backup_data_file(s)
        self.update_saturation(s)
        if self.show_wf.isChecked() and s["waveform_gen"] != self.last_gen:
            self.last_gen = s["waveform_gen"]
            self.draw_waveforms(s, ch)
        live = 100.0 * s["live_s"] / s["elapsed_s"] if s["elapsed_s"] > 0 else 0
        self.status.setText(
            f"{'RUNNING' if s['running'] else 'Stopped'}   t={s['elapsed_s']:.1f}s   triggers={s['triggers']}   "
            f"pulses={s['pulses'][ch]}   rate={self.cur_rate:.1f} Hz   live={live:.0f}%   "
            f"dt={s['dt_ns']:.1f}ns   file={s['file_bytes'] / 1e6:.2f} MB   queue={s['writer_pending']}")

    def update_saturation(self, s):
        el = max(s["elapsed_s"], 1e-9)
        now = time.monotonic()
        prev = getattr(self, "_sat_prev", None)
        if prev is None or now - prev[0] >= 1.0 or not s["running"]:
            self._sat_prev = (now, s["file_bytes"], s["acq_wait_s"], s["ana_busy_s"], s["elapsed_s"], s["live_s"])
            # 1 s windows: batches finish every ~0.1-0.5 s, shorter windows are lumpy
            if prev and s["running"] and s["elapsed_s"] > prev[4]:
                de = s["elapsed_s"] - prev[4]
                self._sat_w = ((s["file_bytes"] - prev[1]) / max(now - prev[0], 1e-9) / 1e6,
                               (s["acq_wait_s"] - prev[2]) / de, (s["ana_busy_s"] - prev[3]) / de,
                               1 - (s["live_s"] - prev[5]) / de)
            elif not s["running"] or prev is None:
                self._sat_w = (0.0, s["acq_wait_s"] / el, s["ana_busy_s"] / el, 1 - s["live_s"] / el)
        mbps, wait, busy, dead = getattr(self, "_sat_w", (0.0, 0.0, 0.0, 0.0))
        vals = {"dead": dead, "backlog": s["full_depth"] / 2.0, "busy": busy,
                "writer": s["writer_pending"] / 512.0, "wait": wait}
        for k, v in vals.items():
            v = min(max(v, 0.0), 1.0)
            b = self.bars[k]
            b.setValue(int(round(100 * v)))
            col = "#2ca02c" if v < 0.3 else "#ff7f0e" if v < 0.7 else "#d62728"
            b.setStyleSheet(f"QProgressBar::chunk {{ background: {col}; }}")
        sat = vals["backlog"] >= 1.0 or vals["wait"] > 0.1 or vals["writer"] > 0.8
        self.sat_info.setText(
            f"Run-average dead time {100 * (1 - s['live_s'] / el):.1f}% | write {mbps:.2f} MB/s | "
            f"waveforms dropped {s['waves_dropped']} | partial batches {s['partial_batches']}"
            + ("\nBUFFER SATURATED: analysis/disk cannot keep up" if sat and s["running"] else ""))
        self.sat_info.setStyleSheet("color: #d62728; font-weight: bold;" if sat and s["running"] else "")

    def draw_waveforms(self, s, ch):
        wf, res = self.engine.waveforms(ch)
        if len(wf) == 0:
            return
        n = s["n_samples"]
        tx = (np.arange(n) - s["pre_samples"]) * s["dt_ns"]
        k = self.overlay.value()
        old = wf[-k:-1]
        if len(old):
            gap = np.full((len(old), 1), np.nan, dtype=np.float32)
            self.wf_overlay.setData(np.tile(np.append(tx, np.nan), len(old)),
                                    np.hstack([np.asarray(old, np.float32), gap]).ravel())
        else:
            self.wf_overlay.setData([], [])
        self.wf_latest.setData(tx, wf[-1])
        r = res[-1]
        if r[0] > 0:
            thr = self.thr_line.value()
            sign = 1.0 if self.edge.currentIndex() == 0 else -1.0
            self.markers.setData(x=[r[3], r[4], r[5]], y=[thr, sign * r[1], thr],
                                 brush=[pg.mkBrush("orange"), pg.mkBrush("m"), pg.mkBrush("c")])
        else:
            self.markers.setData([], [])

    def closeEvent(self, e):
        self.finish_run()
        try:
            self.save_default_settings()
        except OSError:
            pass
        e.accept()


def main():
    app = QtWidgets.QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec_() if hasattr(app, "exec_") else app.exec())
