import ctypes
import time
import numpy as np
import pandas as pd
import json
from pathlib import Path
from datetime import datetime
import matplotlib.pyplot as plt
from matplotlib.ticker import AutoMinorLocator
from picosdk.ps5000a import ps5000a as ps
from picosdk.functions import assert_pico_ok


# =============================================================================
# USER CONFIGURATION
# =============================================================================
CONFIG = {
    # Channel settings
    # Note: On USB power only Channels A and B are available on the 5444D.
    "active_channels": ["A"],
    "channel_ranges": {"A": "2V", "B": "2V"},
    "coupling": "DC",
    "bit_resolution": "12BIT",  # Options: 8BIT, 12BIT, 14BIT, 15BIT, 16BIT

    # Timing and acquisition settings
    "target_dt_ns": 16.0,
    "pre_trigger_ns": 1000.0,
    "post_trigger_ns": 4000.0,
    "num_waveforms": 100,

    # Trigger settings
    "trigger_channel": "A",
    "threshold_mv": 40.0,
    "trigger_edge": "LEADING",  # Options: LEADING (rising) or FALLING
    "auto_trigger_ms": 1000,    # Set to 0 to wait indefinitely for real pulses

    # Signal conditioning settings
    "filter_mode": "NONE",      # Options: NONE, INTEGRATE, DIFFERENTIATE, CR_RC
    "integration_tau_ns": 50.0,
    "differentiation_tau_ns": 200.0,

    # Plotting and histogram settings
    "max_waveforms_to_plot": 5,
    "hist_parameter": "pulse_height",  # Options: pulse_height, time_over_threshold, area_over_threshold
    "hist_bins": None,                 # Integer bin count, or None for automatic binning
    "hist_xlim": None,                 # Tuple of (min, max), or None for automatic limits
    
    # Data saving settings
    "save_data": True,
    "save_waveforms": True,
    "output_dir": "./picoscope_captures",
    "run_prefix": "pulse_run",
}


# =============================================================================
# HARDWARE LOOKUP TABLES
# =============================================================================
RANGE_MAP_MV = {
    "10MV": 10.0, "20MV": 20.0, "50MV": 50.0, "100MV": 100.0,
    "200MV": 200.0, "500MV": 500.0, "1V": 1000.0, "2V": 2000.0,
    "5V": 5000.0, "10V": 10000.0, "20V": 20000.0
}


# =============================================================================
# SIGNAL CONDITIONING AND PULSE ANALYSIS
# =============================================================================
def condition_signal(voltage_mv, dt_ns, mode, int_tau_ns, diff_tau_ns):
    """Applies optional numerical integration and differentiation filters."""
    mode = mode.upper()
    if mode == "NONE":
        return voltage_mv.copy()

    filtered = voltage_mv.astype(float).copy()

    if mode in ["DIFFERENTIATE", "CR_RC"]:
        # High-pass CR differentiator filter
        alpha_d = diff_tau_ns / (diff_tau_ns + dt_ns)
        out_d = np.zeros_like(filtered)
        for i in range(1, len(filtered)):
            out_d[i] = alpha_d * (out_d[i - 1] + filtered[i] - filtered[i - 1])
        filtered = out_d

    if mode in ["INTEGRATE", "CR_RC"]:
        # Low-pass RC integrator filter for smoothing
        alpha_i = dt_ns / (int_tau_ns + dt_ns)
        out_i = np.zeros_like(filtered)
        out_i[0] = filtered[0]
        for i in range(1, len(filtered)):
            out_i[i] = alpha_i * filtered[i] + (1.0 - alpha_i) * out_i[i - 1]
        filtered = out_i

    return filtered


