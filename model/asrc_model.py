"""Reference models of the ASRC datapath: polyphase interpolator and 2:1 half-band decimator.

The integer functions here are the BIT-EXACT CONTRACT for rtl/asrc/asrc_datapath.vhd
(see docs/asrc-numerics.md). Coefficients are read from the generated VHDL package
rtl/asrc/asrc_coef_pkg.vhd, so model and hardware always use the same tables.

    uv run python -m model.asrc_model vectors <dir>   # write test-vector files

Integer arithmetic conventions: Python ints (unbounded), `>>` on a negative number is an
arithmetic shift (floor division by a power of two), exactly like numeric_std
shift_right() on `signed`.
"""

from __future__ import annotations

import argparse
import functools
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
PKG_PATH = ROOT / "rtl" / "asrc" / "asrc_coef_pkg.vhd"

SAMPLE_W = 24
SMIN, SMAX = -(1 << (SAMPLE_W - 1)), (1 << (SAMPLE_W - 1)) - 1
FRAC_W = 24
BUF_LEN = 256


# --------------------------------------------------------------------------------------
# Coefficients


@dataclass(frozen=True)
class Coefs:
    n: int            # ASRC_N
    l: int            # ASRC_L
    half: int         # ASRC_HALF = N*L/2
    rom_depth: int    # ASRC_ROM_DEPTH (> half, multiple of 512)
    seg_bits: int     # ASRC_SEG_BITS (7)
    c_frac: int       # ASRC_C_FRAC (23)
    mu_w: int         # ASRC_MU_W (17)
    m_w: int          # ASRC_M_W (18)
    out_shift: int    # ASRC_OUT_SHIFT (23)
    acc_w: int        # ASRC_ACC_W
    delay: int        # ASRC_DELAY
    rom: tuple        # ASRC_ROM, length rom_depth (zero from index half on)
    rom_shl: tuple    # ASRC_ROM_SHL, one left shift per segment of 2^seg_bits entries
    hb_len: int       # ASRC_HB_LEN
    hb_k: int         # ASRC_HB_K
    hb_frac: int      # ASRC_HB_FRAC (24)
    hb_acc_w: int     # ASRC_HB_ACC_W
    hb_coef: tuple    # ASRC_HB_COEF, length hb_k (18-bit mantissas)
    hb_shl: tuple     # ASRC_HB_SHL, length hb_k (tap = coef << shl, scale 2^hb_frac)

    def aligned(self, i: int) -> int:
        """Aligned ROM value (units of 2^-23) at index i = |m|, 0 <= i <= half:
        ASRC_ROM(i) << ASRC_ROM_SHL(i >> ASRC_SEG_BITS)."""
        if not 0 <= i <= self.half:
            raise IndexError(i)
        return self.rom[i] << self.rom_shl[i >> self.seg_bits]

    @functools.cached_property
    def aligned_table(self) -> np.ndarray:
        """aligned(i) for i = 0 .. rom_depth-1 as int64 (index half and above are 0)."""
        i = np.arange(self.rom_depth)
        return np.array(self.rom, dtype=np.int64) << np.array(self.rom_shl, dtype=np.int64)[i >> self.seg_bits]

    @functools.cached_property
    def hb_taps(self) -> np.ndarray:
        """All 4K-1 integer half-band taps (centre included), scale 2^hb_frac."""
        t = np.zeros(self.hb_len, dtype=np.int64)
        c = self.hb_len // 2
        t[c] = 1 << (self.hb_frac - 1)
        for i, (v, s) in enumerate(zip(self.hb_coef, self.hb_shl)):
            t[c - 2 * i - 1] = v << s
            t[c + 2 * i + 1] = v << s
        return t


