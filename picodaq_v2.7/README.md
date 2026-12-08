# PicoDAQ

- **C++ core** (`core/`, Python module `daqcore`): rapid-block acquisition (hundreds–thousands of triggers per
  transfer), double-buffered so the scope re-arms while the previous batch is analysed on another thread; pulse analysis
  (threshold crossings, height, time-over-threshold, area, optional CR/RC filters); histograms; compact binary writer on its own
  thread. `ps5000a.dll` is loaded at run time, so no SDK is needed to build.
- **GUI** (`picodaq/gui.py`, pyqtgraph): refreshes every 0.25 s. Rate vs time with Poisson error bars (sqrt(N)/dt, configurable bin,
  optional live-time correction), a **PH vs ToT heatmap** (`cb.iris` colour scale, count scale linear/log) with the pulse-height
  and ToT spectra as its marginals, the threshold marked on the PH axis, an **area-over-threshold** spectrum
  (0.5 x ToT x (PH - thr)), and a waveform view with trigger line, draggable threshold line, threshold-crossing/peak markers
  and overlay of recent waveforms. Major/minor grids everywhere; all plots autoscale except the scope, whose y-axis is fixed
  to +/- the viewed channel's range. Pulse height is digitised in 1/4 LSB of each channel's range, so resolution follows the
  range setting. Threshold changes apply live. The **Settings** menu saves/loads all settings as JSON; they are also
  auto-restored at startup (`%APPDATA%\PicoDAQ\settings.json`) and embedded in each recording's header (`meta.settings`).
- **Simulator** checkbox generates pulses so everything can be tried without hardware.
## Navigate
```powershell
 cd C:\Users\Romul\DAQ\Pico
.\.venv\Scripts\Activate.ps1
cd C:\Users\Romul\DAQ\Pico\picodaq_v2.6
```

## v2.7

- Saved-settings loading validates JSON types/options and reports incompatible values instead of silently ignoring them.
- Channel selection now switches cleanly between enabled channels; only the selected channel controls the rate plot and
  selecting B first when only B is enabled makes B the default view.
- Acquisition settings are checked before starting, with warnings for disabled triggers, invalid ranges and unsafe timing.
- Rate plots support independent rebinning and Hz/kHz/MHz/log scaling. CSV rate export has a separate bin setting and
  defaults to the 10 ms engine histogram resolution, while `.pdaq` acquisition timing remains unchanged.
- Rolling rate windows use only elapsed wall time in the selected window.
- The UI displays real-world and elapsed time and can show a live all-active-channel summary.
- PicoDAQ sets an above-normal process priority to reduce interference from simultaneous applications.
- Recording data is snapshotted into `_backup_<timestamp>.pdaq` copies whenever the file-size threshold is reached.

## v2.6

- Per-channel trigger source (`ch_trig`) and per-channel analysis windows (`pre/post/merge`), so A/B/C/D can trigger and
  be analysed with different pulse windows in one run.
- ROI can now be defined by pulse-height, by ToT, or by a triangle in the PH-vs-ToT plane.
- In triangle ROI mode, the ROI-selected counts are overlaid on both PH and ToT marginals.
- New rate display mode: runtime-binned (existing) or rolling live-time window (default 60 s).
- PH binning is aligned to ADC-code/voltage scaling (code-centred bins) to avoid staircase aliasing from mismatched bins.

## v2.5

- Per-channel range, coupling, edge, threshold and ROI (GUI "Per-channel settings"); optional OR multi-channel trigger.
- Each run writes to its own folder (`.pdaq`, `.json`, optional histogram/rate CSVs).
- Rate is computed from a 10 ms time histogram in the C++ core, removing the batch/bin oscillation; bins are multiples of 10 ms.
- PicoRate / PicoRateGUI write only rate-vs-time CSV (total + ROI, with error and variance), multi-channel, e.g.
  `PicoRate --ch A:range=1000,thr=50,roi=200-600 --ch B:range=2000,thr=100,falling`.
