"""Settings schema: same keys and defaults as PicoDAQ v2.7, round trip, v2.7 file compatibility."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from picodaq import settings as S  # noqa: E402

# Defaults of PicoDAQ v2.7 (picodaq_v2.7/picodaq/gui.py: widget constructors + MainWindow.chs)
V27_GLOBAL = {
    "chA_enabled": True, "chB_enabled": False, "chC_enabled": False, "chD_enabled": False,
    "chA_range": 7, "chB_range": 7, "chC_range": 7, "chD_range": 7,
    "resolution": 1, "sample_interval_ns": 16.0, "pre_ns": 500.0, "post_ns": 4000.0, "trigger_channel": 0,
    "multi_trigger": False, "histogram_csv": True, "auto_trigger_ms": 0, "batch": 2000, "batch_ms": 500,
    "filter": 0, "int_tau_ns": 50.0, "diff_tau_ns": 200.0, "record": True, "prefix": "run",
    "waveform_mode": 0, "waveform_decimation": 1, "simulate": False, "sim_rate_hz": 5000.0,
    "view_channel": 0, "rate_bin_s": 0.25, "rate_of": 0, "rate_mode": 0, "live_window_s": 60.0,
    "deadtime_corrected": False, "show_waveforms": True, "overlay": 8, "valid_only": False, "log_scale": False,
    "encoding": 2, "store_timestamps": True, "ph_bin_group": 2, "tot_bin_group": 0, "rolling_window_s": 10.0,
    "retrigger_veto_ns": 100.0, "backup_mb": 100, "csv_rate_bin_s": 0.01, "rate_scale": 0, "rate_log": False,
    "show_all_channels": False,
}
V27_CH = {"coupling": 0, "edge": 0, "trigger": True, "threshold_mv": 40.0, "pre_ns": 500.0, "post_ns": 4000.0,
          "merge_ns": 100.0, "roi_enabled": True, "roi_mode": 0, "roi_lo_mv": 100.0, "roi_hi_mv": 300.0,
          "roi_tlo_ns": 200.0, "roi_thi_ns": 1200.0, "roi_tri": [100.0, 200.0, 250.0, 900.0, 500.0, 300.0]}


# added after v2.7 (v3.1): new keys are allowed, v2.7 keys and defaults must stay identical
ADDED = {"heatmap_scale": 0, "heatmap_cmap": 0, "page": 0, "settings_panel": True}


def test_same_keys_and_defaults_as_v27():
    d = S.defaults()
    expected = dict(V27_GLOBAL, **ADDED)
    for n in "ABCD":
        for k, v in V27_CH.items():
            expected[f"ch{n}_{k}"] = v
    expected["folder"] = d["folder"]  # cwd-dependent in both versions
    assert set(d) == set(expected), (set(d) ^ set(expected))
    for k, v in expected.items():
        assert d[k] == v and type(d[k]) is type(v), (k, d[k], v)


def test_roundtrip_and_v27_file():
    d = S.defaults()
    d["chB_enabled"] = True
    d["chB_threshold_mv"] = 90.0
    d["rate_scale"] = 1
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, "s.json")
        S.save(d, p)
        assert S.load(p) == d
        # v2.7 wrote exactly these keys; strings for combos and bare per-channel keys must be accepted too
        v27 = dict(d)
        v27["resolution"] = "14 bit"
        v27["threshold_mv"] = 55
        v27["unknown_future_key"] = 1
        with open(p, "w", encoding="utf-8") as f:
            json.dump(v27, f)
        got = S.load(p)
        assert got["resolution"] == 2
        assert all(got[f"ch{n}_threshold_mv"] == 55.0 for n in "ABCD")
        assert "unknown_future_key" not in got


def test_invalid_values_are_reported():
    for bad in ({"resolution": "99 bit"}, {"rate_bin_s": "abc"}, {"chA_roi_tri": [1, 2, 3]}, {"encoding": 7}):
        try:
            S.merge(bad)
        except ValueError as ex:
            assert "Invalid saved setting" in str(ex)
        else:
            raise AssertionError(f"accepted {bad}")


def test_validate_and_config():
    d = S.defaults()
    assert S.validate(d) == []
    d["chA_enabled"] = False
    assert any("No channel" in w for w in S.validate(d))
    d["chB_enabled"] = True
    assert S.effective_trigger_channel(d) == 1
    d["chB_threshold_mv"] = 5000.0
    assert any("threshold exceeds" in w for w in S.validate(d))
    c = S.make_config(d, "x.pdaq", "{}")
    assert c.ch_enabled == [False, True, False, False] and c.trigger_channel == 1
    assert c.roi_mode == [1, 1, 1, 1] and c.roi_lo_mv[1] == 100.0 and c.roi_hi_mv[1] == 300.0
    assert c.encoding == 2 and c.batch == 2000 and c.max_batch_ms == 500 and c.merge_ns == 100.0
    d["chB_roi_enabled"] = False
    assert S.make_config(d).roi_mode[1] == 0
    meta = S.run_meta(d, "20260101_000000")
    assert meta["roi_mode"][1] is None and meta["thresholds_mv"][1] == 5000.0 and meta["settings"] == d
    assert "Rate bin" in S.reference_text()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
