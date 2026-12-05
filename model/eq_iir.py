"""IIR EQ: biquad design, coefficient quantization and the bit-exact model of rtl/eq/eq_iir.vhd.

Spec: docs/eq-iir-design.md. Where that page and this model differ, the model wins.

Filter design follows the RBJ "Audio EQ Cookbook" (peak, shelves, low / high pass,
notch, all-pass), in double precision. A design is quantized to coefficient words, and
`EqIir` runs those words exactly as the hardware does, sample by sample, including the
layout of its two block RAMs, so a vector file from here can be replayed through the
RTL and compared bit for bit.

Number formats (integers; "sample units" = 24-bit LSBs, full scale +/-2^23):

    coefficient  32-bit, Q3.29: value = word / 2^29, range [-4, 4)
    stage words  [b0, b1, b2, -a1, -a2] (a0 = 1; the a's are stored negated so the
                 engine only adds)
    gain word    32-bit: output = node * word / 2^29, i.e. gain = word / 2^20 (unity
                 = 2^20, range [-2048, 2048), in practice <= 4)
    node value   35-bit: sample * 2^9, range [-4, 4) of full scale (+12 dB headroom)
    product      (c * v) >> 17 (floor), 50 bits; accumulator 52 bits
    result       y = acc >> 12 (floor), saturated to 35 bits (a node) or 24 bits (an
                 output); remainder e = acc mod 2^12
    acc start    a stage: its own remainder from the previous sample (error feedback,
                 below); an output: 2^11 (round half up); an input: the sample << 21

The engine is Direct Form I: node 0 is the input (sample << 9), node k the output of
stage k; stage k reads node k at n-1, n-2 and node k-1 at n, n-1, n-2 (in that order).
Each node keeps its last four values in a ring indexed by the sample count mod 4.

Error feedback ("fraction saving"): each node word also holds the 12-bit remainder e
of the result that produced it, and stage k starts its accumulator at the e stored
with node k at n-1. Then y[n] = (S[n] + e[n-1] - e[n]) / 2^12, so the rounding error
is shaped by (1 - z^-1): a zero at DC that cancels most of the noise gain of poles near
z = 1 (low-frequency peaks and shelves), and no DC bias although the result is floored.

The stages always run, also with bypass (which only makes the output read node 0), so
their history always belongs to the filters in use. Changing the filters (a bank
switch) keeps the history unless `clear` is given with the sample: then the history
counts as zero (the terms of age 1 and 2 and the remainder in that sample, the terms of
age 2 in the next), as if the filters started from silence. A large change without it
can ring at full scale: a low-frequency resonator turns a history that does not belong
to it into an oscillation about 1 / sin(w0) times larger (150x at 50 Hz). A reset also
clears (the ring index restarts, so the slots no longer line up).
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

FS = 48000.0

COEF_W = 32
COEF_F = 29                 # coefficient fraction bits (Q3.29)
STATE_W = 35                # node value width
STATE_S = 9                 # node fraction bits below the sample LSB
SAMPLE_W = 24
PROD_DROP = 17              # product LSBs dropped before accumulation
ACC_W = 52
RES_SHIFT = COEF_F - PROD_DROP      # 12: acc >> 12 = sum(c * v) / 2^29
ROUND = 1 << (RES_SHIFT - 1)        # 2^11, the accumulator's start value
GAIN_F = COEF_F - STATE_S           # 20: unity output gain = 2^20

ONE = 1 << COEF_F                   # coefficient 1.0
UNITY_GAIN = 1 << GAIN_F
IDENTITY = (ONE, 0, 0, 0, 0)        # a stage that passes its input unchanged

K_GAIN = 5                  # word 5 of stage 0 = the channel's output gain
STAGE_LOG2 = 4              # default: 16 stages per channel (generic G_STAGE_LOG2)


def _sat(x: int, w: int) -> int:
    hi = (1 << (w - 1)) - 1
    lo = -(1 << (w - 1))
    return hi if x > hi else lo if x < lo else x


def _wrap(x: int, w: int) -> int:
    x &= (1 << w) - 1
    return x - (1 << w) if x >> (w - 1) else x


# --- filter design (double precision, RBJ cookbook) -------------------------------

@dataclass(frozen=True)
class Biquad:
    """Normalized biquad: H(z) = (b0 + b1 z^-1 + b2 z^-2) / (1 + a1 z^-1 + a2 z^-2)."""
    b0: float
    b1: float
    b2: float
    a1: float
    a2: float

    @property
    def b(self) -> tuple[float, float, float]:
        return (self.b0, self.b1, self.b2)

    @property
    def a(self) -> tuple[float, float, float]:
        return (1.0, self.a1, self.a2)


def _norm(b0, b1, b2, a0, a1, a2) -> Biquad:
    return Biquad(b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _w0(f: float, fs: float) -> float:
    if not 0.0 < f < fs / 2:
        raise ValueError(f"frequency {f} Hz outside (0, {fs / 2}) Hz")
    return 2.0 * math.pi * f / fs


def _alpha(w0: float, q: float) -> float:
    if not q > 0.0:
        raise ValueError(f"Q must be > 0, got {q}")
    return math.sin(w0) / (2.0 * q)


def peak(f: float, q: float, gain_db: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    A = 10.0 ** (gain_db / 40.0)
    c = math.cos(w0)
    return _norm(1 + al * A, -2 * c, 1 - al * A, 1 + al / A, -2 * c, 1 - al / A)


def low_shelf(f: float, q: float, gain_db: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    A = 10.0 ** (gain_db / 40.0)
    c = math.cos(w0)
    s = 2.0 * math.sqrt(A) * al
    return _norm(A * ((A + 1) - (A - 1) * c + s),
                 2 * A * ((A - 1) - (A + 1) * c),
                 A * ((A + 1) - (A - 1) * c - s),
                 (A + 1) + (A - 1) * c + s,
                 -2 * ((A - 1) + (A + 1) * c),
                 (A + 1) + (A - 1) * c - s)


def high_shelf(f: float, q: float, gain_db: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    A = 10.0 ** (gain_db / 40.0)
    c = math.cos(w0)
    s = 2.0 * math.sqrt(A) * al
    return _norm(A * ((A + 1) + (A - 1) * c + s),
                 -2 * A * ((A - 1) + (A + 1) * c),
                 A * ((A + 1) + (A - 1) * c - s),
                 (A + 1) - (A - 1) * c + s,
                 2 * ((A - 1) - (A + 1) * c),
                 (A + 1) - (A - 1) * c - s)


def low_pass(f: float, q: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    c = math.cos(w0)
    return _norm((1 - c) / 2, 1 - c, (1 - c) / 2, 1 + al, -2 * c, 1 - al)


def high_pass(f: float, q: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    c = math.cos(w0)
    return _norm((1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + al, -2 * c, 1 - al)


def notch(f: float, q: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    c = math.cos(w0)
    return _norm(1, -2 * c, 1, 1 + al, -2 * c, 1 - al)


def all_pass(f: float, q: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    c = math.cos(w0)
    return _norm(1 - al, -2 * c, 1 + al, 1 + al, -2 * c, 1 - al)


DESIGNERS = {
    "peak": peak, "low_shelf": low_shelf, "high_shelf": high_shelf,
    "low_pass": low_pass, "high_pass": high_pass, "notch": notch, "all_pass": all_pass,
}


def design(kind: str, f: float, q: float, gain_db: float = 0.0, fs: float = FS) -> Biquad:
    """One band of the control API's parametric list (docs/control-design.md section 6)."""
    fn = DESIGNERS[kind]
    if kind in ("peak", "low_shelf", "high_shelf"):
        return fn(f, q, gain_db, fs)
    return fn(f, q, fs)


