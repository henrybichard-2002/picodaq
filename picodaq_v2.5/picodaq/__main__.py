"""Entry point:  PicoDAQ.exe            -> GUI
                PicoDAQ.exe export run.pdaq [out.npz|out.csv]  -> convert a recording"""
import sys


def export(path, out=None):
    from .decode import export_csv, export_npz, load

    run = load(path)
    out = out or path.rsplit(".", 1)[0] + ".npz"
    (export_csv if out.endswith(".csv") else export_npz)(run, out)
    print(f"{len(run.pulses['event'])} pulses, {len(run.waveforms['event'])} waveforms -> {out}")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "export":
        export(*sys.argv[2:4])
    else:
        from .gui import main
        main()
