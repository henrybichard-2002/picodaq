"""PicoRate: lean console DAQ. Live rate, 16-bit compact pulse words, rate-vs-time CSV and a run summary.

No GUI and no waveforms: the whole C++ pipeline is tuned for throughput (100 kHz+).
"""
import argparse
import json
import math
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from . import daqcore

RANGES_MV = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
RES_BITS = {8: 0, 12: 1, 14: 2, 15: 3, 16: 4}
ENC = {"16": 3, "32": 2, "64": 1}


def parse():
    a = argparse.ArgumentParser(prog="PicoRate", description=__doc__)
    a.add_argument("--range-mv", type=int, default=2000, choices=RANGES_MV, help="channel A range (default 2000)")
    a.add_argument("--threshold-mv", type=float, default=40.0, help="trigger/pulse threshold magnitude")
    a.add_argument("--falling", action="store_true", help="falling-edge trigger (negative pulses)")
    a.add_argument("--ac", action="store_true", help="AC coupling (default DC)")
    a.add_argument("--resolution", type=int, default=12, choices=list(RES_BITS))
    a.add_argument("--dt-ns", type=float, default=32.0, help="target sample interval (coarse = faster)")
    a.add_argument("--pre-ns", type=float, default=300.0)
    a.add_argument("--post-ns", type=float, default=3500.0, help="window after trigger; must cover the pulse")
    a.add_argument("--batch", type=int, default=5000, help="captures per rapid-block batch (bigger = less dead time)")
    a.add_argument("--max-batch-ms", type=int, default=50, help="flush partial batches so the rate stays live")
    a.add_argument("--encoding", choices=list(ENC), default="16", help="packed pulse word size in bits")
    a.add_argument("--timestamps", action="store_true", help="also store per-pulse timestamps (larger files)")
    a.add_argument("--no-pulses", action="store_true", help="rate only, do not write the pulse file")
    a.add_argument("--bin", type=float, default=0.25, help="rate-vs-time bin width in seconds")
    a.add_argument("--duration", type=float, default=0, help="stop after N seconds (0 = until q / Ctrl-C)")
    a.add_argument("--out", default="runs", help="output directory")
    a.add_argument("--name", default="rate", help="run file prefix")
    a.add_argument("--notes", default="", help="notes stored in the summary json")
    a.add_argument("--simulate", action="store_true", help="synthetic pulses, no scope needed")
    a.add_argument("--sim-rate", type=float, default=100000.0)
    return a.parse_args()


def make_config(a, path):
    c = daqcore.Config()
    c.ch_enabled = [True, False, False, False]
    c.ch_range = [RANGES_MV.index(a.range_mv)] * 4
    c.coupling = 0 if a.ac else 1
    c.resolution = RES_BITS[a.resolution]
    c.target_dt_ns, c.pre_ns, c.post_ns = a.dt_ns, a.pre_ns, a.post_ns
    c.trigger_channel, c.rising, c.threshold_mv = 0, not a.falling, a.threshold_mv
    c.batch, c.max_batch_ms = a.batch, a.max_batch_ms
    c.filter = 0
    c.ph_bins, c.tot_bins = 256, 128
    c.save_waveforms = 0
    c.waveform_ring = 1
    c.simulate, c.sim_rate_hz = a.simulate, a.sim_rate
    c.encoding = ENC[a.encoding]
    c.store_timestamps = a.timestamps
    c.output_path = path
    return c


def fmt_rate(r):
    return f"{r / 1e3:8.3f} kHz" if r >= 1e3 else f"{r:8.1f}  Hz"


