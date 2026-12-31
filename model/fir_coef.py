"""FIR taps to upload words: quantization, the tap stream, checksums, the responses and the
level checks, and the golden vectors for the XIAO's C code.

    uv run python -m model.fir_coef           # rewrites model/golden/eq_fir.json

Spec: docs/eq-fir-design.md sections 3, 6 and 7; the engine and the commands: model/eq_fir.py.

Quantization, per channel and filter: s = (1 - 2^-16) / max |H| on a 65,536-point FFT, always
applied, up or down; m = round(h * s * 2^17), ties to even. The gain word of the IIR bank undoes
s (gain_words()). Then |m| <= 2^17 - 1 and sum |m| < 2^21 must hold.

An upload is 'H' with the bank, the words of fir_image() as 'J', and 'Z' with fir_crc(), which
runs over the H data word too. Source and delays of the path go into the IIR bank's image
(eq_iir.bank_image(path=...)).

Comparing C with the golden vectors: integers, words and checksums exactly; the doubles of a
response within 1e-9 (absolute), levels within 1e-6 dB. "formats" has the grid of the responses
(log_points(): f_i = 10 * 2400^(i / 479) Hz) and the generator of the long tap lists
(lcg_taps()). The scale s comes from an FFT, whose
last bits differ between libraries, so the vectors carry s (hex float) and the taps follow from
it exactly.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Sequence

import numpy as np

from model import eq_iir as iir
from model.eq_fir import (CHAIN, D_RESET, DLY, DRY, F0, F1, FIR_ONLY, KEEP, N_TAPS, SUM_LIMIT, TAP_F,
                          TAP_W)

FS = 48000
N_FFT = 65536
PEAK = 1.0 - 2.0 ** -16             # the scaled filter's peak gain
M_MAX = (1 << (TAP_W - 1)) - 1
NODE_LIMIT_DB = 18.0                # highest level inside the cascade (24 dB - 6 dB for the crest)
PREAMP_MARGIN_DB = 1.0
N_POINTS = 480
GOLDEN = Path(__file__).resolve().parent / "golden" / "eq_fir.json"
GOLDEN_VERSION = 1


# --- quantization --------------------------------------------------------------------------

def peak_gain(h: Sequence[float]) -> float:
    """max |H(f)| on the 65,536-point grid."""
    return float(np.abs(np.fft.rfft(np.asarray(h, dtype=float), N_FFT)).max())


def scale(h: Sequence[float]) -> float:
    p = peak_gain(h)
    if not (math.isfinite(p) and p > 0.0):
        raise ValueError("the filter has no finite, non-zero gain")
    return PEAK / p


def quantize(h: Sequence[float], s: float) -> np.ndarray:
    """round(h * s * 2^17), ties to even. ValueError if check_taps() fails."""
    m = np.rint(np.asarray(h, dtype=float) * s * float(1 << TAP_F))
    if not np.all(np.isfinite(m)) or np.abs(m).max(initial=0.0) > M_MAX:
        raise ValueError("a tap is out of range")
    m = m.astype(np.int64)
    check_taps(m)
    return m


def check_taps(m: Sequence[int]) -> None:
    m = np.asarray(m, dtype=np.int64)
    if np.abs(m).max(initial=0) > M_MAX:
        raise ValueError("a tap is out of range")
    if int(np.abs(m).sum()) >= SUM_LIMIT:
        raise ValueError("the taps' absolute sum is 16 or more")


def gain_words(preamp: float, s: float) -> tuple[int, int]:
    """(gain word, dry gain word) for a linear preamp and the filter's scale: the gain word
    undoes the scale, the dry signal gets the preamp, at most 1."""
    return iir.gain_word(preamp / s), iir.gain_word(min(preamp, 1.0))


# --- upload --------------------------------------------------------------------------------

def pack(taps: Sequence[int]) -> list[int]:
    """18-bit two's complement taps as a stream of 32-bit words, LSB first."""
    if len(taps) * TAP_W % 32:
        raise ValueError("the taps must fill whole words")
    v = 0
    out, have = [], 0
    for m in taps:
        m = int(m)
        if not -(1 << (TAP_W - 1)) <= m < (1 << (TAP_W - 1)):
            raise ValueError(f"tap {m} is not an {TAP_W}-bit number")
        v |= (m & ((1 << TAP_W) - 1)) << have
        have += TAP_W
        while have >= 32:
            out.append(v & 0xFFFFFFFF)
            v >>= 32
            have -= 32
    return out


