"""Views of an impulse response: frequency-dependent window, fractional-octave smoothing, group delay,
minimum and excess phase (docs/measurement.md; docs/fir-plan.md section 7.1).

An impulse response is an array with its time zero at a sample index `at`, which may lie between two
samples (the arrival of the direct sound, model/meas.py). Every response here is relative to `at`:
a pure delay to that point has phase 0. Frequencies in Hz.

The fixed 1/3-octave analysis bank of the plan's pre-ringing check is not here; it belongs to the
filter design (step F6).
"""

from __future__ import annotations

from typing import Sequence

import numpy as np
from scipy import fft

FS = 48000


def log_grid(lo: float, hi: float, per_octave: int = 48) -> np.ndarray:
    """Frequencies from lo to at most hi, per_octave of them in each octave."""
    n = int(np.floor(np.log2(hi / lo) * per_octave + 1e-9))
    return lo * 2.0 ** (np.arange(n + 1) / per_octave)


def response(ir: np.ndarray, f: Sequence[float], at: float = 0.0, fs: float = FS) -> np.ndarray:
    """H(f) of the whole impulse response, at any frequencies."""
    ir = np.asarray(ir, dtype=float)
    f = np.asarray(f, dtype=float)
    # On a fine FFT grid with an eighth-order interpolation it would be faster; this is exact.
    k = np.arange(len(ir)) - at
    return np.array([np.dot(ir, np.exp(-2j * np.pi * x / fs * k)) for x in f])


def group_delay(ir: np.ndarray, f: Sequence[float], at: float = 0.0, fs: float = FS) -> np.ndarray:
    """-d phase / d omega in seconds, relative to `at`: Re(sum n h[n] e / sum h[n] e), with no
    unwrapping."""
    ir = np.asarray(ir, dtype=float)
    k = np.arange(len(ir)) - at
    out = []
    for x in np.asarray(f, dtype=float):
        e = np.exp(-2j * np.pi * x / fs * k)
        out.append((np.dot(ir * k, e) / np.dot(ir, e)).real / fs)
    return np.array(out)


# --- frequency-dependent window --------------------------------------------------------------------

def fdw(ir: np.ndarray, at: float, f: Sequence[float], cycles: float, left: float | None = None,
        fs: float = FS) -> np.ndarray:
    """H(f), each frequency seen through its own window around `at`: it falls from 1 at `at` to 0
    after `cycles` periods, as the right half of a Hann window. Before `at` it rises the same way
    over `left` periods (default: as many), or over what the array holds if that is less.

    So at 1 kHz with 6 cycles a reflection that comes 6 ms later is out, and at 100 Hz the first 60 ms
    count: the resolution stays a constant share of an octave."""
    ir = np.asarray(ir, dtype=float)
    left = cycles if left is None else left
    if not 0 <= at < len(ir):
        raise ValueError("the window's centre is outside the impulse response")
    out = []
    for x in np.asarray(f, dtype=float):
        r, l = cycles / x * fs, min(left / x * fs, at + 1.0)
        k = np.arange(max(0, int(np.ceil(at - l))), min(len(ir), int(np.floor(at + r)) + 1))
        d = k - at
        w = 0.5 + 0.5 * np.cos(np.pi * np.where(d < 0, d / max(l, 1e-9), d / r))
        out.append(np.dot(ir[k] * w, np.exp(-2j * np.pi * x / fs * d)))
    return np.array(out)


# --- smoothing ---------------------------------------------------------------------------------------

