"""EQ settings to coefficient words: the reference for the XIAO's filter design and its
golden vectors (docs/control-design.md sections 6 and 7).

The XIAO takes the parametric settings of the control API (JSON), designs each band in
double precision and quantizes it for the board's EQ; the result is the bank image it
uploads ('A', the 'D' words, 'X' with the CRC). This module defines that path, and
`golden()` writes vectors (settings in, doubles, words, images and CRCs out) that the
XIAO's C code must reproduce:

    uv run python -m model.eq_coef            # rewrites model/golden/eq_coef.json

Engine ("kind" here, after the status record's byte 75 b3, which is 1 for it): "a7",
the Cmod A7's EQ (model/eq_iir.py: Q4.44, 32 biquads, gain word unity 2^44). The
vectors keep one entry per engine under its kind, so the layout stays the same if
another engine is added.

Settings (the API's `PUT /api/eq` body):

    {"preamp_db": -6.0, "link": false,
     "channels": {"L": [band, ...], "R": [band, ...]}}

    band = {"type": "peak" | "low_shelf" | "high_shelf", "f": Hz, "q": Q, "gain_db": dB}
         | {"type": "low_pass" | "high_pass" | "notch" | "all_pass", "f": Hz, "q": Q}
         | {"type": "biquad", "b0": .., "b1": .., "b2": .., "a1": .., "a2": ..}
           (48 kHz, H(z) = (b0 + b1 z^-1 + b2 z^-2) / (1 + a1 z^-1 + a2 z^-2))
         each optionally with "on": false

Rules (the C code follows them exactly):

- A band with "on": false is skipped: it is neither checked nor designed, and the
  stages of the bands that are on fill the channel from stage 0; the rest are identity.
- "link": true uses the L list for both channels (R is ignored). Channel L is the EQ's
  channel 0 (S/PDIF subframe A), R channel 1. A missing "R" is an empty list.
- The preamp (default 0 dB) is the gain word of both channels: 10^(preamp_db / 20)
  quantized as the engine's gain_word(). The dry gain word (word 7 of stage 0, the gain of the
  bypass from step F9 on; today's hardware ignores it) is the same, but at most unity. The path
  word (word 6) is 0: keep the FIR and the delays.
- Design: model/biquad.py (RBJ cookbook) at fs = 48000, in the same operation order (the
  C code must not reorder or fuse operations: -ffp-contract=off).
- Quantization: round(x * 2^frac) to nearest, ties to even (Python's round(); C's
  nearbyint() in the default rounding mode), then the range check.

Settings are checked in this order: the preamp, then channel L (first the number of
bands on, then each band in list order), then R. Error codes, checked in this order
for each band (the first one found is reported):
"type" unknown type; "frequency" f not finite or not in (0, fs/2); "q" Q not finite or
not > 0; "gain" gain_db missing or not finite (gain types only); "coefficients" a raw
biquad's numbers missing or not finite; "range" a coefficient not finite or outside the
engine's range after rounding; "unstable" the quantized stage is not stable (|a2| < 1 and
|a1| < 1 + a2 fail, checked on the integer words). For the settings: "gain" preamp not
finite, "range" its gain word out of range, "stages" more bands on than the engine has
stages (checked before any band of that channel). Bands are checked L first, then R, in
list order; the error names the channel and the band's index in its list.

Bit-exactness and libm: the C code's sin, cos and pow may differ from the PC's in the
last bit of a double. The golden vectors therefore carry the reference doubles (as hex
floats) next to the words, and the C test checks (1) that quantizing the *reference*
doubles gives the golden words exactly, (2) that its own doubles are within
2^-48 * max(1, |reference|) of the reference (16 units in the last place; a last-bit
difference in sin or cos moves a coefficient by about 2^-52), and (3) that any word of
its own that differs does so because the reference value lies within that difference of
a rounding boundary. Everything after the doubles (rounding, range, stability, the bank
image, the CRC) must match exactly. `compare()` is that rule in code; pytest uses it
too, because Python's own math functions differ between platforms in the same way.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import Any, Sequence

from model import biquad, eq_iir
from model.biquad import Biquad

ENGINES = {"a7": eq_iir}
FS = biquad.FS
GAIN_TYPES = ("peak", "low_shelf", "high_shelf")
DESIGN_TYPES = tuple(biquad.DESIGNERS)          # the RBJ types
RAW_KEYS = ("b0", "b1", "b2", "a1", "a2")
GOLDEN = Path(__file__).resolve().parent / "golden" / "eq_coef.json"
GOLDEN_VERSION = 1


class EqCoefError(ValueError):
    """A setting the engine cannot take; `code` is one of the error codes above."""

    def __init__(self, code: str, msg: str, channel: str | None = None,
                 band: int | None = None):
        super().__init__(msg)
        self.code, self.channel, self.band = code, channel, band


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


# --- one band ------------------------------------------------------------------------

def band_biquad(band: dict) -> Biquad:
    """The band's filter in double precision (checks: type, frequency, q, gain,
    coefficients)."""
    kind = band.get("type")
    if kind == "biquad":
        vals = [band.get(k) for k in RAW_KEYS]
        if not all(_num(v) for v in vals):
            raise EqCoefError("coefficients", "a biquad needs finite b0, b1, b2, a1, a2")
        return Biquad(*(float(v) for v in vals))
    if kind not in DESIGN_TYPES:
        raise EqCoefError("type", f"unknown filter type {kind!r}")
    f, q = band.get("f"), band.get("q")
    if not (_num(f) and 0.0 < f < FS / 2):
        raise EqCoefError("frequency", f"frequency {f!r} not in (0, {FS / 2}) Hz")
    if not (_num(q) and q > 0.0):
        raise EqCoefError("q", f"Q {q!r} must be > 0")
    g = band.get("gain_db", None)
    if kind in GAIN_TYPES and not _num(g):
        raise EqCoefError("gain", f"gain_db {g!r} must be a finite number")
    try:
        return biquad.design(kind, float(f), float(q), float(g) if kind in GAIN_TYPES else 0.0)
    except OverflowError:       # 10 ** huge: C's pow() gives inf, which "range" catches
        return Biquad(math.inf, math.inf, math.inf, math.inf, math.inf)


def quantize(x: float, kind: str) -> int:
    """A coefficient as the engine's word ("range" if not finite or out of range)."""
    if not math.isfinite(x):
        raise EqCoefError("range", f"coefficient {x} is not finite")
    try:
        return ENGINES[kind].q_coef(x)
    except ValueError as e:
        raise EqCoefError("range", str(e)) from None


