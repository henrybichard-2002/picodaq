import os, sys, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pyqtgraph.Qt import QtWidgets
from picodaq import rate_gui

app = QtWidgets.QApplication([])
w = rate_gui.RateWindow()
w.sim.setChecked(True)
w.outdir.setText(os.path.join(os.environ["TEMP"], "prgui"))
w.panels[1].enabled.setChecked(True)
w.panels[0].roi_on.setChecked(True)
w.panels[1].thr.setValue(90)
w.toggle()
t0 = time.time()
while time.time() - t0 < 5:
    app.processEvents(); time.sleep(0.01)
w.panels[1].roi_on.setChecked(True)
w.tabs.setCurrentIndex(1)
t0 = time.time()
while time.time() - t0 < 3:
    app.processEvents(); time.sleep(0.01)
print([l.text() for pair in w.big for l in pair])
print("roi curve pts", [len(c.getData()[0]) if c.getData()[0] is not None else 0 for c in w.c_roi])
w.stop()
print(open(w.run.csv_path).read().splitlines()[-3:])
