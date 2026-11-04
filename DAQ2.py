# -*- coding: utf-8 -*-
"""
Optimized PicoScope 5444D MSO & CAEN N14xxET Acquisition Script
"""
import ctypes
import csv
import time
import numpy as np
import pandas as pd
import json
from pathlib import Path
from datetime import datetime
import matplotlib.pyplot as plt
from matplotlib.ticker import AutoMinorLocator
from numba import njit
from picosdk.ps5000a import ps5000a as ps
from picosdk.functions import assert_pico_ok

# =============================================================================
# PUBLICATION QUALITY PLOTTING SETUP
# =============================================================================
def configure_plot_style():
    """Sets Matplotlib parameters for clean publication-ready figures."""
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
    "num_waveforms": 1000,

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
    "hist_parameter": "pulse_height",
    "hist_bins": None,
    "hist_xlim": None,
    
    # Data saving settings
    "save_data": True,
    "save_waveforms": True,
    "output_dir": "./picoscope_captures",
    "run_prefix": "pulse_run",
}

def fetch_caen_metadata(ip_address="169.254.89.100", channel=3):
    """Temporarily connects to the CAEN crate to read active HV parameters."""
    try:
        caen = ctypes.cdll.LoadLibrary("CAENHVWrapper.dll")
    except OSError:
        print("CAENHVWrapper.dll not found. Skipping HV metadata.")
        return {"error": "DLL not found"}

    handle = ctypes.c_int(-1)
    res = caen.CAENHV_InitSystem(ctypes.c_int(11), ctypes.c_int(0), 
                                 ip_address.encode('utf-8'), b"admin", b"admin", 
                                 ctypes.byref(handle))
    
    if res != 0:
        print(f"Failed to connect to CAEN for metadata (Error {res}).")
        return {"error": f"Connection failed with code {res}"}
        
    ch_list = (ctypes.c_ushort * 1)(channel)
    
    def read_float(param):
        val = (ctypes.c_float * 1)()
        caen.CAENHV_GetChParam(handle, 0, param, 1, ch_list, val)
        return round(float(val[0]), 3)
        
    def read_int(param):
        val = (ctypes.c_int * 1)()
        caen.CAENHV_GetChParam(handle, 0, param, 1, ch_list, val)
        return int(val[0])

    hv_metadata = {
        "ip_address": ip_address,
        "channel": channel,
        "V0Set_V": read_float(b"V0Set"),
        "I0Set_uA": read_float(b"I0Set"),
        "VMon_V": read_float(b"VMon"),
        "IMon_uA": read_float(b"IMon"),
        "Power_State": "ON" if read_int(b"Pw") == 1 else "OFF"
    }
    
    caen.CAENHV_DeinitSystem(handle)
    return hv_metadata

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
@njit
def _apply_cr_differentiator(data, alpha):
    out = np.zeros_like(data)
    for i in range(1, len(data)):
        out[i] = alpha * (out[i - 1] + data[i] - data[i - 1])
    return out

@njit
def _apply_rc_integrator(data, alpha):
    out = np.zeros_like(data)
    out[0] = data[0]
    for i in range(1, len(data)):
        out[i] = alpha * data[i] + (1.0 - alpha) * out[i - 1]
    return out

def condition_signal(voltage_mv, dt_ns, mode, int_tau_ns, diff_tau_ns):
    """Applies optional numerical integration and differentiation filters."""
    mode = mode.upper()
    if mode == "NONE":
        return voltage_mv.copy()

    filtered = voltage_mv.astype(float).copy()

    if mode in ["DIFFERENTIATE", "CR_RC"]:
        alpha_d = diff_tau_ns / (diff_tau_ns + dt_ns)
        filtered = _apply_cr_differentiator(filtered, alpha_d)

    if mode in ["INTEGRATE", "CR_RC"]:
        alpha_i = dt_ns / (int_tau_ns + dt_ns)
        filtered = _apply_rc_integrator(filtered, alpha_i)

    return filtered

def analyze_pulse(time_ns, signal_mv, threshold_mv, edge):
    """Extracts timing, amplitude, and integral metrics from a single waveform."""
    edge = edge.upper()
    is_positive = edge in ["LEADING", "RISING"]

    if is_positive:
        over = signal_mv >= threshold_mv
    else:
        over = signal_mv <= threshold_mv

    transitions = np.diff(over.astype(np.int8))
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
    v0, v1 = signal_mv[idx1], signal_mv[idx1 + 1]
    t0, t1 = time_ns[idx1], time_ns[idx1 + 1]
    frac1 = (threshold_mv - v0) / (v1 - v0) if v1 != v0 else 0.0
    t_cross_1 = t0 + frac1 * (t1 - t0)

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

    if status == 3:
        print("Device is locked by a previous run. Resetting active handles...")
        for h in range(16384, 16392):
            ps.ps5000aCloseUnit(ctypes.c_int16(h))
        time.sleep(0.5)

        print("Retrying connection...")
        status = ps.ps5000aOpenUnit(ctypes.byref(chandle), None, resolution)

    usb_powered = False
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

