"""Coefficient design for the ASRC (polyphase interpolator + 2:1 half-band decimator).

    uv run python -m model.asrc_design          # regenerate rtl/asrc/asrc_coef_pkg.vhd
    uv run python -m model.asrc_design --check  # only print the design figures

Everything here is deterministic (fixed parameters, no random search), so regenerating
the package gives the same file (a pytest checks this). The fixed-point algorithm that
uses these tables is defined in model/asrc_model.py and documented in
docs/asrc-numerics.md.

Interpolator prototype
----------------------
h(t), t in [-N/2, N/2] input samples, tabulated at t = m/L (m = -N*L/2 .. N*L/2) and
linearly interpolated between adjacent table points at run time. Designed as an
equiripple (remez) lowpass at a low oversampling factor L0 = 8 with a stopband weight
that rises with frequency (so the stopband side lobes fall off and the summed power of
all images of a tone stays well below the peak side lobe), then resampled to L points
per sample with a quintic interpolating spline (its own images are below -140 dB).

ROM: only h[0 .. N*L/2 - 1] is stored (h is even; h(N/2) = 0 is index N*L/2, a zero in
the padding). Words are signed 18 bit in "segment floating point": entries are grouped in
segments of 2^SEG_BITS = 128, and segment s has scale 2^(23 - SHL(s)), SHL(s) in 0..6,
chosen as small as the 18-bit range allows and forced non-increasing in s. The tails of h
are small, so they get up to 6 more fraction bits than the main lobe (one fixed 2^17
scale would put the coefficient noise near -96 dB re full scale).

At run time the interpolated coefficient c (scale 2^23, 24 bit) is rounded to an 18-bit
mantissa m at the scale of its segment, and the data product x*m (24x18) is shifted left
by SHL before accumulation: one 24x18 multiply per tap.

Half-band decimator
-------------------
Standard half-band built from a type-II remez filter g of length 2K:
hb[2i] = g[i]/2, hb[2K-1] = 1/2 (centre), other odd-index taps zero; length 4K-1.
The K distinct outer taps are signed 18-bit mantissas with a per-tap left shift
(aligned scale 2^24); the centre tap (2^23) is implicit (a shift).
"""

from __future__ import annotations

import argparse
import functools
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import scipy.interpolate as si
import scipy.signal as sg

ROOT = Path(__file__).resolve().parents[1]
PKG_PATH = ROOT / "rtl" / "asrc" / "asrc_coef_pkg.vhd"

# ---- Specification (normalized to the stage's INPUT sample rate) ---------------------
F_PASS = 0.4535     # 20 kHz at 44.1 kHz
F_STOP = 0.5465     # 24.1 kHz at 44.1 kHz
HB_F_PASS = 0.2268  # 20 kHz at 88.2 kHz (normalized to the decimator input rate)
HB_F_STOP = 0.2732  # 24.1 kHz at 88.2 kHz

# ---- Chosen interpolator parameters --------------------------------------------------
N_TAPS = 52        # taps per output sample (even)
L_PHASES = 96      # table points per input sample (need not be a power of two)
ROM_W = 18         # ROM word width (signed)
M_W = 18           # coefficient mantissa width fed to the data multiplier (signed)
C_FRAC = 23        # common coefficient scale 2^23 (aligned ROM values and c)
SHL_MAX = 6        # ROM segment scale 2^(C_FRAC - shl), shl = 0..SHL_MAX (2^17 .. 2^23)
SEG_BITS = 7       # segment = ROM index >> SEG_BITS (128 entries)
ROM_ALPHA = 1.0    # error feedback along the k direction when rounding (0 = plain rounding)
MU_W = 17          # phase-interpolation factor width (unsigned)
FRAC_W = 24        # rd_frac width (eq_pkg.FRAC_W)
C_W = 24           # interpolated coefficient c, signed, scale 2^23
OUT_SHIFT = C_FRAC  # 23: acc -> output sample
DELAY = 40         # recommended tracker G_DELAY: N/2 + 14 input samples
SAMPLE_W = 24
BUF_LEN = 256

