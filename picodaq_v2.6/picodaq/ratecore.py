"""Shared PicoRate logic (console + GUI): multi-channel setup and rate-vs-time CSV output.

Each channel has its own range, coupling, polarity, threshold and pulse-height ROI. Channels trigger independently
(hardware OR-trigger). Output is one CSV (long format, one row per channel per bin).
"""
import json
import time
from datetime import datetime
from pathlib import Path

from . import daqcore
from .ratebin import RateBinner

RANGES_MV = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
RES_BITS = {8: 0, 12: 1, 14: 2, 15: 3, 16: 4}
LETTERS = "ABCD"

CH_DEFAULT = dict(enabled=False, range_mv=2000, threshold_mv=40.0, falling=False, ac=False, roi_lo=0.0, roi_hi=0.0)
DEFAULTS = dict(resolution=12, dt_ns=32.0, pre_ns=300.0, post_ns=3500.0, batch=500, max_batch_ms=50, merge_ns=100.0,
                bin=0.25, window=10.0, duration=0.0, out="runs", name="rate", notes="", simulate=False,
                sim_rate=100000.0, write_json=False,
                channels={"A": {**CH_DEFAULT, "enabled": True}, "B": dict(CH_DEFAULT), "C": dict(CH_DEFAULT),
                          "D": dict(CH_DEFAULT)})

CSV_COLS = ["channel", "t_mid_s", "bin_s", "rate_hz", "rate_err_hz", "rate_var_hz2", "roi_rate_hz", "roi_err_hz",
            "roi_var_hz2", "dead_frac"]


def merged(params):
    a = {**DEFAULTS, **params}
    given = params.get("channels", DEFAULTS["channels"])
    a["channels"] = {L: {**CH_DEFAULT, **given.get(L, {})} for L in LETTERS}
    return a


def make_config(a):
    ch = a["channels"]
    c = daqcore.Config()
    en = [bool(ch[L]["enabled"]) for L in LETTERS]
    c.ch_enabled = en
    c.ch_range = [RANGES_MV.index(int(ch[L]["range_mv"])) for L in LETTERS]
    c.ch_coupling = [0 if ch[L]["ac"] else 1 for L in LETTERS]
    c.ch_trig = en
    c.ch_thr_mv = [float(ch[L]["threshold_mv"]) for L in LETTERS]
    c.ch_rising = [not ch[L]["falling"] for L in LETTERS]
    c.ch_pre_ns = [a["pre_ns"]] * 4
    c.ch_post_ns = [a["post_ns"]] * 4
    c.ch_merge_ns = [a["merge_ns"]] * 4
    c.roi_lo_mv = [float(ch[L]["roi_lo"]) for L in LETTERS]
    c.roi_hi_mv = [float(ch[L]["roi_hi"]) for L in LETTERS]
    c.roi_mode = [1 if ch[L]["roi_hi"] > ch[L]["roi_lo"] else 0 for L in LETTERS]
    c.roi_t_lo_ns = [0.0] * 4
    c.roi_t_hi_ns = [0.0] * 4
    c.roi_poly = [[] for _ in LETTERS]
    c.multi_trigger = sum(en) > 1
    c.trigger_channel = en.index(True)
    c.resolution = RES_BITS[a["resolution"]]
    c.target_dt_ns, c.pre_ns, c.post_ns = a["dt_ns"], a["pre_ns"], a["post_ns"]
    c.batch, c.max_batch_ms = a["batch"], a["max_batch_ms"]
    c.filter = 0
    c.ph_bins, c.tot_bins = 256, 128
    c.save_waveforms = 0
    c.waveform_ring = 1
    c.simulate, c.sim_rate_hz = a["simulate"], a["sim_rate"]
    c.encoding = 3
    c.store_timestamps = False
    c.merge_ns = a["merge_ns"]
    c.output_path = ""
    return c


