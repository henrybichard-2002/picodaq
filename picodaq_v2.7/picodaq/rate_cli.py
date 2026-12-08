"""PicoRate: lean console DAQ. Live rate per channel, writes only rate vs time (total + ROI, with errors) to CSV.

Channel option: --ch LETTER[:key=value,...]   keys: range (mV), thr (mV), falling, ac, roi=LO-HI (mV)
Example: PicoRate --ch A:range=1000,thr=50,roi=200-600 --ch B:range=2000,thr=100,falling --duration 600
"""
import argparse
import sys
import time

from .ratecore import DEFAULTS, LETTERS, RANGES_MV, RateRun


def parse_ch(specs):
    chs = {}
    for spec in specs or ["A"]:
        name, _, rest = spec.partition(":")
        name = name.strip().upper()
        if name not in LETTERS:
            raise SystemExit(f"bad channel '{name}' (use A-D)")
        c = dict(enabled=True, range_mv=2000, threshold_mv=40.0, falling=False, ac=False, roi_lo=0.0, roi_hi=0.0)
        for kv in filter(None, rest.split(",")):
            k, _, v = kv.partition("=")
            k = k.strip().lower()
            if k == "range":
                c["range_mv"] = int(float(v))
                if c["range_mv"] not in RANGES_MV:
                    raise SystemExit(f"range must be one of {RANGES_MV}")
            elif k in ("thr", "threshold"):
                c["threshold_mv"] = float(v)
            elif k == "falling":
                c["falling"] = True
            elif k == "ac":
                c["ac"] = True
            elif k == "roi":
                lo, _, hi = v.partition("-")
                c["roi_lo"], c["roi_hi"] = float(lo), float(hi)
            else:
                raise SystemExit(f"unknown channel key '{k}'")
        chs[name] = c
    return chs


def parse(argv=None):
    d = DEFAULTS
    a = argparse.ArgumentParser(prog="PicoRate", description=__doc__, epilog="See PicoRate_settings.txt for every setting.",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--ch", action="append", help="channel spec, repeat for several channels (default A)")
    a.add_argument("--resolution", type=int, default=d["resolution"], choices=[8, 12, 14, 15, 16])
    a.add_argument("--dt-ns", type=float, default=d["dt_ns"], help="target sample interval (coarse = faster)")
    a.add_argument("--pre-ns", type=float, default=d["pre_ns"])
    a.add_argument("--post-ns", type=float, default=d["post_ns"], help="window after trigger; must cover the pulse")
    a.add_argument("--batch", type=int, default=d["batch"], help="captures per rapid-block batch")
    a.add_argument("--max-batch-ms", type=int, default=d["max_batch_ms"])
    a.add_argument("--merge-ns", type=float, default=d["merge_ns"], help="re-triggers within this gap of a pulse are vetoed")
    a.add_argument("--window", type=float, default=d["window"], help="rolling-average window (s)")
    a.add_argument("--bin", type=float, default=d["bin"], help="rate bin width in seconds (multiple of 0.01)")
    a.add_argument("--duration", type=float, default=0, help="stop after N seconds (0 = until q / Ctrl-C)")
    a.add_argument("--out", default=d["out"], help="output directory")
    a.add_argument("--name", default=d["name"], help="file prefix")
    a.add_argument("--json", action="store_true", help="also write a small run json (settings, start/end time)")
    a.add_argument("--simulate", action="store_true", help="synthetic pulses, no scope needed")
    a.add_argument("--sim-rate", type=float, default=100000.0)
    p = vars(a.parse_args(argv))
    p["channels"] = parse_ch(p.pop("ch"))
    p["write_json"] = p.pop("json")
    return p


def fmt_rate(r):
    return f"{r / 1e3:8.3f} kHz" if r >= 1e3 else f"{r:8.1f}  Hz"


def main(argv=None):
    a = parse(argv)
    run = RateRun(a)
    err = run.start()
    if err:
        print("Start failed:", err, file=sys.stderr)
        return 1
    print(f"PicoRate running -> {run.csv_path}   (press q or Ctrl-C to stop)")
    try:
        import msvcrt
    except ImportError:
        msvcrt = None
    try:
        while True:
            time.sleep(0.05)
            run.poll()
            s = run.s
            parts = []
            for c in run.channels:
                m, sd, _ = run.rolling(c)
                txt = f"{LETTERS[c]} {fmt_rate(m)}+/-{sd:6.1f}"
                if run.roi_on(c):
                    m2, sd2, _ = run.rolling(c, roi=True)
                    txt += f" ROI {fmt_rate(m2)}+/-{sd2:6.1f}"
                parts.append(txt)
            sys.stdout.write(f"\r t={s['elapsed_s']:7.1f}s  " + " | ".join(parts) + f"  buf {s['full_depth']}/2 ")
            sys.stdout.flush()
            if run.error:
                print("\nERROR:", run.error); break
            if a["duration"] and s["elapsed_s"] >= a["duration"]:
                break
            if msvcrt and msvcrt.kbhit() and msvcrt.getwch().lower() == "q":
                break
    except KeyboardInterrupt:
        pass
    run.stop()
    sm = run.summary()
    print(f"\n start {sm['start_time']}  end {sm['end_time']}  runtime {sm['runtime_s']} s  "
          f"dead {100 * (sm['dead_time_fraction'] or 0):.2f}%\n rate csv: {run.csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
