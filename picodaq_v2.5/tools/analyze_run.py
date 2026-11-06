"""Inspect a PicoDAQ recording.

    python tools/analyze_run.py run.pdaq                 # summary
    python tools/analyze_run.py run.pdaq --plot          # rate, PH, ToT, PH-vs-ToT, area, waveforms
    python tools/analyze_run.py run.pdaq --csv out.csv   # pulse table
    python tools/analyze_run.py run.pdaq --npz out.npz
"""
import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from picodaq.decode import export_csv, export_npz, load  # noqa: E402


def summary(run):
    h, f = run.header, run.footer
    print(f"channels {run.channels}  dt {h['dt_ns']} ns  window {h['n_samples']} samples "
          f"({h['pre_samples']} pre)  threshold {h['threshold_mv']} mV  rising={h['rising']}")
    print(f"duration {run.duration_s:.2f} s  pulses {len(run.pulses['event'])}  "
          f"waveforms {len(run.waveforms['event'])}  footer {f}")
    for c in run.channels:
        s = run.select(c)
        if len(s["event"]):
            hh = s["height_mv"]
            print(f"  ch {'ABCD'[c]}: {len(hh)} pulses, PH mean {hh.mean():.1f} mV, median {np.median(hh):.1f} mV, "
                  f"max {hh.max():.1f} mV, mean ToT {s['tot_ns'].mean():.1f} ns")


def plot(run, channel, bin_s):
    import matplotlib.pyplot as plt

    s = run.select(channel)
    thr = abs(run.header.get("thresholds_mv", [run.header["threshold_mv"]] * 4)[channel])
    fig, ax = plt.subplots(2, 3, figsize=(15, 8))
    t, r, e = run.rate(bin_s, channel)
    ax[0, 0].errorbar(t, r, e, fmt="o-", ms=3)
    ax[0, 0].set(xlabel="Time (s)", ylabel="Rate (Hz)", title="Rate (Poisson errors)")
    ax[0, 1].hist(s["height_mv"], 200, color="#2b5c8f")
    ax[0, 1].axvline(thr, color="r", ls="--", label="threshold")
    ax[0, 1].set(xlabel="Pulse height (mV)", ylabel="Counts", title="Pulse height")
    ax[0, 1].legend()
    ax[0, 2].hist(s["tot_ns"], 200, color="#c85a28")
    ax[0, 2].set(xlabel="ToT (ns)", ylabel="Counts", title="Time over threshold")
    hm = ax[1, 0].hist2d(s["height_mv"], s["tot_ns"], 150, cmin=1, cmap="viridis")
    fig.colorbar(hm[3], ax=ax[1, 0])
    ax[1, 0].axvline(thr, color="r", ls="--")
    ax[1, 0].set(xlabel="Pulse height (mV)", ylabel="ToT (ns)", title="PH vs ToT")
    area = 0.5 * s["tot_ns"] * np.maximum(s["height_mv"] - thr, 0)
    ax[1, 1].hist(area, 200, color="g")
    ax[1, 1].set(xlabel="Area over threshold (mV ns)", ylabel="Counts", title="0.5 * ToT * (PH - thr)")
    w = run.waveforms
    m = w["channel"] == channel
    if m.any():
        tx = run.waveform_time_ns()
        for y in w["mv"][m][:20]:
            ax[1, 2].plot(tx, y, lw=0.7, alpha=0.6)
        ax[1, 2].axhline(thr if run.header["rising"] else -thr, color="r", ls="--")
        ax[1, 2].axvline(0, color="g", ls="--")
    ax[1, 2].set(xlabel="Time rel. trigger (ns)", ylabel="mV", title="Waveforms")
    for a in ax.flat:
        a.minorticks_on()
        a.grid(True, which="major", alpha=0.5)
        a.grid(True, which="minor", alpha=0.2)
    fig.tight_layout()
    plt.show()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--plot", action="store_true")
    ap.add_argument("--channel", type=int, default=None, help="0=A .. 3=D (default: first recorded)")
    ap.add_argument("--bin", type=float, default=1.0, help="rate bin width in s")
    ap.add_argument("--csv")
    ap.add_argument("--npz")
    a = ap.parse_args()
    run = load(a.file)
    summary(run)
    if a.csv:
        export_csv(run, a.csv)
    if a.npz:
        export_npz(run, a.npz)
    if a.plot:
        plot(run, a.channel if a.channel is not None else run.channels[0], a.bin)
