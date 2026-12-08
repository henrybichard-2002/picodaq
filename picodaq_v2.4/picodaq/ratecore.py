"""Shared PicoRate logic (console + GUI): engine setup, fixed-cadence rate bins, dead time, ROI, run summary."""
import json
import math
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from . import daqcore

RANGES_MV = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
RES_BITS = {8: 0, 12: 1, 14: 2, 15: 3, 16: 4}
ENC = {"16": 3, "32": 2, "64": 1}

DEFAULTS = dict(range_mv=2000, threshold_mv=40.0, falling=False, ac=False, resolution=12, dt_ns=32.0,
                pre_ns=300.0, post_ns=3500.0, batch=500, max_batch_ms=50, encoding="16", timestamps=False,
                no_pulses=False, bin=0.25, duration=0.0, out="runs", name="rate", notes="", simulate=False,
                sim_rate=100000.0, merge_ns=100.0, roi_lo=0.0, roi_hi=0.0, window=10.0)


def make_config(a, path):
    c = daqcore.Config()
    c.ch_enabled = [True, False, False, False]
    c.ch_range = [RANGES_MV.index(a["range_mv"])] * 4
    c.coupling = 0 if a["ac"] else 1
    c.resolution = RES_BITS[a["resolution"]]
    c.target_dt_ns, c.pre_ns, c.post_ns = a["dt_ns"], a["pre_ns"], a["post_ns"]
    c.trigger_channel, c.rising, c.threshold_mv = 0, not a["falling"], a["threshold_mv"]
    c.batch, c.max_batch_ms = a["batch"], a["max_batch_ms"]
    c.filter = 0
    c.ph_bins, c.tot_bins = 256, 128
    c.save_waveforms = 0
    c.waveform_ring = 1
    c.simulate, c.sim_rate_hz = a["simulate"], a["sim_rate"]
    c.encoding = ENC[a["encoding"]]
    c.store_timestamps = a["timestamps"]
    c.merge_ns = a["merge_ns"]
    c.output_path = path
    return c