def unpack(words: Sequence[int]) -> list[int]:
    v, have, out = 0, 0, []
    for w in words:
        v |= (w & 0xFFFFFFFF) << have
        have += 32
        while have >= TAP_W:
            m = v & ((1 << TAP_W) - 1)
            out.append(m - (1 << TAP_W) if m >> (TAP_W - 1) else m)
            v >>= TAP_W
            have -= TAP_W
    return out


def fir_image(ma: Sequence[int], mb: Sequence[int], n_taps: int = N_TAPS) -> list[int]:
    """The 'J' words of a bank: channel A's taps, then channel B's, each filled up with zeros
    to n_taps."""
    if max(len(ma), len(mb)) > n_taps:
        raise ValueError(f"at most {n_taps} taps")
    t = np.zeros((2, n_taps), dtype=np.int64)
    t[0, :len(ma)], t[1, :len(mb)] = ma, mb
    return pack(t.reshape(-1))


def fir_crc(bank: int, words: Sequence[int]) -> int:
    """'Z' for an upload into FIR bank 0 (F0) or 1 (F1): CRC-32 over the H word and the J words."""
    if bank not in (0, 1):
        raise ValueError("FIR bank 0 or 1")
    return iir.bank_crc([bank, *words])


def words_crc(words: Sequence[int]) -> int:
    """CRC-32 of the J words alone: how the XIAO knows a stored filter, whatever its bank."""
    return iir.bank_crc(words)


def tap_data(tap: int, fade: int = 0) -> int:
    """'Y': tap 0 chain, 1 dry, 2 FIR only; crossfade over 2^fade samples."""
    if not (tap in (CHAIN, DRY, FIR_ONLY) and 0 <= fade <= iir.FADE_MAX):
        raise ValueError("tap 0..2, fade code 0..15")
    return tap | fade << 4


# --- responses and levels --------------------------------------------------------------------

def log_points(n: int = N_POINTS, lo: float = 10.0, hi: float = 24000.0) -> np.ndarray:
    return lo * (hi / lo) ** (np.arange(n) / (n - 1))


def fir_response(m: Sequence[int], f: Sequence[float]) -> np.ndarray:
    """H(f) of quantized taps (with the scale still in them)."""
    m = np.asarray(m, dtype=float) / (1 << TAP_F)
    k = np.arange(len(m))
    return np.array([np.dot(m, np.exp(-2j * np.pi * x / FS * k)) for x in f])


def stage_responses(stages: Sequence[Sequence[int]], f: Sequence[float]) -> np.ndarray:
    """H(f) of each quantized stage (stages x points)."""
    z = np.exp(-2j * np.pi * np.asarray(f, dtype=float) / FS)
    out = []
    for w in stages:
        b = [x / iir.ONE for x in w]
        out.append((b[0] + b[1] * z + b[2] * z * z) / (1 - b[3] * z - b[4] * z * z))
    return np.array(out).reshape(len(stages), len(z))


def chain_response(h_fir: Sequence[complex], stages: Sequence[Sequence[int]], gain: int,
                   f: Sequence[float]) -> np.ndarray:
    """The chain tap's response: the FIR's at f (fir_response) times the stages and the gain."""
    return np.asarray(h_fir) * np.prod(stage_responses(stages, f), axis=0) * (gain / iir.UNITY_GAIN)


def level_points(centres: Sequence[float] = ()) -> np.ndarray:
    """Where levels() looks: the 480 log points and the centre frequencies of the bands. Without
    them a narrow peak between two points is missed (Q 16 +10 dB by 0.75 dB, Q 30 +15 dB by
    3.5 dB)."""
    return np.array(sorted({*log_points().tolist(), *(float(c) for c in centres)}))


