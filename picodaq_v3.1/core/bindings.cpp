#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include "engine.hpp"

namespace py = pybind11;
using namespace daq;

template <class T>
static py::array_t<T> to_np(const std::vector<T>& v) {
    py::array_t<T> a(static_cast<py::ssize_t>(v.size()));
    if (!v.empty()) std::memcpy(a.mutable_data(), v.data(), v.size() * sizeof(T));
    return a;
}

PYBIND11_MODULE(daqcore, m) {
    m.doc() = "PicoScope 5000A fast DAQ core (acquisition, analysis, compact storage)";

    py::class_<Config>(m, "Config")
        .def(py::init<>())
        .def_property("ch_enabled",
            [](Config& c) { return std::vector<bool>(c.ch_enabled, c.ch_enabled + MAX_CH); },
            [](Config& c, std::vector<bool> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_enabled[i] = v[i]; })
        .def_property("ch_range",
            [](Config& c) { return std::vector<int>(c.ch_range, c.ch_range + MAX_CH); },
            [](Config& c, std::vector<int> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_range[i] = v[i]; })
        .def_property("ch_coupling",
            [](Config& c) { return std::vector<int>(c.ch_coupling, c.ch_coupling + MAX_CH); },
            [](Config& c, std::vector<int> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_coupling[i] = v[i]; })
        .def_property("ch_thr_mv",
            [](Config& c) { return std::vector<double>(c.ch_thr_mv, c.ch_thr_mv + MAX_CH); },
            [](Config& c, std::vector<double> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_thr_mv[i] = v[i]; })
        .def_property("ch_rising",
            [](Config& c) { return std::vector<bool>(c.ch_rising, c.ch_rising + MAX_CH); },
            [](Config& c, std::vector<bool> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_rising[i] = v[i]; })
        .def_property("roi_lo_mv",
            [](Config& c) { return std::vector<double>(c.roi_lo_mv, c.roi_lo_mv + MAX_CH); },
            [](Config& c, std::vector<double> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.roi_lo_mv[i] = v[i]; })
        .def_property("roi_hi_mv",
            [](Config& c) { return std::vector<double>(c.roi_hi_mv, c.roi_hi_mv + MAX_CH); },
            [](Config& c, std::vector<double> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.roi_hi_mv[i] = v[i]; })
        .def_property("ch_trig",
            [](Config& c) { return std::vector<bool>(c.ch_trig, c.ch_trig + MAX_CH); },
            [](Config& c, std::vector<bool> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_trig[i] = v[i]; })
        .def_property("ch_pre_ns",
            [](Config& c) { return std::vector<double>(c.ch_pre_ns, c.ch_pre_ns + MAX_CH); },
            [](Config& c, std::vector<double> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_pre_ns[i] = v[i]; })
        .def_property("ch_post_ns",
            [](Config& c) { return std::vector<double>(c.ch_post_ns, c.ch_post_ns + MAX_CH); },
            [](Config& c, std::vector<double> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_post_ns[i] = v[i]; })
        .def_property("ch_merge_ns",
            [](Config& c) { return std::vector<double>(c.ch_merge_ns, c.ch_merge_ns + MAX_CH); },
            [](Config& c, std::vector<double> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.ch_merge_ns[i] = v[i]; })
        .def_property("roi_mode",
            [](Config& c) { return std::vector<int>(c.roi_mode, c.roi_mode + MAX_CH); },
            [](Config& c, std::vector<int> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.roi_mode[i] = v[i]; })
        .def_property("roi_t_lo_ns",
            [](Config& c) { return std::vector<double>(c.roi_t_lo_ns, c.roi_t_lo_ns + MAX_CH); },
            [](Config& c, std::vector<double> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.roi_t_lo_ns[i] = v[i]; })
        .def_property("roi_t_hi_ns",
            [](Config& c) { return std::vector<double>(c.roi_t_hi_ns, c.roi_t_hi_ns + MAX_CH); },
            [](Config& c, std::vector<double> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.roi_t_hi_ns[i] = v[i]; })
        .def_property("roi_poly",
            [](Config& c) { return std::vector<std::vector<double>>(c.roi_poly, c.roi_poly + MAX_CH); },
            [](Config& c, std::vector<std::vector<double>> v) { for (size_t i = 0; i < v.size() && i < MAX_CH; ++i) c.roi_poly[i] = v[i]; })
        .def_readwrite("multi_trigger", &Config::multi_trigger)
        .def_readwrite("resolution", &Config::resolution)
        .def_readwrite("target_dt_ns", &Config::target_dt_ns)
        .def_readwrite("pre_ns", &Config::pre_ns)
        .def_readwrite("post_ns", &Config::post_ns)
        .def_readwrite("trigger_channel", &Config::trigger_channel)
        .def_readwrite("auto_trigger_ms", &Config::auto_trigger_ms)
        .def_readwrite("batch", &Config::batch)
        .def_readwrite("max_batch_ms", &Config::max_batch_ms)
        .def_readwrite("filter", &Config::filter)
        .def_readwrite("int_tau_ns", &Config::int_tau_ns)
        .def_readwrite("diff_tau_ns", &Config::diff_tau_ns)
        .def_readwrite("ph_bins", &Config::ph_bins)
        .def_readwrite("tot_bins", &Config::tot_bins)
        .def_readwrite("save_waveforms", &Config::save_waveforms)
        .def_readwrite("save_waveform_every", &Config::save_waveform_every)
        .def_readwrite("waveform_ring", &Config::waveform_ring)
        .def_readwrite("simulate", &Config::simulate)
        .def_readwrite("sim_rate_hz", &Config::sim_rate_hz)
        .def_readwrite("output_path", &Config::output_path)
        .def_readwrite("encoding", &Config::encoding)
        .def_readwrite("store_timestamps", &Config::store_timestamps)
        .def_readwrite("merge_ns", &Config::merge_ns)
        .def_readwrite("poll_ms", &Config::poll_ms)
        .def_readwrite("meta_json", &Config::meta_json);

    py::class_<Engine>(m, "Engine")
        .def(py::init<>())
        .def("start", [](Engine& e, const Config& c) {
            py::gil_scoped_release r; return e.start(c);
        })
        .def("stop", [](Engine& e) { py::gil_scoped_release r; e.stop(); })
        .def("set_threshold", &Engine::set_threshold)
        .def("set_roi", &Engine::set_roi)
        .def("set_roi_ex", &Engine::set_roi_ex)
        .def("time_hist", [](Engine& e, size_t from, bool partial) {
            TimeHist h = e.time_hist(from, partial);
            py::dict d;
            d["bin_s"] = h.bin_s; d["start"] = h.start;
            d["seen"] = to_np(h.seen); d["live_s"] = to_np(h.live_s);
            py::list pul, roi;
            for (int c = 0; c < MAX_CH; ++c) { pul.append(to_np(h.pul[c])); roi.append(to_np(h.roi[c])); }
            d["pulses"] = pul; d["roi"] = roi;
            return d;
        }, py::arg("from_bin") = 0, py::arg("partial") = false)
        .def("set_waveform_valid_only", &Engine::set_waveform_valid_only)
        .def("clear_histograms", &Engine::clear_histograms)
        .def("stats", [](Engine& e) {
            Stats s = e.stats();
            py::dict d;
            d["running"] = s.running; d["elapsed_s"] = s.elapsed_s; d["live_s"] = s.live_s;
            d["triggers"] = s.triggers; d["batches"] = s.batches;
            d["file_bytes"] = s.file_bytes; d["writer_pending"] = s.writer_pending;
            d["pulses"] = std::vector<uint64_t>(s.pulses, s.pulses + MAX_CH);
            d["dt_ns"] = s.dt_ns; d["pre_samples"] = s.pre_samples; d["n_samples"] = s.n_samples;
            d["waveform_gen"] = s.waveform_gen; d["error"] = s.error;
            d["acq_wait_s"] = s.acq_wait_s; d["ana_busy_s"] = s.ana_busy_s;
            d["full_depth"] = s.full_depth; d["free_depth"] = s.free_depth;
            d["waves_dropped"] = s.waves_dropped; d["partial_batches"] = s.partial_batches;
            d["enc_bits"] = s.enc_bits; d["max_adc_spec"] = s.max_adc_spec; d["amp_shift"] = s.amp_shift;
            d["seen"] = s.seen; d["vetoed"] = s.vetoed; d["pileup"] = s.pileup; d["rearm_s"] = s.rearm_s;
            d["multi_trigger_active"] = s.multi_trigger_active;
            d["tot_mean_ns"] = s.tot_mean_ns; d["t_runblock_s"] = s.t_runblock_s; d["t_getvalues_s"] = s.t_getvalues_s;
            d["t_copy_s"] = s.t_copy_s; d["t_poll_s"] = s.t_poll_s; d["readout_s"] = s.readout_s;
            return d;
        })
        .def("histogram2d", [](Engine& e, int ch) {
            double phmax = 0, tmax = 0, phoff = 0; int nph = 0, nt = 0;
            auto h = e.histogram2d(ch, phmax, tmax, nph, nt, phoff);
            py::array_t<uint32_t> a({static_cast<py::ssize_t>(nph), static_cast<py::ssize_t>(nt)});
            if (!h.empty()) std::memcpy(a.mutable_data(), h.data(), h.size() * sizeof(uint32_t));
            return py::make_tuple(a, phmax, tmax, phoff);
        })
        .def("waveforms", [](Engine& e, int ch) {
            std::vector<float> mv; std::vector<PulseResult> res; int n = 0;
            e.waveforms(ch, mv, res, n);
            const py::ssize_t k = static_cast<py::ssize_t>(res.size());
            py::array_t<float> w({k, static_cast<py::ssize_t>(n)});
            if (!mv.empty()) std::memcpy(w.mutable_data(), mv.data(), mv.size() * sizeof(float));
            py::array_t<float> r({k, static_cast<py::ssize_t>(6)});
            float* rp = r.mutable_data();
            for (py::ssize_t i = 0; i < k; ++i) {
                const PulseResult& p = res[i];
                float row[6] = {p.valid ? 1.f : 0.f, p.height, p.tot, p.t_cross1, p.t_peak, p.t_cross2};
                std::memcpy(rp + i * 6, row, sizeof row);
            }
            return py::make_tuple(w, r);
        });

    m.def("read_run", [](const std::string& path) {
        RunData d;
        if (!read_run(path, d)) throw std::runtime_error("not a valid .pdaq file: " + path);
        py::dict o;
        o["header"] = d.header_json; o["footer"] = d.footer_json;
        py::dict p;
        p["event"] = to_np(d.p_event); p["time_ns"] = to_np(d.p_time_ns); p["channel"] = to_np(d.p_ch);
        p["height_q"] = to_np(d.p_height_q); p["area"] = to_np(d.p_area);
        p["t_cross1_ns"] = to_np(d.p_t1); p["t_peak_ns"] = to_np(d.p_tpk); p["t_cross2_ns"] = to_np(d.p_t2);
        o["pulses"] = p;
        py::dict pk;
        pk["bits"] = d.pk_bits; pk["word"] = to_np(d.pk_word); pk["channel"] = to_np(d.pk_ch);
        pk["event"] = to_np(d.pk_event); pk["time_ns"] = to_np(d.pk_time_ns);
        o["packed"] = pk;
        py::dict w;
        w["event"] = to_np(d.w_event); w["channel"] = to_np(d.w_ch);
        const py::ssize_t n = static_cast<py::ssize_t>(d.w_n);
        const py::ssize_t k = n ? static_cast<py::ssize_t>(d.w_samples.size() / n) : 0;
        py::array_t<int16_t> s({k, n});
        if (k) std::memcpy(s.mutable_data(), d.w_samples.data(), d.w_samples.size() * sizeof(int16_t));
        w["adc"] = s;
        o["waveforms"] = w;
        return o;
    });
}