def stable(words: Sequence[int], kind: str) -> bool:
    """The quantized stage is stable: |a2| < 1 and |a1| < 1 + a2, on the integer words
    (w[3] = -a1, w[4] = -a2, one = 2^frac)."""
    one = ENGINES[kind].ONE
    return abs(words[4]) < one and abs(words[3]) < one - words[4]


def biquad_words(bq: Biquad, kind: str) -> tuple[int, int, int, int, int]:
    """Quantize a designed band: [b0, b1, b2, -a1, -a2] ("range", "unstable")."""
    w = tuple(quantize(x, kind) for x in (bq.b0, bq.b1, bq.b2, -bq.a1, -bq.a2))
    if not stable(w, kind):
        raise EqCoefError("unstable", f"stage {w} is not stable")
    return w  # type: ignore[return-value]


def band_words(band: dict, kind: str) -> tuple[int, int, int, int, int]:
    return biquad_words(band_biquad(band), kind)


# --- preamp, settings, bank image ------------------------------------------------------

def preamp_linear(db: Any) -> float:
    if not _num(db):
        raise EqCoefError("gain", f"preamp_db {db!r} must be a finite number")
    try:
        return 10.0 ** (float(db) / 20.0)
    except OverflowError:
        return math.inf


def preamp_word(db: Any, kind: str) -> int:
    g = preamp_linear(db)
    m = ENGINES[kind]
    if not math.isfinite(g):
        raise EqCoefError("range", f"preamp {db} dB is out of range")
    try:
        return m.gain_word(g)
    except ValueError as e:
        raise EqCoefError("range", f"preamp {db} dB: {e}") from None


