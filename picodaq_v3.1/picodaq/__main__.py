"""Entry point:  PicoDAQ.exe            -> GUI
                PicoDAQ.exe export run.pdaq [out.npz|out.csv]  -> convert a recording
                PicoDAQ.exe settings-help -> print the settings reference"""
import sys


def export(path, out=None):
    from .decode import export_csv, export_npz, load

    run = load(path)
    out = out or path.rsplit(".", 1)[0] + ".npz"
    (export_csv if out.endswith(".csv") else export_npz)(run, out)
    print(f"{len(run.pulses['event'])} pulses, {len(run.waveforms['event'])} waveforms -> {out}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 2 and argv[0] == "export":
        export(*argv[1:3])
    elif argv[:1] == ["settings-help"]:
        from .settings import reference_text
        print(reference_text())
    else:
        from .gui import main as gui_main
        gui_main()


if __name__ == "__main__":
    main()