# --- quantization ------------------------------------------------------------------

def q_coef(x: float) -> int:
    """A coefficient as a Q3.29 word (round to nearest); ValueError outside [-4, 4)."""
    w = int(round(x * ONE))
    if not -(1 << (COEF_W - 1)) <= w < (1 << (COEF_W - 1)):
        raise ValueError(f"coefficient {x} outside the Q3.29 range [-4, 4)")
    return w


def stage_words(bq: Biquad) -> tuple[int, int, int, int, int]:
    """The five words of one stage: [b0, b1, b2, -a1, -a2]."""
    return (q_coef(bq.b0), q_coef(bq.b1), q_coef(bq.b2), q_coef(-bq.a1), q_coef(-bq.a2))


def words_biquad(w: Sequence[int]) -> Biquad:
    """The filter the hardware actually runs for stage words w (exact as floats)."""
    return Biquad(w[0] / ONE, w[1] / ONE, w[2] / ONE, -w[3] / ONE, -w[4] / ONE)


def gain_word(g: float) -> int:
    """Output gain g (linear) as a word: round(g * 2^20)."""
    w = int(round(g * UNITY_GAIN))
    if not -(1 << (COEF_W - 1)) <= w < (1 << (COEF_W - 1)):
        raise ValueError(f"gain {g} out of range")
    return w


