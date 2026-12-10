# PicoDAQ autosave design: run data survives a hang

Date: 2026-12-08. Applies to the v3.1 code base (`picodaq_v3.1/`), to be delivered as v3.2.

## Intent and why

A recent 24 h run ended with the program hung. The run folder held only the run `.json` (status
"running"). "Record to disk" had been off, so there was no `.pdaq`, and every graph (rate vs time, PH,
ToT, PH x ToT, area) existed only in memory until Stop. All of it was lost.

The requirement from the user: run data must always be backed up, both the graph CSV data and the
`.pdaq` recording, so that a hang, a kill or a crash never costs more than a few seconds of output.

## How it works today (v3.1)

- `picodaq/runlog.py` `RunRecorder`: the run folder `<folder>/<prefix>_<stamp>/` is created at Start
  with `<base>.json` (status "running"). `finish()` at Stop writes the final json and, if
  `histogram_csv` is on, `export_csv()` writes per channel `<base>_ch<X>_{ph,tot,ph_tot,area,rate}.csv`
  from the engine's in-memory 2D histogram and the `RateBinner`. Nothing else is written during the run.
- `backup()` is called from the GUI tick: every `backup_mb` MB of `.pdaq` growth it copies the whole
  file (`shutil.copy2`) on the GUI thread into `<base>_backup_<stamp>.pdaq` and never deletes old
  copies. On a long run this freezes the display for each copy and the copies add up to many times
  the file size.
- `core/storage.hpp` `Writer`: a C++ thread writes blocks to an `std::ofstream`. The stream is only
  flushed when the run stops, and write errors (disk full) are never checked. The file format is
  self-delimiting and both readers (`read_run` in C++, `decode.py`) tolerate a truncated tail, so
  whatever reached the OS is usable even without the footer.
- `MainWindow.refresh()` in `picodaq/gui.py` ticks every 50 ms on the GUI thread and already calls
  `rec.backup(s)`; `finish_run()` stops the engine and calls `rec.finish()`.

## Goals

1. During a run the run folder always holds graph CSVs no older than the autosave interval, and a
   run `.json` with interim totals and the time of the last autosave.
2. A completed run produces exactly the files v3.1 produces today, with the same names, columns and
   number formats (the json gains fields; nothing is removed or renamed).
3. The `.pdaq` on disk is never more than about one second behind the writer, and a write failure is
   reported instead of silently losing data.
4. Autosave and backup copies never stall the display: file I/O happens off the GUI thread.
5. Disk use of safety copies is bounded (at most one copy of the live `.pdaq` per run).
6. A run that did not finish is recognisable afterwards without opening files by hand.
7. Every v2.7 setting keeps its key and default; new settings go through the schema.

## Non-goals

- Durability across power loss (no `fsync`); the threat is a hung or killed program.
- Rebuilding CSVs from a `.pdaq` after the fact (candidate follow-up; PicoRate pieces exist).
- Finding the cause of the hang (separate job, after this one).
- Changes to PicoRate / PicoRateGUI, the `.pdaq` format or the packed encodings.
- Writing a `.pdaq` when "Record to disk" is off; the user is warned instead.

## Anti-goals

- An autosave that makes the rate readout stutter or the GUI freeze, even at hour 23.
- Interim files that a reader could mistake for a completed run's output with no way to tell.
- A worker that silently piles up jobs so memory grows over a long run.

## Constraints

- Settings keys and defaults must stay v2.7-identical; `tests/test_settings.py` enforces this and new
  keys are listed in its `ADDED` dict. Regenerate `PicoDAQ_settings.txt` with
  `tools/make_settings_txt.py` after adding a key.
- The C++ core is rebuilt with `build.ps1 -Python <venv python>` (uses the `ziglang` pip package and
  pybind11 from `.venv`, both present). The `.pyd` and `dist/*.exe` are gitignored, so the binary and
  the one-file exe (`build.ps1 -Exe`) must be rebuilt locally after the change; the user runs the exe.
- Tests are plain scripts (`python tests\test_x.py`), no pytest. The GUI test runs offscreen with the
  simulator. The scope may be held by a running v2.7 instance, so hardware is never assumed.
- Output file names and the run folder layout are unchanged.

## Approaches considered

1. **Periodic autosave from the Python side, same files Stop writes (chosen).** Every N seconds the
   GUI thread grabs the arrays and a worker thread writes the spectra CSVs atomically, appends the new
   rate bins to the rate CSV and updates the json. Small, uses the existing export code, and the
   worst case after a hang is N seconds. Chosen by the user.
2. **The C++ engine writes the snapshots itself.** Survives even a fully wedged Python side, but the
   CSV layouts and the ROI bookkeeping (`roi_t0`) live in Python, so the engine would have to
   reproduce them or write a binary snapshot plus a converter. Much more work for seconds of extra
   safety. Rejected.