def main():
    a = parse()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = out / f"{a.name}_{stamp}"
    pdaq = "" if a.no_pulses else str(base) + ".pdaq"
    cfg = make_config(a, pdaq)
    eng = daqcore.Engine()
    err = eng.start(cfg)
    if err:
        print("Start failed:", err, file=sys.stderr)
        return 1
    start = datetime.now().astimezone()
    print(f"PicoRate running -> {base}.*   (press q or Ctrl-C to stop)")

    rows = []                      # t_end, triggers, pulses, live_s
    hist = [(0.0, 0, 0.0)]         # (t, triggers, live) for sliding window
    last_bin = (0.0, 0, 0, 0.0)
    bin_next = a.bin
    win = 1.0
    peak = 0.0
    try:
        import msvcrt
    except ImportError:
        msvcrt = None
    try:
        while True:
            time.sleep(0.05)
            s = eng.stats()
            t, trig = s["elapsed_s"], s["triggers"]
            pul = sum(s["pulses"])
            hist.append((t, trig, s["live_s"]))
            while len(hist) > 2 and hist[1][0] < t - win:
                hist.pop(0)
            if t >= bin_next:
                dt = t - last_bin[0]
                dn = trig - last_bin[1]
                live = s["live_s"] - last_bin[3]
                rows.append((round(last_bin[0] + dt / 2, 4), dt, dn, pul - last_bin[2],
                             dn / dt, math.sqrt(dn) / dt, 1 - min(1.0, live / dt)))
                last_bin = (t, trig, pul, s["live_s"])
                bin_next = t + a.bin
            t0, n0, l0 = hist[0]
            w = max(t - t0, 1e-9)
            n = trig - n0
            rate, rerr = n / w, math.sqrt(n) / w
            peak = max(peak, rate)
            dead = 100 * (1 - min(1.0, (s["live_s"] - l0) / w))
            line = (f"\r t={t:7.1f}s  rate {fmt_rate(rate)} +/- {rerr:7.1f}  total {trig:>12,d}  "
                    f"pulses {pul:>12,d}  dead {dead:5.1f}%  buf {s['full_depth']:>3d}  "
                    f"{s['file_bytes'] / 1e6:7.2f} MB ")
            sys.stdout.write(line); sys.stdout.flush()
            if s["error"]:
                print("\nERROR:", s["error"]); break
            if a.duration and t >= a.duration:
                break
            if msvcrt and msvcrt.kbhit() and msvcrt.getwch().lower() == "q":
                break
    except KeyboardInterrupt:
        pass
    s = eng.stats()
    eng.stop()
    s = eng.stats()
    end = datetime.now().astimezone()
    print()

    with open(str(base) + "_rate.csv", "w") as f:
        f.write("t_mid_s,bin_s,triggers,pulses,rate_hz,rate_err_hz,dead_frac\n")
        for r in rows:
            f.write(f"{r[0]},{r[1]:.4f},{r[2]},{r[3]},{r[4]:.2f},{r[5]:.2f},{r[6]:.4f}\n")

    el = s["elapsed_s"]
    mean = s["triggers"] / el if el > 0 else 0.0
    rates = [r[4] for r in rows]
    summary = {
        "run_name": base.name, "start_time": start.isoformat(timespec="seconds"),
        "end_time": end.isoformat(timespec="seconds"), "runtime_s": round(end.timestamp() - start.timestamp(), 3),
        "acquisition_s": round(el, 3), "live_s": round(s["live_s"], 3),
        "dead_time_fraction": round(1 - s["live_s"] / el, 6) if el > 0 else None,
        "triggers": s["triggers"], "pulses": sum(s["pulses"]),
        "mean_rate_hz": round(mean, 2),
        "mean_rate_err_hz": round(math.sqrt(s["triggers"]) / el, 2) if el > 0 else None,
        "live_corrected_rate_hz": round(s["triggers"] / s["live_s"], 2) if s["live_s"] > 0 else None,
        "peak_rate_hz": round(max(rates), 2) if rates else None,
        "min_rate_hz": round(min(rates), 2) if rates else None,
        "rate_bin_s": a.bin, "rate_csv": str(base) + "_rate.csv", "pulse_file": pdaq or None,
        "data_bytes": s["file_bytes"],
        "bytes_per_trigger": round(s["file_bytes"] / s["triggers"], 3) if s["triggers"] else None,
        "acq_blocked_s": round(s["acq_wait_s"], 3), "analysis_busy_s": round(s["ana_busy_s"], 3),
        "partial_batches": s["partial_batches"], "batches": s["batches"],
        "encoding": {"word_bits": s["enc_bits"], "max_adc": s["max_adc_spec"], "amp_shift": s["amp_shift"]},
        "settings": vars(a), "notes": a.notes,
        "status": "error: " + s["error"] if s["error"] else "completed",
    }
    Path(str(base) + "_summary.json").write_text(json.dumps(summary, indent=2, default=str))

    print("---- run summary ----")
    print(f" runtime        {summary['runtime_s']} s   (live {summary['live_s']} s, dead {100 * (summary['dead_time_fraction'] or 0):.2f}%)")
    print(f" triggers       {s['triggers']:,}   mean rate {fmt_rate(mean)} +/- {summary['mean_rate_err_hz']}")
    print(f" peak/min rate  {summary['peak_rate_hz']} / {summary['min_rate_hz']} Hz  ({a.bin}s bins)")
    print(f" pulse data     {s['file_bytes'] / 1e6:.2f} MB  ({summary['bytes_per_trigger']} B/trigger)")
    print(f" files          {base}_summary.json, _rate.csv" + (", .pdaq" if pdaq else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