def grid_magnitude(h480: Sequence[complex], f: Sequence[float]) -> np.ndarray:
    """|H_FIR| at f from its values on log_points() (all that a calibration carries): at a grid
    point its value, between two points the larger neighbour; outside, the end's."""
    g, a = log_points(), np.abs(np.asarray(h480))
    f = np.asarray(f, dtype=float)
    lo = np.clip(np.searchsorted(g, f, side="right") - 1, 0, len(g) - 1)
    hi = np.clip(np.searchsorted(g, f, side="left"), 0, len(g) - 1)
    return np.maximum(a[lo], a[hi])


def levels(mag_fir: Sequence[float], stages: Sequence[Sequence[int]], s: float,
           f: Sequence[float]) -> dict:
    """What the XIAO checks for a channel before it applies a preset, in dB, from the FIR's
    magnitude (grid_magnitude()) at the points f (level_points()):
    node_db: the highest level at any node, the FIR's own output included, whose peak gain is
    PEAK by its scaling (limit NODE_LIMIT_DB); peak_db: the peak gain of FIR and IIR with the
    scale undone; preamp_db: the highest preamp that keeps it at or below -PREAMP_MARGIN_DB.
    Both channels get the lower of their two preamps. Not in here, because they need more than
    the magnitude: the reserve for the crest of real programme and the limit of -3 dB with a
    phase correction (fir-plan.md section 5.7). The PC tool puts them into the calibration."""
    a = np.abs(np.asarray(mag_fir))
    top = max(PEAK, float(np.max(a)))
    for r in np.abs(stage_responses(stages, f)):
        a = a * r
        top = max(top, float(np.max(a)))
    db = lambda v: 20.0 * math.log10(max(float(v), 1e-12))      # noqa: E731
    peak = db(np.max(a) / s)
    return {"node_db": db(top), "peak_db": peak, "preamp_db": -peak - PREAMP_MARGIN_DB}


# --- golden vectors ----------------------------------------------------------------------------

def lcg_taps(n: int, seed: int, shift: int) -> list[int]:
    """Taps the C test makes itself: x = (x * 1103515245 + 12345) mod 2^31 from seed; the tap is
    ((x >> 8) mod 2^18 - 2^17), shifted right (arithmetic) by `shift`."""
    out, x = [], seed
    for _ in range(n):
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out.append((((x >> 8) & 0x3FFFF) - (1 << 17)) >> shift)
    return out


def _hex(words: Sequence[int]) -> str:
    return b"".join(int(w).to_bytes(4, "little") for w in words).hex()