def gain_word_db(db: float) -> int:
    return gain_word(10.0 ** (db / 20.0))


# --- coefficient RAM layout ----------------------------------------------------------

def coef_addr(bank: int, ch: int, stage: int, k: int, stage_log2: int = STAGE_LOG2) -> int:
    """Word address in the coefficient RAM: bank & ch & stage & k (k = 0..4, 5 = gain)."""
    if not (0 <= bank <= 1 and 0 <= ch <= 1 and 0 <= stage < (1 << stage_log2) and 0 <= k < 8):
        raise ValueError("coefficient address field out of range")
    return (((bank << 1 | ch) << stage_log2 | stage) << 3) | k


@dataclass
class ChannelEq:
    """One channel's settings: up to 2^stage_log2 stages (missing ones = identity) and
    the output gain word."""
    stages: list[tuple[int, int, int, int, int]] = field(default_factory=list)
    gain: int = UNITY_GAIN


def bank_writes(bank: int, a: ChannelEq, b: ChannelEq,
                stage_log2: int = STAGE_LOG2) -> list[tuple[int, int]]:
    """(address, word) writes that load a whole bank: every stage of both channels
    (identity where none is given) and both gain words."""
    n = 1 << stage_log2
    out = []
    for ch, eq in enumerate((a, b)):
        if len(eq.stages) > n:
            raise ValueError(f"{len(eq.stages)} stages, at most {n}")
        st = list(eq.stages) + [IDENTITY] * (n - len(eq.stages))
        for s, w in enumerate(st):
            for k in range(5):
                out.append((coef_addr(bank, ch, s, k, stage_log2), w[k]))
        out.append((coef_addr(bank, ch, 0, K_GAIN, stage_log2), eq.gain))
    return out


def bank_image(a: ChannelEq, b: ChannelEq, stage_log2: int = STAGE_LOG2) -> list[int]:
    """A whole bank as the command layer (rtl/eq/eq_ctl.vhd) uploads it: 2^(stage_log2 +
    4) words in address order (ch & stage & k), unused words (k = 5..7, except the gain
    word) 0, each word as an unsigned 32-bit value."""
    img = [0] * (1 << (stage_log2 + 4))
    for addr, w in bank_writes(0, a, b, stage_log2):
        img[addr] = w & 0xFFFFFFFF
    return img


def bank_crc(words: Sequence[int]) -> int:
    """The commit checksum of an upload: zlib's CRC-32 over the words as little-endian
    bytes, in order."""
    return zlib.crc32(b"".join((w & 0xFFFFFFFF).to_bytes(4, "little") for w in words))


class EqCtl:
    """The command layer of rtl/eq/eq_ctl.vhd (uploads into the shadow bank, checked
    commit, bypass): verdicts and status, and the write each accepted word makes."""

    def __init__(self, stage_log2: int = STAGE_LOG2):
        self.nw = 1 << (stage_log2 + 4)
        self.bank = 0
        self.bypass = True
        self.open = False
        self.clr_up = False
        self.words: list[int] = []
        self.crc = 0                # CRC of the active bank's upload (0: none since reset)
        self.commits = 0            # mod 256

    def start(self, clear: bool = False) -> bool:
        self.open, self.clr_up, self.words = True, bool(clear), []
        return True

    def word(self, w: int) -> tuple[bool, int | None]:
        """(ok, the bank word address it was written to, with the bank bit)."""
        if not self.open or len(self.words) == self.nw:
            self.open = False
            return False, None
        addr = (1 - self.bank) * self.nw + len(self.words)
        self.words.append(w & 0xFFFFFFFF)
        return True, addr

    def commit(self, crc: int) -> bool:
        good = self.open and len(self.words) == self.nw and crc == bank_crc(self.words)
        self.open = False
        if good:
            self.bank ^= 1
            self.crc = crc
            self.commits = (self.commits + 1) & 0xFF
        return good

    def set_bypass(self, on: bool) -> bool:
        self.bypass = bool(on)
        return True


