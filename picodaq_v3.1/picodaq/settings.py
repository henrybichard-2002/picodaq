"""Settings schema for PicoDAQ v3.0: every configurable value, its default, its widget and its help text.

The keys and defaults are those of PicoDAQ v2.7 (a v2.7 ``settings.json`` loads unchanged). The GUI builds its
controls from this table, so the settings panel, the JSON load/save, the ``settings`` block of each run .json and the
settings reference are all derived from one place.

Global settings are flat keys (``rate_bin_s``). Per-channel settings are ``ch<A-D>_<name>`` (``chA_threshold_mv``);
a bare per-channel name in a settings file (``threshold_mv``) applies to all four channels, as in v2.7.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

CH_NAMES = "ABCD"
RANGES_MV = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
RANGES = ["10 mV", "20 mV", "50 mV", "100 mV", "200 mV", "500 mV", "1 V", "2 V", "5 V", "10 V", "20 V"]
RESOLUTIONS = ["8 bit", "12 bit", "14 bit", "15 bit", "16 bit"]
FILTERS = ["None", "Integrate (RC)", "Differentiate (CR)", "CR-RC"]
SAVE_MODES = ["No waveforms", "All triggers", "Only valid pulses"]
ENCODINGS = ["Legacy varint (full precision)", "64-bit word (lossless)", "32-bit word (fast streaming)",
             "16-bit word (extreme compression)"]
GROUPS = ["1", "2", "4", "8", "16", "32", "64"]
ROI_MODES = ["Pulse height (PH)", "ToT", "Triangle in PH x ToT"]
RATE_MODES = ["Runtime bins", "Rolling live window", "Full run (auto-rebin)"]
# v2.7 stored index 0 = valid pulses of the viewed channel, 1 = triggers seen by the scope (its labels were swapped).
RATE_OF = ["Valid pulses (view ch)", "Triggers (all channels)"]
RATE_SCALES = ["Linear (Hz)", "kHz", "MHz"]
PAGES = ["Rate", "Detail"]
HEATMAP_SCALES = ["Log", "Sqrt", "Linear"]
HEATMAP_CMAPS = ["viridis", "inferno", "turbo", "cividis", "magma", "iris (cblind)"]
# settings without an auto-built control: the header owns them (channel buttons, page buttons, settings toggle)
HIDDEN_KEYS = {"view_channel", "page", "settings_panel"}

SETTINGS_DIR = Path(os.environ.get("APPDATA", Path.home())) / "PicoDAQ"
SETTINGS_FILE = SETTINGS_DIR / "settings_v3.json"
LEGACY_SETTINGS_FILE = SETTINGS_DIR / "settings.json"  # written by v2.6 / v2.7


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    kind: str                 # bool | choice | int | float | text | list
    default: object
    group: str
    help: str = ""
    options: tuple = ()       # choice
    lo: float = 0.0
    hi: float = 0.0
    dec: int = 0              # float: decimals
    step: float = 0.0
    suffix: str = ""
    prefix: str = ""
    live: bool = False        # may be changed while a run is active
    length: int = 0           # list: fixed length


def _s(key, label, kind, default, group, help="", **kw):
    return Setting(key, label, kind, default, group, help, **kw)


def B(key, label, default, group, help="", **kw):
    return _s(key, label, "bool", bool(default), group, help, **kw)


def C(key, label, options, default, group, help="", **kw):
    return _s(key, label, "choice", int(default), group, help, options=tuple(options), **kw)


def I(key, label, lo, hi, default, group, help="", **kw):  # noqa: E743
    return _s(key, label, "int", int(default), group, help, lo=lo, hi=hi, **kw)


def F(key, label, lo, hi, default, group, help="", dec=1, step=1.0, **kw):
    return _s(key, label, "float", float(default), group, help, lo=lo, hi=hi, dec=dec, step=step, **kw)


def T(key, label, default, group, help="", **kw):
    return _s(key, label, "text", str(default), group, help, **kw)


# ------------------------------------------------------------------------------------------------ global settings
# group: run | acquisition | analysis | storage | display | rate   (= the tab / toolbar that shows the control)
GLOBAL: list[Setting] = []
for _i, _n in enumerate(CH_NAMES):
    GLOBAL.append(B(f"ch{_n}_enabled", f"Channel {_n}", _i == 0, "run", "Acquire this channel."))
    GLOBAL.append(C(f"ch{_n}_range", f"Range {_n}", RANGES, 7, "run",
                    "Full-scale input range. Pulse heights are digitised relative to the range, so use the smallest "
                    "range that contains the pulses."))
GLOBAL += [
    C("resolution", "Resolution", RESOLUTIONS, 1, "run", "ADC bits (lower = faster)."),
    B("record", "Record to disk", True, "run", "Write a compact .pdaq file for the run."),
    T("folder", "Folder", str(Path.cwd() / "captures"), "run",
      "Every run gets its own sub-folder <Folder>\\<Prefix>_<YYYYmmdd_HHMMSS>."),
    T("prefix", "Prefix", "run", "run", "Run name prefix (file names start with it)."),
    B("simulate", "Simulate (no hardware)", False, "run", "Synthetic He-3-like pulses instead of the scope."),
    F("sim_rate_hz", "Simulated rate", 1, 1e6, 5000, "run", "Trigger rate of the simulator.", dec=0, step=100,
      suffix=" Hz"),

    F("sample_interval_ns", "Sample interval", 1, 10000, 16, "acquisition",
      "Target sample spacing. Coarser is faster; 16-32 ns is fine for 1-3 us pulses.", dec=1, step=1, suffix=" ns"),
    F("pre_ns", "Pre-trigger", 0, 1e6, 500, "acquisition", "Window kept before the trigger (baseline).", dec=0,
      step=100, suffix=" ns"),
    F("post_ns", "Post-trigger", 0, 1e6, 4000, "acquisition",
      "Window kept after the trigger; must cover the whole pulse (1-3 us pulses: 4000 ns).", dec=0, step=100,
      suffix=" ns"),
    C("trigger_channel", "Trigger channel", list(CH_NAMES), 0, "acquisition",
      "Channel used for the hardware trigger (fallback when the multi-channel trigger is off or unsupported)."),
    B("multi_trigger", "Multi-channel trigger (OR of enabled channels)", False, "acquisition",
      "Trigger on any enabled channel, each with its own threshold and edge."),
    I("auto_trigger_ms", "Auto trigger", 0, 100000, 0, "acquisition",
      "Fire a trigger after this many ms without signal (0 = wait forever).", suffix=" ms (0 = off)"),
    I("batch", "Captures / batch", 1, 100000, 2000, "acquisition",
      "Rapid-block captures per transfer. Does not change the rate values."),
    I("batch_ms", "Max batch wait", 10, 5000, 500, "acquisition",
      "Longest wait for a batch to fill before it is flushed. This is the rate-display latency at low rates.",
      suffix=" ms"),
    F("retrigger_veto_ns", "Re-trigger veto gap", 0, 2000, 100, "acquisition",
      "Triggers within this gap after a pulse are treated as the same pulse (ringing / long tails).", dec=0,
      step=10, suffix=" ns", live=True),
    C("filter", "Filter", FILTERS, 0, "analysis", "Optional pulse shaping before height / ToT extraction."),
    F("int_tau_ns", "Integration tau", 1, 1e5, 50, "analysis", "RC time constant.", dec=0, step=10, suffix=" ns"),
    F("diff_tau_ns", "Differentiation tau", 1, 1e5, 200, "analysis", "CR time constant.", dec=0, step=10,
      suffix=" ns"),

    C("encoding", "Pulse encoding", ENCODINGS, 2, "storage", "Per-pulse word format in the .pdaq file."),
    B("store_timestamps", "Store timestamps (event + time deltas)", True, "storage",
      "Needed to rebuild rates / event times from the .pdaq file."),
    C("waveform_mode", "Waveforms", SAVE_MODES, 0, "storage", "Which raw waveforms to store."),
    I("waveform_decimation", "Decimation", 1, 100000, 1, "storage", "Store every N-th waveform.", prefix="every "),
    I("backup_mb", "Backup file every", 10, 10000, 100, "storage",
      "Copy the active .pdaq into a timestamped safety backup each time it grows by this much.", suffix=" MB"),
    B("histogram_csv", "Save histograms + rate as CSV after run", True, "storage",
      "Writes per-channel PH, ToT, PH x ToT, area and rate-vs-time CSV files into the run folder."),
    F("csv_rate_bin_s", "CSV rate bin", 0.01, 3600, 0.01, "storage",
      "Bin width of the exported rate CSV (multiple of 0.01 s). Does not change acquisition or .pdaq timing.",
      dec=3, step=0.01, suffix=" s", live=True),

    C("rate_mode", "Rate mode", RATE_MODES, 0, "rate",
      "Runtime bins: the whole run, one point per rate bin. Rolling live window: only the last 'Live window' seconds,\n"
      "as rate bins, with the mean over that window as a dashed line. Full run (auto-rebin): the whole run, rebinned\n"
      "to a round width so there are at most ~120 points; errors are combined (sqrt of the summed counts).",
      live=True),
    F("rate_bin_s", "Rate bin", 0.05, 3600, 0.25, "rate", "Width of each rate point (multiple of 0.01 s).", dec=2,
      step=0.05, suffix=" s", live=True),
    F("live_window_s", "Live window", 1, 3600, 60, "rate", "Width of the plot (last N seconds) and of the dashed mean line in the rolling live mode.", dec=1,
      step=1, suffix=" s", live=True),
    F("rolling_window_s", "Readout window", 0.5, 3600, 10.0, "rate",
      "Window of the big TOTAL / ROI readouts: pulses in the last N seconds divided by the live time.", dec=1,
      step=1, suffix=" s", live=True),
    C("rate_of", "Rate of", RATE_OF, 0, "rate",
      "Valid pulses of the viewed channel, or all triggers seen by the scope.", live=True),
    B("deadtime_corrected", "Live-time corrected", False, "rate",
      "Divide by live time (wall time minus re-arm dead time) instead of wall time.", live=True),
    C("rate_scale", "Rate scale", RATE_SCALES, 0, "rate", "Unit of the rate axis and readouts.", live=True),
    B("rate_log", "Log rate axis", False, "rate", "", live=True),
    B("show_all_channels", "All channels table", False, "rate",
      "Show a live table with total / ROI rate of every enabled channel.", live=True),

    C("view_channel", "View channel", list(CH_NAMES), 0, "display", "Channel shown in all plots.", live=True),
    B("show_waveforms", "Show waveforms", True, "display", "", live=True),
    I("overlay", "Overlay", 1, 256, 8, "display", "Number of recent waveforms overlaid.", live=True),
    B("valid_only", "Valid pulses only", False, "display", "Only show waveforms that contain a valid pulse.",
      live=True),
    B("log_scale", "Log histograms", False, "display", "Logarithmic count axis of the spectra.", live=True),
    C("ph_bin_group", "PH bin group", GROUPS, 2, "display", "Merge N pulse-height bins in the displayed spectra.",
      live=True),
    C("tot_bin_group", "ToT bin group", GROUPS, 0, "display", "Merge N ToT bins in the displayed spectra.",
      live=True),
    # --- added in v3.1
    C("heatmap_scale", "Heatmap colour", HEATMAP_SCALES, 0, "display",
      "How counts map to colour in the PH x ToT heatmap. Log shows the weak populations next to the main peak.",
      live=True),
    C("heatmap_cmap", "Colour map", HEATMAP_CMAPS, 0, "display",
      "Perceptually uniform, colour-blind safe maps; zero counts stay white.", live=True),
    C("page", "Page", PAGES, 0, "view", "Rate: only the rate-vs-time plot. Detail: spectra, waveforms, metrics. "
      "(header buttons, F1 / F2)", live=True),
    B("settings_panel", "Show settings column", True, "view", "Hide the settings column for a clean rate display "
      "(header button, F9).", live=True),
]

# ------------------------------------------------------------------------------------------- per-channel settings
# key is the short name; the stored key is f"ch{N}_{key}"
CHANNEL: list[Setting] = [
    C("coupling", "Coupling", ["DC", "AC"], 0, "channel", ""),
    C("edge", "Edge", ["Rising", "Falling"], 0, "channel", "Falling = negative pulses."),
    B("trigger", "Use channel as trigger source", True, "channel",
      "Include this channel in the hardware trigger (OR with the other trigger channels)."),
    F("threshold_mv", "Threshold", 0, 50000, 40, "channel",
      "Counting threshold. Live-editable; red dashed line on the plots, draggable on the waveform view.", dec=1,
      step=1, suffix=" mV", live=True),
    F("pre_ns", "Pre-trigger (ch)", 0, 1e6, 500, "channel", "Analysis window before the trigger for this channel.",
      dec=0, step=100, suffix=" ns"),
    F("post_ns", "Post-trigger (ch)", 0, 1e6, 4000, "channel", "Analysis window after the trigger for this channel.",
      dec=0, step=100, suffix=" ns"),
    F("merge_ns", "Re-trigger veto (ch)", 0, 1e5, 100, "channel", "Per-channel re-trigger veto gap.", dec=0,
      step=10, suffix=" ns"),
    B("roi_enabled", "ROI rate", True, "channel", "Count pulses inside the region of interest separately.",
      live=True),
    C("roi_mode", "ROI mode", ROI_MODES, 0, "channel", "", live=True),
    F("roi_lo_mv", "PH ROI from", 0, 50000, 100, "channel", "Draggable region on the PH spectrum.", dec=1, step=5,
      suffix=" mV", live=True),
    F("roi_hi_mv", "PH ROI to", 0, 50000, 300, "channel", "", dec=1, step=5, suffix=" mV", live=True),
    F("roi_tlo_ns", "ToT ROI from", 0, 1e7, 200, "channel", "", dec=1, step=10, suffix=" ns", live=True),
    F("roi_thi_ns", "ToT ROI to", 0, 1e7, 1200, "channel", "", dec=1, step=10, suffix=" ns", live=True),
    _s("roi_tri", "Triangle (PH, ToT) x 3", "list", (100.0, 200.0, 250.0, 900.0, 500.0, 300.0), "channel",
       "Three corners of the ROI triangle in the PH x ToT plane.", length=6, live=True),
]

BY_KEY = {s.key: s for s in GLOBAL}
CH_BY_KEY = {s.key: s for s in CHANNEL}


def ch_key(ch, name):
    return f"ch{CH_NAMES[ch]}_{name}"


def defaults():
    """Complete settings dict with v2.7 defaults."""
    d = {s.key: s.default for s in GLOBAL}
    for i in range(4):
        for s in CHANNEL:
            d[ch_key(i, s.key)] = list(s.default) if s.kind == "list" else s.default
    return d


def all_keys():
    return list(defaults().keys())


def _as_bool(v):
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")


def coerce(spec: Setting, v):
    """Return v converted to the type of `spec`; raise ValueError if it is not a valid value."""
    if spec.kind == "bool":
        return _as_bool(v)
    if spec.kind == "choice":
        if isinstance(v, str) and not v.strip().lstrip("-").isdigit():
            if v in spec.options:
                return spec.options.index(v)
            raise ValueError(f"unknown option {v!r}")
        ix = int(v)
        if not 0 <= ix < len(spec.options):
            raise ValueError(f"option index {ix} out of range")
        return ix
    if spec.kind == "int":
        x = int(float(v))
        return int(min(max(x, spec.lo), spec.hi))
    if spec.kind == "float":
        x = float(v)
        if x != x:
            raise ValueError("not a number")
        return float(min(max(x, spec.lo), spec.hi))
    if spec.kind == "text":
        return str(v)
    if spec.kind == "list":
        lst = [float(x) for x in v]
        if len(lst) != spec.length:
            raise ValueError(f"expected {spec.length} values")
        return lst
    raise ValueError(spec.kind)


def merge(d, base=None):
    """Validated settings: `base` (default: defaults()) updated with the recognised keys of `d`.

    Raises ValueError naming the first invalid entry. Unknown keys are ignored (forward compatibility).
    Bare per-channel names (``threshold_mv``) apply to every channel, as in v2.7.
    """
    if not isinstance(d, dict):
        raise ValueError("Settings must be a JSON object")
    out = dict(base if base is not None else defaults())
    for k, v in d.items():
        try:
            if k in BY_KEY:
                out[k] = coerce(BY_KEY[k], v)
            elif k in CH_BY_KEY:
                for i in range(4):
                    out[ch_key(i, k)] = coerce(CH_BY_KEY[k], v)
            elif len(k) > 4 and k[:2] == "ch" and k[2] in CH_NAMES and k[3] == "_" and k[4:] in CH_BY_KEY:
                out[k] = coerce(CH_BY_KEY[k[4:]], v)
        except (TypeError, ValueError) as ex:
            raise ValueError(f"Invalid saved setting '{k}': {ex}") from ex
    return out


def load(path):
    return merge(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def save(d, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_startup():
    """Startup settings: v3 file, else the v2.6/2.7 file, else defaults. Returns (settings, message)."""
    for p in (SETTINGS_FILE, LEGACY_SETTINGS_FILE):
        if p.exists():
            try:
                return load(p), f"Settings restored from {p}"
            except (OSError, ValueError) as ex:
                return defaults(), f"Startup settings ignored ({p.name}): {ex}"
    return defaults(), ""


def channel(d, ch):
    """Per-channel settings of channel `ch` as a dict of short names."""
    return {s.key: d[ch_key(ch, s.key)] for s in CHANNEL}


def enabled_channels(d):
    return [i for i in range(4) if d[ch_key(i, "enabled")]]


def effective_trigger_channel(d):
    en = [d[ch_key(i, "enabled")] for i in range(4)]
    t = d["trigger_channel"]
    return t if en[t] else next((i for i, on in enumerate(en) if on), 0)


def roi_bounds(c):
    """(mode, plo, phi, tlo, thi, poly) for engine.set_roi_ex; mode 0 when the ROI is off."""
    if not c["roi_enabled"]:
        return 0, 0.0, 0.0, 0.0, 0.0, []
    lo, hi = sorted((float(c["roi_lo_mv"]), float(c["roi_hi_mv"])))
    tlo, thi = sorted((float(c["roi_tlo_ns"]), float(c["roi_thi_ns"])))
    return int(c["roi_mode"]) + 1, lo, hi, tlo, thi, [float(x) for x in c["roi_tri"]]


def validate(d):
    """Warnings (strings) about an acquisition configuration; empty list = fine."""
    w = []
    en = [d[ch_key(i, "enabled")] for i in range(4)]
    if not any(en):
        w.append("No channel is enabled.")
    if any(en) and not en[d["trigger_channel"]] and not d["multi_trigger"]:
        w.append(f"The hardware trigger channel is disabled; channel {CH_NAMES[effective_trigger_channel(d)]} "
                 "will be used.")
    if d["sample_interval_ns"] < 4:
        w.append("Sample interval is unusually small (below 4 ns).")
    if d["pre_ns"] + d["post_ns"] > 1e6:
        w.append("Pre-trigger plus post-trigger exceeds 1 ms.")
    if d["batch"] < 10:
        w.append("Capture batch size is very small; CPU usage may be high.")
    if d["batch_ms"] < 20:
        w.append("Maximum batch wait is very short; partial batches may increase load.")
    for i in range(4):
        if not en[i]:
            continue
        c = channel(d, i)
        rng = RANGES_MV[d[ch_key(i, "range")]]
        if abs(c["threshold_mv"]) > rng:
            w.append(f"Channel {CH_NAMES[i]} threshold exceeds its {rng:g} mV range.")
        if c["roi_enabled"] and c["roi_mode"] == 0 and min(c["roi_lo_mv"], c["roi_hi_mv"]) > rng:
            w.append(f"Channel {CH_NAMES[i]} PH ROI is outside its voltage range.")
    if not d["folder"].strip():
        w.append("The output folder is empty.")
    prefix = d["prefix"].strip()
    if not prefix:
        w.append("The run prefix is empty.")
    elif any(ch in prefix for ch in '<>:"/\\|?*'):
        w.append("The run prefix contains characters that are invalid in Windows file names.")
    return w


def make_config(d, output_path="", meta_json="{}"):
    """daqcore.Config for settings `d` (same mapping as PicoDAQ v2.7)."""
    from . import daqcore

    chs = [channel(d, i) for i in range(4)]
    c = daqcore.Config()
    c.ch_enabled = [bool(d[ch_key(i, "enabled")]) for i in range(4)]
    c.ch_range = [int(d[ch_key(i, "range")]) for i in range(4)]
    c.ch_coupling = [1 if x["coupling"] == 0 else 0 for x in chs]
    c.ch_trig = [bool(x["trigger"]) for x in chs]
    c.ch_thr_mv = [float(x["threshold_mv"]) for x in chs]
    c.ch_rising = [x["edge"] == 0 for x in chs]
    c.ch_pre_ns = [float(x["pre_ns"]) for x in chs]
    c.ch_post_ns = [float(x["post_ns"]) for x in chs]
    c.ch_merge_ns = [float(x["merge_ns"]) for x in chs]
    rois = [roi_bounds(x) for x in chs]
    c.roi_mode = [r[0] for r in rois]
    c.roi_lo_mv = [r[1] for r in rois]
    c.roi_hi_mv = [r[2] for r in rois]
    c.roi_t_lo_ns = [r[3] for r in rois]
    c.roi_t_hi_ns = [r[4] for r in rois]
    c.roi_poly = [r[5] for r in rois]
    c.multi_trigger = bool(d["multi_trigger"])
    c.resolution = int(d["resolution"])
    c.target_dt_ns = float(d["sample_interval_ns"])
    c.pre_ns, c.post_ns = float(d["pre_ns"]), float(d["post_ns"])
    c.trigger_channel = effective_trigger_channel(d)
    c.auto_trigger_ms = int(d["auto_trigger_ms"])
    c.batch = int(d["batch"])
    c.max_batch_ms = int(d["batch_ms"])
    c.filter = int(d["filter"])
    c.int_tau_ns, c.diff_tau_ns = float(d["int_tau_ns"]), float(d["diff_tau_ns"])
    c.save_waveforms = int(d["waveform_mode"])
    c.save_waveform_every = int(d["waveform_decimation"])
    c.encoding = int(d["encoding"])
    c.store_timestamps = bool(d["store_timestamps"])
    c.waveform_ring = 256
    c.merge_ns = float(d["retrigger_veto_ns"])
    c.simulate = bool(d["simulate"])
    c.sim_rate_hz = float(d["sim_rate_hz"])
    c.output_path = output_path
    c.meta_json = meta_json
    return c


def run_meta(d, stamp):
    """Human-readable configuration block stored in the .pdaq header and the run .json (v2.7 layout)."""
    chs = [channel(d, i) for i in range(4)]
    return dict(
        coupling=["DC" if x["coupling"] == 0 else "AC" for x in chs],
        thresholds_mv=[x["threshold_mv"] for x in chs],
        edges=["rising" if x["edge"] == 0 else "falling" for x in chs],
        trigger_ch=[x["trigger"] for x in chs],
        pre_ch_ns=[x["pre_ns"] for x in chs], post_ch_ns=[x["post_ns"] for x in chs],
        merge_ch_ns=[x["merge_ns"] for x in chs],
        roi_mode=[["PH", "ToT", "Triangle"][x["roi_mode"]] if x["roi_enabled"] else None for x in chs],
        roi_mv=[[x["roi_lo_mv"], x["roi_hi_mv"]] if x["roi_enabled"] else None for x in chs],
        roi_tot_ns=[[x["roi_tlo_ns"], x["roi_thi_ns"]] if x["roi_enabled"] else None for x in chs],
        roi_tri=[x["roi_tri"] if x["roi_enabled"] else None for x in chs],
        multi_trigger=bool(d["multi_trigger"]), resolution=RESOLUTIONS[d["resolution"]],
        ranges=[RANGES[d[ch_key(i, "range")]] for i in range(4)], filter=FILTERS[d["filter"]],
        int_tau_ns=d["int_tau_ns"], diff_tau_ns=d["diff_tau_ns"], auto_trigger_ms=d["auto_trigger_ms"],
        batch=d["batch"], started=stamp, settings=dict(d))


def reference_text():
    """Settings reference (the content of PicoDAQ_settings.txt), generated from the schema."""
    titles = {"run": "Run tab", "channel": "Threshold / ROI tab (per channel; edits the channel selected in the header)",
              "acquisition": "Acquisition tab", "analysis": "Acquisition tab - analysis", "storage": "Storage tab",
              "rate": "Rate toolbar (above the rate plot, Rate page)",
              "display": "Detail page toolbar (above the spectra)", "view": "Header"}
    out = []
    for g in ("view", "run", "channel", "acquisition", "analysis", "storage", "rate", "display"):
        out.append(titles[g])
        out.append("-" * len(titles[g]))
        specs = CHANNEL if g == "channel" else [s for s in GLOBAL if s.group == g]
        for s in specs:
            if s.kind == "choice":
                dflt = s.options[s.default]
            elif s.kind == "bool":
                dflt = "on" if s.default else "off"
            elif s.kind == "list":
                dflt = ", ".join(f"{x:g}" for x in s.default)
            else:
                dflt = f"{s.default}{s.suffix}".strip()
            line = f"  {s.label:<28} default {dflt}"
            if s.kind == "choice":
                line += "   options: " + " | ".join(s.options)
            if s.live:
                line += "   (live)"
            out.append(line)
            if s.help:
                out.append(f"{'':32}{s.help}")
        out.append("")
    return "\n".join(out)