def parse_vhdl_package(text: str) -> dict:
    consts = {m.group(1): int(m.group(2)) for m in re.finditer(
        r"constant\s+(ASRC_\w+)\s*:\s*natural\s*:=\s*(\d+)\s*;", text)}
    arrays = {}
    for m in re.finditer(r"constant\s+(ASRC_\w+)\s*:\s*\w+\s*:=\s*\((.*?)\)\s*;", text, re.S):
        arrays[m.group(1)] = tuple(int(v) for v in re.findall(r"-?\d+", m.group(2)))
    return {**consts, **arrays}


@functools.lru_cache(maxsize=None)
def load_coefs(path: str | Path = PKG_PATH) -> Coefs:
    d = parse_vhdl_package(Path(path).read_text())
    c = Coefs(
        n=d["ASRC_N"], l=d["ASRC_L"], half=d["ASRC_HALF"], rom_depth=d["ASRC_ROM_DEPTH"],
        seg_bits=d["ASRC_SEG_BITS"], c_frac=d["ASRC_C_FRAC"], mu_w=d["ASRC_MU_W"], m_w=d["ASRC_M_W"],
        out_shift=d["ASRC_OUT_SHIFT"], acc_w=d["ASRC_ACC_W"], delay=d["ASRC_DELAY"],
        rom=d["ASRC_ROM"], rom_shl=d["ASRC_ROM_SHL"],
        hb_len=d["ASRC_HB_LEN"], hb_k=d["ASRC_HB_K"], hb_frac=d["ASRC_HB_FRAC"],
        hb_acc_w=d["ASRC_HB_ACC_W"], hb_coef=d["ASRC_HB_COEF"], hb_shl=d["ASRC_HB_SHL"],
    )
    assert c.half == c.n * c.l // 2 and len(c.rom) == c.rom_depth > c.half
    assert not any(c.rom[c.half:]), "ROM padding must be zero"
    assert len(c.rom_shl) == c.rom_depth >> c.seg_bits
    assert all(a >= b for a, b in zip(c.rom_shl, c.rom_shl[1:])), "ROM_SHL must be non-increasing"
    assert len(c.hb_coef) == len(c.hb_shl) == c.hb_k and c.hb_len == 4 * c.hb_k - 1
    return c


def sat(v: int) -> int:
    return SMIN if v < SMIN else SMAX if v > SMAX else v


def _round_shift(v: int, s: int) -> int:
    """Round half up, then arithmetic shift: (v + 2^(s-1)) >> s."""
    return (v + (1 << (s - 1))) >> s


# --------------------------------------------------------------------------------------
# Interpolator: bit-exact


def phase_and_mu(rd_frac: int, cf: Coefs | None = None) -> tuple[int, int]:
    """Phase p (0..L-1) and interpolation factor mu (0..2^MU_W-1) from rd_frac (0..2^24-1).

    pl = rd_frac * L (31 bits for L=96); p = pl >> 24; mu = (pl mod 2^24) >> (24 - MU_W).
    """
    cf = cf or load_coefs()
    if not 0 <= rd_frac < (1 << FRAC_W):
        raise ValueError("rd_frac out of range")
    pl = rd_frac * cf.l
    p = pl >> FRAC_W
    mu = (pl & ((1 << FRAC_W) - 1)) >> (FRAC_W - cf.mu_w)
    return p, mu


