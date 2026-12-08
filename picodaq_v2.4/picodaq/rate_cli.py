"""PicoRate: lean console DAQ. Live rate, compact pulse words, rate-vs-time CSV and a run summary.

No waveforms: the whole C++ pipeline is tuned for throughput (100 kHz+). Use PicoRateGUI for a simple window.
"""
import argparse
import sys
import time

from .ratecore import DEFAULTS, ENC, RANGES_MV, RES_BITS, RateRun


def parse(argv=None):
    d = DEFAULTS
    a = argparse.ArgumentParser(prog="PicoRate", description=__doc__)
    a.add_argument("--range-mv", type=int, default=d["range_mv"], choices=RANGES_MV)
    a.add_argument("--threshold-mv", type=float, default=d["threshold_mv"], help="trigger/pulse threshold magnitude")
    a.add_argument("--falling", action="store_true", help="falling-edge trigger (negative pulses)")
    a.add_argument("--ac", action="store_true", help="AC coupling (default DC)")
    a.add_argument("--resolution", type=int, default=d["resolution"], choices=list(RES_BITS))
    a.add_argument("--dt-ns", type=float, default=d["dt_ns"], help="target sample interval (coarse = faster)")
    a.add_argument("--pre-ns", type=float, default=d["pre_ns"])
    a.add_argument("--post-ns", type=float, default=d["post_ns"], help="window after trigger; must cover the pulse")
    a.add_argument("--batch", type=int, default=d["batch"], help="captures per rapid-block batch")
    a.add_argument("--max-batch-ms", type=int, default=d["max_batch_ms"], help="flush partial batches")
    a.add_argument("--merge-ns", type=float, default=d["merge_ns"], help="re-triggers within this gap of a pulse are vetoed")
    a.add_argument("--encoding", choices=list(ENC), default=d["encoding"], help="packed pulse word size in bits")
    a.add_argument("--timestamps", action="store_true", help="also store per-pulse timestamps (larger files)")
    a.add_argument("--no-pulses", action="store_true", help="rate only, do not write the pulse file")
    a.add_argument("--roi-lo", type=float, default=0.0, help="ROI lower pulse height (mV)")
    a.add_argument("--roi-hi", type=float, default=0.0, help="ROI upper pulse height (mV); 0 = no ROI")
    a.add_argument("--window", type=float, default=d["window"], help="rolling-average window (s)")
    a.add_argument("--bin", type=float, default=d["bin"], help="rate-vs-time bin width in seconds")
    a.add_argument("--duration", type=float, default=0, help="stop after N seconds (0 = until q / Ctrl-C)")
    a.add_argument("--out", default=d["out"], help="output directory")
    a.add_argument("--name", default=d["name"], help="run file prefix")
    a.add_argument("--notes", default="", help="notes stored in the summary json")
    a.add_argument("--simulate", action="store_true", help="synthetic pulses, no scope needed")
    a.add_argument("--sim-rate", type=float, default=100000.0)
    return a.parse_args(argv)


def fmt_rate(r):
    return f"{r / 1e3:8.3f} kHz" if r >= 1e3 else f"{r:8.1f}  Hz"


def main(argv=None):
    a = vars(parse(argv))
    run = RateRun(a)
    err = run.start()
    if err:
        print("Start failed:", err, file=sys.stderr)
        return 1
    print(f"PicoRate running -> {run.base}.*   (press q or Ctrl-C to stop)")
    try:
        import msvcrt
    except ImportError:
        msvcrt = None
    try:
        while True:
            time.sleep(0.02)
            run.poll()
            s = run.s
            m, sd, n = run.rolling()
            if run.rows:
                r = run.rows[-1]
                line = (f"\r t={s['elapsed_s']:7.1f}s  rate {fmt_rate(m)} +/- {sd:7.1f} ({n} bins)  "
                        f"corr {fmt_rate(r['corr_rate_hz'])}  seen {s['seen']:>11,d}  dead {100 * r['dead_frac']:5.1f}%  "
                        f"veto {s['vetoed']:>7,d}  buf {s['full_depth']:>2d} ")
                sys.stdout.write(line); sys.stdout.flush()
            if run.error:
                print("\nERROR:", run.error); break
            if a["duration"] and s["elapsed_s"] >= a["duration"]:
                break
            if msvcrt and msvcrt.kbhit() and msvcrt.getwch().lower() == "q":
                break
    except KeyboardInterrupt:
        pass
    run.stop()
    print()
    sm = run.summary("done")
    print("---- run summary ----")
    print(f" start / end    {sm['start_time']}  ->  {sm['end_time']}   runtime {sm['runtime_s']} s")
    print(f" live           {sm['live_s']} s armed, dead {100 * (sm['dead_time_fraction'] or 0):.2f}% (incl. re-arm)")
    print(f" triggers       {sm['triggers_seen']:,} seen / {sm['pulses']:,} pulses / {sm['vetoed_retriggers']:,} vetoed")
    print(f" rate           mean {sm['mean_rate_hz']} Hz, dead-time corrected {sm['corrected_rate_hz']} Hz")
    print(f" peak/min rate  {sm['peak_rate_hz']} / {sm['min_rate_hz']} Hz   (bin {a['bin']} s)")
    t = sm["timing_s"]
    print(f" timing         readout {t['readout_s']}s (GetValues {t['t_getvalues_s']}s, copy {t['t_copy_s']}s), "
          f"RunBlock {t['t_runblock_s']}s, acq blocked {t['acq_wait_s']}s")
    print(f" files          {sm['rate_csv']}\n                {run.base}_summary.json" +
          (f"\n                {sm['pulse_file']} ({sm['data_bytes'] / 1e6:.2f} MB)" if sm["pulse_file"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