def analyze_pulse(time_ns, signal_mv, threshold_mv, edge):
    """Extracts timing, amplitude, and integral metrics from a single waveform."""
    edge = edge.upper()
    is_positive = edge in ["LEADING", "RISING"]

    if is_positive:
        over = signal_mv >= threshold_mv
    else:
        over = signal_mv <= threshold_mv

    transitions = np.diff(over.astype(int))
    entry_indices = np.where(transitions == 1)[0]

    if len(entry_indices) == 0:
        return {
            "valid": False,
            "pulse_height": np.nan,
            "time_over_threshold": np.nan,
            "area_over_threshold": np.nan,
            "t_cross_1": np.nan,
            "t_peak": np.nan,
            "t_cross_2": np.nan,
        }

    idx1 = entry_indices[0]
    # Linear interpolation for first threshold crossing time
    v0, v1 = signal_mv[idx1], signal_mv[idx1 + 1]
    t0, t1 = time_ns[idx1], time_ns[idx1 + 1]
    frac1 = (threshold_mv - v0) / (v1 - v0) if v1 != v0 else 0.0
    t_cross_1 = t0 + frac1 * (t1 - t0)

    # Find when the signal crosses back below the threshold
    exit_indices = np.where(transitions[idx1 + 1:] == -1)[0]
    if len(exit_indices) > 0:
        idx2 = idx1 + 1 + exit_indices[0]
        v2, v3 = signal_mv[idx2], signal_mv[idx2 + 1]
        t2, t3 = time_ns[idx2], time_ns[idx2 + 1]
        frac2 = (threshold_mv - v2) / (v3 - v2) if v3 != v2 else 0.0
        t_cross_2 = t2 + frac2 * (t3 - t2)
        slice_end = idx2 + 1
    else:
        t_cross_2 = time_ns[-1]
        slice_end = len(signal_mv)

    time_over_threshold = t_cross_2 - t_cross_1

    # Isolate the active pulse region
    pulse_slice = signal_mv[idx1 + 1:slice_end]
    time_slice = time_ns[idx1 + 1:slice_end]

    if len(pulse_slice) == 0:
        return {
            "valid": False,
            "pulse_height": np.nan,
            "time_over_threshold": np.nan,
            "area_over_threshold": np.nan,
            "t_cross_1": np.nan,
            "t_peak": np.nan,
            "t_cross_2": np.nan,
        }

    if is_positive:
        peak_local_idx = np.argmax(pulse_slice)
        pulse_height = float(pulse_slice[peak_local_idx])
    else:
        peak_local_idx = np.argmin(pulse_slice)
        pulse_height = float(abs(pulse_slice[peak_local_idx]))

    t_peak = float(time_slice[peak_local_idx])

    # Include the interpolated crossing boundaries for accurate trapezoidal integration
    t_bounded = np.concatenate(([t_cross_1], time_slice, [t_cross_2]))
    v_bounded = np.concatenate(([0.0], np.abs(pulse_slice - threshold_mv), [0.0]))
    area_over_threshold = float(np.trapezoid(v_bounded, t_bounded))

    return {
        "valid": True,
        "pulse_height": pulse_height,
        "time_over_threshold": float(time_over_threshold),
        "area_over_threshold": area_over_threshold,
        "t_cross_1": float(t_cross_1),
        "t_peak": t_peak,
        "t_cross_2": float(t_cross_2),
    }


# =============================================================================
# HARDWARE ACQUISITION PIPELINE
# =============================================================================
def find_best_timebase(chandle, target_dt_ns, total_samples):
    """Steps through hardware timebases to match the requested sampling interval."""
    time_interval_ns = ctypes.c_float()
    max_samples = ctypes.c_int32()

    for tb in range(0, 500):
        status = ps.ps5000aGetTimebase2(
            chandle, tb, total_samples, ctypes.byref(time_interval_ns), ctypes.byref(max_samples), 0
        )
        if status == 0 and time_interval_ns.value >= target_dt_ns:
            return tb, float(time_interval_ns.value)

    raise RuntimeError("Could not find a valid timebase for the requested configuration.")


def open_picoscope_safely(resolution):
    """Opens the PicoScope and automatically clears locked handles if a previous run crashed."""
    chandle = ctypes.c_int16()
    status = ps.ps5000aOpenUnit(ctypes.byref(chandle), None, resolution)

    # Status 3 is PICO_NOT_FOUND, meaning the handle is still locked in the current session
    if status == 3:
        print("Device is locked by a previous run. Resetting active handles...")
        # Force close standard 5000a series handles (starting at 16384)
        for h in range(16384, 16392):
            ps.ps5000aCloseUnit(ctypes.c_int16(h))
        time.sleep(0.5)

        print("Retrying connection...")
        status = ps.ps5000aOpenUnit(ctypes.byref(chandle), None, resolution)

    usb_powered = False
    # 282 is PICO_POWER_SUPPLY_NOT_CONNECTED, 286 is PICO_USB3_0_DEVICE_NON_USB3_0_PORT
    if status in [282, 286]:
        print("Switching to USB power mode...")
        power_status = ps.ps5000aChangePowerSource(chandle, status)
        if power_status != 0:
            ps.ps5000aCloseUnit(chandle)
            assert_pico_ok(power_status)
        usb_powered = True
    elif status != 0:
        if chandle.value > 0:
            ps.ps5000aCloseUnit(chandle)
        assert_pico_ok(status)

    return chandle, usb_powered