def channel_lists(settings: dict) -> tuple[list, list]:
    ch = settings.get("channels", {})
    left = list(ch.get("L", []))
    right = left if settings.get("link", False) else list(ch.get("R", []))
    return left, right


def settings_image(settings: dict, kind: str) -> list[int]:
    """The bank image (bank_image() of the engine: each word an unsigned 32-bit value) for
    the settings; EqCoefError with channel and band if they cannot be loaded."""
    m = ENGINES[kind]
    gain = preamp_word(settings.get("preamp_db", 0.0), kind)
    chans = []
    for name, bands in zip(("L", "R"), channel_lists(settings)):
        on = [(i, b) for i, b in enumerate(bands) if b.get("on", True)]
        if len(on) > (1 << m.STAGE_LOG2):
            raise EqCoefError("stages", f"{len(on)} bands on, the EQ has {1 << m.STAGE_LOG2}"
                              " stages per channel", channel=name)
        stages = []
        for i, b in on:
            try:
                stages.append(band_words(b, kind))
            except EqCoefError as e:
                raise EqCoefError(e.code, f"{name}[{i}]: {e}", channel=name, band=i) from None
        chans.append(m.ChannelEq(stages, gain, min(gain, m.UNITY_GAIN)))
    return m.bank_image(chans[0], chans[1], m.STAGE_LOG2)


def image_crc(image: Sequence[int], kind: str) -> int:
    return ENGINES[kind].bank_crc(image)


def image_hex(image: Sequence[int]) -> str:
    """The image as the little-endian bytes the CRC runs over, in hex."""
    return b"".join((w & 0xFFFFFFFF).to_bytes(4, "little") for w in image).hex()


def image_from_hex(text: str) -> list[int]:
    b = bytes.fromhex(text)
    return [int.from_bytes(b[i:i + 4], "little") for i in range(0, len(b), 4)]


def image_ram(image: Sequence[int], kind: str) -> list[int]:
    """The coefficient RAM words (signed) of one bank that an image writes, by address
    (ch & stage & k): two image words per RAM word, low first."""
    m = ENGINES[kind]
    return [m.image_value(image[i], image[i + 1]) for i in range(0, len(image), 2)]


def settings_doubles(settings: dict) -> dict:
    """The reference doubles behind a settings image: per channel, for each band that is
    on, its b0, b1, b2, a1, a2; and the preamp's linear gain. Only for settings that
    load."""
    out: dict[str, Any] = {"preamp": preamp_linear(settings.get("preamp_db", 0.0)).hex()}
    for name, bands in zip(("L", "R"), channel_lists(settings)):
        out[name] = [[float(x).hex() for x in (bq.b0, bq.b1, bq.b2, bq.a1, bq.a2)]
                     for bq in (band_biquad(b) for b in bands if b.get("on", True))]
    return out


# --- comparing against the golden vectors ------------------------------------------------

DOUBLE_TOL = 2.0 ** -48     # relative to max(1, |reference|): 16 units in the last place


def doubles_close(ref: float, new: float) -> bool:
    if math.isinf(ref) or math.isinf(new):
        return ref == new
    return abs(new - ref) <= DOUBLE_TOL * max(1.0, abs(ref))


def near_boundary(ref: float, new: float, scale: float) -> bool:
    """A word quantized from `new` may differ from one quantized from `ref` (both scaled
    by `scale` and rounded): the reference lies within |new - ref| of a rounding
    boundary (k + 1/2)."""
    v, d = ref * scale, abs(new - ref) * scale
    return abs((v - math.floor(v)) - 0.5) <= d


def _coef_scale(kind: str) -> float:
    return float(ENGINES[kind].ONE)


def _gain_scale(kind: str) -> float:
    return float(ENGINES[kind].UNITY_GAIN)


