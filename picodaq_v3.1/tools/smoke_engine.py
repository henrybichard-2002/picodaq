"""Engine smoke test (simulator, v3.0): per-channel thresholds + smooth time histogram."""
import sys, time, os
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from picodaq import daqcore as d

multi = len(sys.argv) > 1 and sys.argv[1] == "multi"
c = d.Config()
c.simulate = True
c.ch_enabled = [True, True, False, False]
c.ch_range = [8, 8, 8, 8]
c.ch_thr_mv = [50, 150, 40, 40]
c.roi_lo_mv = [100, 0, 0, 0]
c.roi_hi_mv = [300, 0, 0, 0]
c.multi_trigger = multi
e = d.Engine()
print("start:", e.start(c))
time.sleep(12)
e.stop()
s = e.stats()
print({k: s[k] for k in ("triggers", "multi_trigger_active") if k in s})
h = e.time_hist(0, True)
for ch in (0, 1):
    p = np.asarray(h["pulses"][ch], float)
    print("ch", ch, "pulses", int(p.sum()), "roi", int(np.asarray(h["roi"][ch]).sum()))
seen = np.asarray(h["seen"], float)
live = np.asarray(h["live_s"], float)
n = len(seen) // 25
bs = seen[:n * 25].reshape(n, 25).sum(1)
print("bins", len(seen), "0.25s seen mean %.1f var %.1f (Poisson ~ mean)" % (bs.mean(), bs.var()))
p0 = np.asarray(h["pulses"][0], float)[:n * 25].reshape(n, 25).sum(1)
print("ch0 pulses/0.25s mean %.1f var %.1f" % (p0.mean(), p0.var()))
print("live total %.2f s, run %.2f s" % (live.sum(), len(seen) * h["bin_s"]))