# =============================================================================
# HARDWARE ACQUISITION PIPELINE WITH LIVE PROCESSING
# =============================================================================
def run_acquisition_live(cfg):
    res_key = f"PS5000A_DR_{cfg['bit_resolution'].upper()}"
    resolution = ps.PS5000A_DEVICE_RESOLUTION[res_key]
    status = {}

    print("Opening PicoScope...")
    chandle, usb_powered = open_picoscope_safely(resolution)

    try:
        available_channels = ["A", "B"] if usb_powered else ["A", "B", "C", "D"]
        active_channels = [ch.upper() for ch in cfg["active_channels"]]

        coupling_enum = ps.PS5000A_COUPLING[f"PS5000A_{cfg['coupling'].upper()}"]
        for ch in available_channels:
            ch_enum = ps.PS5000A_CHANNEL[f"PS5000A_CHANNEL_{ch}"]
            if ch in active_channels:
                rng_str = cfg["channel_ranges"][ch].upper()
                rng_enum = ps.PS5000A_RANGE[f"PS5000A_{rng_str}"]
                status[f"setCh{ch}"] = ps.ps5000aSetChannel(chandle, ch_enum, 1, coupling_enum, rng_enum, 0.0)
            else:
                status[f"setCh{ch}"] = ps.ps5000aSetChannel(chandle, ch_enum, 0, coupling_enum, ps.PS5000A_RANGE["PS5000A_2V"], 0.0)
            assert_pico_ok(status[f"setCh{ch}"])

        max_adc = ctypes.c_int16()
        status["maximumValue"] = ps.ps5000aMaximumValue(chandle, ctypes.byref(max_adc))
        assert_pico_ok(status["maximumValue"])
        max_adc_val = float(max_adc.value)

        trig_ch = cfg["trigger_channel"].upper()
        trig_ch_enum = ps.PS5000A_CHANNEL[f"PS5000A_CHANNEL_{trig_ch}"]
        trig_range_mv = RANGE_MAP_MV[cfg["channel_ranges"][trig_ch].upper()]
        threshold_adc = int(np.clip((cfg["threshold_mv"] / trig_range_mv) * max_adc_val, -max_adc_val, max_adc_val))
        
        edge_str = cfg["trigger_edge"].upper()
        dir_key = "PS5000A_RISING" if edge_str in ["LEADING", "RISING"] else "PS5000A_FALLING"
        status["trigger"] = ps.ps5000aSetSimpleTrigger(chandle, 1, trig_ch_enum, threshold_adc, ps.PS5000A_THRESHOLD_DIRECTION[dir_key], 0, int(cfg["auto_trigger_ms"]))
        assert_pico_ok(status["trigger"])

        est_pre = max(10, int(round(cfg["pre_trigger_ns"] / cfg["target_dt_ns"])))
        est_post = max(10, int(round(cfg["post_trigger_ns"] / cfg["target_dt_ns"])))
        timebase, actual_dt_ns = find_best_timebase(chandle, cfg["target_dt_ns"], est_pre + est_post)

        pre_samples = max(10, int(round(cfg["pre_trigger_ns"] / actual_dt_ns)))
        post_samples = max(10, int(round(cfg["post_trigger_ns"] / actual_dt_ns)))
        total_samples = pre_samples + post_samples
        print(f"Sampling interval set to {actual_dt_ns:.2f} ns.")

        buffers = {}
        mode = ps.PS5000A_RATIO_MODE["PS5000A_RATIO_MODE_NONE"]
        for ch in active_channels:
            ch_enum = ps.PS5000A_CHANNEL[f"PS5000A_CHANNEL_{ch}"]
            buffers[ch] = (ctypes.c_int16 * total_samples)()
            status[f"buf_{ch}"] = ps.ps5000aSetDataBuffer(chandle, ch_enum, ctypes.byref(buffers[ch]), total_samples, 0, mode)
            assert_pico_ok(status[f"buf_{ch}"])

        time_ns = (np.arange(total_samples) - pre_samples) * actual_dt_ns

        plt.ion()
        configure_plot_style()
        fig, (ax_cps, ax_ph) = plt.subplots(1, 2, figsize=(10, 4.5))
        fig.canvas.manager.set_window_title('Live Acquisition Dashboard')

        cps_times, cps_rates = [], []
        line_cps, = ax_cps.plot([], [], '-', color="#1f77b4", linewidth=1.5)
        ax_cps.set_xlabel("Runtime (s)")
        ax_cps.set_ylabel("Count Rate (CPS)")
        ax_cps.set_title("Trigger Rate")

        max_mv = RANGE_MAP_MV[cfg["channel_ranges"][active_channels[0]].upper()]
        hist_bins = np.linspace(0, max_mv, 100)
        hist_counts = np.zeros(len(hist_bins) - 1)
        _, _, bar_container = ax_ph.hist(hist_bins[:-1], bins=hist_bins, weights=hist_counts, color="#2b5c8f", edgecolor="black", linewidth=0.8)
        ax_ph.set_xlabel("Pulse Height (mV)")
        ax_ph.set_ylabel("Counts")
        ax_ph.set_title("Pulse Height Spectrum")
        fig.tight_layout()

        out_dir = Path(cfg.get("output_dir", "./picoscope_captures"))
        out_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        print("Fetching CAEN HV parameters for metadata...")
        cfg["caen_hv_status"] = fetch_caen_metadata("169.254.89.100", channel=0)
        
        config_path = out_dir / f"{cfg.get('run_prefix', 'run')}_{timestamp}_config.json"
        with open(config_path, "w") as f:
            json.dump(cfg, f, indent=4)
    
        csv_path = out_dir / f"{cfg.get('run_prefix', 'run')}_{timestamp}_live_pulses.csv"

        with open(csv_path, 'w', newline='') as csvfile:
            writer = csv.writer(csvfile)
            writer.writerow(["waveform_id", "channel", "amplitude_mv", "t_peak_ns", "t_rise_cross_ns", "t_fall_cross_ns"])

            start_time = time.time()
            last_print_time = start_time
            last_plot_time = start_time
            
            pulses_since_last_print = 0
            total_valid_pulses = 0

            for i in range(cfg["num_waveforms"]):
                time_indisposed_ms = ctypes.c_int32()
                
                status["runBlock"] = ps.ps5000aRunBlock(chandle, pre_samples, post_samples, timebase, ctypes.byref(time_indisposed_ms), 0, None, None)
                assert_pico_ok(status["runBlock"])

                ready = ctypes.c_int16(0)
                while ready.value == 0:
                    ps.ps5000aIsReady(chandle, ctypes.byref(ready))
                    time.sleep(0.001)

                c_max_samples = ctypes.c_int32(total_samples)
                overflow = ctypes.c_int16()
                status["getValues"] = ps.ps5000aGetValues(chandle, 0, ctypes.byref(c_max_samples), 1, mode, 0, ctypes.byref(overflow))
                assert_pico_ok(status["getValues"])

                valid_pulses_in_block = 0
                new_heights = []

                for ch in active_channels:
                    ch_range_mv = RANGE_MAP_MV[cfg["channel_ranges"][ch].upper()]
                    raw_adc = np.frombuffer(buffers[ch], dtype=np.int16, count=c_max_samples.value)
                    raw_mv = (raw_adc.astype(float) / max_adc_val) * ch_range_mv

                    cond_mv = condition_signal(raw_mv, actual_dt_ns, cfg["filter_mode"], cfg["integration_tau_ns"], cfg["differentiation_tau_ns"])
                    metrics = analyze_pulse(time_ns, cond_mv, cfg["threshold_mv"], cfg["trigger_edge"])

                    if metrics["valid"]:
                        writer.writerow([
                            i, ch, 
                            metrics["pulse_height"], 
                            metrics["t_peak"], 
                            metrics["t_cross_1"], 
                            metrics["t_cross_2"]
                        ])
                        new_heights.append(metrics["pulse_height"])
                        valid_pulses_in_block += 1
                
                pulses_since_last_print += valid_pulses_in_block
                total_valid_pulses += valid_pulses_in_block
                current_time = time.time()
                dt_print = current_time - last_print_time

                if new_heights:
                    batch_counts, _ = np.histogram(new_heights, bins=hist_bins)
                    hist_counts += batch_counts

                if dt_print >= 1.0:
                    current_cps = pulses_since_last_print / dt_print
                    
                    print(f"[{current_time - start_time:.1f}s] Waveform: {i}/{cfg['num_waveforms']} | Rate: {current_cps:.2f} CPS | Total Pulses: {total_valid_pulses}")
                    
                    cps_times.append(current_time - start_time)
                    cps_rates.append(current_cps)
                    
                    pulses_since_last_print = 0
                    last_print_time = current_time

                    if current_time - last_plot_time >= 1.0:
                        line_cps.set_data(cps_times, cps_rates)
                        ax_cps.relim()
                        ax_cps.autoscale_view()

                        for count, rect in zip(hist_counts, bar_container):
                            rect.set_height(count)
                        ax_ph.relim()
                        ax_ph.autoscale_view()

                        plt.pause(0.01) 
                        last_plot_time = current_time
                        
                    csvfile.flush()

            print(f"Acquisition complete. Processed {cfg['num_waveforms']} waveforms.")
            print(f"Data saved to {csv_path}")

        plt.ioff()
        plt.show(block=True)

    finally:
        if chandle.value > 0:
            ps.ps5000aStop(chandle)
            ps.ps5000aCloseUnit(chandle)
            print("PicoScope connection closed safely.")

if __name__ == "__main__":
    run_acquisition_live(CONFIG)