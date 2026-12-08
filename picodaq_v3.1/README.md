# PicoDAQ v3.1

## v3.1 (2026-12-08)

- **Two pages**, switched with the RATE / DETAIL buttons in the header (F1 / F2). RATE shows only the rate-vs-time
  plot. DETAIL shows the spectra, the waveform view, a live-fraction / ROI-share trend and twelve detector-metric
  tiles (trigger and valid-pulse rate, ROI share, dead time, pile-up and re-trigger-veto fractions, PH peak / mean /
  median, peak FWHM, clipped fraction with a range warning, ToT mean / median, pulses per channel, data rate).
  Only the visible page is redrawn. The gear button (F9) hides the settings column for a clean rate display.
- **Three rate modes.** *Runtime bins*: the whole run, one point per rate bin. *Rolling live window*: only the
  last "Live window" seconds, as rate bins with their +-sqrt(N) bars, plus the mean rate over that same window as a
  dashed line with its +-sqrt(N) band; the plot scrolls with the run. *Full run (auto-rebin)*: the whole run rebinned
  to a round width (0.05 s ... 1 h) so there are at most ~120 points however long the run; counts are summed, so a
  merged point's error is sqrt(sum N) / its time.
- **Rolling live rate fixed.** Since v2.7 the rolling-window mode divided the counts of the whole window by one
  10 ms bin unless "Live-time corrected" was on, so it read 100-6000x too high. Every binner result now carries the
  wall width it covers (`width`, `roi_width`) and all rates are formed from it.
- **Error bars drawn properly.** pyqtgraph 0.13+ ignored the pair-connect option given at construction, so the
  +-sqrt(N) bars came out as a zigzag line. They are now vertical bars with end caps. The TOTAL readout also shows
  the bin-to-bin scatter (sigma over the rate bins in the readout window) next to the statistical error.
- **Heatmap**: perceptually uniform colour maps (viridis default, inferno, turbo, cividis, magma, cblind iris),
  log / sqrt / linear colour scale (new settings `heatmap_cmap`, `heatmap_scale`), single counts visible, zero white.
- New settings: `heatmap_scale`, `heatmap_cmap`, `page`, `settings_panel`. All v2.7 keys and defaults unchanged.

# PicoDAQ v3.0

PicoScope 5000A pulse-counting DAQ: the v2.7 C++ core and file formats with a new window built around one job,
**showing the count rate, total and inside the ROI, clearly and as fast as the acquisition allows**.

- **Same settings, same defaults, same outputs as v2.7.** Every v2.7 setting exists with its v2.7 default
  (`PicoDAQ_settings.txt`); a v2.7 `settings.json` loads unchanged; `.pdaq`, run `.json` and CSV files are
  unchanged. PicoRate / PicoRateGUI are the v2.7 tools.
- **Header strip**: START/STOP, channel buttons A-D, big TOTAL RATE and ROI RATE readouts (pulses in the last
  "Readout window" seconds / that time, ± √N, ROI as % of total), run time, live %, wall clock.
- **Rate plot** is the largest element; its settings (bin, mode, window, scale...) are in the toolbar directly
  above it. Spectra (PH with draggable ROI, PH x ToT heatmap, ToT, area) and the waveform view with the draggable
  threshold sit below, in resizable rows.
- **Settings tabs** instead of one long scrolling column: *Run* (channels, range, resolution, output folder, notes,
  simulator), *Threshold / ROI* (per channel; follows the header channel buttons), *Acquisition*, *Storage*.
  Controls that cannot change during a run are greyed out while it runs; threshold, ROI and display settings stay live.
- **Rate pipeline**: engine 10 ms time histogram as before; `RateBinner` now keeps running cumulative sums, so
  rebinning, the rolling-live mode and the readouts cost the same in hour 3 as in second 3 (v2.7's rolling window
  was a Python loop over every 10 ms bin). The GUI ticks every 50 ms and redraws the rate as soon as new bins
  complete. At low rates the latency is the engine's batch flush ("Max batch wait", default 500 ms).
- After an ROI change the ROI readout uses only the time since the change, so a new ROI shows its rate at once.

## Navigate / run

```powershell
cd C:\Users\Romul\DAQ\Pico
.\.venv\Scripts\Activate.ps1
cd C:\Users\Romul\DAQ\Pico\picodaq_v3.0
python run_daq.py                   # GUI
python run_daq.py export run.pdaq out.csv
python -m picodaq settings-help     # settings reference
```

## Build

```powershell
pip install -r requirements.txt
.\build.ps1 -Python python          # builds picodaq\daqcore*.pyd with zig c++ (the v2.7 build is included)
.\build.ps1 -Python python -Exe     # dist\PicoDAQ.exe, dist\PicoRate.exe, dist\PicoRateGUI.exe (PyInstaller)
python tools\make_settings_txt.py   # regenerate PicoDAQ_settings.txt from picodaq\settings.py
```

## Tests (simulator, no hardware)

```powershell
python tests\test_settings.py       # keys/defaults identical to v2.7, v2.7 file compatibility, validation
python tests\test_ratebin.py        # incremental binner == v2.7 arithmetic; 1 h run refresh < 1 ms
python tests\test_gui.py            # offscreen GUI run: live threshold/ROI, outputs, readouts
python tests\test_rate_gui.py       # PicoRateGUI
python tools\smoke_engine.py        # engine / simulator
```

## Code layout

| File | Role |
|---|---|
| `picodaq/settings.py` | The settings schema: key, label, widget kind, default, help, group. Load/save/validate, `make_config`. |
| `picodaq/ratebin.py` | Incremental rate binning (bins, rolling live, headline window). |
| `picodaq/gui.py` | Main window: header + RATE / DETAIL pages, run control, refresh tick. |
| `picodaq/metrics.py` | Detector-metric tiles and the live-fraction / ROI-share trend (DETAIL page). |
| `picodaq/header.py` | Header strip (readouts) and the acquisition-health bars. |
| `picodaq/rateview.py` | Rate plot + toolbar + all-channel table; `rate_arrays`, `headline`. |
| `picodaq/spectra.py` | PH / PH x ToT / ToT / area plots with ROI overlays. |
| `picodaq/scope.py` | Waveform view with draggable threshold. |
| `picodaq/settings_ui.py` | The settings tabs, built from the schema. |
| `picodaq/runlog.py` | Run folder, run .json, safety backups, CSV export. |
| `picodaq/widgets.py` | Widget factory for schema entries, error bars, readout tiles, channel buttons. |
| `picodaq/ratecore.py`, `rate_cli.py`, `rate_gui.py`, `decode.py` | Unchanged from v2.7. |
| `core/` | Unchanged C++ core (`daqcore`). |

## Notes on v2.7 differences

- v2.7's "Rate of" combo listed "Triggers" first but index 0 computed valid pulses. v3.0 keeps the stored index
  meaning (0 = valid pulses, 1 = triggers) and labels the options correctly, so saved settings behave as they did.
- The "All active channels" table, "Re-trigger veto gap", "CSV rate bin" and "Rolling window" controls moved from the
  plot toolbars into the rate toolbar / Acquisition / Storage tabs. Same keys, same defaults.
- Startup settings are kept in `%APPDATA%\PicoDAQ\settings_v3.json`; v2.7's `settings.json` is read if the v3 file
  does not exist, and is never overwritten.
- `docs/2026-12-08-v3-design.md` records the design and the approaches considered.

See the v2.7 README for the `.pdaq` format, the packed encodings, PicoRate usage and decoding examples; all of that
is unchanged.
