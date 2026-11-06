import os, sys, time, json, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pyqtgraph.Qt import QtWidgets
from picodaq import gui

app = QtWidgets.QApplication([])
w = gui.MainWindow()
out = tempfile.mkdtemp(prefix="pdgui")
w.outdir.setText(out)
w.sim.setChecked(True)
w.sim_rate.setValue(5000)
w.ch_en[1].setChecked(True)
w.multi.setChecked(True)
w.sel_ch.setCurrentIndex(0)
w.thr.setValue(60); w.roi_lo.setValue(100); w.roi_hi.setValue(400)
w.sel_ch.setCurrentIndex(1)
w.thr.setValue(90); w.edge.setCurrentIndex(1); w.roi_on.setChecked(False)
w.sel_ch.setCurrentIndex(0)
assert w.chs[0]["thr"] == 60 and w.chs[1]["thr"] == 90, w.chs
w.rate_w.setValue(0.25)
w.toggle()
t0 = time.time()
while time.time() - t0 < 4:
    app.processEvents(); time.sleep(0.01)
w.sel_ch.setCurrentIndex(1)
t0 = time.time()
while time.time() - t0 < 2:
    app.processEvents(); time.sleep(0.01)
print("rate pts", len(w.rate_curve.getData()[0] if w.rate_curve.getData()[0] is not None else []), "roi pts", len(w.roi_curve.getData()[0] if w.roi_curve.getData()[0] is not None else []), w.big_rate.text())
w.sel_ch.setCurrentIndex(0)
t0 = time.time()
while time.time() - t0 < 1:
    app.processEvents(); time.sleep(0.01)
print("roi pts ch A", len(w.roi_curve.getData()[0] if w.roi_curve.getData()[0] is not None else []), w.big_roi_rate.text())
print("dbg", w._cur, w.roi_on.isChecked(), w._roi_t0, w.roi_curve.isVisible(), w._rate_arrays(0)[3][-3:], w.chs[0])
w.toggle()
app.processEvents()
for root, _, fs in os.walk(out):
    print(root, sorted(fs))
j = [os.path.join(r, f) for r, _, fs in os.walk(out) for f in fs if f.endswith(".json")][0]
d = json.load(open(j))
print(d["status"], d["runtime_s"], d.get("csv_files"), d.get("csv_error"))
print(d["config"]["thresholds_mv"], d["config"]["edges"], d["config"]["roi_mv"])
d2 = w.get_settings()
w.apply_settings(d2)
print(d2["chA_threshold_mv"], d2["chB_threshold_mv"], d2["chB_edge"])