def example_filter(n: int = 512, d: int = 64) -> np.ndarray:
    """A small filter with a boost, a cut and a delay, for the vectors and the tests."""
    f = np.fft.rfftfreq(N_FFT, 1 / FS)
    mag = 1.0 + 0.9 * np.exp(-(np.log2(np.maximum(f, 1) / 300.0) / 0.8) ** 2) \
        - 0.6 * np.exp(-(np.log2(np.maximum(f, 1) / 3000.0) / 0.5) ** 2)
    h = np.fft.irfft(mag * np.exp(-2j * np.pi * f * d / FS), N_FFT)[:n]
    w = np.ones(n)
    w[:d // 2] = 0.5 - 0.5 * np.cos(np.pi * np.arange(d // 2) / (d // 2))
    w[-n // 8:] = 0.5 + 0.5 * np.cos(np.pi * np.arange(n // 8) / (n // 8))
    return h * w



def golden() -> dict:
    quant = []
    lsb = 2.0 ** -TAP_F
    for name, h, s in (
            ("ties to even", [k * lsb / 2 for k in range(-7, 8)], 1.0),
            ("range", [M_MAX * lsb, -M_MAX * lsb, (M_MAX + 0.49) * lsb], 1.0),
            ("too large", [0.0, 1.0], 1.0),
            ("rounds up to too large", [(M_MAX + 0.5) * lsb], 1.0),
            ("-1 is too large", [-1.0], 1.0),
            ("sum 2^21 - 1", [M_MAX * lsb, -M_MAX * lsb] * 8 + [15 * lsb], 1.0),
            ("sum 2^21", [M_MAX * lsb, -M_MAX * lsb] * 8 + [16 * lsb], 1.0),
            ("a filter", list(example_filter(64, 16)), None)):
        s = scale(h) if s is None else s
        e = {"name": name, "h": [float(x).hex() for x in h], "scale": float(s).hex()}
        try:
            e["m"] = [int(x) for x in quantize(h, s)]
        except ValueError:
            e["error"] = "range" if np.abs(np.rint(np.array(h) * s * 2 ** TAP_F)).max() > M_MAX else "sum"
        quant.append(e)

    images = []
    for name, n, seed, shift in (("16 taps", 8, 1, 0), ("64 taps per channel", 64, 2, 3),
                                 ("a whole bank", N_TAPS, 3, 9)):
        t = lcg_taps(2 * n, seed, shift)
        w = fir_image(t[:n], t[n:], n)
        e = {"name": name, "taps_per_channel": n, "seed": seed, "shift": shift, "words": len(w),
             "crc_f0": f"{fir_crc(0, w):08x}", "crc_f1": f"{fir_crc(1, w):08x}",
             "sums": [sum(map(abs, t[:n])), sum(map(abs, t[n:]))]}
        if n <= 64:
            e |= {"taps": t, "image": _hex(w)}
        images.append(e)

    # integers, so that the checksums do not hang on a maths library
    a = iir.ChannelEq([(17500000000001, -34900000000000, 17400000000003, 34900000000000,
                        -17300000000004)], 12600000000005, 8800000000006)
    b = iir.ChannelEq([], 9800000000007, 8800000000008)
    paths = []
    for path in ((KEEP, 0, 0), (F0, 1024, 1030), (F1, 0, 8191), (DLY, 256, 256)):
        img = iir.bank_image(a, b, path=path)
        paths.append({"source": path[0], "d_a": path[1], "d_b": path[2],
                      "path_words": list(iir.path_words(*path)), "crc": f"{iir.bank_crc(img):08x}",
                      "channels": [{"stages": [list(x) for x in e.stages], "gain": e.gain,
                                    "dry": e.dry} for e in (a, b)]})

    s = scale(example_filter())
    m = quantize(example_filter(), s)
    f = log_points()
    h = fir_response(m, f)
    stages = [iir.stage_words(x) for x in (iir.peak(40, 5, -9), iir.low_shelf(100, 0.7, 4),
                                           iir.peak(2500, 1, 3))]
    gain = iir.gain_word_db(-7.0)
    hc = chain_response(h, stages, gain, f)
    pick = list(range(0, N_POINTS, 16)) + [N_POINTS - 1]
    cplx = lambda v: [[float(v[i].real).hex(), float(v[i].imag).hex()] for i in pick]   # noqa: E731
    lev = []
    for name, bands in (
            ("no biquads", []),
            ("cuts only: node 0 is the highest", [(80.0, 2.0, -9.0), (4000.0, 1.0, -6.0)]),
            ("+12 dB, then -12 dB: an inner node", [(150.0, 1.0, 12.0), (150.0, 1.0, -12.0)]),
            ("a narrow boost between two points", [(51.19, 30.0, 15.0)]),
            ("+21 dB inside: refused", [(100.0, 1.0, 10.5), (100.0, 1.0, 10.5), (100.0, 1.0, -15.0)])):
        w = [iir.stage_words(iir.peak(*x)) for x in bands]
        p = level_points([x[0] for x in bands])
        lev.append({"name": name, "centres": [x[0] for x in bands], "stages": [list(x) for x in w],
                    **levels(grid_magnitude(h, p), w, s, p)})
        lev[-1]["allowed"] = lev[-1]["node_db"] <= NODE_LIMIT_DB
    return {
        "about": "Golden vectors for the FIR's upload and the level checks, generated by "
                 "model/fir_coef.py (uv run python -m model.fir_coef); do not edit. Rules are in "
                 "that module's docstring.",
        "version": GOLDEN_VERSION,
        "formats": {"tap_bits": TAP_W, "tap_frac": TAP_F, "sum_limit": SUM_LIMIT,
                    "taps_per_channel": N_TAPS, "bank_words": 2 * N_TAPS * TAP_W // 32,
                    "d_reset": D_RESET, "points": N_POINTS, "node_limit_db": NODE_LIMIT_DB,
                    "preamp_margin_db": PREAMP_MARGIN_DB,
                    "grid": "f_i = 10 * 2400^(i / 479) Hz, i = 0 .. 479",
                    "seed_shift": "x = (x * 1103515245 + 12345) mod 2^31 from seed; "
                                  "tap = (((x >> 8) mod 2^18) - 2^17) >> shift, arithmetic"},
        "quantize": quant,
        "images": images,
        "gains": [{"preamp": float(p).hex(), "scale": float(x).hex(), "words": list(gain_words(p, x))}
                  for p, x in ((1.0, 1.0), (0.5, 0.7), (0.25, 1.9), (1.5, 1.0), (0.501187, 0.123))],
        "commands": [{"cmd": "Y", "tap": t, "fade": fd, "data": tap_data(t, fd)}
                     for t, fd in ((0, 0), (1, 10), (2, 15))]
        + [{"cmd": "A", "clear": c, "fade": fd, "warm": w, "data": iir.start_data(c, fd, w)}
           for c, fd, w in ((True, 10, 1243), (False, 0, 0), (True, 15, 65535))],
        "paths": paths,
        "response": [{"taps": [int(x) for x in m], "scale": float(s).hex(),
                      "stages": [list(x) for x in stages], "gain": gain, "points": pick,
                      "freq": [float(f[i]).hex() for i in pick], "fir": cplx(h), "chain": cplx(hc)}],
        "levels": {"scale": float(s).hex(), "fir_magnitude": [float(v).hex() for v in np.abs(h)],
                   "cases": lev},
    }


def compare(ref: dict, new: dict) -> list[str]:
    """Problems between the golden file and another run, under the rule in the docstring (the
    inputs that come from an FFT or a sine, too, within 1e-9)."""
    def far(a, b) -> bool:
        a, b = (np.array([[float.fromhex(x) for x in v] if isinstance(v, list) else float.fromhex(v)
                          for v in e]) for e in (a, b))
        return a.shape != b.shape or bool(np.abs(a - b).max() > 1e-9 * max(1.0, np.abs(a).max()))

    out = [f"{k} differs" for k in ("version", "formats", "images", "gains", "commands", "paths")
           if ref.get(k) != new.get(k)]
    for r, n in zip(ref["quantize"], new["quantize"], strict=True):
        if (r["name"] != n["name"] or r.get("m") != n.get("m") or r.get("error") != n.get("error")
                or far(r["h"], n["h"]) or far([r["scale"]], [n["scale"]])):
            out.append(f"quantize '{r['name']}' differs")
    for r, n in zip(ref["response"], new["response"], strict=True):
        if any(r[k] != n[k] for k in ("taps", "stages", "gain", "points")):
            out.append("response: the integers differ")
        for k in ("freq", "fir", "chain"):
            if far(r[k], n[k]):
                out.append(f"response '{k}' differs")
        if far([r["scale"]], [n["scale"]]):
            out.append("response 'scale' differs")
    r, n = ref["levels"], new["levels"]
    if far([r["scale"]], [n["scale"]]) or far(r["fir_magnitude"], n["fir_magnitude"]):
        out.append("levels: the filter differs")
    for a, b in zip(r["cases"], n["cases"], strict=True):
        if (any(a[k] != b[k] for k in ("name", "centres", "stages", "allowed"))
                or any(abs(a[k] - b[k]) > 1e-6 for k in ("node_db", "peak_db", "preamp_db"))):
            out.append(f"levels '{a['name']}' differs")
    return out


def main() -> None:
    from model.eq_coef import dumps  # noqa: PLC0415
    GOLDEN.write_text(dumps(golden()), encoding="utf-8", newline="\n")
    print(f"{GOLDEN}: {GOLDEN.stat().st_size // 1024} KB; "
          f"{compare(json.loads(GOLDEN.read_text(encoding='utf-8')), golden()) or 'reads back'}")


if __name__ == "__main__":
    main()