def _words_ok(ref_w, new_w, ref_d, new_d, kind, where, problems) -> None:
    """Band words (or error codes) from the reference and the new run."""
    if ref_w == new_w:
        return
    signs = (1.0, 1.0, 1.0, -1.0, -1.0)      # the words are b0, b1, b2, -a1, -a2
    if isinstance(ref_w, list) and isinstance(new_w, list):
        bad = [k for k in range(5) if ref_w[k] != new_w[k]
               and not (abs(ref_w[k] - new_w[k]) == 1
                        and near_boundary(signs[k] * ref_d[k], signs[k] * new_d[k],
                                          _coef_scale(kind)))]
        if not bad:
            return
        problems.append(f"{where} {kind}: words {ref_w} != {new_w} (positions {bad})")
    else:
        problems.append(f"{where} {kind}: {ref_w} != {new_w}")


def compare(ref: dict, new: dict) -> list[str]:
    """Problems between golden vectors `ref` (the committed file) and `new` (another
    run, or the C code's results in the same layout), under the rule in the module
    docstring; [] if they agree."""
    problems: list[str] = []
    if ref.get("version") != new.get("version") or ref.get("engines") != new.get("engines"):
        return ["version or engines differ"]
    rb, nb = ref["bands"], new["bands"]
    if [b["band"] for b in rb] != [b["band"] for b in nb]:
        return ["the band cases differ"]
    for i, (r, n) in enumerate(zip(rb, nb)):
        where = f"bands[{i}] {r['band']}"
        if r.get("error") != n.get("error"):
            problems.append(f"{where}: error {r.get('error')} != {n.get('error')}")
            continue
        if "error" in r:
            continue
        rd = [float.fromhex(x) for x in r["double"]]
        nd = [float.fromhex(x) for x in n["double"]]
        far = [k for k in range(5) if not doubles_close(rd[k], nd[k])]
        if far:
            problems.append(f"{where}: doubles {far} differ by more than the tolerance")
            continue
        for kind in ENGINES:
            _words_ok(r[kind], n[kind], rd, nd, kind, where, problems)

    rp, np_ = ref["preamp"], new["preamp"]
    if [p["preamp_db"] for p in rp] != [p["preamp_db"] for p in np_]:
        return problems + ["the preamp cases differ"]
    for r, n in zip(rp, np_):
        rl, nl = float.fromhex(r["linear"]), float.fromhex(n["linear"])
        if not doubles_close(rl, nl):
            problems.append(f"preamp {r['preamp_db']}: linear gain differs")
            continue
        for kind in ENGINES:
            if r[kind] != n[kind] and not (
                    isinstance(r[kind], int) and isinstance(n[kind], int)
                    and abs(r[kind] - n[kind]) == 1
                    and near_boundary(rl, nl, _gain_scale(kind))):
                problems.append(f"preamp {r['preamp_db']} {kind}: {r[kind]} != {n[kind]}")

    rs, ns = ref["settings"], new["settings"]
    if [(s["name"], s["settings"]) for s in rs] != [(s["name"], s["settings"]) for s in ns]:
        return problems + ["the settings cases differ"]
    for r, n in zip(rs, ns):
        for kind in ENGINES:
            _settings_ok(r, n, kind, problems)
    return problems


def _settings_ok(r: dict, n: dict, kind: str, problems: list[str]) -> None:
    where = f"settings '{r['name']}' {kind}"
    ra, na = r[kind], n[kind]
    if "error" in ra or "error" in na:
        if ra != na:
            problems.append(f"{where}: {ra} != {na}")
        return
    if ra == na:
        return
    m = ENGINES[kind]
    rram = image_ram(image_from_hex(ra["image"]), kind)
    nram = image_ram(image_from_hex(na["image"]), kind)
    if len(rram) != len(nram):
        problems.append(f"{where}: image lengths differ")
        return
    rd, nd = r["doubles"], n["doubles"]
    signs = (1.0, 1.0, 1.0, -1.0, -1.0)
    for addr, (a, b) in enumerate(zip(rram, nram)):
        if a == b:
            continue
        ch = (addr >> (m.STAGE_LOG2 + 3)) & 1
        stage = (addr >> 3) & ((1 << m.STAGE_LOG2) - 1)
        k = addr & 7
        name = "LR"[ch]
        if k in (m.K_GAIN, m.K_DRY) and stage == 0:
            ref_v, new_v, scale = float.fromhex(rd["preamp"]), float.fromhex(nd["preamp"]), _gain_scale(kind)
        elif k < 5 and stage < len(rd[name]):
            ref_v = signs[k] * float.fromhex(rd[name][stage][k])
            new_v = signs[k] * float.fromhex(nd[name][stage][k])
            scale = _coef_scale(kind)
        else:
            problems.append(f"{where}: word {addr} differs where no coefficient is")
            return
        if not (abs(a - b) == 1 and doubles_close(ref_v, new_v)
                and near_boundary(ref_v, new_v, scale)):
            problems.append(f"{where}: word {addr} ({name} stage {stage} k {k}) {a} != {b}")
            return


