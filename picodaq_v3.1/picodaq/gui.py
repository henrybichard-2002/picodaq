"""PicoDAQ v3.1 main window.

Header (Start, channel and page buttons, big rate readouts) over two pages: RATE (only the rate-vs-time plot) and
DETAIL (metric tiles, spectra, waveforms, live-fraction trend). All acquisition and analysis happens in the C++ core
(daqcore); this module only wires the panels together. Only the visible page is redrawn.
"""
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtGui, QtWidgets

from . import daqcore
from . import settings as S
from .header import HeaderBar, HealthPanel
from .metrics import MetricsPanel, TrendPanel
from .ratebin import RateBinner
from .rateview import RatePanel, headline, spread
from .runlog import RunRecorder
from .scope import ScopePanel
from .settings_ui import SettingsTabs
from .spectra import SpectraPanel
from .widgets import on_change, widget_get, widget_set

UPDATE_MS = 50       # GUI tick; the rate plot follows the engine's 10 ms histogram as soon as bins complete
SPECTRA_MS = 200     # spectra / heatmap / metric tiles refresh
HEADLINE_MS = 100    # header readouts


class DetailPage(QtWidgets.QWidget):
    def __init__(self, spectra, scope):
        super().__init__()
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        self.metrics = MetricsPanel()
        v.addWidget(self.metrics)
        self.trend = TrendPanel()
        self.vsplit = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.vsplit.addWidget(spectra)
        self.hsplit = QtWidgets.QSplitter()
        self.hsplit.addWidget(scope)
        self.hsplit.addWidget(self.trend)
        self.hsplit.setSizes([700, 400])
        self.vsplit.addWidget(self.hsplit)
        self.vsplit.setSizes([520, 300])
        v.addWidget(self.vsplit, 1)


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PicoDAQ v3.1")
        self.resize(1600, 950)
        self.engine = daqcore.Engine()
        self.S, msg = S.load_startup()
        self.cur = int(self.S["view_channel"])
        self.binner = RateBinner(self.engine, 0.0)
        self.roi_t0 = [0.0] * 4
        self.rec = None
        self.rate_dirty = True
        self.trend_dirty = True
        self._spec_t = 0.0
        self._head_t = 0.0
        self._head = None
        self._err_shown = False
        self._set_process_priority()
        self._build_ui()
        self._wire()
        self.apply_settings(self.S)
        self.set_running(False)
        if msg:
            self.statusBar().showMessage(msg, 5000)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(UPDATE_MS)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    # -------------------------------------------------------------------------------------------------- layout
    def _build_ui(self):
        pg.setConfigOptions(antialias=False, background="w", foreground="k")
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        v = QtWidgets.QVBoxLayout(central)
        v.setContentsMargins(4, 4, 4, 4)
        v.setSpacing(4)
        self.header = HeaderBar()
        v.addWidget(self.header)

        self.split = QtWidgets.QSplitter()
        v.addWidget(self.split, 1)
        self.left = QtWidgets.QWidget()
        lv = QtWidgets.QVBoxLayout(self.left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.tabs = SettingsTabs()
        self.health = HealthPanel()
        lv.addWidget(self.tabs, 1)
        lv.addWidget(self.health)
        self.left.setMinimumWidth(340)
        self.left.setMaximumWidth(460)
        self.split.addWidget(self.left)

        self.rate = RatePanel()
        self.spectra = SpectraPanel()
        self.scope = ScopePanel()
        self.detail = DetailPage(self.spectra, self.scope)
        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self.rate)
        self.stack.addWidget(self.detail)
        self.split.addWidget(self.stack)
        self.split.setStretchFactor(1, 1)

        self.status = QtWidgets.QLabel("Idle")
        self.statusBar().addWidget(self.status, 1)

        m = self.menuBar().addMenu("&Settings")
        for text, fn in (("Save settings as...", self.save_settings_as), ("Load settings...", self.load_settings_from),
                         ("Save as startup default", self.save_default_settings),
                         ("Reset to defaults", lambda: self.apply_settings(S.defaults()))):
            m.addAction(text).triggered.connect(lambda _=False, f=fn: f())
        vm = self.menuBar().addMenu("&View")
        for text, key, fn in (("Rate page", "F1", lambda: self.set_page(0)), ("Detail page", "F2", lambda: self.set_page(1)),
                              ("Settings column", "F9", lambda: self.header.gear.toggle())):
            a = vm.addAction(text)
            a.setShortcut(QtGui.QKeySequence(key))
            a.triggered.connect(lambda _=False, f=fn: f())
        h = self.menuBar().addMenu("&Help")
        h.addAction("Settings reference").triggered.connect(lambda: self.show_reference())

        # every global setting has exactly one widget, except the header-owned keys
        self.w = {**self.tabs.widgets, **self.rate.widgets, **self.spectra.widgets}
        missing = set(S.BY_KEY) - set(self.w) - S.HIDDEN_KEYS
        assert not missing, missing
        self.chw = self.tabs.chwidgets

    def _wire(self):
        for key, w in self.w.items():
            on_change(w, lambda k=key: self._global_changed(k))
        for key, w in self.chw.items():
            on_change(w, lambda k=key: self._channel_changed(k))
        self.header.startClicked.connect(self.toggle)
        self.header.channels.changed.connect(self.select_channel)
        self.header.pages.changed.connect(self.set_page)
        self.header.settingsToggled.connect(self.set_settings_visible)
        self.spectra.roiDragged.connect(self._roi_dragged)
        self.spectra.clearRequested.connect(self.clear_spectra)
        self.rate.autoscaleRequested.connect(self.autoscale_all)
        self.scope.thresholdDragged.connect(lambda v: self.chw["threshold_mv"].setValue(v))
        self.tabs.saveClicked.connect(self.save_settings_clicked)
        self.tabs.loadClicked.connect(self.load_settings_from)

    # ------------------------------------------------------------------------------------------------ settings
    def _global_changed(self, key):
        self.S[key] = widget_get(self.w[key])
        spec = S.BY_KEY[key]
        if key.endswith("_enabled"):
            self._sync_channel_buttons()
        elif key.endswith("_range"):
            self._update_scope_range()
        elif key == "valid_only":
            self.engine.set_waveform_valid_only(bool(self.S[key]))
        elif key == "show_waveforms":
            self.scope.setVisible(bool(self.S[key]))
        if spec.group == "rate":
            self.rate_dirty = True
            self.trend_dirty = True
        elif spec.group == "display":
            self.spectra.invalidate()
            self.scope.invalidate()

    def _channel_changed(self, key):
        v = widget_get(self.chw[key])
        self.S[S.ch_key(self.cur, key)] = v
        c = S.channel(self.S, self.cur)
        if key == "threshold_mv":
            self.engine.set_threshold(self.cur, float(v))
            self.scope.set_threshold(float(v), c["edge"])
            self.spectra.set_overlays(c)
        elif key == "edge":
            self.scope.set_threshold(c["threshold_mv"], c["edge"])
        elif key.startswith("roi"):
            self._push_roi(self.cur)
            self.spectra.set_overlays(c)
            self.tabs.set_roi_mode_enabled(c)
            self.roi_t0[self.cur] = self.binner.span_s
            self.rate_dirty = True
            self.trend_dirty = True

    def _roi_dragged(self, lo, hi):
        widget_set(self.chw["roi_mode"], 0)
        self.S[S.ch_key(self.cur, "roi_mode")] = 0
        widget_set(self.chw["roi_lo_mv"], lo)
        self.S[S.ch_key(self.cur, "roi_lo_mv")] = lo
        self.chw["roi_hi_mv"].setValue(hi)  # emits -> _channel_changed("roi_hi_mv") pushes everything

    def _push_roi(self, ch):
        self.engine.set_roi_ex(ch, *S.roi_bounds(S.channel(self.S, ch)))

    def _sync_channel_buttons(self):
        en = [self.S[S.ch_key(i, "enabled")] for i in range(4)]
        self.header.channels.set_enabled_channels(en)
        if any(en) and not en[self.cur]:
            self.select_channel(en.index(True))

    def _update_scope_range(self):
        self.scope.set_range(S.RANGES_MV[self.S[S.ch_key(self.cur, "range")]])

    def select_channel(self, i):
        """Make channel i the viewed and edited channel."""
        self.cur = int(i)
        self.S["view_channel"] = self.cur
        self.header.channels.set_current(self.cur)
        c = S.channel(self.S, self.cur)
        for key, w in self.chw.items():
            widget_set(w, c[key])
        self.tabs.set_channel_title(self.cur)
        self.tabs.set_roi_mode_enabled(c)
        self.spectra.set_overlays(c)
        self.scope.set_threshold(c["threshold_mv"], c["edge"])
        self._update_scope_range()
        self.spectra.invalidate()
        self.scope.invalidate()
        self.rate_dirty = True
        self.trend_dirty = True

    def set_page(self, i):
        i = int(i)
        self.S["page"] = i
        self.header.pages.set_current(i)
        self.stack.setCurrentIndex(i)
        self.rate_dirty = True
        self.trend_dirty = True
        self.spectra.invalidate()
        self.scope.invalidate()
        self._spec_t = 0.0

    def set_settings_visible(self, on):
        self.S["settings_panel"] = bool(on)
        self.left.setVisible(bool(on))
        if self.header.gear.isChecked() != bool(on):
            self.header.gear.setChecked(bool(on))

    def apply_settings(self, d):
        """Replace all settings (validated dict from settings.merge/load)."""
        self.S = dict(d)
        for key, w in self.w.items():
            widget_set(w, self.S[key])
        self.engine.set_waveform_valid_only(bool(self.S["valid_only"]))
        self.scope.setVisible(bool(self.S["show_waveforms"]))
        self.rate.table.setVisible(bool(self.S["show_all_channels"]))
        self._sync_channel_buttons()
        self.select_channel(int(self.S["view_channel"]))
        self.set_page(int(self.S["page"]))
        self.set_settings_visible(bool(self.S["settings_panel"]))
        for i in range(4):
            self.engine.set_threshold(i, float(self.S[S.ch_key(i, "threshold_mv")]))
            self._push_roi(i)
        self.rate_dirty = True

    def save_settings_as(self):
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save settings", str(Path.cwd() / "settings.json"),
                                                     "JSON (*.json)")
        if p:
            S.save(self.S, p)
            self.statusBar().showMessage(f"Settings saved to {p}", 4000)

    def save_settings_clicked(self):
        if self.rec is not None:
            self.rec.refresh(self.S, self.tabs.notes.toPlainText())
        self.save_settings_as()

    def load_settings_from(self):
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load settings", str(Path.cwd()), "JSON (*.json)")
        if p:
            try:
                self.apply_settings(S.load(p))
                self.statusBar().showMessage(f"Settings loaded from {p}", 4000)
            except (OSError, ValueError) as ex:
                QtWidgets.QMessageBox.critical(self, "Could not load settings", f"{p}\n\n{ex}")

    def save_default_settings(self):
        S.save(self.S, S.SETTINGS_FILE)
        self.statusBar().showMessage(f"Settings saved to {S.SETTINGS_FILE}", 4000)

    def show_reference(self):
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("PicoDAQ settings reference")
        dlg.resize(900, 700)
        v = QtWidgets.QVBoxLayout(dlg)
        t = QtWidgets.QPlainTextEdit(S.reference_text())
        t.setReadOnly(True)
        t.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        v.addWidget(t)
        dlg.show()

    # ------------------------------------------------------------------------------------------------- control
    @staticmethod
    def _set_process_priority():
        if os.name != "nt":
            return
        try:
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x8000)
        except Exception:
            pass

    def set_running(self, running):
        self.header.set_running(running)
        for key, w in self.w.items():
            if not S.BY_KEY[key].live:
                w.setEnabled(not running)
        for key, w in self.chw.items():
            if not S.CH_BY_KEY[key].live:
                w.setEnabled(not running)
        if not running:
            self.tabs.set_roi_mode_enabled(S.channel(self.S, self.cur))

    def toggle(self):
        if self.engine.stats()["running"]:
            self.finish_run()
            return
        self.start_run()

    def start_run(self):
        self.engine.stop()
        warnings = S.validate(self.S)
        if warnings:
            box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "Check acquisition settings",
                                        "\n".join(f"- {w}" for w in warnings) + "\n\nStart anyway?",
                                        QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel, self)
            if not S.enabled_channels(self.S) or box.exec() == QtWidgets.QMessageBox.Cancel:
                return
        try:
            rec = RunRecorder(self.S, self.tabs.notes.toPlainText(), lambda m: self.statusBar().showMessage(m, 5000))
            cfg, meta = rec.config()
        except OSError as ex:
            QtWidgets.QMessageBox.critical(self, "Output folder", str(ex))
            return
        err = self.engine.start(cfg)
        if err:
            QtWidgets.QMessageBox.critical(self, "Start failed", err)
            return
        self.rec = rec
        rec.began(cfg, meta)
        self._err_shown = False
        self.engine.set_waveform_valid_only(bool(self.S["valid_only"]))
        self.binner = RateBinner(self.engine, self.engine.stats().get("rearm_s", 0.0))
        self.roi_t0 = [0.0] * 4
        self.rate.reset()
        self.health.reset()
        self.spectra.invalidate()
        self.scope.invalidate()
        self._head = None
        en = S.enabled_channels(self.S)
        if self.cur not in en:
            self.select_channel(en[0])
        self.set_running(True)
        self.statusBar().showMessage(f"Run started: {rec.dir}", 5000)

    def finish_run(self):
        end_dt, end_perf = datetime.now().astimezone(), time.perf_counter()
        self.engine.stop()
        self.set_running(False)
        rec, self.rec = self.rec, None
        if rec is None:
            return
        stats = self.engine.stats()
        self.binner.update(partial=True)
        self.rate.draw(self.binner, self.S, self.cur, bool(S.channel(self.S, self.cur)["roi_enabled"]),
                       self.roi_t0[self.cur], stats["elapsed_s"], False)
        rec.finish(end_dt, end_perf, stats, self.binner, self.S, self.tabs.notes.toPlainText(), self.roi_t0,
                   self.rate.rolling_summary(self.binner, self.S, self.cur, self.roi_t0[self.cur]), self.engine)
        self.rate_dirty = True
        self.trend_dirty = True

    def clear_spectra(self):
        self.engine.clear_histograms()
        self.spectra.invalidate()

    def autoscale_all(self):
        self.rate.autoscale()
        self.spectra.autoscale()

    # ------------------------------------------------------------------------------------------------- refresh
    def refresh(self):
        s = self.engine.stats()
        running = s["running"]
        if s["error"] and not running and not self._err_shown:
            self._err_shown = True
            self.finish_run()
            QtWidgets.QMessageBox.critical(self, "Acquisition error", s["error"])
            return
        if not running and self.rec is not None:
            self.finish_run()
        ch = self.cur
        c = S.channel(self.S, ch)
        roi_on = bool(c["roi_enabled"])
        new = self.binner.update() if running else 0
        now = time.monotonic()
        page = self.stack.currentIndex()

        if new or self._head is None or now - self._head_t >= HEADLINE_MS / 1000.0:
            self._head_t = now
            self._head = headline(self.binner, self.S, ch, self.roi_t0[ch])
            self._sd = spread(self.binner, self.S, ch)[0]
        self.header.update(self._head, self._sd, self.S, s, running, roi_on)

        if page == 0:
            if new or self.rate_dirty:
                self.rate_dirty = False
                self.rate.draw(self.binner, self.S, ch, roi_on, self.roi_t0[ch], s["elapsed_s"], running)
            self.rate.update_table(self.binner, self.S, s, self.roi_t0)
        else:
            if now - self._spec_t >= SPECTRA_MS / 1000.0:
                self._spec_t = now
                self.spectra.update(self.engine, s, ch, c, self.S)
                self.detail.metrics.update(s, self.binner, self.S, ch, self._head, self.spectra.stats,
                                           self.health.mbps)
            if self.S["show_waveforms"]:
                self.scope.update(self.engine, s, ch, int(self.S["overlay"]))
            if new or self.trend_dirty:
                self.trend_dirty = False
                self.detail.trend.draw(self.binner, self.S, ch, self.roi_t0[ch], s["elapsed_s"], running)
        if running and self.rec is not None:
            self.rec.backup(s)
        self.health.update(s)
        self.status.setText(
            f"{'RUNNING' if running else 'Stopped'}   triggers={s['triggers']:,}   pulses {S.CH_NAMES[ch]}="
            f"{s['pulses'][ch]:,}   dt={s['dt_ns']:.1f} ns   window={s['n_samples']} samples   "
            f"file={s['file_bytes'] / 1e6:.2f} MB   writer queue={s['writer_pending']}"
            + (f"   run folder: {self.rec.dir}" if self.rec else ""))

    def closeEvent(self, e):
        self.finish_run()
        try:
            self.save_default_settings()
        except OSError:
            pass
        e.accept()


def main():
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    w = MainWindow()
    w.show()
    sys.exit(app.exec_() if hasattr(app, "exec_") else app.exec())


if __name__ == "__main__":
    main()