# Prototype design knobs (remez at L0 with a rising stopband weight).
_L0 = 8
_REMEZ_EDGES = (F_STOP, 0.6, 0.7, 0.85, 1.2, 1.8, 2.5, 3.5, _L0 / 2)
_REMEZ_W0 = 50.0    # stopband/passband weight ratio at the stopband edge
_REMEZ_GAMMA = 3.0  # weight ~ (f / F_STOP)^gamma

# ---- Chosen half-band parameters -----------------------------------------------------
HB_K = 32          # distinct outer taps; length 4K-1 = 127
HB_W = 18          # coefficient mantissa width (signed)
HB_FRAC = 24       # aligned scale 2^24; centre tap 1/2 = 2^23 is implicit
HB_SHL_MAX = 6     # per-tap left shift 0..6 (mantissa scale 2^18 .. 2^24)
HB_LEN = 4 * HB_K - 1


@dataclass
class AsrcDesign:
    n: int
    l: int
    h_float: np.ndarray          # full float prototype, length N*L+1, h[N*L/2 + m] = h(m/L)
    rom: np.ndarray              # int64[N*L/2], ROM words (|m| = 0 .. N*L/2-1)
    rom_shl: np.ndarray          # int64[n_seg], left shift aligning segment s to 2^23
    hb_float: np.ndarray         # float half-band, length 4K-1
    hb_coef: np.ndarray          # int64[K], mantissas of the outer taps at offsets +/-(2i+1)
    hb_shl: np.ndarray           # int64[K], their left shifts (aligned = coef << shl, 2^24)
    figures: dict = field(default_factory=dict)

    @property
    def half(self) -> int:
        return self.n * self.l // 2


# --------------------------------------------------------------------------------------
# Interpolator prototype


def design_prototype(n: int = N_TAPS, l: int = L_PHASES) -> np.ndarray:
    """Float prototype h[0 .. n*l] (h[n*l/2] = centre), normalized to 0 dB mid-ripple."""
    if n % 2:
        raise ValueError("N must be even")
    edges = _REMEZ_EDGES
    bands = [0.0, F_PASS]
    weights = [1.0]
    for i in range(len(edges) - 1):
        lo = edges[i] + (1e-3 if i else 0.0)
        bands += [lo, edges[i + 1]]
        mid = 0.5 * (edges[i] + edges[i + 1])
        weights.append(_REMEZ_W0 * (mid / F_STOP) ** _REMEZ_GAMMA)
    desired = [1.0] + [0.0] * (len(weights) - 1)
    # n*L0 - 1 taps: the samples at t = +/-n/2 are the zeros added below.
    h0 = sg.remez(n * _L0 - 1, bands, desired, weight=weights, fs=_L0, maxiter=400)
    pad = 4 * _L0
    hp = np.concatenate([np.zeros(pad + 1), h0, np.zeros(pad + 1)])
    tp = (np.arange(len(hp)) - (len(hp) - 1) / 2) / _L0
    spline = si.make_interp_spline(tp, hp, k=5)
    t = (np.arange(n * l + 1) - n * l / 2) / l
    h = spline(t) * _L0
    h[0] = h[-1] = 0.0
    # Normalize the passband to 0 dB at the middle of its ripple band.
    f, mag = continuous_response(h, l, f_max=F_PASS)
    h /= 0.5 * (mag.max() + mag.min())
    return h


def continuous_response(h: np.ndarray, l: int, f_max: float | None = None, nfft: int = 1 << 21):
    """|H(f)| of the run-time filter: prototype tabulated at L/sample, linearly interpolated.

    f is in units of the input sample rate. Linear interpolation multiplies the
    L-periodic DTFT of the table by sinc^2(f/L).
    """
    H = np.abs(np.fft.rfft(h, nfft)) / l
    f = np.arange(len(H)) * l / nfft
    H = H * np.sinc(f / l) ** 2
    if f_max is not None:
        sel = f <= f_max
        return f[sel], H[sel]
    return f, H


def continuous_response_at(h: np.ndarray, l: int, f: np.ndarray) -> np.ndarray:
    """Same as continuous_response, evaluated exactly at arbitrary frequencies f."""
    f = np.atleast_1d(np.asarray(f, float))
    m = len(h) // 2
    hh = h[m:]
    out = np.full(len(f), hh[0])
    k = np.arange(1, len(hh))
    for s in range(0, len(f), 512):
        fs_ = f[s:s + 512]
        out[s:s + 512] += 2 * np.cos(2 * np.pi * np.outer(fs_, k) / l) @ hh[1:]
    return np.abs(out) / l * np.sinc(f / l) ** 2