# --- golden vectors -----------------------------------------------------------------------

def _band_cases() -> list[dict]:
    cases: list[dict] = []
    freqs = [20.0, 63.0, 250.0, 1000.0, 4000.0, 12000.0, 20000.0]
    qs = [0.5, 0.707, 2.0, 8.0]
    gains = [-15.0, -6.0, -1.5, 0.0, 3.0, 9.0, 15.0]
    n = 0
    for t in GAIN_TYPES:
        for f in freqs:
            for q in qs:
                for _ in range(2):
                    cases.append({"type": t, "f": f, "q": q, "gain_db": gains[n % len(gains)]})
                    n += 1
    for t in ("low_pass", "high_pass", "notch", "all_pass"):
        for f in freqs:
            for q in qs:
                cases.append({"type": t, "f": f, "q": q})
    # edges: frequency, Q and gain extremes, and the errors
    cases += [
        {"type": "peak", "f": 1.0, "q": 0.7, "gain_db": 6.0},
        {"type": "peak", "f": 23999.0, "q": 0.7, "gain_db": 6.0},
        {"type": "peak", "f": 50.0, "q": 50.0, "gain_db": -20.0},
        {"type": "peak", "f": 30.0, "q": 0.05, "gain_db": 12.0},
        {"type": "low_shelf", "f": 100.0, "q": 0.7, "gain_db": 18.0},
        {"type": "high_shelf", "f": 5000.0, "q": 0.7, "gain_db": 18.0},
        {"type": "high_shelf", "f": 5000.0, "q": 0.7, "gain_db": 30.0},
        {"type": "low_shelf", "f": 100.0, "q": 0.7, "gain_db": -30.0},
        {"type": "peak", "f": 1000.0, "q": 1.0, "gain_db": 400.0},
        {"type": "low_pass", "f": 5.0, "q": 0.707},
        {"type": "high_pass", "f": 23900.0, "q": 0.707},
        {"type": "notch", "f": 60.0, "q": 30.0},
        {"type": "peak", "f": 1000.0, "q": 1.0, "gain_db": 3.0, "on": True},
        {"type": "low_pass", "f": 1000.0, "q": 0.707, "gain_db": 99.0},   # gain ignored
        {"type": "peak", "f": 0.0, "q": 1.0, "gain_db": 3.0},
        {"type": "peak", "f": 24000.0, "q": 1.0, "gain_db": 3.0},
        {"type": "peak", "f": -50.0, "q": 1.0, "gain_db": 3.0},
        {"type": "peak", "f": "1000", "q": 1.0, "gain_db": 3.0},
        {"type": "peak", "f": 1000.0, "q": 0.0, "gain_db": 3.0},
        {"type": "peak", "f": 1000.0, "q": -1.0, "gain_db": 3.0},
        {"type": "peak", "f": 1000.0, "q": 1.0},
        {"type": "peak", "f": 1000.0, "q": 1.0, "gain_db": None},
        {"type": "band_pass", "f": 1000.0, "q": 1.0},
        {"type": "peak", "f": 24000.0, "q": 0.0},                         # frequency first
        {"type": "biquad", "b0": 1.0, "b1": 0.0, "b2": 0.0, "a1": 0.0, "a2": 0.0},
        {"type": "biquad", "b0": 1.0012, "b1": -1.9930, "b2": 0.9919, "a1": -1.9930,
         "a2": 0.9931},
        {"type": "biquad", "b0": 5.0, "b1": 0.0, "b2": 0.0, "a1": 0.0, "a2": 0.0},
        {"type": "biquad", "b0": 1.0, "b1": 0.0, "b2": 0.0, "a1": 0.0, "a2": 1.0},
        {"type": "biquad", "b0": 1.0, "b1": 0.0, "b2": 0.0, "a1": -1.5, "a2": 0.5},
        {"type": "biquad", "b0": 1.0, "b1": 0.0, "b2": 0.0, "a1": -1.49999, "a2": 0.5},
        {"type": "biquad", "b0": 1.0, "b1": 0.0, "b2": 0.0, "a1": 0.0},
    ]
    rng = random.Random(20261207)
    for _ in range(120):
        t = rng.choice(DESIGN_TYPES)
        band = {"type": t, "f": round(10 ** rng.uniform(1.0, math.log10(23000.0)), 2),
                "q": round(10 ** rng.uniform(-1.0, math.log10(20.0)), 3)}
        if t in GAIN_TYPES:
            band["gain_db"] = round(rng.uniform(-20.0, 20.0), 1)
        cases.append(band)
    return cases