def run_acquisition(cfg):
    """Connects to the PicoScope, acquires waveforms, and extracts pulse parameters."""
    res_key = f"PS5000A_DR_{cfg['bit_resolution'].upper()}"
    resolution = ps.PS5000A_DEVICE_RESOLUTION[res_key]
    status = {}

    print("Opening PicoScope...")
    chandle, usb_powered = open_picoscope_safely(resolution)

    try:
        available_channels = ["A", "B"] if usb_powered else ["A", "B", "C", "D"]
        active_channels = [ch.upper() for ch in cfg["active_channels"]]

        # Configure active channels and disable unused ones
        coupling_enum = ps.PS5000A_COUPLING[f"PS5000A_{cfg['coupling'].upper()}"]
        for ch in available_channels:
            ch_enum = ps.PS5000A_CHANNEL[f"PS5000A_CHANNEL_{ch}"]
            if ch in active_channels:
                rng_str = cfg["channel_ranges"][ch].upper()
                rng_enum = ps.PS5000A_RANGE[f"PS5000A_{rng_str}"]
                status[f"setCh{ch}"] = ps.ps5000aSetChannel(
                    chandle, ch_enum, 1, coupling_enum, rng_enum, 0.0
                )
            else:
                status[f"setCh{ch}"] = ps.ps5000aSetChannel(
                    chandle, ch_enum, 0, coupling_enum, ps.PS5000A_RANGE["PS5000A_2V"], 0.0
                )
            assert_pico_ok(status[f"setCh{ch}"])

        # Query maximum ADC count for the selected bit resolution
        max_adc = ctypes.c_int16()
        status["maximumValue"] = ps.ps5000aMaximumValue(chandle, ctypes.byref(max_adc))
        assert_pico_ok(status["maximumValue"])
        max_adc_val = float(max_adc.value)

        # Configure trigger
        trig_ch = cfg["trigger_channel"].upper()
        trig_ch_enum = ps.PS5000A_CHANNEL[f"PS5000A_CHANNEL_{trig_ch}"]
        trig_range_mv = RANGE_MAP_MV[cfg["channel_ranges"][trig_ch].upper()]
        threshold_adc = int(np.clip((cfg["threshold_mv"] / trig_range_mv) * max_adc_val, -max_adc_val, max_adc_val))

        edge_str = cfg["trigger_edge"].upper()
        dir_key = "PS5000A_RISING" if edge_str in ["LEADING", "RISING"] else "PS5000A_FALLING"
        direction_enum = ps.PS5000A_THRESHOLD_DIRECTION[dir_key]

        status["trigger"] = ps.ps5000aSetSimpleTrigger(
            chandle, 1, trig_ch_enum, threshold_adc, direction_enum, 0, int(cfg["auto_trigger_ms"])
        )
        assert_pico_ok(status["trigger"])

        # Calculate sample counts and find optimal timebase
        est_pre = max(10, int(round(cfg["pre_trigger_ns"] / cfg["target_dt_ns"])))
        est_post = max(10, int(round(cfg["post_trigger_ns"] / cfg["target_dt_ns"])))
        timebase, actual_dt_ns = find_best_timebase(chandle, cfg["target_dt_ns"], est_pre + est_post)

        pre_samples = max(10, int(round(cfg["pre_trigger_ns"] / actual_dt_ns)))
        post_samples = max(10, int(round(cfg["post_trigger_ns"] / actual_dt_ns)))
        total_samples = pre_samples + post_samples

        print(f"Sampling interval set to {actual_dt_ns:.2f} ns ({total_samples} samples per waveform).")

        # Set up data buffers for each active channel
        buffers = {}
        mode = ps.PS5000A_RATIO_MODE["PS5000A_RATIO_MODE_NONE"]
        for ch in active_channels:
            ch_enum = ps.PS5000A_CHANNEL[f"PS5000A_CHANNEL_{ch}"]
            buffers[ch] = (ctypes.c_int16 * total_samples)()
            status[f"buf_{ch}"] = ps.ps5000aSetDataBuffer(
                chandle, ch_enum, ctypes.byref(buffers[ch]), total_samples, 0, mode
            )
            assert_pico_ok(status[f"buf_{ch}"])

        time_ns = (np.arange(total_samples) - pre_samples) * actual_dt_ns

        waveforms_raw = {ch: [] for ch in active_channels}
        waveforms_cond = {ch: [] for ch in active_channels}
        records = {ch: [] for ch in active_channels}

        # Loop over requested number of captures
        for i in range(cfg["num_waveforms"]):
            time_indisposed_ms = ctypes.c_int32()
            status["runBlock"] = ps.ps5000aRunBlock(
                chandle, pre_samples, post_samples, timebase, ctypes.byref(time_indisposed_ms), 0, None, None
            )
            assert_pico_ok(status["runBlock"])

            ready = ctypes.c_int16(0)
            while ready.value == 0:
                ps.ps5000aIsReady(chandle, ctypes.byref(ready))
                time.sleep(0.002)

            c_max_samples = ctypes.c_int32(total_samples)
            overflow = ctypes.c_int16()
            status["getValues"] = ps.ps5000aGetValues(
                chandle, 0, ctypes.byref(c_max_samples), 1, mode, 0, ctypes.byref(overflow)
            )
            assert_pico_ok(status["getValues"])

            for ch in active_channels:
                ch_range_mv = RANGE_MAP_MV[cfg["channel_ranges"][ch].upper()]
                raw_adc = np.frombuffer(buffers[ch], dtype=np.int16, count=c_max_samples.value)
                raw_mv = (raw_adc.astype(float) / max_adc_val) * ch_range_mv

                cond_mv = condition_signal(
                    raw_mv, actual_dt_ns, cfg["filter_mode"],
                    cfg["integration_tau_ns"], cfg["differentiation_tau_ns"]
                )

                metrics = analyze_pulse(time_ns, cond_mv, cfg["threshold_mv"], cfg["trigger_edge"])
                metrics["waveform_id"] = i

                waveforms_raw[ch].append(raw_mv)
                waveforms_cond[ch].append(cond_mv)
                records[ch].append(metrics)

            print(f"Captured waveform {i + 1}/{cfg['num_waveforms']}")

        results_df = {ch: pd.DataFrame(records[ch]) for ch in active_channels}
        return time_ns, waveforms_raw, waveforms_cond, results_df

    finally:
        if chandle.value > 0:
            print("Closing PicoScope connection...")
            ps.ps5000aStop(chandle)
            ps.ps5000aCloseUnit(chandle)
            print("Connection closed safely.")