3. **Force `.pdaq` recording on and add a "rebuild CSVs from this run" command.** Everything is
   derivable from a `.pdaq` with timestamps, but it forces large files on every run, the rebuilt rates
   lack the engine's live-time histogram, and there is no graph until the tool is run. It does not
   cover what was actually lost. Rejected; the rebuild command may come later.

## Design

### 1. New setting

`autosave_s`: int, "Autosave graphs every", 5 to 3600 s, default 60, group `storage`, `live=True`
(the tick reads it each time, so changing it mid-run takes effect at once). Help text along the lines
of: "While a run is going, the spectra CSVs are rewritten, the new rate bins appended to the rate CSV
and the run .json updated this often, so a crash loses at most this much. Needs 'Save histograms +
rate as CSV'." Add to `ADDED` in `tests/test_settings.py`, regenerate `PicoDAQ_settings.txt`.

My call: autosave follows the existing `histogram_csv` switch. If that is off, only the json interim
update happens, and the start dialog warns (see 6). Reason: the user keeps control of whether CSVs
exist at all; the defaults (both on) give full safety.

### 2. Autosave cycle

Driven from `MainWindow.refresh()` while a run is active: `rec.autosave(...)` is called when at least
`autosave_s` seconds have passed since the last autosave (first one `autosave_s` after Start).

On the GUI thread (must stay in the low milliseconds):

- For each enabled channel: `engine.histogram2d(ch)` (already returns a fresh copy), the channel's
  threshold, `roi_enabled`, `roi_t0[ch]`.
- The complete rate bins of width `csv_rate_bin_s` not yet appended for that channel, from the
  `RateBinner`. Add a `start` (first coarse bin index) parameter to `RateBinner.bins()` so this is
  O(new bins), not O(run length); the recorder keeps `rows_done[ch]`.
- Current engine stats (counts, elapsed, live time, file bytes), the current run notes and a copy of
  the current settings dict.

These are packaged into one snapshot job and handed to the saver worker. If the worker still has a
snapshot job pending, this cycle is skipped and counted (`autosave_skipped` in the json); jobs never
queue up.

On the worker (`runlog.Saver`, a daemon `threading.Thread` with a queue; one per `RunRecorder`,
used only for snapshots; the `.pdaq` safety copy has its own thread, see 8, so a long copy never
delays a snapshot):

- Spectra CSVs (`ph`, `tot`, `ph_tot`, `area`): written to `<name>.tmp` in the run folder then
  `os.replace`d over the final name, so a half-written file never replaces a good one. Same columns,
  header lines and `fmt` strings as today's `export_csv` (refactor it so the final export and the
  snapshot share one function that takes the already-fetched arrays).
- Rate CSV: created with its header on first use; new rows appended. Columns and formats identical to
  today. ROI columns of the appended rows use the ROI in force at write time: rows whose bin starts
  before `roi_t0[ch]` get NaN, as the final export does today. If `csv_rate_bin_s` has changed since
  the file was started, the next snapshot rewrites the rate CSV from scratch with the new width and
  resets `rows_done[ch]`.
