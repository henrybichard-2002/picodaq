"""Decoder for PicoDAQ ``.pdaq`` recordings.

Works with or without the compiled ``daqcore`` module (pure-Python fallback, slower but dependency-free
apart from numpy).

    from picodaq.decode import load
    run = load("run.pdaq")
    run.pulses["height_mv"], run.pulses["time_s"], run.pulses["channel"] ...
    t, r, err = run.rate(bin_s=1.0)
    run.waveforms["mv"], run.waveforms["t_ns"]

File layout (little endian):
    "PDAQ1\\0\\0\\0" | u32 json_len | header json
    blocks: u8 type | u32 count | u32 payload_len | payload
        1   pulses    per pulse: varint d_event, varint d_time_ns, u8 channel, varint height_q, f32 area,
                      zigzag varint t_cross1*10, t_peak*10, t_cross2*10 (ns, relative to the trigger)
        2   waveforms varint n_samples, then per waveform: varint d_event, u8 channel,
                      n_samples zigzag varints of the ADC difference to the previous sample
        3   packed    u8 word_bits (16/32/64), u8 channel, u8 flags (bit0 timestamps), u8 0, `count` little-endian
                      words, then (if timestamps) per word varint d_event, varint d_time_ns (deltas per channel).
                      64-bit: [63] pileup [47-62] raw ADC [16-46] rise index [0-15] ToT samples
                      32-bit: [31] pileup [20-30] raw ADC >> amp_shift [8-19] rise index [0-7] ToT samples (<=255)
                      16-bit: [15] pileup [8-14] raw ADC >> amp_shift [4-7] coarse rise bin (n_samples/16)
                              [0-3] ToT category = bit_length(ToT samples), capped at 15
                      raw = int(amp_mv/range_mv*max_adc); rise = int((t_rise_ns+pre_trig_ns)/dt_ns); ToT = int(width/dt)
        255 footer    json run summary (absent if the run crashed)
    d_event / d_time_ns accumulate across blocks. height_q is in 1/height_quanta_per_lsb ADC LSBs of the
    channel's range (header format 2); format 1 files store 0.01 mV units.
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field

import numpy as np

try:  # compiled fast path
    from . import daqcore as _core
except Exception:  # pragma: no cover
    _core = None


# --------------------------------------------------------------------------- pure python parser
def _varint(buf, pos):
    v = 0
    s = 0
    n = len(buf)
    while pos < n:
        c = buf[pos]
        pos += 1
        v |= (c & 0x7F) << s
        if not c & 0x80:
            break
        s += 7
    return v, pos


def _zz(v):
    return (v >> 1) ^ -(v & 1)


def _parse_python(path):
    with open(path, "rb") as f:
        data = f.read()
    if data[:5] != b"PDAQ1":
        raise ValueError(f"{path} is not a .pdaq file")
    (hlen,) = struct.unpack_from("<I", data, 8)
    header = data[12:12 + hlen].decode()
    pos = 12 + hlen
    footer = ""
    ev = tn = wev = 0
    P = {k: [] for k in ("event", "time_ns", "channel", "height_q", "area", "t_cross1_ns", "t_peak_ns", "t_cross2_ns")}
    W_ev, W_ch, W_s, w_n = [], [], [], 0
    PK = {"bits": 0, "word": [], "channel": [], "event": [], "time_ns": []}
    pev = [0] * 256
    ptn = [0] * 256
    while pos + 9 <= len(data):
        typ, count, plen = struct.unpack_from("<BII", data, pos)
        pos += 9
        if pos + plen > len(data):
            break  # truncated tail
        buf = data[pos:pos + plen]
        pos += plen
        p = 0
        if typ == 1:
            for _ in range(count):
                d, p = _varint(buf, p); ev += d
                d, p = _varint(buf, p); tn += d
                ch = buf[p]; p += 1
                h, p = _varint(buf, p)
                (a,) = struct.unpack_from("<f", buf, p); p += 4
                t1, p = _varint(buf, p)
                tp, p = _varint(buf, p)
                t2, p = _varint(buf, p)
                P["event"].append(ev); P["time_ns"].append(tn); P["channel"].append(ch)
                P["height_q"].append(h); P["area"].append(a)
                P["t_cross1_ns"].append(_zz(t1) / 10); P["t_peak_ns"].append(_zz(tp) / 10)
                P["t_cross2_ns"].append(_zz(t2) / 10)
        elif typ == 2:
            w_n, p = _varint(buf, p)
            for _ in range(count):
                d, p = _varint(buf, p); wev += d
                ch = buf[p]; p += 1
                prev = 0
                for _k in range(w_n):
                    d, p = _varint(buf, p)
                    prev += _zz(d)
                    W_s.append(prev)
                W_ev.append(wev); W_ch.append(ch)
        elif typ == 3:
            bits, ch, fl = buf[0], buf[1], buf[2]
            nb = bits // 8
            p = 4
            words = np.frombuffer(buf, dtype=f"<u{nb}", count=count, offset=p).astype(np.uint64)
            p += count * nb
            PK["bits"] = bits
            PK["word"].append(words); PK["channel"].append(np.full(count, ch, np.uint8))
            if fl & 1:
                evs = np.empty(count, np.uint32); tns = np.empty(count, np.uint64)
                for i in range(count):
                    d, p = _varint(buf, p); pev[ch] += d
                    d, p = _varint(buf, p); ptn[ch] += d
                    evs[i] = pev[ch]; tns[i] = ptn[ch]
            else:
                evs = np.zeros(count, np.uint32); tns = np.zeros(count, np.uint64)
            PK["event"].append(evs); PK["time_ns"].append(tns)
        elif typ == 255:
            footer = buf.decode()
    dt = {"event": np.uint32, "time_ns": np.uint64, "channel": np.uint8, "height_q": np.uint32,
          "area": np.float32, "t_cross1_ns": np.float32, "t_peak_ns": np.float32, "t_cross2_ns": np.float32}
    pulses = {k: np.array(v, dtype=dt[k]) for k, v in P.items()}
    k = len(W_ev)
    wave = {"event": np.array(W_ev, dtype=np.uint32), "channel": np.array(W_ch, dtype=np.uint8),
            "adc": np.array(W_s, dtype=np.int16).reshape(k, w_n) if k else np.zeros((0, w_n), np.int16)}
    packed = {"bits": PK["bits"]}
    for key, t in (("word", np.uint64), ("channel", np.uint8), ("event", np.uint32), ("time_ns", np.uint64)):
        packed[key] = np.concatenate(PK[key]) if PK[key] else np.zeros(0, t)
    return {"header": header, "footer": footer, "pulses": pulses, "waveforms": wave, "packed": packed}


def _decode_packed(pk, header):
    """Unpack 16/32/64-bit pulse words (header: max_adc, amp_shift, pre_trig_ns, dt_ns, range_mv)."""
    bits = int(pk["bits"])
    w = pk["word"].astype(np.uint64)
    ch = pk["channel"]
    dt = header["dt_ns"]
    pre = header["pre_trig_ns"]
    max_adc = header["max_adc"]
    shift = header.get("amp_shift", 0)
    rng = np.zeros(256)
    for c, r in zip(header["channels"], header["range_mv"]):
        rng[c] = r
    if bits == 64:
        pileup = (w >> 63).astype(bool)
        raw = ((w >> 47) & 0xFFFF).astype(np.float64)
        rise = ((w >> 16) & 0x7FFFFFFF).astype(np.float64)
        tot = (w & 0xFFFF).astype(np.float64)
        t1 = rise * dt - pre
        tot_ns = tot * dt
    elif bits == 32:
        pileup = (w >> 31).astype(bool)
        raw = (((w >> 20) & 0x7FF) << np.uint64(shift)).astype(np.float64)
        rise = ((w >> 8) & 0xFFF).astype(np.float64)
        tot = (w & 0xFF).astype(np.float64)
        t1 = rise * dt - pre
        tot_ns = tot * dt
    else:
        pileup = (w >> 15).astype(bool)
        raw = (((w >> 8) & 0x7F) << np.uint64(shift)).astype(np.float64)
        coarse = ((w >> 4) & 0xF).astype(np.float64)
        cat = (w & 0xF).astype(np.float64)
        t1 = (coarse + 0.5) * header["n_samples"] / 16 * dt - pre   # centre of the coarse bin
        tot_ns = np.where(cat > 0, 1.5 * 2.0 ** (cat - 1), 0.0) * dt  # centre of the log2 category
    height = (raw / max_adc * rng[ch]).astype(np.float32)
    order = np.lexsort((pk["event"], pk["time_ns"])) if pk["time_ns"].any() else np.arange(len(w))
    thr = np.abs(np.asarray(header.get("thresholds_mv", [header["threshold_mv"]] * 4), float))[np.asarray(ch, int)]
    out = {
        "event": pk["event"], "time_ns": pk["time_ns"], "channel": ch, "height_mv": height,
        "t_cross1_ns": t1.astype(np.float32), "t_cross2_ns": (t1 + tot_ns).astype(np.float32),
        "t_peak_ns": np.full(len(w), np.nan, np.float32),  # not stored in packed modes
        "area": (0.5 * tot_ns * np.maximum(height - thr, 0.0)).astype(np.float32),  # triangle estimate
        "pileup": pileup,
    }
    return {k: v[order] for k, v in out.items()}


# ------------------------------------------------------------------------------- public API
@dataclass
class Run:
    header: dict
    footer: dict
    pulses: dict = field(default_factory=dict)
    waveforms: dict = field(default_factory=dict)

    @property
    def channels(self):
        return list(self.header.get("channels", []))

    @property
    def dt_ns(self):
        return self.header["dt_ns"]

    @property
    def duration_s(self):
        if self.footer.get("elapsed_s"):
            return self.footer["elapsed_s"]
        t = self.pulses["time_s"]
        return float(t[-1]) if len(t) else 0.0

    @property
    def settings(self):
        """GUI settings that were active for this run (header meta)."""
        return self.header.get("meta", {})

    def select(self, channel):
        m = self.pulses["channel"] == channel
        return {k: v[m] for k, v in self.pulses.items()}

    def rate(self, bin_s=1.0, channel=None, triggers=False):
        """Rate vs time with Poisson errors. triggers=True counts distinct events (all channels)."""
        t = self.pulses["time_s"]
        if channel is not None:
            t = t[self.pulses["channel"] == channel]
        if triggers:
            t = t[np.unique(self.pulses["event"], return_index=True)[1]] if len(t) else t
        end = max(self.duration_s, float(t[-1]) if len(t) else 0.0)
        edges = np.arange(0.0, end + bin_s, bin_s)
        n, _ = np.histogram(t, edges)
        return 0.5 * (edges[:-1] + edges[1:]), n / bin_s, np.sqrt(np.maximum(n, 1)) / bin_s

    def tot_ns(self):
        return self.pulses["t_cross2_ns"] - self.pulses["t_cross1_ns"]

    def triangle_area(self, threshold_mv=None):
        """Area over threshold from PH and ToT: 0.5 * ToT * (PH - threshold)  [mV ns]."""
        if threshold_mv is None:
            th = np.abs(np.asarray(self.header.get("thresholds_mv", [self.header["threshold_mv"]] * 4), float))
            thr = th[np.asarray(self.pulses["channel"], int)]
        else:
            thr = abs(threshold_mv)
        return 0.5 * self.tot_ns() * np.maximum(self.pulses["height_mv"] - thr, 0.0)

    def waveform_time_ns(self):
        n = self.waveforms["adc"].shape[1]
        return (np.arange(n) - self.header["pre_samples"]) * self.header["dt_ns"]


def load(path) -> Run:
    raw = _core.read_run(path) if _core is not None else _parse_python(path)
    header = json.loads(raw["header"])
    footer = json.loads(raw["footer"]) if raw["footer"] else {}
    chans = header.get("channels", [])
    scale = dict(zip(chans, header.get("adc_to_mv", [])))

    p = dict(raw["pulses"])
    pk = raw.get("packed")
    if pk is not None and len(pk["word"]):
        p = _decode_packed(pk, header)
    else:
        q = p.pop("height_q").astype(np.float64)
        if header.get("format", 1) >= 2:
            per_lsb = header.get("height_quanta_per_lsb", 4)
            lut = np.zeros(256)
            for c, s in scale.items():
                lut[c] = s / per_lsb
            p["height_mv"] = (q * lut[p["channel"]]).astype(np.float32)
        else:
            p["height_mv"] = (q / 100.0).astype(np.float32)
        p["pileup"] = np.zeros(len(q), dtype=bool)
    p["time_s"] = p["time_ns"].astype(np.float64) * 1e-9
    p["tot_ns"] = p["t_cross2_ns"] - p["t_cross1_ns"]

    w = dict(raw["waveforms"])
    if len(w["event"]):
        lut = np.zeros(256, dtype=np.float32)
        for c, s in scale.items():
            lut[c] = s
        w["mv"] = w["adc"].astype(np.float32) * lut[w["channel"]][:, None]
    else:
        w["mv"] = np.zeros_like(w["adc"], dtype=np.float32)
    return Run(header, footer, p, w)


def export_csv(run: Run, path):
    p = run.pulses
    cols = ["event", "time_s", "channel", "height_mv", "tot_ns", "area", "t_cross1_ns", "t_peak_ns", "t_cross2_ns"]
    np.savetxt(path, np.column_stack([p[c].astype(np.float64) for c in cols]), delimiter=",",
               header=",".join(cols), comments="", fmt=["%d", "%.9f", "%d", "%.4f", "%.2f", "%.3f", "%.1f", "%.1f", "%.1f"])


def export_npz(run: Run, path):
    np.savez_compressed(path, header=json.dumps(run.header), footer=json.dumps(run.footer),
                        **{f"pulse_{k}": v for k, v in run.pulses.items()},
                        **{f"wave_{k}": v for k, v in run.waveforms.items()})
