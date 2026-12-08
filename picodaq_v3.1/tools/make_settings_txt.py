"""Regenerate PicoDAQ_settings.txt from the settings schema:  python tools\\make_settings_txt.py"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from picodaq.settings import reference_text  # noqa: E402

HEAD = r"""PicoDAQ v3.1 (GUI) - settings reference
=======================================

Same settings and defaults as PicoDAQ v2.7; a v2.7 settings.json loads unchanged. Generated from picodaq/settings.py
by tools\make_settings_txt.py (also shown by Help > Settings reference in the program and by
"PicoDAQ.exe settings-help").  (live) = can be changed while a run is active.

Window layout
  Header       START / STOP, channel buttons A-D (the channel that is viewed in every plot AND edited in the
               Threshold / ROI tab), TOTAL RATE and ROI RATE readouts (pulses in the last "Readout window" seconds
               divided by that time, +- sqrt(N); after an ROI change only the time since the change is used),
               run time, live fraction, wall clock.
               RATE / DETAIL page buttons (F1 / F2) and the gear button (F9) that hides the settings column.
  Left column  Settings tabs (Run, Threshold / ROI, Acquisition, Storage) and the acquisition-health bars.
  RATE page    Only the rate-vs-time plot (toolbar above it holds the rate settings), +-sqrt(N) error bars on every
               point. Rate modes: "Runtime bins" (whole run, one point per rate bin), "Rolling live window" (only
               the last "Live window" seconds, with the mean over that window as a dashed line and band), "Full run
               (auto-rebin)" (whole run rebinned to a round width so there are at most ~120 points, errors combined).
               The TOTAL readout also gives the bin-to-bin scatter (sigma bins) next to the statistical error.
  DETAIL page  Metric tiles (trigger / valid / ROI rates, dead time, pile-up, veto, PH peak / FWHM / clipping, ToT,
               pulses per channel, data), spectra (PH with draggable ROI, PH x ToT heatmap, ToT, area over
               threshold), waveforms with the draggable threshold line, live-fraction / ROI-share trend.

Every run gets its own folder:  <Folder>\<Prefix>_<YYYYmmdd_HHMMSS>\  containing
  <run>.pdaq                       compact binary pulse data (decode with picodaq.decode / tools\analyze_run.py)
  <run>.json                       settings, real start/end time, runtime, counters, rolling rates, notes
  <run>_ch<A-D>_ph.csv             pulse-height spectrum        (if "Save histograms + rate as CSV" is ticked)
  <run>_ch<A-D>_tot.csv            time-over-threshold spectrum
  <run>_ch<A-D>_ph_tot.csv         2D PH x ToT matrix (sparse: non-empty bins only)
  <run>_ch<A-D>_area.csv           area-over-threshold spectrum
  <run>_ch<A-D>_rate.csv           rate vs time with error, variance and ROI rate (bin = "CSV rate bin")
Histogram CSVs contain the data since the last "Clear spectra" click; the rate CSV always covers the whole run.
Startup settings: %APPDATA%\PicoDAQ\settings_v3.json (saved on exit); if absent, v2.7's settings.json is read.

"""

if __name__ == "__main__":
    out = ROOT / "PicoDAQ_settings.txt"
    out.write_text(HEAD + reference_text(), encoding="utf-8", newline="\n")
    print("wrote", out)