class RateRun:
    """One acquisition. Call poll() every ~20-50 ms; it emits exactly one rate bin per `bin` seconds."""

    def __init__(self, params):
        self.a = {**DEFAULTS, **params}
        self.eng = daqcore.Engine()
        self.rows = []  # dicts, one per closed bin
        self.base = None
        self.start_dt = self.end_dt = None
        self.s = {}
        self.error = ""
        self.running = False

    # ---------------------------------------------------------------- control
    def start(self):
        a = self.a
        out = Path(a["out"]); out.mkdir(parents=True, exist_ok=True)
        self.start_dt = datetime.now().astimezone()  # taken before the (slow) hardware start
        self.t_perf0 = time.perf_counter()
        self.base = out / f"{a['name']}_{self.start_dt.strftime('%Y%m%d_%H%M%S')}"
        pdaq = "" if a["no_pulses"] else str(self.base) + ".pdaq"
        err = self.eng.start(make_config(a, pdaq))
        if err:
            self.error = err
            return err
        self.pdaq = pdaq
        self.running = True
        self.rows = []
        self._last = dict(t=0.0, seen=0, pul=0, live=0.0, roi=0, veto=0)
        self._next = a["bin"]
        self.roi = (a["roi_lo"], a["roi_hi"])
        self._roi_cum = 0
        self.s = self.eng.stats()
        self.write_summary("running")
        return ""

    def set_threshold(self, mv):
        self.a["threshold_mv"] = float(mv)
        self.eng.set_threshold(float(mv))

    def set_roi(self, lo, hi):
        self.roi = (min(lo, hi), max(lo, hi))
        self.a["roi_lo"], self.a["roi_hi"] = self.roi
        self._roi_cum = self._roi_counts()
        self._last["roi"] = self._roi_cum

    def _roi_counts(self):
        lo, hi = self.roi
        if hi <= lo:
            return 0
        h2, phmax, _ = self.eng.histogram2d(0)
        d = phmax / h2.shape[0]
        return int(h2[max(int(round(lo / d)), 0):max(int(round(hi / d)), 0)].sum(dtype=np.uint64))

    def spectrum(self):
        h2, phmax, tmax = self.eng.histogram2d(0)
        return h2.sum(1), phmax, h2, tmax

    # ------------------------------------------------------------------- poll
    def poll(self):
        """Returns the list of newly closed bins (possibly empty) and refreshes self.s."""
        s = self.s = self.eng.stats()
        if s["error"]:
            self.error = s["error"]
        new = []
        t = s["elapsed_s"]
        if t >= self._next and s["running"]:
            L = self._last
            dt = t - L["t"]
            pul = sum(s["pulses"])
            roi_cum = self._roi_counts() if self.roi[1] > self.roi[0] else 0
            dn = s["seen"] - L["seen"]
            dlive = s["live_s"] - L["live"]
            live_eff = max(dlive - dn * s["rearm_s"], 0.0)
            dead = min(1.0, max(0.0, 1.0 - live_eff / dt))
            row = dict(t_mid_s=L["t"] + dt / 2, bin_s=dt, triggers=dn, pulses=pul - L["pul"],
                       vetoed=s["vetoed"] - L["veto"], roi=roi_cum - L["roi"],
                       rate_hz=dn / dt, rate_err_hz=math.sqrt(dn) / dt,
                       corr_rate_hz=(dn / live_eff) if live_eff > 0.05 * dt else float("nan"),
                       pulse_rate_hz=(pul - L["pul"]) / dt, roi_rate_hz=(roi_cum - L["roi"]) / dt,
                       roi_err_hz=math.sqrt(max(roi_cum - L["roi"], 0)) / dt,
                       dead_frac=dead, dead_readout=min(1.0, max(0.0, 1.0 - dlive / dt)))
            self.rows.append(row)
            new.append(row)
            self._last = dict(t=t, seen=s["seen"], pul=pul, live=s["live_s"], roi=roi_cum, veto=s["vetoed"])
            while self._next <= t:
                self._next += self.a["bin"]
        return new

    def rolling(self, window=None, key="rate_hz", err="rate_err_hz"):
        """mean and std of the per-bin rates over the last `window` seconds."""
        w = window or self.a["window"]
        if not self.rows:
            return 0.0, 0.0, 0
        t_end = self.rows[-1]["t_mid_s"] + self.rows[-1]["bin_s"] / 2
        v = np.array([r[key] for r in self.rows if r["t_mid_s"] >= t_end - w], float)
        v = v[np.isfinite(v)]
        if not len(v):
            return 0.0, 0.0, 0
        return float(v.mean()), float(v.std(ddof=1)) if len(v) > 1 else 0.0, len(v)

    # ------------------------------------------------------------------- stop
    def stop(self):
        self.eng.stop()
        self.end_dt = datetime.now().astimezone()
        self.s = self.eng.stats()
        self.running = False
        self.write_summary("error: " + self.s["error"] if self.s["error"] else "completed")
        self.write_csv()

    def runtime_s(self):
        return (self.end_dt - self.start_dt).total_seconds() if self.end_dt else time.perf_counter() - self.t_perf0

    def write_csv(self):
        cols = ["t_mid_s", "bin_s", "triggers", "pulses", "vetoed", "roi", "rate_hz", "rate_err_hz", "corr_rate_hz",
                "roi_rate_hz", "roi_err_hz", "dead_frac", "dead_readout"]
        with open(str(self.base) + "_rate.csv", "w") as f:
            f.write(",".join(cols) + "\n")
            for r in self.rows:
                f.write(",".join(f"{r[c]:.4f}" if isinstance(r[c], float) else str(r[c]) for c in cols) + "\n")

    def summary(self, status):
        s, a = self.s, self.a
        el = s.get("elapsed_s", 0.0)
        live_eff = max(s.get("live_s", 0.0) - s.get("seen", 0) * s.get("rearm_s", 0.0), 0.0)
        rates = [r["rate_hz"] for r in self.rows]
        pulses = sum(s.get("pulses", [0]))
        return {
            "run_name": self.base.name,
            "start_time": self.start_dt.isoformat(timespec="milliseconds"),
            "end_time": self.end_dt.isoformat(timespec="milliseconds") if self.end_dt else None,
            "runtime_s": round(self.runtime_s(), 3), "acquisition_s": round(el, 3),
            "live_s": round(s.get("live_s", 0.0), 3), "live_after_rearm_s": round(live_eff, 3),
            "dead_time_fraction": round(1 - live_eff / el, 6) if el > 0 else None,
            "triggers_seen": s.get("seen", 0), "triggers_analysed": s.get("triggers", 0), "pulses": pulses,
            "vetoed_retriggers": s.get("vetoed", 0), "pileup_flagged": s.get("pileup", 0),
            "mean_tot_ns": round(s.get("tot_mean_ns", 0.0), 1),
            "mean_rate_hz": round(s.get("seen", 0) / el, 2) if el > 0 else None,
            "corrected_rate_hz": round(s.get("seen", 0) / live_eff, 2) if live_eff > 0 else None,
            "pulse_rate_hz": round(pulses / el, 2) if el > 0 else None,
            "peak_rate_hz": round(max(rates), 2) if rates else None,
            "min_rate_hz": round(min(rates), 2) if rates else None,
            "roi_mv": list(self.roi) if self.roi[1] > self.roi[0] else None,
            "rate_bin_s": a["bin"], "rate_csv": str(self.base) + "_rate.csv", "pulse_file": self.pdaq or None,
            "data_bytes": s.get("file_bytes", 0),
            "timing_s": {k: round(s.get(k, 0.0), 4) for k in ("t_runblock_s", "t_getvalues_s", "t_copy_s", "t_poll_s",
                                                              "readout_s", "acq_wait_s", "ana_busy_s")},
            "partial_batches": s.get("partial_batches", 0), "batches": s.get("batches", 0),
            "rearm_s_per_trigger": s.get("rearm_s", 0.0),
            "encoding": {"word_bits": s.get("enc_bits"), "max_adc": s.get("max_adc_spec"),
                         "amp_shift": s.get("amp_shift")},
            "settings": a, "notes": a["notes"], "status": status,
        }

    def write_summary(self, status):
        Path(str(self.base) + "_summary.json").write_text(json.dumps(self.summary(status), indent=2, default=str))