def image_power_db(h: np.ndarray, l: int, f0: float, j_max: int | None = None):
    """(sum, max) in dB of |H| at all images j +/- f0 (j = 1..j_max) of an input tone f0.

    For a resampler every image ends up somewhere in the output spectrum, so the sum
    bounds the image part of THD+N and the max is the worst single spur.
    """
    j_max = j_max or 3 * l
    j = np.arange(1, j_max + 1)
    mag = continuous_response_at(h, l, np.concatenate([j - f0, j + f0]))
    return 10 * np.log10(np.sum(mag**2)), 20 * np.log10(mag.max())


def rom_depth_for(half: int) -> int:
    """ROM depth: N*L/2 + 1 (the zero at |m| = N*L/2) rounded up to a multiple of 512."""
    return -(-(half + 1) // 512) * 512


def quantize_rom(h: np.ndarray, n: int, l: int, alpha: float = ROM_ALPHA):
    """Quantize the stored half of the prototype into 18-bit words + per-segment shifts.

    Returns (rom[half], shl[n_seg]); the value of entry i is rom[i] * 2^shl[i >> SEG_BITS]
    in units of 2^-23. shl is non-increasing in the segment number (needed so that the
    run-time mantissa m always fits 18 bits, see interp_bounds). alpha > 0 adds error
    feedback along each phase column (entries r, r+L, r+2L, ..., i.e. along the tap
    index k), which pushes the coefficient rounding error toward high frequencies.
    """
    half = n * l // 2
    hs = h[half:half + half] * float(1 << C_FRAC)  # target values in units of 2^-23
    n_seg = rom_depth_for(half) >> SEG_BITS
    lim = (1 << (ROM_W - 1)) - 1
    shl = np.zeros(n_seg, dtype=np.int64)
    for sg_ in range(n_seg):
        seg = np.abs(hs[sg_ << SEG_BITS:(sg_ + 1) << SEG_BITS])
        peak = seg.max() if len(seg) else 0.0
        s_ = 0
        while s_ < SHL_MAX and peak / (1 << s_) + 1.0 > lim:  # +1: rounding/feedback headroom
            s_ += 1
        if peak / (1 << s_) + 1.0 > lim:
            raise ValueError("ROM value does not fit even at the coarsest segment scale")
        shl[sg_] = s_
    for sg_ in range(n_seg - 2, -1, -1):  # make non-increasing
        shl[sg_] = max(shl[sg_], shl[sg_ + 1])
    rom = np.zeros(half, dtype=np.int64)
    for r in range(l):
        err = 0.0
        for i in range(r, half, l):
            step = float(1 << int(shl[i >> SEG_BITS]))
            v = hs[i] - alpha * err
            q = int(np.floor(v / step + 0.5))
            rom[i] = q
            err = q * step - v
    if np.abs(rom).max() > lim:
        raise ValueError("ROM coefficient out of range")
    return rom, shl


def rom_aligned(rom: np.ndarray, shl: np.ndarray) -> np.ndarray:
    """Aligned values (units of 2^-23) for |m| = 0 .. half (the last one is the zero)."""
    idx = np.arange(len(rom))
    return np.concatenate([rom << shl[idx >> SEG_BITS], [0]])


# --------------------------------------------------------------------------------------
# Half-band decimator


def design_halfband(k: int = HB_K) -> np.ndarray:
    """Float half-band, length 4k-1, centre tap 0.5."""
    g = sg.remez(2 * k, [0.0, 2 * HB_F_PASS], [1.0], fs=1.0, maxiter=400)  # type II
    hb = np.zeros(4 * k - 1)
    hb[0::2] = g / 2
    hb[2 * k - 1] = 0.5
    return hb


def quantize_halfband(hb: np.ndarray, k: int = HB_K):
    """Outer taps u_i (offset +/-(2i+1) from the centre) as (mantissa[k], shl[k]).

    aligned_i = mantissa_i << shl_i ~ u_i * 2^HB_FRAC; shl_i is the smallest shift in
    0..HB_SHL_MAX that keeps the mantissa within HB_W bits (signed), so small tail taps get
    more fraction bits. Plain round-half-up.
    """
    c = 2 * k - 1
    u = hb[c + 1::2] * float(1 << HB_FRAC)  # offsets 1, 3, 5, ...
    assert len(u) == k
    lim = (1 << (HB_W - 1)) - 1
    shl = np.zeros(k, dtype=np.int64)
    for i in range(k):
        while shl[i] < HB_SHL_MAX and abs(u[i]) / (1 << int(shl[i])) + 1.0 > lim:
            shl[i] += 1
    q = np.floor(u / (2.0 ** shl) + 0.5).astype(np.int64)
    if np.abs(q).max() > lim:
        raise ValueError("HB coefficient out of range")
    return q, shl


def hb_full_taps(hb_coef: np.ndarray, hb_shl: np.ndarray) -> np.ndarray:
    """Integer taps (scale 2^HB_FRAC) of the whole half-band (length 4K-1)."""
    k = len(hb_coef)
    taps = np.zeros(4 * k - 1, dtype=np.int64)
    c = 2 * k - 1
    taps[c] = 1 << (HB_FRAC - 1)
    al = np.asarray(hb_coef, np.int64) << np.asarray(hb_shl, np.int64)
    for i, v in enumerate(al):
        taps[c + 2 * i + 1] = v
        taps[c - 2 * i - 1] = v
    return taps


# --------------------------------------------------------------------------------------
# Bounds needed by the datapath


def interp_bounds(rom: np.ndarray, shl: np.ndarray, n: int, l: int) -> dict:
    """Worst-case magnitudes over every phase p and tap k (any mu).

    For a tap: ia = |a|, ib = |a-1|, a = kL - p; c lies between ha = aligned(ia) and
    hb = aligned(ib) (round-half-up of a value between 0 and delta cannot leave
    [min(0, delta), max(0, delta)]); m << s = c rounded to a multiple of 2^s, so
    |m << s| <= max(|ha|, |hb|) + 2^(s-1). Both mantissa extremes are checked against
    the 18-bit range, and sum_k |m << s| bounds the accumulator.
    """
    al = rom_aligned(rom, shl)
    p = np.arange(l)
    dmax = 0
    sums = np.zeros(l, dtype=np.int64)
    m_hi, m_lo = 0, 0
    for k in range(-n // 2 + 1, n // 2 + 1):
        a = k * l - p
        ia, ib = np.abs(a), np.abs(a - 1)
        ha, hb = al[ia], al[ib]
        s = shl[np.minimum(ia, ib) >> SEG_BITS]
        dmax = max(dmax, int(np.abs(hb - ha).max()))
        cmax = np.maximum(ha, hb)
        cmin = np.minimum(ha, hb)
        rnd = np.where(s > 0, np.left_shift(1, np.maximum(s - 1, 0)), 0)
        m_hi = max(m_hi, int(((cmax + rnd) >> s).max()))
        m_lo = min(m_lo, int(((cmin + rnd) >> s).min()))
        sums += np.maximum(np.abs(ha), np.abs(hb)) + rnd
    worst_sum = int(sums.max())
    acc_max = (1 << (SAMPLE_W - 1)) * worst_sum
    return {"aligned_max": int(np.abs(al).max()), "delta_max": dmax, "m_max": m_hi, "m_min": m_lo,
            "sum_abs_c": worst_sum, "acc_max": acc_max, "acc_w": int(acc_max).bit_length() + 1}


def hb_bounds(hb_coef: np.ndarray, hb_shl: np.ndarray) -> dict:
    al = np.asarray(hb_coef, np.int64) << np.asarray(hb_shl, np.int64)
    s = (1 << (HB_FRAC - 1)) + 2 * int(np.abs(al).sum())
    acc_max = (1 << (SAMPLE_W - 1)) * s
    return {"sum_abs": s, "acc_max": acc_max, "acc_w": int(acc_max).bit_length() + 1}


# --------------------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def design() -> AsrcDesign:
    h = design_prototype(N_TAPS, L_PHASES)
    rom, shl = quantize_rom(h, N_TAPS, L_PHASES)
    hbf = design_halfband(HB_K)
    hbq, hbs = quantize_halfband(hbf, HB_K)
    d = AsrcDesign(N_TAPS, L_PHASES, h, rom, shl, hbf, hbq, hbs)
    d.figures = compute_figures(d)
    return d


def rom_as_float_prototype(rom: np.ndarray, shl: np.ndarray) -> np.ndarray:
    """Full prototype (length N*L+1) rebuilt from the quantized ROM, scale 1."""
    pos = rom_aligned(rom, shl) / float(1 << C_FRAC)
    return np.concatenate([pos[:0:-1], pos])


def hb_response(taps: np.ndarray, nfft: int = 1 << 18):
    H = np.abs(np.fft.rfft(np.asarray(taps, float), nfft))
    return np.arange(len(H)) / nfft, H


def compute_figures(d: AsrcDesign) -> dict:
    fig = {}
    for name, h in (("float", d.h_float), ("rom", rom_as_float_prototype(d.rom, d.rom_shl))):
        f, mag = continuous_response(h, d.l)
        pb = 20 * np.log10(mag[f <= F_PASS])
        fig[f"{name}_ripple_db"] = (float(pb.max()), float(pb.min()))
        fig[f"{name}_stop_db"] = float(20 * np.log10(mag[(f >= F_STOP) & (f <= d.l - 1)].max()))
        fig[f"{name}_img_1k_44k1"] = image_power_db(h, d.l, 1000 / 44100)
        fig[f"{name}_img_20k_44k1"] = image_power_db(h, d.l, F_PASS)
    taps = hb_full_taps(d.hb_coef, d.hb_shl) / float(1 << HB_FRAC)
    for name, hb in (("hb_float", d.hb_float), ("hb_q", taps)):
        f, H = hb_response(hb)
        pb = 20 * np.log10(H[f <= HB_F_PASS])
        fig[f"{name}_ripple_db"] = (float(pb.max()), float(pb.min()))
        fig[f"{name}_stop_db"] = float(20 * np.log10(H[f >= HB_F_STOP].max()))
    fig.update({f"interp_{k}": v for k, v in interp_bounds(d.rom, d.rom_shl, d.n, d.l).items()})
    fig.update({f"hb_{k}": v for k, v in hb_bounds(d.hb_coef, d.hb_shl).items()})
    fig["rom_bits"] = d.half * ROM_W
    fig["rom_depth"] = rom_depth_for(d.half)
    fig["rom_m9k"] = rom_depth_for(d.half) // 512
    return fig


# --------------------------------------------------------------------------------------
# VHDL package


def _int_rows(vals, per_row=12, indent="    ", width=7):
    vals = [int(v) for v in vals]
    rows = []
    for i in range(0, len(vals), per_row):
        rows.append(indent + ", ".join(f"{v:{width}d}" for v in vals[i:i + per_row]))
    return ",\n".join(rows)


def vhdl_package(d: AsrcDesign) -> str:
    fg = d.figures
    half = d.half
    rom_depth = rom_depth_for(half)
    n_seg = rom_depth >> SEG_BITS
    rp = fg["rom_ripple_db"]
    rom_padded = np.concatenate([d.rom, np.zeros(rom_depth - half, dtype=np.int64)])
    if fg["interp_delta_max"] >= 1 << 17:
        raise ValueError("delta does not fit 18 bits")
    if fg["interp_m_max"] > (1 << (M_W - 1)) - 1 or fg["interp_m_min"] < -(1 << (M_W - 1)):
        raise ValueError("mantissa m does not fit 18 bits")
    return f"""\
-- GENERATED FILE - do not edit by hand.
-- Generator: model/asrc_design.py   Regenerate: uv run python -m model.asrc_design
-- Fixed-point algorithm (the bit-exact contract for asrc_datapath): model/asrc_model.py,
-- documented in docs/asrc-numerics.md.
--
-- Interpolator: N = {d.n} taps per output sample, L = {d.l} table points per input sample,
--   linear interpolation between table points. Passband ripple {rp[0]:+.4f}/{rp[1]:+.4f} dB to
--   0.4535 fs_in, stopband {fg['rom_stop_db']:.1f} dB from 0.5465 fs_in (quantized table,
--   including the images of the linear interpolation).
-- Half-band 2:1 decimator: {HB_LEN} taps, stopband {fg['hb_q_stop_db']:.1f} dB from 0.2732 fs_in.

package asrc_coef_pkg is

  -- ---- Polyphase interpolator -------------------------------------------------------
  constant ASRC_N         : natural := {d.n};    -- taps per output sample (k = -N/2+1 .. N/2)
  constant ASRC_L         : natural := {d.l};    -- table points (phases) per input sample
  constant ASRC_HALF      : natural := {half};  -- N*L/2: ROM indices 0 .. N*L/2 are used
  constant ASRC_ROM_DEPTH : natural := {rom_depth};  -- multiple of 512; ASRC_ROM(i) = 0 for i >= ASRC_HALF
  constant ASRC_ROM_W     : natural := {ROM_W};    -- ROM word width (signed)
  constant ASRC_SEG_BITS  : natural := {SEG_BITS};     -- ROM segment = index >> ASRC_SEG_BITS
  constant ASRC_N_SEG     : natural := {n_seg};    -- ASRC_ROM_DEPTH / 2**ASRC_SEG_BITS
  constant ASRC_SHL_MAX   : natural := {SHL_MAX};     -- max ASRC_ROM_SHL value; ASRC_ROM_SHL is non-increasing
  constant ASRC_C_FRAC    : natural := {C_FRAC};    -- aligned ROM values and c have scale 2^23
  constant ASRC_ALIGN_W   : natural := {C_W};    -- aligned ROM value width (signed); |value| <= {fg['interp_aligned_max']}
  constant ASRC_MU_W      : natural := {MU_W};    -- phase-interpolation factor mu, unsigned
  constant ASRC_DELTA_W   : natural := 18;    -- delta = aligned(ib) - aligned(ia), signed
  constant ASRC_DELTA_MAX : natural := {fg['interp_delta_max']};  -- max |delta|
  constant ASRC_C_W       : natural := {C_W};    -- interpolated coefficient c, signed, scale 2^23
  constant ASRC_M_W       : natural := {M_W};    -- mantissa m of c (data multiplier operand), signed
  constant ASRC_PROD_W    : natural := {SAMPLE_W + M_W};    -- x * m (24 x 18)
  constant ASRC_ACC_W     : natural := {fg['interp_acc_w']};    -- accumulator width that cannot overflow
  constant ASRC_OUT_SHIFT : natural := {OUT_SHIFT};    -- y = sat((acc + 2^(OUT_SHIFT-1)) >> OUT_SHIFT)
  constant ASRC_DELAY     : natural := {DELAY};    -- recommended asrc_track G_DELAY (input samples)

  type asrc_rom_t is array (0 to ASRC_ROM_DEPTH - 1) of integer range -2**(ASRC_ROM_W - 1) to 2**(ASRC_ROM_W - 1) - 1;
  type asrc_shl_t is array (0 to ASRC_N_SEG - 1) of natural range 0 to ASRC_SHL_MAX;

  -- Aligned value of index i (units of 2^-23): ASRC_ROM(i) * 2**ASRC_ROM_SHL(i / 2**ASRC_SEG_BITS)
  -- ~ h(i / L) * 2^23 (h even, h(N/2) = 0). Zero padded to ASRC_ROM_DEPTH.
  -- Block-RAM inference (Quartus, 10M08): copy ASRC_ROM into a SIGNAL array of
  -- std_logic_vector, read it with two registered ports addressed by `natural range 0 to
  -- ASRC_ROM_DEPTH - 1` -> one true-dual-port 2560x18 ROM = 5 M9K. Initialized block RAM
  -- needs the device option INTERNAL_FLASH_UPDATE_MODE "SINGLE IMAGE WITH ERAM".
  constant ASRC_ROM_SHL : asrc_shl_t := (
{_int_rows(d.rom_shl, per_row=20, width=1)}
  );
  constant ASRC_ROM : asrc_rom_t := (
{_int_rows(rom_padded)}
  );

  -- ---- Half-band 2:1 decimator (88.2 / 96 kHz inputs) ----------------------------------
  constant ASRC_HB_LEN     : natural := {HB_LEN};   -- taps; window = newest {HB_LEN} input samples
  constant ASRC_HB_K       : natural := {HB_K};    -- distinct outer taps (per side)
  constant ASRC_HB_W       : natural := {HB_W};    -- coefficient mantissa width (signed)
  constant ASRC_HB_SHL_MAX : natural := {HB_SHL_MAX};     -- max ASRC_HB_SHL value
  constant ASRC_HB_FRAC    : natural := {HB_FRAC};    -- aligned scale 2^24; y = sat((acc + 2^23) >> 24)
  constant ASRC_HB_ACC_W   : natural := {fg['hb_acc_w']};    -- accumulator width that cannot overflow

  type asrc_hb_t is array (0 to ASRC_HB_K - 1) of integer range -2**(ASRC_HB_W - 1) to 2**(ASRC_HB_W - 1) - 1;
  type asrc_hb_shl_t is array (0 to ASRC_HB_K - 1) of natural range 0 to ASRC_HB_SHL_MAX;
  -- Tap at offsets +/-(2i+1) from the centre = ASRC_HB_COEF(i) * 2**ASRC_HB_SHL(i) / 2^24.
  -- The centre tap is exactly 1/2 (acc += x << 23); all other even offsets are zero.
  constant ASRC_HB_COEF : asrc_hb_t := (
{_int_rows(d.hb_coef, per_row=8)}
  );
  constant ASRC_HB_SHL : asrc_hb_shl_t := (
{_int_rows(d.hb_shl, per_row=32, width=1)}
  );

end package;
"""


def write_package(path: Path = PKG_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = vhdl_package(design())
    with open(path, "w", newline="\n") as fh:
        fh.write(text)
    return path


def summary(d: AsrcDesign) -> str:
    fg = d.figures
    lines = [
        f"Interpolator: N={d.n}, L={d.l}, ROM {d.half} (+pad {fg['rom_depth'] - d.half}) x {ROM_W} bit"
        f" = {fg['rom_m9k']} x 512x18 blocks, segment shifts {list(map(int, d.rom_shl))}",
    ]
    for name in ("float", "rom"):
        r = fg[f"{name}_ripple_db"]
        lines.append(
            f"  {name:5s}: ripple {r[0]:+.5f}/{r[1]:+.5f} dB, stopband {fg[f'{name}_stop_db']:.2f} dB, "
            f"1k images sum/max {fg[f'{name}_img_1k_44k1'][0]:.1f}/{fg[f'{name}_img_1k_44k1'][1]:.1f} dB, "
            f"20k images sum/max {fg[f'{name}_img_20k_44k1'][0]:.1f}/{fg[f'{name}_img_20k_44k1'][1]:.1f} dB"
        )
    lines.append(
        f"  max|aligned|={fg['interp_aligned_max']}, max|delta|={fg['interp_delta_max']}, "
        f"m in [{fg['interp_m_min']}, {fg['interp_m_max']}], "
        f"max sum|m<<s|={fg['interp_sum_abs_c']} ({fg['interp_sum_abs_c'] / 2**C_FRAC:.3f}), "
        f"acc width {fg['interp_acc_w']}"
    )
    for name in ("hb_float", "hb_q"):
        r = fg[f"{name}_ripple_db"]
        lines.append(f"HB {name}: ripple {r[0]:+.6f}/{r[1]:+.6f} dB, stopband {fg[f'{name}_stop_db']:.2f} dB")
    lines.append(f"  HB len {HB_LEN}, shifts {list(map(int, d.hb_shl))}, acc width {fg['hb_acc_w']}, "
                 f"sum|taps| {fg['hb_sum_abs'] / 2**HB_FRAC:.4f}")
    return "\n".join(lines)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="print figures, do not write the package")
    ap.add_argument("-o", "--output", type=Path, default=PKG_PATH)
    args = ap.parse_args(argv)
    d = design()
    print(summary(d))
    if not args.check:
        p = write_package(args.output)
        print(f"wrote {p}")


if __name__ == "__main__":
    main()
