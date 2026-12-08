"""Offscreen GUI smoke test with the simulator: settings wiring, live threshold/ROI, run outputs, rate readout."""
import json
import os
import sys
import tempfile
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pyqtgraph.Qt import QtWidgets  # noqa: E402

from picodaq import gui, settings as S  # noqa: E402


def pump(app, seconds):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        time.sleep(0.01)


def main():
    app = QtWidgets.QApplication([])
    w = gui.MainWindow()
    w.apply_settings(S.defaults())  # independent of whatever is in %APPDATA%
    out = tempfile.mkdtemp(prefix="pdgui3")
    w.w["folder"].setText(out)
    w.w["folder"].editingFinished.emit()
    assert w.S["folder"] == out
    w.w["simulate"].setChecked(True)
    w.w["sim_rate_hz"].setValue(5000)
    w.w["chB_enabled"].setChecked(True)
    assert w.S["simulate"] and w.S["chB_enabled"] and w.header.channels.buttons[1].isEnabled()
    # per-channel editing follows the header channel buttons
    w.select_channel(0)
    w.chw["threshold_mv"].setValue(60)
    w.chw["roi_lo_mv"].setValue(100)
    w.chw["roi_hi_mv"].setValue(400)
    w.select_channel(1)
    w.chw["threshold_mv"].setValue(90)
    w.chw["edge"].setCurrentIndex(1)
    w.chw["roi_enabled"].setChecked(False)
    w.select_channel(0)
    assert w.S["chA_threshold_mv"] == 60 and w.S["chB_threshold_mv"] == 90 and w.S["chB_edge"] == 1
    assert w.chw["threshold_mv"].value() == 60 and w.S["chB_roi_enabled"] is False
    w.rate.widgets["rate_bin_s"].setValue(0.25)
    assert w.S["rate_bin_s"] == 0.25

    w.toggle()
    assert w.rec is not None and w.engine.stats()["running"]
    assert not w.w["batch"].isEnabled() and w.chw["threshold_mv"].isEnabled()
    pump(app, 4)
    # live threshold change while running, dragged ROI
    w.chw["threshold_mv"].setValue(70)
    w.spectra.roiDragged.emit(120.0, 380.0)
    assert w.S["chA_roi_lo_mv"] == 120.0 and w.S["chA_roi_hi_mv"] == 380.0
    w.select_channel(1)
    pump(app, 2)
    total_b = w.header.total.val.text()
    assert total_b != "-", total_b
    assert w.header.roi.val.text() == "-"  # ROI off on B
    w.select_channel(0)
    pump(app, 1.5)
    x_rate = w.rate.curve.getData()[0]
    x_roi = w.rate.roi_curve.getData()[0]
    print("rate pts", len(x_rate), "roi pts", len(x_roi), "| TOTAL", w.header.total.val.text(),
          w.header.total.sub.text(), "| ROI", w.header.roi.val.text(), w.header.roi.sub.text())
    assert len(x_rate) >= 20 and 0 < len(x_roi) < len(x_rate)
    assert w.header.roi.val.text() != "-"
    # error bars are real pair-connected segments (vertical bar + 2 caps per point), not a zigzag line
    ex, ey = w.rate.err.getData()
    assert w.rate.err.curve.opts["connect"] == "pairs" and len(ex) == 6 * len(x_rate)
    assert abs(ex[0] - ex[1]) < 1e-12 and ey[1] > ey[0]
    # rolling-live mode without live-time correction must give the same rate as the runtime bins (v2.7 bug)
    r_bins = w.rate.curve.getData()[1][-8:].mean()
    w.rate.widgets["rate_mode"].setCurrentIndex(1)
    w.rate.widgets["live_window_s"].setValue(2.0)
    pump(app, 0.3)
    r_roll = w.rate.curve.getData()[1][-1]
    print(f"runtime-bin mean {r_bins:.0f} Hz, rolling-live last {r_roll:.0f} Hz")
    assert 0.8 * r_bins < r_roll < 1.25 * r_bins, (r_bins, r_roll)
    w.rate.widgets["rate_scale"].setCurrentIndex(1)
    pump(app, 0.5)
    assert "kHz" in w.header.total.sub.text() and "σ bins" in w.header.total.sub.text()
    # detail page: spectra, metrics and trend update while visible; rate page is left alone
    w.set_page(1)
    pump(app, 1.0)
    assert w.stack.currentIndex() == 1 and w.S["page"] == 1
    assert w.detail.metrics.t["ph"].val.text() != "-" and w.detail.metrics.t["valid"].val.text().endswith("Hz")
    assert len(w.detail.trend.live.getData()[0]) > 10 and w.spectra.stats["n"] > 1000
    print("metrics:", {k: t.val.text() for k, t in w.detail.metrics.t.items()})
    w.w["heatmap_cmap"].setCurrentIndex(2)
    w.w["heatmap_scale"].setCurrentIndex(2)
    pump(app, 0.5)
    assert w.spectra.lut_name == "turbo"
    w.set_page(0)
    pump(app, 0.3)
    assert w.stack.currentIndex() == 0
    w.toggle()
    app.processEvents()
    assert w.rec is None and not w.engine.stats()["running"] and w.w["batch"].isEnabled()

    runs = [os.path.join(r, f) for r, _, fs in os.walk(out) for f in fs]
    names = sorted(os.path.basename(p) for p in runs)
    print("\n".join(names))
    j = json.load(open(next(p for p in runs if p.endswith(".json")), encoding="utf-8"))
    assert j["status"] == "completed" and j["runtime_s"] > 5 and j["settings"]["chA_threshold_mv"] == 60
    assert j["settings_at_end"]["chA_threshold_mv"] == 70 and j["config"]["edges"][1] == "falling"
    assert j["config"]["roi_mode"] == ["PH", None, "PH", "PH"]
    assert "rolling_rate_hz" in j and j["final_window_rates"]["A"]["rate_hz"] > 0
    assert any(n.endswith("_chA_rate.csv") for n in names) and any(n.endswith("_chB_ph.csv") for n in names)
    assert any(n.endswith(".pdaq") for n in names) and "csv_error" not in j
    rate_csv = open(next(p for p in runs if p.endswith("_chA_rate.csv"))).read().splitlines()
    assert rate_csv[0].startswith("t_mid_s,bin_s,rate_hz") and len(rate_csv) > 100

    # settings round trip through the GUI
    d = dict(w.S)
    w.apply_settings(S.defaults())
    assert w.S["chB_enabled"] is False
    w.apply_settings(d)
    assert w.S == d and w.chw["threshold_mv"].value() == 70
    w.header.gear.setChecked(False)
    assert not w.left.isVisible() and w.S["settings_panel"] is False
    print("GUI smoke test OK")


if __name__ == "__main__":
    main()