def _smooth(v: np.ndarray, fs_bins: float, f: np.ndarray, frac: float) -> np.ndarray:
    """The mean of v, given at k * fs_bins Hz, over 1/frac octave around each f, every part of an
    octave with the same weight (d f / f). v counts as constant within half a bin of its point."""
    k = np.arange(1, len(v))
    edge = np.log(np.arange(len(v)) + 0.5)                  # between bins k and k + 1
    c = np.concatenate([[0], np.cumsum(v[1:] * np.diff(edge)[:len(k)])])
    half = np.log(2.0) / (2 * frac)
    x = np.log(np.asarray(f, dtype=float) / fs_bins)
    lo, hi = np.clip(x - half, edge[0], edge[-1]), np.clip(x + half, edge[0], edge[-1])
    if np.any(hi - lo <= 0):
        raise ValueError("a frequency lies outside the spectrum")
    at = lambda p: np.interp(p, edge, c.real) + (1j * np.interp(p, edge, c.imag)   # noqa: E731
                                                 if np.iscomplexobj(c) else 0)
    return (at(hi) - at(lo)) / (hi - lo)


def smooth_power(ir: np.ndarray, f: Sequence[float], frac: float, fs: float = FS,
                 n_fft: int | None = None) -> np.ndarray:
    """|H| at f, the rms over 1/frac octave (a rectangle in log f)."""
    n = n_fft or max(1 << 16, fft.next_fast_len(len(ir), real=True))
    return np.sqrt(np.maximum(_smooth(np.abs(fft.rfft(ir, n)) ** 2, fs / n, np.asarray(f), frac).real, 0))


def smooth_complex(ir: np.ndarray, at: float, f: Sequence[float], frac: float, fs: float = FS,
                   n_fft: int | None = None) -> np.ndarray:
    """H at f, the complex mean over 1/frac octave. What arrives late turns quickly in phase and
    cancels, so this acts like a window that is longer at low frequencies; `at` must be the
    arrival."""
    n = n_fft or max(1 << 16, fft.next_fast_len(len(ir), real=True))
    h = fft.rfft(ir, n) * np.exp(2j * np.pi * np.arange(n // 2 + 1) / n * at)
    return _smooth(h, fs / n, np.asarray(f), frac)


# --- minimum and excess phase --------------------------------------------------------------------------

def min_phase(mag: np.ndarray) -> np.ndarray:
    """The minimum-phase spectrum with this magnitude, on the grid of an rfft of 2 (len - 1) points
    (by the cepstrum). The magnitude must be positive everywhere: hold_band() first."""
    mag = np.asarray(mag, dtype=float)
    if not np.all(np.isfinite(mag)) or mag.min() <= 0:
        raise ValueError("a minimum phase needs a finite, positive magnitude")
    n = 2 * (len(mag) - 1)
    c = fft.irfft(np.log(mag), n)
    c[1:n // 2] *= 2
    c[n // 2 + 1:] = 0
    return np.exp(fft.rfft(c, n))


def hold_band(mag: np.ndarray, band: tuple[float, float], fs: float = FS) -> np.ndarray:
    """A magnitude on an rfft grid with everything outside `band` (Hz) replaced by its value at the
    band's edge. A measurement knows nothing outside its band, and its zeros there would turn the
    minimum phase inside; what is held instead still makes the phase uncertain near the edges."""
    mag = np.array(mag, dtype=float)
    df = fs / (2 * (len(mag) - 1))
    lo, hi = int(np.ceil(band[0] / df)), int(np.floor(band[1] / df))
    if not 0 <= lo < hi < len(mag):
        raise ValueError("the band is not inside the spectrum")
    mag[:lo], mag[hi + 1:] = mag[lo], mag[hi]
    return mag


def excess_phase(ir: np.ndarray, at: float, band: tuple[float, float], fs: float = FS,
                 n_fft: int = 1 << 17) -> tuple[np.ndarray, np.ndarray]:
    """(f, E) on the FFT grid: E = H / its minimum-phase part, relative to `at`; magnitude 1 inside
    the band, whose phase is what no minimum-phase filter can correct."""
    if len(ir) > n_fft:
        raise ValueError("the impulse response is longer than the FFT")
    f = np.arange(n_fft // 2 + 1) * fs / n_fft
    h = fft.rfft(ir, n_fft) * np.exp(2j * np.pi * f / fs * at)
    return f, h / min_phase(hold_band(np.abs(h), band, fs))