def coef_ram_init(stage_log2: int = STAGE_LOG2) -> list[int]:
    """The coefficient RAM's contents after configuration (the RTL's init function):
    identity stages and unity gain in both banks, every other word 0."""
    mem = [0] * (1 << (stage_log2 + 5))
    for bank in (0, 1):
        for addr, w in bank_writes(bank, ChannelEq(), ChannelEq(), stage_log2):
            mem[addr] = w
    return mem


# --- bit-exact engine model ----------------------------------------------------------

def _term(c: int, v: int) -> int:
    return (c * v) >> PROD_DROP


def _result(acc: int, w: int, sat: dict[int, int] | None = None) -> int:
    """acc >> 12 saturated to w bits; counts saturated results in sat[w] (coverage)."""
    assert -(1 << (ACC_W - 1)) <= acc < (1 << (ACC_W - 1)), "accumulator overflow"
    r = acc >> RES_SHIFT
    y = _sat(r, w)
    if y != r and sat is not None:
        sat[w] += 1
    return y


class EqIir:
    """The engine of rtl/eq/eq_iir.vhd, one output sample per `sample()` call.

    State: the coefficient RAM (writable with `write`) and the node RAM (2 channels x
    2^(stage_log2 + 1) nodes x 4 ring slots; each word a node value and its remainder;
    all zero after configuration), the 2-bit sample counter that selects the ring slot,
    and the clear flags. The hardware's `rst` clears the sample counter and makes the
    next sample a clearing one; both RAMs keep their contents."""

    def __init__(self, stage_log2: int = STAGE_LOG2):
        self.sl = stage_log2
        self.n = 1 << stage_log2
        self.coef = coef_ram_init(stage_log2)
        self.node = [0] * (2 << (stage_log2 + 3))      # ch & node(sl+1 bits) & slot(2)
        self.rem = [0] * (2 << (stage_log2 + 3))       # the remainder in the same word
        self.p = 0
        self.clr_pend = True        # the next sample clears (after configuration, reset)
        self.clr_prev = False       # the previous sample cleared
        self.sat = {STATE_W: 0, SAMPLE_W: 0}    # saturated results so far (coverage)

    def reset(self) -> None:
        self.p = 0
        self.clr_pend = True

    def write(self, addr: int, word: int) -> None:
        self.coef[addr] = _wrap(word, COEF_W)

    def _na(self, ch: int, node: int, slot: int) -> int:
        return ((ch << (self.sl + 1) | node) << 2) | (slot & 3)

    def sample(self, xa: int, xb: int, bank: int = 0, bypass: bool = False,
               clear: bool = False) -> tuple[int, int]:
        p = self.p
        nd = self.node
        rm = self.rem
        cf = self.coef
        x = (xa, xb)
        for v in x:
            if not -(1 << (SAMPLE_W - 1)) <= v < (1 << (SAMPLE_W - 1)):
                raise ValueError(f"input {v} is not a {SAMPLE_W}-bit sample")
        clr = clear or self.clr_pend
        z1 = clr                            # terms of age 1 and the remainder count as 0
        z2 = clr or self.clr_prev           # terms of age 2 count as 0
        self.clr_pend = False
        self.clr_prev = clr
        for ch in (0, 1):                                    # input ops
            i = self._na(ch, 0, p)
            nd[i] = _result(x[ch] << (RES_SHIFT + STATE_S), STATE_W, self.sat)
            rm[i] = 0
        for ch in (0, 1):                                    # stage ops
            for s in range(self.n):
                ca = coef_addr(bank, ch, s, 0, self.sl)
                y1 = self._na(ch, s + 1, p - 1)
                acc = 0 if z1 else rm[y1]
                if not z1:
                    acc += _term(cf[ca + 3], nd[y1])
                if not z2:
                    acc += _term(cf[ca + 4], nd[self._na(ch, s + 1, p - 2)])
                acc += _term(cf[ca], nd[self._na(ch, s, p)])
                if not z1:
                    acc += _term(cf[ca + 1], nd[self._na(ch, s, p - 1)])
                if not z2:
                    acc += _term(cf[ca + 2], nd[self._na(ch, s, p - 2)])
                i = self._na(ch, s + 1, p)
                nd[i] = _result(acc, STATE_W, self.sat)
                rm[i] = acc & ((1 << RES_SHIFT) - 1)
        out = []
        last = 0 if bypass else self.n
        for ch in (0, 1):                                    # output ops
            g = cf[coef_addr(bank, ch, 0, K_GAIN, self.sl)]
            out.append(_result(ROUND + _term(g, nd[self._na(ch, last, p)]), SAMPLE_W, self.sat))
        self.p = (p + 1) & 3
        return out[0], out[1]

    def run(self, xa: Iterable[int], xb: Iterable[int], bank: int = 0,
            bypass: bool = False) -> tuple[np.ndarray, np.ndarray]:
        ya, yb = [], []
        for a, b in zip(xa, xb):
            u, v = self.sample(int(a), int(b), bank, bypass)
            ya.append(u)
            yb.append(v)
        return np.array(ya, dtype=np.int64), np.array(yb, dtype=np.int64)