def _peak(f, q, g, on=True):
    b = {"type": "peak", "f": f, "q": q, "gain_db": g}
    if not on:
        b["on"] = False
    return b


def _settings_cases() -> list[tuple[str, dict]]:
    rng = random.Random(7)
    many = [_peak(round(20 * 1.2 ** i, 1), 1.0 + 0.1 * i, round(rng.uniform(-9, 6), 1))
            for i in range(33)]
    return [
        ("empty", {"channels": {"L": [], "R": []}}),
        ("design doc example", {
            "preamp_db": -6.0, "link": False,
            "channels": {"L": [_peak(63.0, 4.0, -5.0),
                               {"type": "low_shelf", "f": 120.0, "q": 0.7, "gain_db": 2.0}],
                         "R": []}}),
        ("link, a band off", {
            "preamp_db": -3.5, "link": True,
            "channels": {"L": [_peak(45.0, 6.0, -8.0), _peak(90.0, 3.0, 4.0, on=False),
                               {"type": "high_pass", "f": 25.0, "q": 0.707},
                               {"type": "high_shelf", "f": 8000.0, "q": 0.6, "gain_db": -2.0}],
                         "R": [_peak(1000.0, 1.0, 12.0)]}}),
        ("raw biquad among designed bands", {
            "preamp_db": -1.0,
            "channels": {"L": [{"type": "biquad", "b0": 1.0012, "b1": -1.9930, "b2": 0.9919,
                                "a1": -1.9930, "a2": 0.9931},
                               _peak(300.0, 2.0, -4.0)],
                         "R": [{"type": "notch", "f": 50.0, "q": 20.0}]}}),
        ("16 bands per channel", {
            "preamp_db": -9.0, "channels": {"L": many[:16], "R": many[16:32]}}),
        ("34 bands on L, 2 of them off", {
            "channels": {"L": many[:16] + [_peak(100.0, 1.0, 1.0, on=False)] * 2 + many[16:32],
                         "R": []}}),
        ("32 bands per channel", {
            "preamp_db": -12.0, "channels": {"L": many[:32], "R": many[1:33]}}),
        ("33 bands on R", {"channels": {"L": [], "R": many}}),
        ("+18 dB shelf, -18 dB preamp", {
            "preamp_db": -18.0,
            "channels": {"L": [{"type": "high_shelf", "f": 5000.0, "q": 0.7, "gain_db": 18.0}],
                         "R": []}}),
        ("+6 dB preamp: the bypass stays at 0 dB", {
            "preamp_db": 6.0, "channels": {"L": [_peak(200.0, 1.0, -9.0)], "R": []}}),
        ("bad band on R", {
            "channels": {"L": [_peak(100.0, 1.0, 1.0)],
                         "R": [_peak(100.0, 1.0, 1.0), _peak(100.0, 0.0, 1.0)]}}),
        ("bad band off is ignored", {
            "channels": {"L": [_peak(100.0, 0.0, 1.0, on=False)], "R": []}}),
        ("preamp +20 dB (out of range)", {"preamp_db": 20.0, "channels": {"L": [], "R": []}}),
    ]