# =============================================================================
# PUBLICATION QUALITY PLOTTING
# =============================================================================
def configure_plot_style():
    """Sets Matplotlib parameters for clean, publication-ready figures."""
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.size": 11,
        "axes.labelsize": 12,
        "axes.titlesize": 12,
        "xtick.labelsize": 10,
        "ytick.labelsize": 10,
        "xtick.direction": "in",
        "ytick.direction": "in",
        "xtick.top": True,
        "ytick.right": True,
        "axes.linewidth": 1.0,
        "legend.frameon": True,
        "legend.edgecolor": "0.8",
        "figure.dpi": 150,
    })


def plot_results(cfg, time_ns, waveforms_raw, waveforms_cond, results_df):
    """Generates waveform inspection plots and pulse parameter histograms."""
    configure_plot_style()
    active_channels = [ch.upper() for ch in cfg["active_channels"]]
    n_ch = len(active_channels)

    # 1. Waveform Plot
    fig_wf, axes_wf = plt.subplots(n_ch, 1, figsize=(8, 4.0 * n_ch), sharex=True, squeeze=False)

    for idx, ch in enumerate(active_channels):
        ax = axes_wf[idx, 0]
        n_plot = min(cfg["max_waveforms_to_plot"], len(waveforms_cond[ch]))

        for w_idx in range(n_plot):
            raw = waveforms_raw[ch][w_idx]
            cond = waveforms_cond[ch][w_idx]

            if cfg["filter_mode"].upper() != "NONE":
                ax.plot(time_ns, raw, color="0.75", lw=0.8, alpha=0.6,
                        label="Raw Signal" if w_idx == 0 else "")
            ax.plot(time_ns, cond, color="#1f77b4", lw=1.2, alpha=0.85,
                    label="Conditioned Signal" if w_idx == 0 else "")

        # Draw threshold line
        ax.axhline(cfg["threshold_mv"], color="#d62728", ls="--", lw=1.2,
                   label=f"Threshold ({cfg['threshold_mv']:.1f} mV)")

        # Annotate crossings and area on the first valid pulse
        df = results_df[ch]
        valid_rows = df[df["valid"]]
        if not valid_rows.empty:
            first_valid = valid_rows.iloc[0]
            w_id = int(first_valid["waveform_id"])
            trace = waveforms_cond[ch][w_id]

            t1 = first_valid["t_cross_1"]
            tp = first_valid["t_peak"]
            t2 = first_valid["t_cross_2"]
            v_peak = trace[np.argmin(np.abs(time_ns - tp))]

            ax.plot([t1, t2], [cfg["threshold_mv"], cfg["threshold_mv"]], "o",
                    color="#2ca02c", ms=5, zorder=5, label="Threshold Crossings")
            ax.plot(tp, v_peak, "^", color="#ff7f0e", ms=6, zorder=5, label="Pulse Peak")

            mask = (time_ns >= t1) & (time_ns <= t2)
            ax.fill_between(time_ns[mask], cfg["threshold_mv"], trace[mask],
                            color="#1f77b4", alpha=0.2, label="Area Over Threshold")

        ax.set_ylabel(f"Channel {ch} Voltage (mV)")
        ax.xaxis.set_minor_locator(AutoMinorLocator())
        ax.yaxis.set_minor_locator(AutoMinorLocator())
        ax.legend(loc="best", fontsize=9)

    axes_wf[-1, 0].set_xlabel("Time Relative to Trigger (ns)")
    fig_wf.tight_layout()

    # 2. Histogram Plot
    param = cfg["hist_parameter"]
    param_labels = {
        "pulse_height": "Pulse Height (mV)",
        "time_over_threshold": "Time Over Threshold (ns)",
        "area_over_threshold": "Area Over Threshold (mV ns)",
    }
    x_label = param_labels.get(param, param)

    fig_hist, axes_hist = plt.subplots(1, n_ch, figsize=(5.5 * n_ch, 4.2), squeeze=False)

    for idx, ch in enumerate(active_channels):
        ax = axes_hist[0, idx]
        data = results_df[ch][param].dropna().to_numpy()

        if len(data) == 0:
            ax.text(0.5, 0.5, "No valid pulses crossed threshold",
                    ha="center", va="center", transform=ax.transAxes)
        else:
            bins = cfg["hist_bins"] if cfg["hist_bins"] is not None else "auto"
            ax.hist(data, bins=bins, range=cfg["hist_xlim"], color="#2b5c8f",
                    edgecolor="black", linewidth=0.8, alpha=0.85)

            if cfg["hist_xlim"] is not None:
                ax.set_xlim(cfg["hist_xlim"])

        ax.set_title(f"Channel {ch}")
        ax.set_xlabel(x_label)
        ax.set_ylabel("Counts")
        ax.xaxis.set_minor_locator(AutoMinorLocator())
        ax.yaxis.set_minor_locator(AutoMinorLocator())

    fig_hist.tight_layout()
    plt.show()
    
    