def interp_coef(k: int, p: int, mu: int, cf: Coefs | None = None) -> tuple[int, int]:
    """Coefficient of tap k as (m, s): signed 18-bit mantissa m and left shift s (0..6).

    The tap's value is m * 2^s / 2^23. Steps (all integer, `>>` = arithmetic shift):

    a     = k*L - p                         (range -N*L/2+1 .. N*L/2)
    ia    = |a|,  ib = |a - 1|              (0 .. N*L/2; index N*L/2 holds 0)
    ha    = ROM(ia) << SHL(ia >> 7)         aligned values, scale 2^23, signed 24 bit
    hb    = ROM(ib) << SHL(ib >> 7)
    delta = hb - ha                         (|delta| <= ASRC_DELTA_MAX < 2^17: 18 bit)
    c     = ha + ((delta * mu + 2^16) >> 17)    (delta*mu: 18 x 17(unsigned) product)
    s     = SHL(min(ia, ib) >> 7)           (min(ia, ib) = a-1 if a > 0 else -a)
    m     = c                     if s = 0
            (c + 2^(s-1)) >> s    if s > 0  (fits 18 bit signed, proven in asrc_design)
    """
    cf = cf or load_coefs()
    a = k * cf.l - p
    ia, ib = abs(a), abs(a - 1)
    ha = cf.aligned(ia)
    hb = cf.aligned(ib)
    c = ha + _round_shift((hb - ha) * mu, cf.mu_w)
    s = cf.rom_shl[min(ia, ib) >> cf.seg_bits]
    m = c if s == 0 else _round_shift(c, s)
    return m, s