- Run json: interim fields (see 3), written atomically as today. All json writes (GUI thread's
  `write_json`/`refresh`, the worker's) are serialised with one lock.

Any `OSError` in the worker is reported through the status callback and recorded in the json
(`autosave_error`); the worker keeps running.

### 3. Run json while running

Each snapshot updates: `last_autosave` (ISO time), `last_autosave_runtime_s`, `autosave_count`,
`autosave_skipped`, `triggers`, `triggers_seen`, `pulses_per_channel`, `acquisition_s`, `live_s`,
`data_bytes`, `csv_files` (names written so far), `pdaq_write_error` (bool), `notes` (the notes box
as it is now, so text typed during the run survives a hang) and `settings_now` (the current settings
dict; `settings` keeps meaning the settings at Start, `settings_at_end` is still written only at
Stop). `status` stays "running". At Stop, `finish()` overwrites these with the final values exactly
as today.

### 4. Stop

`finish()` first stops the saver accepting new jobs and waits for it to drain (a snapshot takes at
most a few seconds; join with a short timeout such as 30 s and report if it times out), and waits
for a safety copy in flight to finish (up to 120 s; if it times out, the copy is abandoned and
reported). After that no worker may write the json again. Then it performs the final export exactly
as today on the GUI thread: every CSV, the rate CSV included, is rewritten from scratch, so the
completed run's files are byte-identical to v3.1's. Then the final json, then the pointer file (5)
is removed.

### 5. Interrupted-run detection

At Start (after `began()`), write `%APPDATA%\PicoDAQ\active_run.json` with the run json path and
start time. `finish()` deletes it. At `MainWindow` start-up, if the pointer exists: load the run json;
if its status is still "running", set `status` to `"interrupted"`, add `interrupted_noticed` (ISO
time) and write it back; show a status-bar message that stays until the next run starts, e.g.
"Previous run <name> did not finish; autosaved files up to <last_autosave> are in <folder>". Delete
the pointer in every case (missing json included). Two simultaneous instances are not supported and
need no handling beyond "last writer wins".

### 6. Start-dialog warnings

`settings.validate()` gains two warnings, shown through the existing "Check acquisition settings ...
Start anyway?" box:

- `record` off: "Record to disk is off: no .pdaq will be written; only the autosaved CSVs and the run
  .json survive a crash."
- `histogram_csv` off: "CSV output is off: graphs are not autosaved during the run."

### 7. `.pdaq` writer flush and error reporting (C++)

In `Writer::loop`: flush the stream whenever the queue is found empty before blocking on the
condition variable, and in any case at least once a second while items keep coming (steady clock
timestamp of the last flush). This pushes data to the OS page cache, which survives a process kill.

After each write check the stream; on failure set a `failed_` flag, stop writing further items (drop
them, still pop the queue so nothing piles up) and expose `bool failed()`. `Stats` gains
`bool write_error`, filled from the writer in `Engine::stats()`, and the binding exposes it as
`write_error`. The engine keeps acquiring: the live histograms and the autosaved CSVs are still
valid, which is more useful than aborting the run. `Writer::open` also resets the flag.

GUI: when `write_error` becomes true during a run, show a persistent status-bar message
(".pdaq write failed (disk full?); recording stopped, acquisition continues") and set
`pdaq_write_error` in the json. The final json `status` stays "completed" with that field set.

### 8. Safety backup copies

Trigger unchanged (`backup_mb`, every N MB of growth, key and default untouched), but:

- The copy runs on its own thread (not the GUI thread and not the snapshot worker, so a copy that
  takes minutes on a large file never delays a snapshot). While a copy is in flight the trigger is
  ignored; the growth baseline for the next copy is the file size when the copy finished, so copies
  happen at most back to back, never queued.
- After a copy succeeds, the previous backup copy of this run is deleted, so at most one copy exists
  and disk use stays at most twice the live file.
- `backup_files` in the json lists the copies that currently exist (so at most one); add
  `backup_count` for the number made. Written under the json lock like every other json write.
- Update the setting's help text to say that only the latest copy is kept and that, now the live
  file is flushed every second, the copy is insurance against a corrupted live file; long recorded
  runs should set it high.

### 9. Tests

- `tests/test_ratebin.py`: `bins(width, ch, start=g0)` equals the tail of the full result; an
  interval shorter than one coarse bin returns nothing.
- `tests/test_runlog.py` (new, Qt-free, fake engine/binner or the simulator engine): snapshot writes
  the four spectra CSVs via temp + replace; rate CSV appended over several snapshots equals one full
  export of the same bins; a `csv_rate_bin_s` change rewrites the file; json interim fields; the
  pointer file appears at Start and is gone after `finish()`; a left-over pointer marks the run
  "interrupted"; worker errors land in the json; the final export after autosaves matches a run that
  never autosaved (same bytes).
- `tests/test_gui.py`: set `autosave_s` to 5 and check, while the run is still going, that the run
  folder has `_chA_rate.csv` and `_chA_ph.csv` and the json has `last_autosave`; then Stop and keep
  the existing output checks. With `record` on, read the live `.pdaq` with `decode.load` a few seconds
  into the run and check it already contains pulses (exercises the flush; needs the rebuilt core).
- `tools/smoke_engine.py` or a small check that `stats()["write_error"]` exists and is false.
- Run all of `tests/test_settings.py`, `test_ratebin.py`, `test_runlog.py`, `test_gui.py`,
  `test_rate_gui.py` and `tools/smoke_engine.py` after rebuilding the core.

### 10. Delivery

Delivered as **v3.2** in a new folder `picodaq_v3.2/` copied from `picodaq_v3.1/` (the repository's
pattern: one folder per version). README gets a v3.2 section; `picodaq_version` in the run json
becomes "3.2". The user confirms the folder choice before building. The core `.pyd` and the three
exes are rebuilt with `build.ps1 -Exe` at the end.

## Implementation notes (from the builder check)

- `settings_ui._storage_tab` lists its keys by hand and `MainWindow._build_ui` asserts every key has
  a widget, so `autosave_s` must be added there as well as to the schema.
- Tests must redirect `APPDATA` (or `settings.SETTINGS_DIR`) so the pointer file never lands in the
  user's real profile.
- numpy's `savetxt` on Windows text mode writes `\r\n`; appending to the rate CSV must match, or the
  "same bytes" test fails.
- `self.status` in the GUI is rewritten every tick, so the interrupted-run notice and the write-error
  notice need their own persistent label (or the status bar's permanent widget).
- Version strings live in `gui.py`, `runlog.py` and the HEAD of `tools/make_settings_txt.py`.

## Left to the builder

- Exact queue/worker implementation, the json lock, and the status message wording.
- Signature details of the `start` parameter on `RateBinner.bins()`.
- Where the one-second flush timer lives inside `Writer::loop`, as long as the two flush conditions
  above hold.
- Whether to add a health-panel indicator for the write error in addition to the status bar.
- How the fake engine for `test_runlog.py` is built (the simulator engine is acceptable if simpler).
