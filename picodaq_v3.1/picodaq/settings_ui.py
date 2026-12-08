"""Settings tabs (Run / Threshold & ROI / Acquisition / Storage), built from the settings schema."""
from pyqtgraph.Qt import QtCore, QtWidgets

from . import settings as S
from .widgets import add_form_row, hbox, make_widget


class SettingsTabs(QtWidgets.QTabWidget):
    """`widgets`: global setting key -> widget. `chwidgets`: per-channel short key -> widget (shows one channel)."""

    saveClicked = QtCore.pyqtSignal()
    loadClicked = QtCore.pyqtSignal()

    def __init__(self):
        super().__init__()
        self.widgets = {}
        self.chwidgets = {}
        self.setDocumentMode(True)
        self.addTab(self._run_tab(), "Run")
        self.addTab(self._channel_tab(), "Threshold / ROI")
        self.addTab(self._acq_tab(), "Acquisition")
        self.addTab(self._storage_tab(), "Storage")

    # ------------------------------------------------------------------ helpers
    def _w(self, key):
        w = make_widget(S.BY_KEY[key])
        self.widgets[key] = w
        return w

    def _form(self, keys, form=None):
        form = form or QtWidgets.QFormLayout()
        form.setLabelAlignment(QtCore.Qt.AlignRight)
        for k in keys:
            add_form_row(form, S.BY_KEY[k], self._w(k))
        return form

    @staticmethod
    def _page(*layouts):
        page = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(page)
        v.setContentsMargins(6, 8, 6, 6)
        for lay in layouts:
            if isinstance(lay, QtWidgets.QWidget):
                v.addWidget(lay)
            else:
                v.addLayout(lay)
        v.addStretch(1)
        return page

    @staticmethod
    def _box(title, layout):
        g = QtWidgets.QGroupBox(title)
        g.setLayout(layout)
        return g

    # --------------------------------------------------------------------- tabs
    def _run_tab(self):
        grid = QtWidgets.QGridLayout()
        grid.addWidget(QtWidgets.QLabel("<b>Acquire</b>"), 0, 0)
        grid.addWidget(QtWidgets.QLabel("<b>Range</b>"), 0, 1)
        for i, n in enumerate(S.CH_NAMES):
            en = self._w(f"ch{n}_enabled")
            en.setText(n)
            grid.addWidget(en, i + 1, 0)
            grid.addWidget(self._w(f"ch{n}_range"), i + 1, 1)
        grid.addWidget(QtWidgets.QLabel("Resolution"), 5, 0)
        grid.addWidget(self._w("resolution"), 5, 1)
        channels = self._box("Channels", grid)

        store = self._form(["record", "folder", "prefix"])
        browse = QtWidgets.QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        store.addRow("", browse)
        self.notes = QtWidgets.QPlainTextEdit()
        self.notes.setPlaceholderText("Notes for this run (saved into the run .json)")
        self.notes.setFixedHeight(64)
        store.addRow("Run notes", self.notes)
        output = self._box("Output", store)

        sim = self._form(["simulate", "sim_rate_hz"])
        simbox = self._box("Simulator", sim)

        save = QtWidgets.QPushButton("Save settings...")
        save.setToolTip("Save all settings to a JSON file (also refreshes the settings stored in a running run's json)")
        load = QtWidgets.QPushButton("Load settings...")
        save.clicked.connect(self.saveClicked.emit)
        load.clicked.connect(self.loadClicked.emit)
        return self._page(channels, output, simbox, hbox(save, load))

    def _channel_tab(self):
        self.ch_title = QtWidgets.QLabel("Channel A")
        self.ch_title.setStyleSheet("font-size: 15px; font-weight: bold;")
        hint = QtWidgets.QLabel("Edits the channel selected in the header. Threshold and ROI apply live.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #666666;")
        f1 = QtWidgets.QFormLayout()
        f1.setLabelAlignment(QtCore.Qt.AlignRight)
        f2 = QtWidgets.QFormLayout()
        f2.setLabelAlignment(QtCore.Qt.AlignRight)
        f3 = QtWidgets.QFormLayout()
        f3.setLabelAlignment(QtCore.Qt.AlignRight)
        for spec in S.CHANNEL:
            w = make_widget(spec)
            self.chwidgets[spec.key] = w
            form = f2 if spec.key.startswith("roi") else f3 if spec.key in ("pre_ns", "post_ns", "merge_ns") else f1
            add_form_row(form, spec, w)
        f1.addRow(self._w("multi_trigger"))
        head = QtWidgets.QVBoxLayout()
        head.addWidget(self.ch_title)
        head.addWidget(hint)
        return self._page(head, self._box("Input and threshold", f1), self._box("Region of interest", f2),
                          self._box("Analysis window (this channel)", f3))

    def _acq_tab(self):
        timing = self._form(["sample_interval_ns", "pre_ns", "post_ns", "trigger_channel", "auto_trigger_ms",
                             "batch", "batch_ms", "retrigger_veto_ns"])
        analysis = self._form(["filter", "int_tau_ns", "diff_tau_ns"])
        return self._page(self._box("Timing and trigger", timing), self._box("Pulse shaping", analysis))

    def _storage_tab(self):
        f = self._form(["encoding", "store_timestamps", "waveform_mode", "waveform_decimation", "backup_mb"])
        csv = self._form(["histogram_csv", "csv_rate_bin_s"])
        return self._page(self._box(".pdaq recording", f), self._box("CSV export after the run", csv))

    def _browse(self):
        p = QtWidgets.QFileDialog.getExistingDirectory(self, "Output folder", self.widgets["folder"].text())
        if p:
            self.widgets["folder"].setText(p)
            self.widgets["folder"].editingFinished.emit()

    def set_channel_title(self, ch):
        self.ch_title.setText(f"Channel {S.CH_NAMES[ch]}")

    def set_roi_mode_enabled(self, c):
        on, mode = bool(c["roi_enabled"]), int(c["roi_mode"])
        self.chwidgets["roi_mode"].setEnabled(on)
        for k in ("roi_lo_mv", "roi_hi_mv"):
            self.chwidgets[k].setEnabled(on and mode == 0)
        for k in ("roi_tlo_ns", "roi_thi_ns"):
            self.chwidgets[k].setEnabled(on and mode == 1)
        self.chwidgets["roi_tri"].setEnabled(on and mode == 2)
