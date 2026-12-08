"""Run bookkeeping: run folder, run .json, safety backups of the .pdaq and the CSV export (v2.7 outputs)."""
import json
import shutil
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from . import settings as S
from .settings import ENCODINGS


class RunRecorder:
    """One run: created at Start, finished at Stop. Writes <folder>/<prefix>_<stamp>/<prefix>_<stamp>.{pdaq,json,csv}."""

    def __init__(self, d, notes, status_cb=None):
        self.d = dict(d)
        self.notes = notes
        self.status = status_cb or (lambda msg: None)
        self.start_dt = datetime.now().astimezone()
        self.start_perf = time.perf_counter()
        self.stamp = self.start_dt.strftime("%Y%m%d_%H%M%S")
        base = f"{d['prefix']}_{self.stamp}"
        self.dir = Path(d["folder"]) / base
        self.dir.mkdir(parents=True, exist_ok=True)
        self.json_path = self.dir / f"{base}.json"
        self.data_path = self.dir / f"{base}.pdaq" if d["record"] else None
        self.backup_files = []
        self._backup_last_mb = 0.0
        self.info = None
        self.finished = False

    def config(self):
        meta = S.run_meta(self.d, self.stamp)
        return S.make_config(self.d, str(self.data_path) if self.data_path else "", json.dumps(meta, default=str)), meta

    def began(self, cfg, meta):
        self.info = {
            "run_name": self.json_path.stem,
            "data_file": cfg.output_path or None,
            "start_time": self.start_dt.isoformat(timespec="milliseconds"),
            "start_unix": self.start_dt.timestamp(),
            "acquisition_start_time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "end_time": None, "runtime_s": None,
            "settings": dict(self.d),
            "encoding": ENCODINGS[cfg.encoding],
            "config": meta,
            "notes": self.notes,
            "status": "running",
            "picodaq_version": "3.0",
        }
        self.write_json()

    def write_json(self):
        try:
            tmp = self.json_path.with_name(self.json_path.name + ".tmp")
            tmp.write_text(json.dumps(self.info, indent=2, default=str), encoding="utf-8")
            tmp.replace(self.json_path)
        except OSError as ex:
            self.status(f"Could not write run json: {ex}")

    def refresh(self, d, notes):
        """Update settings / notes in the run json while running (Save settings during a run)."""
        if self.info is None:
            return
        self.info["settings"] = dict(d)
        self.info["notes"] = notes
        self.write_json()

    def backup(self, stats):
        threshold_mb = self.d["backup_mb"]
        size_mb = int(stats.get("file_bytes", 0)) / 1e6
        if threshold_mb <= 0 or self.data_path is None or size_mb < threshold_mb:
            return
        if size_mb - self._backup_last_mb < threshold_mb or not self.data_path.exists():
            return
        dst = self.data_path.with_name(f"{self.data_path.stem}_backup_{datetime.now():%Y%m%d_%H%M%S}.pdaq")
        try:
            shutil.copy2(self.data_path, dst)
            self._backup_last_mb = size_mb
            self.backup_files.append(str(dst))
            if self.info is not None:
                self.info["backup_files"] = list(self.backup_files)
                self.write_json()
            self.status(f"Safety backup: {dst.name}")
        except OSError as ex:
            self.status(f"Safety backup failed: {ex}")

    def finish(self, end_dt, end_perf, stats, binner, d, notes, roi_t0, rolling, engine=None):
        """Final run json. `rolling`: dict from RatePanel.rolling_summary; with `engine` and histogram_csv the CSVs
        are written too."""
        if self.info is None or self.finished:
            return
        self.finished = True
        s = stats
        info = self.info
        info.update({
            "end_time": end_dt.isoformat(timespec="milliseconds"),
            "end_unix": end_dt.timestamp(),
            "runtime_s": round(end_perf - self.start_perf, 3),
            "acquisition_s": round(s["elapsed_s"], 3),
            "live_s": round(s["live_s"], 3),
            "dead_time_fraction": round(1 - s["live_s"] / s["elapsed_s"], 6) if s["elapsed_s"] > 0 else None,
            "triggers": s["triggers"], "triggers_seen": s["seen"], "retriggers_vetoed": s["vetoed"],
            "pileup_flagged": s["pileup"], "pulses_per_channel": list(s["pulses"]),
            "data_bytes": s["file_bytes"], "waveforms_dropped": s["waves_dropped"],
            "partial_batches": s["partial_batches"],
            "analysis_busy_s": round(s["ana_busy_s"], 3), "acq_blocked_s": round(s["acq_wait_s"], 3),
            "encoding_params": {"word_bits": s["enc_bits"], "max_adc": s["max_adc_spec"], "amp_shift": s["amp_shift"]},
            "backup_files": list(self.backup_files),
            "settings_at_end": dict(d),
            "notes": notes,
            "run_folder": str(self.dir),
            "status": "error: " + s["error"] if s["error"] else "completed",
        })
        view = d["view_channel"]
        for k, v in rolling.items():
            info[k] = {**v, "channel": S.CH_NAMES[view]}
        for ch in S.enabled_channels(d):
            h = binner.window(d["rolling_window_s"], ch)
            info.setdefault("final_window_rates", {})[S.CH_NAMES[ch]] = {
                "window_s": d["rolling_window_s"], "rate_hz": None if not np.isfinite(h["rate"]) else round(h["rate"], 3),
                "err_hz": None if not np.isfinite(h["err"]) else round(h["err"], 3),
                "roi_rate_hz": None if not np.isfinite(h["roi_rate"]) else round(h["roi_rate"], 3),
                "roi_err_hz": None if not np.isfinite(h["roi_err"]) else round(h["roi_err"], 3)}
        if engine is not None and d["histogram_csv"]:
            try:
                info["csv_files"] = self.export_csv(binner, d, roi_t0, engine)
            except Exception as ex:  # never lose the run json because of an export problem
                info["csv_error"] = str(ex)
        self.write_json()
        self.status(f"Run info written to {self.json_path}")

    def export_csv(self, binner, d, roi_t0, engine):
        """Per-channel spectra, 2D PH x ToT matrix, area spectrum and rate-vs-time CSVs into the run folder."""
        base = self.json_path.stem
        files = []
        for ch in S.enabled_channels(d):
            n = S.CH_NAMES[ch]
            c = S.channel(d, ch)
            thr = abs(c["threshold_mv"])
            h2, phmax, tmax, phoff = engine.histogram2d(ch)
            h2 = np.asarray(h2)
            nph, nt = h2.shape
            dph, dt = phmax / nph, tmax / nt
            php, tp = h2.sum(1), h2.sum(0)

            def save(suffix, cols, header, fmt):
                p = self.dir / f"{base}_ch{n}_{suffix}.csv"
                np.savetxt(p, np.column_stack(cols), delimiter=",", header=header, comments="", fmt=fmt)
                files.append(p.name)

            kp = int(np.flatnonzero(php)[-1]) + 1 if php.any() else 1
            kt = int(np.flatnonzero(tp)[-1]) + 1 if tp.any() else 1
            save("ph", [np.arange(kp) * dph + phoff, (np.arange(kp) + 1) * dph + phoff, php[:kp]],
                 "ph_lo_mv,ph_hi_mv,counts", ["%.4f", "%.4f", "%d"])
            save("tot", [np.arange(kt) * dt, (np.arange(kt) + 1) * dt, tp[:kt]], "tot_lo_ns,tot_hi_ns,counts",
                 ["%.4f", "%.4f", "%d"])
            ii, jj = np.nonzero(h2)
            save("ph_tot", [ii * dph + phoff, jj * dt, h2[ii, jj]], "ph_lo_mv,tot_lo_ns,counts", ["%.4f", "%.4f", "%d"])
            if len(ii):
                a = 0.5 * (jj + 0.5) * dt * np.maximum((ii + 0.5) * dph + phoff - thr, 0)
                cnt, edges = np.histogram(a, bins=200, weights=h2[ii, jj].astype(float),
                                          range=(0, max(float(a.max()), 1.0)))
                save("area", [edges[:-1], edges[1:], cnt], "area_lo_mVns,area_hi_mVns,counts", ["%.4f", "%.4f", "%.0f"])
            b = binner.bins(d["csv_rate_bin_s"], ch, final=True)
            nan = np.full(len(b["t_mid"]), np.nan)
            if c["roi_enabled"]:
                rr = np.where(b["t_mid"] - b["width"] / 2 >= roi_t0[ch] - 1e-9, b["roi_rate"], np.nan)
                re = np.where(np.isfinite(rr), b["roi_err"], np.nan)
            else:
                rr, re = nan, nan
            save("rate", [b["t_mid"], b["width"], b["rate"], b["err"], b["err"] ** 2, rr, re, re ** 2, b["dead"]],
                 "t_mid_s,bin_s,rate_hz,rate_err_hz,rate_var_hz2,roi_rate_hz,roi_err_hz,roi_var_hz2,dead_frac",
                 ["%.4f"] * 9)
        return files