- `PicoDAQ_settings.txt`, `PicoRate_settings.txt`, `PicoRateGUI_settings.txt` explain every setting and are copied to `dist\`.

## Build / run

```powershell
pip install -r requirements.txt
.\build.ps1 -Python python          # builds picodaq\daqcore*.pyd with zig c++
python run_daq.py                   # GUI
.\build.ps1 -Python python -Exe     # also builds dist\PicoDAQ.exe and dist\PicoRate.exe (PyInstaller)
```

### PicoRate (lean console DAQ, up to 100 kHz)

`dist\PicoRate.exe` has no GUI and no waveforms. It shows a live line (rate ± √N over a 1 s window, total,
dead %, buffer depth, file size) and writes three files per run to `--out` (default `runs\`):
`*.pdaq` (16-bit packed pulse words, ~2 B/pulse without timestamps), `*_rate.csv` (rate ± error and dead fraction
per `--bin` seconds) and `*_summary.json` (times, runtime, mean/peak rate, dead time, bytes, settings, notes).
Stop with `q` or Ctrl-C, or use `--duration`. Examples:

```powershell
.\dist\PicoRate.exe --range-mv 1000 --threshold-mv 50 --duration 600 --notes "source A"
.\dist\PicoRate.exe --simulate --sim-rate 100000 --duration 5
.\dist\PicoRate.exe --help
```

Throughput tuning: coarse `--dt-ns` (32), short window (`--pre-ns`/`--post-ns` just covering the pulse), big
`--batch` (5000). Decode the `.pdaq` with `picodaq.decode` / `tools\analyze_run.py` as for the GUI.

Requires PicoSDK / PicoScope 7 drivers installed (provides `ps5000a.dll`) for real hardware.

## File format (`.pdaq`)

Header JSON (dt, scales, config) followed by self-delimiting blocks; a crash only loses the tail.
Pulses are varint/delta encoded (~17 B each vs ~100 B in CSV). Waveforms are delta + zigzag varint coded
(~1.2 B/sample instead of 2). Optional waveform saving: none / all / only valid pulses, with decimation.

Header `format` 2: pulse height is stored in quarter-LSB units (`height_quanta_per_lsb`) of the channel's range
(`adc_to_mv`, `range_mv` in the header); format 1 used 0.01 mV.

### Packed encodings (block type 3)

Selectable in the GUI (`encoding`: legacy / 64 / 32 / 16-bit). Scaling: `raw = int(amp_mv/range_mv*max_adc)`
(max_adc by resolution: 8b 127, 12b 2047, 14b 8191, 15b 16383, 16b 32767), `rise_idx = int((t_rise+pre_trig)/dt)`,
`tot = int(width/dt)`.

| Word | Layout |
|---|---|
| 64-bit | [63] pileup, [47-62] amplitude (16b), [16-46] rise index (31b), [0-15] ToT samples |
| 32-bit | [31] pileup, [20-30] amplitude (raw>>shift, 11b), [8-19] rise index (12b), [0-7] ToT (cap 255) |
| 16-bit | [15] pileup, [8-14] amplitude (top 7b), [4-7] coarse rise (window/16), [0-3] log2 ToT category |

Optional per-pulse timestamps (needed for rates / events). Packed modes: `t_peak_ns` is NaN, area is the triangle
estimate, 16-bit values are bin centres. Header holds `encoding_bits`, `max_adc`, `amp_shift`, `pre_trig_ns`.

## GUI extras

- PH / ToT bin grouping (1-64) for the displayed histograms.
- ROI between two PH thresholds (draggable on the PH marginal); its rate is overlaid in red on the rate plot.
- Dead time / saturation monitor: dead time, analysis backlog and load, writer queue, acquisition blocked, dropped waveforms.
- Each run writes `<prefix>_<stamp>.json` next to the data: settings, start/end time, runtime, dead-time fraction,
  trigger/pulse counts, notes, status (`running` until cleanly finished).

## Decoding

```python
from picodaq.decode import load            # works with or without the compiled core (numpy fallback)
run = load("run.pdaq")
run.pulses["height_mv"], run.pulses["tot_ns"], run.pulses["time_s"], run.pulses["channel"], run.pulses["area"]
run.waveforms["mv"], run.waveform_time_ns()          # waveforms calibrated to mV
t, rate, err = run.rate(bin_s=1.0)                   # Poisson errors
run.triangle_area()                                  # 0.5*ToT*(PH-thr)
run.settings                                         # GUI settings used for the run
```
```powershell
python tools\analyze_run.py run.pdaq --plot          # summary + matplotlib plots (--csv / --npz to export)
python run_daq.py export run.pdaq out.csv            # or out.npz (pulses + waveforms)
```

Pulse timestamps come from the scope's trigger-time offsets, anchored to the host clock at the start of each batch.
