"""Signal analysis helpers: THD+N, SNR, sine fit, filter-response checks, vector files.

All spectral measurements use a 7-term Blackman-Harris window (side lobes below
-180 dB, main lobe +/-7 bins), so a non-coherent tone frequency does not leak into the
noise estimate. Powers are bin-power sums, which keeps tone and noise on the same
scale (Parseval, with the window's equivalent noise bandwidth cancelling out).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

# 7-term Blackman-Harris (Albrecht 2001), highest side lobe about -180 dB.
_BH7 = (
    0.27105140069342,
    0.43329793923448,
    0.21812299954311,
    0.06592544638803,
    0.01081174209837,
    0.00077658482522,
    0.00001388721735,
)
_BH7_HALF_LOBE = 7  # main-lobe half width in bins


def blackman_harris7(n: int) -> np.ndarray:
    """Periodic 7-term Blackman-Harris window of length n."""
    k = np.arange(n) * (2.0 * np.pi / n)
    w = np.zeros(n)
    for i, a in enumerate(_BH7):
        w += (-1) ** i * a * np.cos(i * k)
    return w


@dataclass
class ToneAnalysis:
    freq: float          # estimated fundamental frequency, Hz
    amp: float           # fundamental amplitude (peak), same units as the input
    thdn_db: float       # (everything in band except the fundamental) / fundamental, dB
    snr_db: float        # fundamental / (in-band noise without harmonics 2..n_harm), dB
    thd_db: float        # harmonics 2..n_harm / fundamental, dB
    noise_spectrum: np.ndarray  # in-band residual bin powers (for debugging)


def _spectrum(x: np.ndarray, fs: float):
    x = np.asarray(x, dtype=float)
    n = len(x)
    w = blackman_harris7(n)
    X = np.fft.rfft((x - x.mean()) * w)
    p = np.abs(X) ** 2
    f = np.arange(len(p)) * fs / n
    return f, p


def analyze_tone(
    x: Sequence[float],
    fs: float,
    f_lo: float = 20.0,
    f_hi: float = 20000.0,
    n_harm: int = 9,
    lobe: int | None = None,
) -> ToneAnalysis:
    """THD+N / SNR / THD of a record holding one dominant sine.

    The record need not contain an integer number of periods. The fundamental's power
    is the sum of the bins within +/-`lobe` of its peak; the noise is every other bin in
    [f_lo, f_hi] (DC is always excluded), scaled up for the bins hidden under the
    fundamental's (and, for SNR, the harmonics') lobes.
    """
    x = np.asarray(x, dtype=float)
    if len(x) < 1024:
        raise ValueError("record too short for a meaningful THD+N")
    lobe = _BH7_HALF_LOBE + 1 if lobe is None else lobe
    f, p = _spectrum(x, fs)
    df = f[1]
    band = (f >= f_lo) & (f <= f_hi)
    band[: lobe + 1] = False  # never count DC leakage
    search = np.where(band)[0]
    k0 = search[np.argmax(p[search])]
    # Interpolated peak position (power-weighted centroid over the main lobe).
    sl = slice(max(k0 - lobe, 0), k0 + lobe + 1)
    kk = np.arange(len(p))[sl]
    kc = float(np.sum(kk * p[sl]) / np.sum(p[sl]))
    fund_mask = np.zeros(len(p), bool)
    fund_mask[sl] = True
    p_fund = p[fund_mask].sum()
    # Window power gain: a sine of amplitude A gives sum(bins) = (A/2)^2 * 2 * sum(w^2) ... use
    # the direct relation sum_k |X_k|^2 (one-sided, k>0) = n * sum(w^2 x^2) / 2 for a tone.
    w = blackman_harris7(len(x))
    amp = np.sqrt(p_fund * 4.0 / (len(x) * np.sum(w**2)))

    noise_mask = band & ~fund_mask
    harm_mask = np.zeros(len(p), bool)
    for h in range(2, n_harm + 1):
        kh = kc * h
        if kh * df > f_hi:
            break
        a = int(round(kh)) - lobe
        b = int(round(kh)) + lobe + 1
        harm_mask[max(a, 0):min(b, len(p))] = True
    harm_mask &= band & ~fund_mask
    n_band = int(band.sum())

    def scaled(mask):
        cnt = int(mask.sum())
        return p[mask].sum() * (n_band / cnt) if cnt else 0.0

    p_thdn = scaled(noise_mask)
    p_noise = scaled(noise_mask & ~harm_mask)
    p_harm = p[harm_mask].sum()
    tiny = 1e-300
    return ToneAnalysis(
        freq=kc * df,
        amp=float(amp),
        thdn_db=10 * np.log10(max(p_thdn, tiny) / p_fund),
        snr_db=10 * np.log10(p_fund / max(p_noise, tiny)),
        thd_db=10 * np.log10(max(p_harm, tiny) / p_fund),
        noise_spectrum=np.where(noise_mask, p, 0.0),
    )


def thdn_db(x, fs, f_lo=20.0, f_hi=20000.0) -> float:
    """THD+N of a sine record in dB re the fundamental (negative = better)."""
    return analyze_tone(x, fs, f_lo, f_hi).thdn_db


def thdn_fit_db(x, fs, f0: float | None = None, f_lo=20.0, f_hi=20000.0) -> float:
    """THD+N in dB from the residual of a sine fit, band-limited to [f_lo, f_hi].

    Unlike analyze_tone this does not hide anything close to the tone: spurs, wow and
    phase-noise sidebands within the window's main lobe (+/-8 bins, e.g. +/-375 Hz for
    1024 points at 48 kHz) all count. Works on any record length (>= 64 points).
    The residual's in-band share is measured on its Blackman-Harris spectrum, so only
    content outside [f_lo, f_hi] (and DC) is excluded.
    """
    x = np.asarray(x, dtype=float)
    if len(x) < 64:
        raise ValueError("record too short")
    _, amp, _, _, res = sine_fit(x, fs, f0=f0)
    n = len(res)
    w = blackman_harris7(n)
    r = np.abs(np.fft.rfft(res * w)) ** 2
    r[1:(n + 1) // 2] *= 2.0                   # one-sided power (DC / Nyquist once)
    f = np.arange(len(r)) * fs / n
    band = (f >= f_lo) & (f <= f_hi)
    band[0] = False
    share = r[band].sum() / max(r.sum(), 1e-300)
    p_res = float(np.mean(res**2)) * share
    return float(10 * np.log10(max(p_res, 1e-300) / (amp**2 / 2)))


def snr_db(x, fs, f_lo=20.0, f_hi=20000.0, n_harm=9) -> float:
    """SNR in dB: fundamental over in-band noise, harmonics 2..n_harm excluded."""
    return analyze_tone(x, fs, f_lo, f_hi, n_harm).snr_db


def max_spur_db(x, fs, f_lo=20.0, f_hi=20000.0) -> float:
    """Largest single in-band spectral line (not the fundamental) re the fundamental, dB.

    The line power is the sum over a main-lobe-wide sliding window, so a spur that falls
    between bins is not under-reported.
    """
    lobe = _BH7_HALF_LOBE + 1
    f, p = _spectrum(np.asarray(x, float), fs)
    band = (f >= f_lo) & (f <= f_hi)
    band[: lobe + 1] = False
    search = np.where(band)[0]
    k0 = search[np.argmax(p[search])]
    p_fund = p[max(k0 - lobe, 0):k0 + lobe + 1].sum()
    q = np.where(band, p, 0.0)
    q[max(k0 - 2 * lobe, 0):k0 + 2 * lobe + 1] = 0.0
    win = np.convolve(q, np.ones(2 * lobe + 1), mode="same")
    return 10 * np.log10(max(win.max(), 1e-300) / p_fund)


def sine_fit(x: Sequence[float], fs: float, f0: float | None = None, iters: int = 8):
    """Least-squares fit x ~ a*cos(2 pi f t) + b*sin(2 pi f t) + c, with f refined.

    Returns (freq, amplitude, phase_rad, dc, residual). Phase is that of
    amplitude*cos(2 pi f t + phase), t = n/fs.
    """
    x = np.asarray(x, dtype=float)
    n = np.arange(len(x))
    if f0 is None:
        f0 = analyze_tone(x, fs, f_lo=0.0, f_hi=fs / 2).freq
    f = float(f0)
    for _ in range(iters):
        w = 2 * np.pi * f / fs
        c, s = np.cos(w * n), np.sin(w * n)
        a_ = np.column_stack([c, s, np.ones_like(c)])
        (a, b, dc), *_ = np.linalg.lstsq(a_, x, rcond=None)
        # Gauss-Newton step on frequency.
        d = (-a * s + b * c) * n * (2 * np.pi / fs)
        r = x - a_ @ np.array([a, b, dc])
        step = float(np.dot(d, r) / max(np.dot(d, d), 1e-300))
        f += step
        if abs(step) < 1e-9 * fs:
            break
    w = 2 * np.pi * f / fs
    c, s = np.cos(w * n), np.sin(w * n)
    a_ = np.column_stack([c, s, np.ones_like(c)])
    (a, b, dc), *_ = np.linalg.lstsq(a_, x, rcond=None)
    amp = float(np.hypot(a, b))
    phase = float(np.arctan2(-b, a))
    return f, amp, phase, float(dc), x - a_ @ np.array([a, b, dc])


@dataclass
class Fade:
    end: int          # index of the first muted sample (gain 0)
    zeros: int        # exact zeros from there on
    resid: float      # largest difference from the tone times the gain, fade and silence


def fade_check(x: Sequence[float], cyc: float, n: int, min_zeros: int = 32) -> Fade:
    """A tone of `cyc` cycles per sample that is muted: its gain falls in a straight line, by
    1/n per sample, to 0 (rtl/common/soft_mute.vhd). The tone is fitted to the samples before the
    fade and carried on through it. For an unmute pass the samples in reverse. ValueError
    if there are no `min_zeros` zeros in a row, or too little tone before the fade."""
    x = np.asarray(x, dtype=float)
    z = np.concatenate([[0], (x == 0).astype(np.int8), [0]])
    runs = [(int(a), int(b)) for a, b in zip(np.nonzero(np.diff(z) == 1)[0],
                                             np.nonzero(np.diff(z) == -1)[0]) if b - a >= min_zeros]
    if not runs:
        raise ValueError(f"no {min_zeros} zeros in a row")
    z0, z1 = runs[0]
    if z0 < n + 100:
        raise ValueError(f"only {z0} samples before the silence")
    i = np.arange(len(x)) - z0
    basis = np.column_stack([np.cos(2 * np.pi * cyc * i), np.sin(2 * np.pi * cyc * i)])
    best = None
    for end in range(z0, z0 + 4):       # the last faded samples may round to 0 too
        fit = slice(max(0, end - n - 4096), end - n + 1)
        c, *_ = np.linalg.lstsq(basis[fit], x[fit], rcond=None)
        gain = np.clip((end - np.arange(len(x))) / n, 0.0, 1.0)
        part = slice(end - n, z1)
        r = float(np.max(np.abs(x[part] - gain[part] * (basis[part] @ c))))
        if best is None or r < best.resid:
            best = Fade(end, z1 - end, r)
    return best


# --------------------------------------------------------------------------------------
# Filter-response helpers


def freq_response(h: Sequence[float], fs: float = 1.0, nfft: int = 1 << 18, gain: float | None = None):
    """Magnitude response |H(f)| of FIR h on f = 0..fs/2. `gain` divides (default sum(h))."""
    h = np.asarray(h, dtype=float)
    nfft = max(nfft, 1 << int(np.ceil(np.log2(len(h) * 8))))
    H = np.abs(np.fft.rfft(h, nfft))
    g = np.sum(h) if gain is None else gain
    return np.arange(len(H)) * fs / nfft, H / abs(g)


def passband_ripple_db(f, mag, f_pass: float):
    """(max dB, min dB) of mag over 0..f_pass."""
    m = 20 * np.log10(np.maximum(mag[f <= f_pass], 1e-300))
    return float(m.max()), float(m.min())


def stopband_atten_db(f, mag, f_stop: float, f_end: float | None = None):
    """Worst (highest) stopband level in dB over f_stop..f_end (negative number)."""
    sel = f >= f_stop
    if f_end is not None:
        sel &= f <= f_end
    return float(20 * np.log10(max(mag[sel].max(), 1e-300)))


# --------------------------------------------------------------------------------------
# Integer sample text files: one line per stereo sample, "<a> <b>" (decimal, signed).


def write_stereo_txt(path: str | Path, a: Iterable[int], b: Iterable[int] | None = None) -> None:
    a = [int(v) for v in a]
    b = a if b is None else [int(v) for v in b]
    if len(a) != len(b):
        raise ValueError("channel lengths differ")
    with open(path, "w", newline="\n") as fh:
        fh.write("".join(f"{x} {y}\n" for x, y in zip(a, b)))


def read_stereo_txt(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    a, b = [], []
    with open(path) as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            a.append(int(parts[0]))
            b.append(int(parts[1]) if len(parts) > 1 else int(parts[0]))
    return np.array(a, dtype=np.int64), np.array(b, dtype=np.int64)