def run_mono(stages: Sequence[Sequence[int]], x: Iterable[int], gain: int = UNITY_GAIN,
             stage_log2: int | None = None) -> np.ndarray:
    """Channel A of an engine loaded with `stages` (bank 0); for quality tests. The
    smallest stage_log2 that holds the stages is used unless one is given (the result
    is the same: extra stages are identity)."""
    if stage_log2 is None:
        stage_log2 = max(0, math.ceil(math.log2(max(1, len(stages)))))
    e = EqIir(stage_log2)
    for addr, w in bank_writes(0, ChannelEq(list(stages), gain), ChannelEq(), stage_log2):
        e.write(addr, w)
    x = [int(v) for v in x]
    return e.run(x, [0] * len(x))[0]


def float_cascade(stages: Sequence[Sequence[int]], x: np.ndarray,
                  gain: int = UNITY_GAIN) -> np.ndarray:
    """The same cascade in double precision (the quantized coefficients, no rounding
    of the signal): the reference for the fixed-point noise and error checks."""
    from scipy.signal import sosfilt
    y = np.asarray(x, dtype=float)
    if stages:
        sos = np.array([[*words_biquad(w).b, *words_biquad(w).a] for w in stages])
        y = sosfilt(sos, y)
    return y * (gain / UNITY_GAIN)


# --- vector files for tb_eq_iir ------------------------------------------------------

def write_vectors(path: str | Path, ops: Sequence[tuple],
                  stage_log2: int = STAGE_LOG2) -> tuple[int, dict[int, int]]:
    """Run `ops` through the model and write the testbench's vector file.

    ops: ("w", addr, word)       coefficient write (between samples)
         ("wb", addr, word)      coefficient write while the next sample is processed
                                 (the testbench issues it during the computation; it
                                 must go to the bank that sample does not use)
         ("s", a, b, bank, byp[, clr])  one sample; the expected output is computed here
         ("r",)                  reset
    File lines (decimal): 0 addr word | 1 addr word | 2 a b bank byp clr ya yb | 3.
    Returns the number of samples and the saturation counts {35: nodes, 24: outputs}."""
    e = EqIir(stage_log2)
    n = 0
    lines = []
    for op in ops:
        if op[0] in ("w", "wb"):
            e.write(op[1], op[2])
            lines.append(f"{0 if op[0] == 'w' else 1} {op[1]} {_wrap(op[2], COEF_W)}")
        elif op[0] == "s":
            a, b, bank, byp = op[1:5]
            clr = bool(op[5]) if len(op) > 5 else False
            ya, yb = e.sample(a, b, bank, bool(byp), clr)
            lines.append(f"2 {a} {b} {bank} {int(bool(byp))} {int(clr)} {ya} {yb}")
            n += 1
        elif op[0] == "r":
            e.reset()
            lines.append("3")
        else:
            raise ValueError(op)
    Path(path).write_text("".join(s + "\n" for s in lines), newline="\n")
    return n, dict(e.sat)