class RateRun:
    """One acquisition. Call poll() every ~20-50 ms; it appends every completed rate bin to the CSV."""

    def __init__(self, params):
        self.a = merged(params)
        self.eng = daqcore.Engine()
        self.csv = None
        self.start_dt = self.end_dt = None
        self.s = {}
        self.error = ""
        self.running = False
        self.channels = [i for i, L in enumerate(LETTERS) if self.a["channels"][L]["enabled"]]
        self._emitted = 0

    def start(self):
        a = self.a
        if not self.channels:
            self.error = "no channel enabled"
            return self.error
        out = Path(a["out"]); out.mkdir(parents=True, exist_ok=True)
        self.start_dt = datetime.now().astimezone()
        self.t_perf0 = time.perf_counter()
        self.base = out / f"{a['name']}_{self.start_dt.strftime('%Y%m%d_%H%M%S')}"
        err = self.eng.start(make_config(a))
        if err:
            self.error = err
            return err
        self.s = self.eng.stats()
        self.bin = RateBinner(self.eng, self.s.get("rearm_s", 0.0))
        self.csv_path = str(self.base) + "_rate.csv"
        self.csv = open(self.csv_path, "w", buffering=1)
        self.csv.write(",".join(CSV_COLS) + "\n")
        self.running = True
        self._emitted = 0
        return ""

    def set_threshold(self, ch, mv):
        self.a["channels"][LETTERS[ch]]["threshold_mv"] = float(mv)
        self.eng.set_threshold(ch, float(mv))

    def set_roi(self, ch, lo, hi):
        lo, hi = min(lo, hi), max(lo, hi)
        self.a["channels"][LETTERS[ch]]["roi_lo"], self.a["channels"][LETTERS[ch]]["roi_hi"] = lo, hi
        self.eng.set_roi(ch, lo, hi)

    def roi_on(self, ch):
        c = self.a["channels"][LETTERS[ch]]
        return c["roi_hi"] > c["roi_lo"]

    def bins(self, ch, final=False):
        return self.bin.bins(self.a["bin"], ch, final)

    def poll(self):
        self.s = self.eng.stats()
        if self.s["error"]:
            self.error = self.s["error"]
        self.bin.update()
        self._flush(False)

    def _flush(self, final):
        if not self.csv:
            return
        per = {c: self.bins(c, final) for c in self.channels}
        n = len(per[self.channels[0]]["t_mid"])
        for i in range(self._emitted, n):
            for c in self.channels:
                b = per[c]
                err, re = b["err"][i], b["roi_err"][i]
                roi = (f"{b['roi_rate'][i]:.4f},{re:.4f},{re * re:.4f}" if self.roi_on(c) else ",,")
                self.csv.write(f"{LETTERS[c]},{b['t_mid'][i]:.4f},{b['width'][i]:.4f},{b['rate'][i]:.4f},{err:.4f},"
                               f"{err * err:.4f},{roi},{b['dead'][i]:.4f}\n")
        self._emitted = max(self._emitted, n)

    def rolling(self, ch, roi=False):
        b = self.bins(ch)
        return RateBinner.rolling(b["t_mid"], b["width"], b["roi_rate" if roi else "rate"], self.a["window"])

    def stop(self):
        if not self.running:
            return
        self.eng.stop()
        self.end_dt = datetime.now().astimezone()
        self.s = self.eng.stats()
        self.running = False
        self.bin.update(partial=True)
        self._flush(True)
        self.csv.close()
        self.csv = None
        if self.a["write_json"]:
            Path(str(self.base) + "_run.json").write_text(json.dumps(self.summary(), indent=2, default=str))

    def runtime_s(self):
        return (self.end_dt - self.start_dt).total_seconds() if self.end_dt else time.perf_counter() - self.t_perf0

    def summary(self):
        s = self.s
        el = s.get("elapsed_s", 0.0)
        live_eff = max(s.get("live_s", 0.0) - s.get("seen", 0) * s.get("rearm_s", 0.0), 0.0)
        return {"start_time": self.start_dt.isoformat(timespec="milliseconds"),
                "end_time": self.end_dt.isoformat(timespec="milliseconds") if self.end_dt else None,
                "runtime_s": round(self.runtime_s(), 3), "acquisition_s": round(el, 3),
                "dead_time_fraction": round(1 - live_eff / el, 6) if el > 0 else None,
                "triggers_seen": s.get("seen", 0), "pulses": list(s.get("pulses", [])),
                "vetoed_retriggers": s.get("vetoed", 0), "multi_trigger_active": s.get("multi_trigger_active"),
                "rate_csv": self.csv_path, "settings": self.a}