def interp_sample(buf: Sequence[int], rd_idx: int, rd_frac: int, cf: Coefs | None = None,
                  return_acc: bool = False):
    """One output sample of one channel, bit exact.

    buf: 256 signed 24-bit ints (circular buffer); rd_idx 0..255; rd_frac 0..2^24-1.
    (p, mu) = phase_and_mu(rd_frac); for k = -N/2+1 .. N/2 (any order):
        (m, s) = interp_coef(k, p, mu);  acc += (buf[(rd_idx+k) mod 256] * m) << s
    y = sat((acc + 2^22) >> 23)   (saturate to [-2^23, 2^23-1])
    """
    cf = cf or load_coefs()
    if len(buf) != BUF_LEN or not 0 <= rd_idx < BUF_LEN:
        raise ValueError("bad buffer / rd_idx")
    p, mu = phase_and_mu(rd_frac, cf)
    acc = 0
    lim = 1 << (cf.acc_w - 1)
    mlim = 1 << (cf.m_w - 1)
    for k in range(-cf.n // 2 + 1, cf.n // 2 + 1):
        m, s = interp_coef(k, p, mu, cf)
        assert -mlim <= m < mlim, "mantissa out of range"
        acc += (int(buf[(rd_idx + k) % BUF_LEN]) * m) << s
        assert -lim <= acc < lim, "accumulator bound violated"
    y = sat(_round_shift(acc, cf.out_shift))
    return (y, acc) if return_acc else y


def coef_arrays(p: np.ndarray, mu: np.ndarray, cf: Coefs | None = None):
    """Vectorized interp_coef for all taps: (m[N, len(p)], s[N, len(p)]), rows k = -N/2+1 .. N/2."""
    cf = cf or load_coefs()
    p = np.asarray(p, dtype=np.int64)
    mu = np.asarray(mu, dtype=np.int64)
    al = cf.aligned_table
    shl = np.array(cf.rom_shl, dtype=np.int64)
    ks = np.arange(-cf.n // 2 + 1, cf.n // 2 + 1, dtype=np.int64)
    a = ks[:, None] * cf.l - p[None, :]
    ia, ib = np.abs(a), np.abs(a - 1)
    ha, hb = al[ia], al[ib]
    c = ha + (((hb - ha) * mu[None, :] + (1 << (cf.mu_w - 1))) >> cf.mu_w)
    s = shl[np.minimum(ia, ib) >> cf.seg_bits]
    rnd = np.where(s > 0, np.left_shift(1, np.maximum(s - 1, 0)), 0)
    m = (c + rnd) >> s
    return m, s


def interp_linear(x: np.ndarray, idx: np.ndarray, frac: np.ndarray, cf: Coefs | None = None) -> np.ndarray:
    """Vectorized bit-exact interpolator on a linear (non-circular) int array.

    y[i] = interp at position idx[i] + frac[i]/2^24 of x; needs
    idx - N/2 + 1 >= 0 and idx + N/2 < len(x). Identical to interp_sample (tested).
    """
    cf = cf or load_coefs()
    x = np.asarray(x, dtype=np.int64)
    idx = np.asarray(idx, dtype=np.int64)
    frac = np.asarray(frac, dtype=np.int64)
    if idx.min() < cf.n // 2 - 1 or idx.max() + cf.n // 2 >= len(x):
        raise ValueError("read window outside the input array")
    pl = frac * cf.l
    p = pl >> FRAC_W
    mu = (pl & ((1 << FRAC_W) - 1)) >> (FRAC_W - cf.mu_w)
    acc = np.zeros(len(idx), dtype=np.int64)  # |acc| < 2^48: int64 is enough
    for s0 in range(0, len(idx), 8192):
        sl = slice(s0, s0 + 8192)
        m, s = coef_arrays(p[sl], mu[sl], cf)
        for j, k in enumerate(range(-cf.n // 2 + 1, cf.n // 2 + 1)):
            acc[sl] += (x[idx[sl] + k] * m[j]) << s[j]
    y = (acc + (1 << (cf.out_shift - 1))) >> cf.out_shift
    return np.clip(y, SMIN, SMAX)


# --------------------------------------------------------------------------------------
# Interpolator: float references


def interp_float(x: np.ndarray, idx: np.ndarray, frac: np.ndarray, h: np.ndarray | None = None,
                 n: int | None = None, l: int | None = None) -> np.ndarray:
    """Float interpolator: y = sum_k x[idx+k] * h_lin(k - frac), frac = rd_frac / 2^24 exactly.

    h is the full prototype (length N*L+1, scale 1); default: the unquantized design.
    h_lin is h linearly interpolated between its L-per-sample points (as in hardware).
    """
    if h is None:
        from model import asrc_design
        d = asrc_design.design()
        h, n, l = d.h_float, d.n, d.l
    x = np.asarray(x, dtype=float)
    idx = np.asarray(idx, dtype=np.int64)
    fr = np.asarray(frac, dtype=float) / (1 << FRAC_W)
    half = n * l // 2
    y = np.zeros(len(idx))
    for k in range(-n // 2 + 1, n // 2 + 1):
        tau = (k - fr) * l + half          # position in h (0 .. N*L)
        j = np.minimum(np.floor(tau).astype(np.int64), n * l - 1)
        w = tau - j
        y += x[idx + k] * (h[j] * (1 - w) + h[j + 1] * w)
    return y


def rom_prototype(cf: Coefs | None = None) -> np.ndarray:
    """Full prototype rebuilt from the integer ROM (scale 1), length N*L+1."""
    cf = cf or load_coefs()
    pos = cf.aligned_table[:cf.half + 1] / float(1 << cf.c_frac)
    return np.concatenate([pos[:0:-1], pos])


# --------------------------------------------------------------------------------------
# Half-band decimator


def hb_decimate(xs: Iterable[int], cf: Coefs | None = None, history: Sequence[int] | None = None) -> list[int]:
    """Bit-exact 2:1 half-band decimator, one channel, streaming.

    Input samples are numbered n = 0, 1, 2, ... from reset (x[n] = 0 for n < 0 unless
    `history` gives x[-len(history)..-1]). After every input with ODD n an output is
    produced: y[m] uses the newest input n = 2m+1:

        acc  = (x[n - c] << 23)
             + sum_{i=0}^{K-1} ((HB(i) * x[n - c + 2i+1]) << SHL(i))
                             + ((HB(i) * x[n - c - 2i-1]) << SHL(i)),
               c = (ASRC_HB_LEN-1)/2 = 63 (centre of the window x[n-126] .. x[n]),
               HB = ASRC_HB_COEF (18 bit), SHL = ASRC_HB_SHL (0..6)
        y[m] = sat((acc + 2^23) >> 24)

    The sum is exact, so any order (or pre-adding the two symmetric samples) gives the
    same result. The kept outputs are those whose window ends on an odd input.
    """
    cf = cf or load_coefs()
    xs = [int(v) for v in xs]
    hist = [0] * (cf.hb_len - 1) if history is None else [int(v) for v in history]
    hist = ([0] * (cf.hb_len - 1) + hist)[-(cf.hb_len - 1):]
    stream = hist + xs
    off = len(hist)
    c = cf.hb_len // 2
    lim = 1 << (cf.hb_acc_w - 1)
    out = []
    for n in range(1, len(xs), 2):
        e = off + n  # position of x[n] in stream
        acc = stream[e - c] << (cf.hb_frac - 1)
        for i, (h, sh) in enumerate(zip(cf.hb_coef, cf.hb_shl)):
            acc += (h * stream[e - c + 2 * i + 1]) << sh
            acc += (h * stream[e - c - 2 * i - 1]) << sh
        assert -lim <= acc < lim
        out.append(sat(_round_shift(acc, cf.hb_frac)))
    return out


def hb_decimate_np(xs: np.ndarray, cf: Coefs | None = None) -> np.ndarray:
    """Vectorized hb_decimate (zero history). Same results (tested)."""
    cf = cf or load_coefs()
    xs = np.asarray(xs, dtype=np.int64)
    taps = cf.hb_taps
    xp = np.concatenate([np.zeros(cf.hb_len - 1, dtype=np.int64), xs])
    nout = len(xs) // 2
    acc = np.zeros(nout, dtype=np.int64)
    ends = cf.hb_len - 1 + 2 * np.arange(nout) + 1  # index of x[2m+1] in xp
    for j in range(cf.hb_len):  # taps[j] multiplies x[n - (hb_len-1) + j]
        if taps[j]:
            acc += taps[j] * xp[ends - (cf.hb_len - 1) + j]
    y = (acc + (1 << (cf.hb_frac - 1))) >> cf.hb_frac
    return np.clip(y, SMIN, SMAX)


def hb_decimate_float(xs: np.ndarray, hb: np.ndarray | None = None) -> np.ndarray:
    if hb is None:
        from model import asrc_design
        hb = asrc_design.design().hb_float
    xs = np.asarray(xs, dtype=float)
    full = np.convolve(xs, hb)[: len(xs)]
    return full[1::2]


# --------------------------------------------------------------------------------------
# Ideal read positions and whole-path helpers (for quality tests)


def ideal_positions(n_out: int, ratio: Fraction, start: Fraction) -> tuple[np.ndarray, np.ndarray]:
    """Exact read positions P_i = start + i*ratio (input samples), as (idx, rd_frac).

    rd_frac = floor(frac(P_i) * 2^24), i.e. what a perfect tracker would deliver.
    """
    ratio, start = Fraction(ratio), Fraction(start)
    den = ratio.denominator * start.denominator
    rn = ratio.numerator * (den // ratio.denominator)
    sn = start.numerator * (den // start.denominator)
    i = np.arange(n_out, dtype=object)
    pos = ((sn + i * rn) * (1 << FRAC_W)) // den  # object ints: no overflow
    pos = np.array([int(v) for v in pos], dtype=np.int64)
    return pos >> FRAC_W, pos & ((1 << FRAC_W) - 1)


def resample(x: np.ndarray, fs_in: float, fs_out: float, n_out: int, ppm: float = 0.0,
             start: float = 40.0, fixed: bool = True, cf: Coefs | None = None) -> np.ndarray:
    """Resample int array x from fs_in to fs_out (+ppm on the input clock) with ideal positions."""
    ratio = Fraction(fs_in).limit_denominator(10**6) / Fraction(fs_out).limit_denominator(10**6)
    if ppm:  # input clock fast by `ppm` -> more input samples per output sample
        ratio *= Fraction(int(round((1e6 + ppm) * 1000)), 10**9)
    idx, frac = ideal_positions(n_out, ratio, Fraction(start).limit_denominator(1 << 20))
    if fixed:
        return interp_linear(x, idx, frac, cf)
    return interp_float(x, idx, frac)


# --------------------------------------------------------------------------------------
# Test vectors
#
# Stream file (interpolator / datapath), one operation per line, integers separated by
# single spaces, no comments:
#     0 <a> <b>                       write: input stereo sample (a = left, b = right)
#     1 <rd_idx> <rd_frac> <ya> <yb>  read:  request output at rd_idx + rd_frac/2^24;
#                                            expected 24-bit outputs
# Without decimation (in_rate 32/44.1/48 kHz) the j-th write (j = 0, 1, ... after reset)
# goes to buffer index j mod 256. With decimation (in_rate 88.2/96 kHz) writes are
# decimator inputs (input counter n = 0 after reset); decimator output m is produced
# after input n = 2m+1 and goes to buffer index m mod 256. A read uses everything written
# before it in the file. Every buffer entry is written before the first read, and the
# decimating file starts with 128 zero inputs, so the expected outputs do not depend on
# the reset contents of the buffer RAM or the decimator delay line.
#
# Decimator files: <in>: one line "<a> <b>" per input sample (n = 0, 1, ...); <out>: one
# line "<m> <ya> <yb>" per output m (m = 0, 1, ...). Outputs m < (ASRC_HB_LEN-1)/2 = 63
# include samples from before the first input (zeros in the model): a testbench must skip
# them unless the datapath clears its delay line on reset.


class DatapathModel:
    """Buffer + optional decimator, mirroring the datapath's write/read behaviour."""

    def __init__(self, decimate: bool = False, cf: Coefs | None = None):
        self.cf = cf or load_coefs()
        self.decimate = decimate
        self.buf = [[0] * BUF_LEN, [0] * BUF_LEN]
        self.widx = 0
        self.hist = [[0] * (self.cf.hb_len - 1), [0] * (self.cf.hb_len - 1)]
        self.n_in = 0

    def _store(self, a: int, b: int) -> None:
        self.buf[0][self.widx] = a
        self.buf[1][self.widx] = b
        self.widx = (self.widx + 1) % BUF_LEN

    def write(self, a: int, b: int) -> None:
        if not self.decimate:
            self._store(a, b)
            return
        outs = []
        for ch, v in enumerate((a, b)):
            h = self.hist[ch]
            h.append(int(v))
            if self.n_in % 2 == 1:
                outs.append(hb_decimate([h[-2], h[-1]], self.cf, history=h[:-2])[0])
            del h[0]
        if outs:
            self._store(*outs)
        self.n_in += 1

    def read(self, rd_idx: int, rd_frac: int) -> tuple[int, int]:
        return (interp_sample(self.buf[0], rd_idx, rd_frac, self.cf),
                interp_sample(self.buf[1], rd_idx, rd_frac, self.cf))


def _rand24(rng, n, lo=SMIN, hi=SMAX):
    return [int(v) for v in rng.integers(lo, hi + 1, n)]


def _frac_edge_cases(cf: Coefs) -> list[int]:
    fr = {0, 1, 2, (1 << 23), (1 << 24) - 2, (1 << 24) - 1}
    for p in (1, 2, cf.l // 2, cf.l - 1):
        b = -(-(p << FRAC_W) // cf.l)  # smallest rd_frac with phase p
        fr.update({b - 1, b, b + 1})
    return sorted(v for v in fr if 0 <= v < (1 << FRAC_W))


def interp_vector_ops(seed: int = 1, n_random: int = 400, decimate: bool = False, cf: Coefs | None = None):
    """Operation list [('w', a, b) | ('r', idx, frac)] covering random and edge cases."""
    cf = cf or load_coefs()
    rng = np.random.default_rng(seed)
    ops: list[tuple] = []
    wr_per_fill = BUF_LEN * (2 if decimate else 1)
    edge_fr = _frac_edge_cases(cf)
    n2 = cf.n // 2

    def fill(a_vals, b_vals):
        for a, b in zip(a_vals, b_vals):
            ops.append(("w", a, b))

    def reads(pairs):
        for i, f in pairs:
            ops.append(("r", int(i) % BUF_LEN, int(f)))

    if decimate:  # flush the decimator delay line (its reset contents are don't-care)
        ops += [("w", 0, 0)] * 128
    # 1. random full-range data: random reads, every rd_idx (all wrap cases), edge fracs.
    fill(_rand24(rng, wr_per_fill), _rand24(rng, wr_per_fill))
    reads(zip(rng.integers(0, BUF_LEN, n_random), rng.integers(0, 1 << FRAC_W, n_random)))
    reads((i, int(rng.integers(0, 1 << FRAC_W))) for i in range(BUF_LEN))
    for i in (0, 1, n2 - 1, n2, 127, BUF_LEN - n2, BUF_LEN - n2 + 1, 254, 255):
        reads((i, f) for f in edge_fr)
    # 2. constant full-scale buffers (both signs) -> output near +/- full scale, saturation.
    for v in (SMAX, SMIN):
        fill([v] * wr_per_fill, [-v - 1 if v == SMAX else SMAX] * wr_per_fill)
        reads((int(rng.integers(0, BUF_LEN)), f) for f in edge_fr + _rand24(rng, 16, 0, (1 << 24) - 1))
    # 3. worst case: data = +/-FS with the sign of the taps of one read point -> |y| >> FS.
    if not decimate:
        for f0 in (0, 1 << 23, 3 << 21):
            p, mu = phase_and_mu(f0, cf)
            r0 = 100
            a = [0] * BUF_LEN
            for k in range(-n2 + 1, n2 + 1):
                c, _ = interp_coef(k, p, mu, cf)
                a[(r0 + k) % BUF_LEN] = SMAX if c >= 0 else SMIN
            b = [SMIN if v == SMAX else SMAX for v in a]
            fill(a, b)
            reads([(r0, f0), (r0, f0 + 1), (r0 + 1, f0), (r0 - 1, f0)])
        # 4. impulses: exposes every coefficient (single non-zero sample).
        for pos, v in ((10, SMAX), (200, SMIN), (128, 1), (255, -1)):
            a = [0] * BUF_LEN
            a[pos] = v
            b = [0] * BUF_LEN
            b[(pos + 7) % BUF_LEN] = -v if v != SMIN else SMAX
            fill(a, b)
            reads((pos - k, int(f)) for k in range(-n2 + 1, n2 + 1, 5)
                  for f in rng.integers(0, 1 << FRAC_W, 3))
            reads([(pos, 0), (pos - 1, (1 << 24) - 1), (pos + n2 - 1, 1), (pos - n2, (1 << 24) - 1)])
    # 5. small values: rounding behaviour near zero.
    fill(_rand24(rng, wr_per_fill, -3, 3), _rand24(rng, wr_per_fill, -300, 300))
    reads(zip(rng.integers(0, BUF_LEN, 200), rng.integers(0, 1 << FRAC_W, 200)))
    # 6. streaming like the real system: sine in, one read per write at a lagging position.
    fs_in, f_sig = 44100.0, 997.0
    pos = Fraction(0)
    step = Fraction(147, 160)  # 44.1k -> 48k
    written = 0
    t = 0
    amp = 0.89 * SMAX
    while written < 3 * wr_per_fill:
        v = int(round(amp * np.sin(2 * np.pi * f_sig * t / fs_in)))
        ops.append(("w", v, -v))
        t += 1
        written += 1
        avail = written // 2 if decimate else written  # buffer samples written in this section
        while pos + cf.delay <= avail - 1:  # read point ASRC_DELAY behind the newest sample
            q = int(pos * (1 << FRAC_W))
            ops.append(("r", (q >> FRAC_W) % BUF_LEN, q & ((1 << FRAC_W) - 1)))
            pos += step
    return ops


def write_stream_vectors(path: str | Path, ops, decimate: bool = False, cf: Coefs | None = None) -> int:
    """Run ops through DatapathModel and write the stream file. Returns number of reads."""
    m = DatapathModel(decimate, cf)
    lines = []
    nreads = 0
    for op in ops:
        if op[0] == "w":
            m.write(op[1], op[2])
            lines.append(f"0 {op[1]} {op[2]}")
        else:
            ya, yb = m.read(op[1], op[2])
            lines.append(f"1 {op[1]} {op[2]} {ya} {yb}")
            nreads += 1
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return nreads


def write_interp_vectors(path: str | Path, seed: int = 1, n_random: int = 400, cf: Coefs | None = None) -> int:
    """Interpolator vectors (no decimation). Returns the number of read checks."""
    return write_stream_vectors(path, interp_vector_ops(seed, n_random, False, cf), False, cf)


def write_datapath_hb_vectors(path: str | Path, seed: int = 3, n_random: int = 200, cf: Coefs | None = None) -> int:
    """Stream vectors with the decimator in the path (in_rate 88.2/96 kHz)."""
    return write_stream_vectors(path, interp_vector_ops(seed, n_random, True, cf), True, cf)


def hb_vector_inputs(seed: int = 2, cf: Coefs | None = None) -> tuple[list[int], list[int]]:
    cf = cf or load_coefs()
    rng = np.random.default_rng(seed)
    a: list[int] = []
    b: list[int] = []
    a += _rand24(rng, 600)
    b += _rand24(rng, 600)
    a += [SMAX] * 200
    b += [SMIN] * 200
    a += [SMAX if i % 2 else SMIN for i in range(200)]   # Nyquist: stopband
    b += [SMIN if i % 4 < 2 else SMAX for i in range(200)]  # fs/4: half-band edge
    # sign-of-taps patterns -> saturation of the output
    taps = cf.hb_taps
    pat = [SMAX if t >= 0 else SMIN for t in taps]
    for rep in range(3):
        a += pat + [0] * (1 + rep)
        b += [SMIN if v == SMAX else SMAX for v in pat] + [0] * (1 + rep)
    t = np.arange(1500)
    sweep = 0.9 * SMAX * np.sin(2 * np.pi * (0.01 * t + 0.49 * t * t / (2 * len(t))))
    a += [int(round(v)) for v in sweep]
    b += [int(round(v)) for v in 0.5 * sweep[::-1]]
    a += _rand24(rng, 301, -5, 5)
    b += _rand24(rng, 301, -5, 5)
    return a, b


def write_hb_vectors(in_path: str | Path, out_path: str | Path, seed: int = 2, cf: Coefs | None = None) -> int:
    """Decimator alone: input file and expected-output file. Returns number of outputs."""
    a, b = hb_vector_inputs(seed, cf)
    ya = hb_decimate(a, cf)
    yb = hb_decimate(b, cf)
    with open(in_path, "w", newline="\n") as fh:
        fh.write("".join(f"{x} {y}\n" for x, y in zip(a, b)))
    with open(out_path, "w", newline="\n") as fh:
        fh.write("".join(f"{m} {x} {y}\n" for m, (x, y) in enumerate(zip(ya, yb))))
    return len(ya)


def write_all_vectors(out_dir: str | Path) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    return {
        "asrc_interp_vectors.txt": write_interp_vectors(out / "asrc_interp_vectors.txt"),
        "asrc_dp_hb_vectors.txt": write_datapath_hb_vectors(out / "asrc_dp_hb_vectors.txt"),
        "asrc_hb_out.txt": write_hb_vectors(out / "asrc_hb_in.txt", out / "asrc_hb_out.txt"),
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="ASRC reference model utilities")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("vectors", help="write test-vector files into a directory")
    v.add_argument("out_dir", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "vectors":
        for name, cnt in write_all_vectors(args.out_dir).items():
            print(f"{args.out_dir / name}: {cnt} checks")


if __name__ == "__main__":
    main()