def _err(e: EqCoefError) -> dict:
    out: dict[str, Any] = {"error": e.code}
    if e.channel is not None:
        out["channel"] = e.channel
        out["band"] = e.band
    return out


def golden() -> dict:
    """The golden vectors (see the module docstring)."""
    bands = []
    for band in _band_cases():
        entry: dict[str, Any] = {"band": band}
        try:
            bq = band_biquad(band)
        except EqCoefError as e:
            entry["error"] = e.code
            bands.append(entry)
            continue
        entry["double"] = [float(x).hex() for x in (bq.b0, bq.b1, bq.b2, bq.a1, bq.a2)]
        for kind in ENGINES:
            try:
                entry[kind] = list(biquad_words(bq, kind))
            except EqCoefError as e:
                entry[kind] = e.code
        bands.append(entry)

    gains = []
    for db in (-60.0, -24.0, -12.0, -6.0, -3.0, -0.5, 0.0, 0.5, 3.0, 6.0, 12.0, 17.9, 18.1,
               20.0):
        entry = {"preamp_db": db, "linear": preamp_linear(db).hex()}
        for kind in ENGINES:
            try:
                entry[kind] = preamp_word(db, kind)
            except EqCoefError as e:
                entry[kind] = e.code
        gains.append(entry)

    settings = []
    for name, s in _settings_cases():
        entry: dict[str, Any] = {"name": name, "settings": s}
        loads = False
        for kind in ENGINES:
            try:
                img = settings_image(s, kind)
                entry[kind] = {"crc": f"{image_crc(img, kind):08x}", "image": image_hex(img)}
                loads = True
            except EqCoefError as e:
                entry[kind] = _err(e)
        if loads:
            entry["doubles"] = settings_doubles(s)
        settings.append(entry)

    engines = {}
    for kind, m in ENGINES.items():
        engines[kind] = {
            "coef_bits": m.COEF_W, "coef_frac": m.COEF_F,
            "gain_unity": m.UNITY_GAIN.bit_length() - 1,
            "stages": 1 << m.STAGE_LOG2,
            "bank_words": len(m.bank_image(m.ChannelEq(), m.ChannelEq(), m.STAGE_LOG2)),
        }
    return {
        "about": "Golden vectors for the XIAO's EQ filter design, generated by "
                 "model/eq_coef.py (uv run python -m model.eq_coef); do not edit. Rules "
                 "and the comparison against C are in that module's docstring.",
        "version": GOLDEN_VERSION,
        "fs": FS,
        "engines": engines,
        "bands": bands,
        "preamp": gains,
        "settings": settings,
    }


def dumps(vectors: dict) -> str:
    """One band, gain or settings case per line, so that diffs stay readable."""
    parts = ["{"]
    keys = list(vectors)
    for i, k in enumerate(keys):
        v = vectors[k]
        sep = "," if i < len(keys) - 1 else ""
        if isinstance(v, list):
            parts.append(f" {json.dumps(k)}: [")
            parts += [f"  {json.dumps(x)}{',' if j < len(v) - 1 else ''}" for j, x in enumerate(v)]
            parts.append(f" ]{sep}")
        else:
            parts.append(f" {json.dumps(k)}: {json.dumps(v)}{sep}")
    parts.append("}")
    return "\n".join(parts) + "\n"


def main() -> None:
    GOLDEN.parent.mkdir(exist_ok=True)
    GOLDEN.write_text(dumps(golden()), encoding="utf-8", newline="\n")
    v = json.loads(GOLDEN.read_text(encoding="utf-8"))
    print(f"{GOLDEN}: {len(v['bands'])} bands, {len(v['preamp'])} preamp values, "
          f"{len(v['settings'])} settings, {GOLDEN.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