def save_acquisition_data(cfg, time_ns, waveforms_raw, waveforms_cond, results_df):
    """Saves pulse summary tables to CSV, waveforms to NPZ, and settings to JSON."""
    if not cfg.get("save_data", False):
        return

    out_dir = Path(cfg.get("output_dir", "./picoscope_captures"))
    out_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = f"{cfg.get('run_prefix', 'run')}_{timestamp}"

    # 1. Save configuration metadata to JSON
    config_path = out_dir / f"{base_name}_config.json"
    with open(config_path, "w") as f:
        json.dump(cfg, f, indent=4)

    # 2. Save pulse parameter DataFrames to CSV for each active channel
    for ch, df in results_df.items():
        csv_path = out_dir / f"{base_name}_ch{ch}_pulses.csv"
        df.to_csv(csv_path, index=False)
        print(f"Saved Channel {ch} pulse metrics to {csv_path}")

    # 3. Save raw and conditioned waveforms to a compressed NumPy archive
    if cfg.get("save_waveforms", True):
        npz_dict = {"time_ns": time_ns}
        for ch in waveforms_raw.keys():
            npz_dict[f"ch{ch}_raw_mv"] = np.asarray(waveforms_raw[ch])
            npz_dict[f"ch{ch}_cond_mv"] = np.asarray(waveforms_cond[ch])

        npz_path = out_dir / f"{base_name}_waveforms.npz"
        np.savez_compressed(npz_path, **npz_dict)
        print(f"Saved waveforms to {npz_path}")


if __name__ == "__main__":
    time_axis, raw_data, cond_data, pulse_tables = run_acquisition(CONFIG)

    for channel_name, df_table in pulse_tables.items():
        print(f"\n--- Channel {channel_name} Pulse Summary ---")
        print(df_table[["waveform_id", "pulse_height", "time_over_threshold",
                        "area_over_threshold", "t_cross_1", "t_peak", "t_cross_2"]].to_string(index=False))

    save_acquisition_data(CONFIG, time_axis, raw_data, cond_data, pulse_tables)
    plot_results(CONFIG, time_axis, raw_data, cond_data, pulse_tables)
    
    

data = np.load("./picoscope_captures/pulse_run_20261027_090000_waveforms.npz")
time_ns = data["time_ns"]
chA_raw = data["chA_raw_mv"]      # 2D array of shape (num_waveforms, num_samples)
chA_cond = data["chA_cond_mv"]