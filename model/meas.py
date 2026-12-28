"""From a recording of the measurement sequence to impulse responses (docs/measurement.md;
docs/fir-plan.md section 6, step F3).

The generator (model/testgen_model.py, 'W' 7) plays single exponential sweeps with gaps around
them, by default on A, B, both and A again. A microphone with a clock of its own records them; so
the recording has another rate (by eps, tens of ppm) and an unknown beginning. process():

  1. finds the sequence in the recording (find_start);
  2. measures eps from the two sweeps on the same channel, whose distance is known exactly
     (clock_error), and resamples the recording to the generator's clock (resample);
  3. divides each segment's spectrum by the sweep's, H = Y / X * B. The sweep is known sample for
     sample. B, the `edge` of the band, is 1 from 4/3 of the sweep's lowest frequency to 0.93 of its
     highest and falls smoothly to 0 outside, where the sweep has no energy. (The same as a
     regularized division, Y X* / (|X|^2 + g) with g = |X|^2 (1/B - 1).)
  4. puts the time zero of all segments where the first sound arrives. It is one for all, so the
     impulse responses keep the time between the channels.

Harmonic k of a distorting speaker arrives log2(k) octaves of sweep before the impulse response,
so it is cut out and measured on its own (Measurement.distortion).

All levels are relative to the generator's digital signal: a recording of its own output gives 1.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from functools import cached_property
from pathlib import Path

import numpy as np
from numba import njit, prange
from scipy import fft
from scipy.io import wavfile

from model import fdw
from model import testgen_model as tm

FS = 48000
A, B, BOTH = 1, 2, 3                    # a segment's channels, as in the 'O' command
CH_NAME = {A: "A", B: "B", BOTH: "A+B"}
PRE = 24000                             # samples of an impulse response before its time zero: the ringing
                                        # of the band's lower edge, cut off here, costs 0.004 dB at 20 Hz
WINDOW_S = 0.5                          # the part of an impulse response that counts for levels
HARMONICS = (2, 3)
MAX_PPM = 200.0                         # more is not a crystal: something resampled the recording
SEARCH_PPM = 2000.0                     # what clock_error() can find
SUM_DB = -20.0                          # Measurement.sum_error() of a good recording


class MeasError(ValueError):
    """The recording can't be evaluated."""


class NoArrival(MeasError):
    """No direct sound stands out above 1 kHz: a silent channel, or a subwoofer."""


def _ramp(x):
    """Half a cosine from 0 at x <= 0 to 1 at x >= 1."""
    return 0.5 - 0.5 * np.cos(np.pi * np.clip(x, 0, 1))


# --- the stimulus --------------------------------------------------------------------------------

_SINE = np.array([tm.s_full(i) for i in range(4097)], dtype=np.int64)
_EXP2 = np.array([*tm.EXP2, 1 << 18], dtype=np.int64)


@dataclass(frozen=True)
class Sequence:
    """Settings of the generator for one measurement; the defaults are those of the plan: 15 Hz to
    22 kHz in 8 s, gaps of 2 s, A B both A, 42.0 s in all."""
    lo: int = 41689                     # 'E', Q5.11
    hi: int = 63231
    step: int = 941184                  # 'S'
    gap_units: int = tm.GAP_DEFAULT     # 'P'
    segments: tuple = (A, B, BOTH, A)   # 'O'
    atten: int = 19                     # 'L', dB: the sweep's peak is at -1 - atten dBFS

    def __post_init__(self):
        object.__setattr__(self, "segments", tuple(self.segments))
        g = tm.TestGen(3)               # the generator's own rules
        for c, v in self.commands():
            if not g.command(c, v):
                raise MeasError(f"the generator does not take '{c}' {v}")

    def check(self) -> None:
        """MeasError unless a recording of it can be evaluated."""
        if self.length + self.gap >= 1 << tm.LIMIT_LOG2:
            raise MeasError("the sequence is too long: the generator stops after 5.8 minutes")
        if self.gap < 2 * PRE:
            raise MeasError(f"the gaps must be at least {2 * PRE / FS:g} s")
        if self.octave < 0.25 * FS:     # harmonic 2 would lie in the impulse response's window
            raise MeasError(f"the sweep is too fast: {self.octave / FS:.2f} s per octave, at least 0.25 s")
        if self.band[0] > 1000 or self.band[1] < 10000:
            raise MeasError("the sweep must cover 750 Hz to 11 kHz, where the arrival is measured")

    @classmethod
    def make(cls, f1: float = 15.0, f2: float = 22000.0, seconds: float = 8.0, gap: float = 2.0,
             segments=(A, B, BOTH, A), atten: int = 19) -> "Sequence":
        lo, hi = tm.sweep_q11(f1, FS), tm.sweep_q11(f2, FS)
        return cls(lo, hi, tm.sweep_step(lo, hi, seconds, FS), max(1, round(gap * FS / tm.GAP_UNIT)),
                   tuple(segments), atten)

    def commands(self) -> list[tuple[str, int]]:
        """The generator commands, the last of which starts it. It must be silent before: a running
        sequence refuses them."""
        return [("L", self.atten), ("E", self.lo | self.hi << 16), ("S", self.step), ("K", 3),
                ("P", self.gap_units),
                ("O", tm.seq_options(self.segments, self.atten < tm.SEQ_MIN_ATTEN)),
                ("W", tm.SEQUENCE)]

    @property
    def peak_dbfs(self) -> int:
        return -1 - self.atten

    @property
    def gap(self) -> int:
        return self.gap_units * tm.GAP_UNIT

    @property
    def rise(self) -> int:
        """Samples of a sweep before its fade-out."""
        return -(-((self.hi - self.lo) << 24) // self.step)

    @property
    def sweep_len(self) -> int:
        # the envelope reaches g = min(rise - 1, 2^13) and then falls by 32 a sample to 0
        return self.rise + -(-min(self.rise - 1, tm.FADE_ONE) // tm.FADE_OUT_STEP)

    @property
    def starts(self) -> list[int]:
        """Where each sweep begins, in samples since the 'W' took effect."""
        return [self.gap + k * (self.sweep_len + self.gap) for k in range(len(self.segments))]

    @property
    def length(self) -> int:
        return self.gap + len(self.segments) * (self.sweep_len + self.gap)

    @property
    def f1(self) -> float:
        return 2.0 ** (self.lo / 2048 - 32) * FS

    @property
    def f2(self) -> float:
        return 2.0 ** (self.hi / 2048 - 32) * FS

    @property
    def octave(self) -> float:
        """Samples that the sweep takes for an octave."""
        return 2.0 ** 35 / self.step

    @property
    def band(self) -> tuple[float, float]:
        """Where the measured response is the true one, with no edge on it."""
        return self.f1 * 4 / 3, self.f2 * 0.93

    @cached_property
    def sweep(self) -> np.ndarray:
        """One sweep, the generator's samples bit for bit."""
        n, r = self.sweep_len, self.rise
        k = np.minimum(np.arange(n, dtype=np.int64), r)
        lam = (self.lo << 24) + k * self.step
        i, u = (lam >> 26) & 511, (lam >> 9) & 0x1FFFF
        m = _EXP2[i] + (((_EXP2[i + 1] - _EXP2[i]) * u + (1 << 16)) >> 17)
        p = np.cumsum((m << (lam >> 35)) >> 17) & tm.M32
        j, d = p >> 20, (p >> 3) & 0x1FFFF
        x = _SINE[j] + (((_SINE[j + 1] - _SINE[j]) * d + (1 << 16)) >> 17)
        g = np.minimum(np.arange(n, dtype=np.int64), tm.FADE_ONE)
        top = min(r - 1, tm.FADE_ONE)
        g[r:] = np.maximum(top - tm.FADE_OUT_STEP * np.arange(1, n - r + 1), 0)
        x = (x * g + (1 << 12)) >> 13
        e = tm.LEVEL_E[self.atten]
        return (x * tm.LEVEL_M[self.atten] + (1 << (15 + e))) >> (16 + e)

    def signal(self) -> np.ndarray:
        """The whole sequence: [channel, sample], 24-bit integers."""
        x = np.zeros((2, self.length), dtype=np.int64)
        for s, ch in zip(self.starts, self.segments):
            for c in (0, 1):
                if ch >> c & 1:
                    x[c, s:s + self.sweep_len] = self.sweep
        return x

    @cached_property
    def n_fft(self) -> int:
        return fft.next_fast_len(self.sweep_len + self.gap, real=True)

    def edge(self, f: np.ndarray) -> np.ndarray:
        """B(f): 1 inside `band`, 0 beyond the sweep's ends, in between half a cosine (of the shapes
        tried, the one that rings least within PRE)."""
        a, b = self.band
        return _ramp((f - self.f1) / (a - self.f1)) * _ramp((self.f2 - f) / (self.f2 - b))

    @cached_property
    def inverse(self) -> np.ndarray:
        """B / X on the grid of n_fft, for a full scale of 1."""
        f = np.arange(self.n_fft // 2 + 1) * FS / self.n_fft
        b = self.edge(f)
        x = fft.rfft(self.sweep / 2.0 ** 23, self.n_fft)
        return np.where(b > 1e-9, b, 0) / np.where(b > 1e-9, x, 1)


# --- the recording's clock ------------------------------------------------------------------------

HALF = 64                               # taps on each side of the interpolator
_KAISER = 12.26                         # 120 dB; flat to 22.5 kHz
_WIN = np.kaiser(2 * HALF * 256 + 1, _KAISER)[HALF * 256:]


@njit(cache=True, parallel=True)
def _interpolate(y, t0, rate, n, win):
    out = np.zeros(n)
    half = HALF
    for i in prange(n):
        t = t0 + i * rate
        k0 = int(np.floor(t))
        d = t - k0
        if d < 1e-12:
            if 0 <= k0 < len(y):
                out[i] = y[k0]
            continue
        s = np.sin(np.pi * d) / np.pi
        acc = 0.0
        for j in range(-half + 1, half + 1):
            k = k0 + j
            if 0 <= k < len(y):
                x = d - j                       # (t - k)
                a = abs(x) * 256
                m = int(a)
                w = win[m] + (win[m + 1] - win[m]) * (a - m) if m < len(win) - 1 else 0.0
                acc += y[k] * w * (s if j % 2 == 0 else -s) / x
        out[i] = acc
    return out


def resample(y: np.ndarray, start: float, rate: float, n: int) -> np.ndarray:
    """y at the times start + i * rate, i = 0 .. n - 1, by a windowed sinc; 0 outside y. For rates
    near 1: nothing is filtered."""
    return _interpolate(np.asarray(y, dtype=float), float(start), float(rate), int(n), _WIN)


def delay_between(a: np.ndarray, b: np.ndarray, band: tuple[float, float], max_lag: int,
                  inverted: bool = False) -> tuple[float, bool]:
    """(how many samples later b is than a, from -max_lag to max_lag; whether b is a's inverse): the
    peak of their cross-correlation within `band` (Hz), found between the samples too. An inverted b
    is looked for only if `inverted`."""
    n = fft.next_fast_len(max(len(a), len(b)) + max_lag + 1, real=True)
    c = np.conj(fft.rfft(a, n)) * fft.rfft(b, n)
    f = np.arange(len(c)) * FS / n
    c[(f < band[0]) | (f > band[1])] = 0
    r = fft.irfft(c, n)
    lags = np.arange(-max_lag, max_lag + 1)
    turned = inverted and -r[lags].min() > r[lags].max()
    if turned:
        c, r = -c, -r
    if r[lags].max() <= 0:
        raise MeasError("the two signals have nothing in common")
    t = float(lags[np.argmax(r[lags])])
    w = 2 * np.pi * np.arange(len(c)) / n
    keep = np.nonzero(c)[0]
    c, w = c[keep], w[keep]
    for _ in range(20):                         # Newton on the correlation's slope
        e = c * np.exp(1j * w * t)
        d1, d2 = -np.sum(w * e.imag), -np.sum(w * w * e.real)
        if d2 >= 0:
            break
        s = float(np.clip(-d1 / d2, -0.5, 0.5))
        t += s
        if abs(s) < 1e-9:
            break
    return t, bool(turned)


def find_start(y: np.ndarray, seq: Sequence) -> int:
    """Where the first sweep begins in the recording, within some ms (process() refines it): the
    offset at which all the sequence's sweeps are found best."""
    n = fft.next_fast_len(len(y) + seq.sweep_len, real=True)
    f = np.arange(n // 2 + 1) * FS / n
    x = fft.rfft(seq.sweep / 2.0 ** 23, n)
    lo, hi = max(150.0, seq.band[0]), min(10000.0, seq.band[1])
    x = np.where((f > lo) & (f < hi), x, 0)
    a = np.abs(x)
    c = fft.irfft(fft.rfft(y, n) * np.conj(x) / np.where(a > 0, a, 1), n)[:len(y)]
    # the energy in 10 ms, so that a clock error's smearing does no harm
    w = 480
    s = np.concatenate([np.zeros(w // 2 + 1), np.cumsum(c * c), np.zeros(w // 2)])
    s[len(c) + w // 2 + 1:] = s[len(c) + w // 2]
    e = np.maximum(s[w:len(c) + w] - s[:len(c)], 0)
    if not np.any(e > 0):
        raise MeasError("the recording is silent")
    floor = max(float(np.median(e)), 1e-12 * float(e.max()))
    lvl = np.log1p(e / floor)
    off = [q - seq.starts[0] for q in seq.starts]
    last = len(y) - off[-1] - seq.sweep_len
    if last <= 0:
        raise MeasError(f"the recording ({len(y) / FS:.1f} s) is shorter than the sequence")
    score = sum(lvl[o:o + last] for o in off)
    i = int(np.argmax(score))
    db = [10 * np.log10(e[i + o] / floor + 1e-30) for o in off]
    if max(db) < 15:
        raise MeasError("no sweep found in the recording (too quiet, or not this sequence?)")
    if not w <= i < last - w:
        raise MeasError("the recording does not hold the whole sequence")
    a = max(0, i - w)
    return a + int(np.argmax(np.abs(c[a:i + w])))


def bookends(seq: Sequence) -> tuple[int, int] | None:
    """The two segments on the same channels that are farthest apart; None if there are none."""
    p = [(j - i, i, j) for i, x in enumerate(seq.segments) for j, z in enumerate(seq.segments)
         if i < j and x == z]
    return max(p, key=lambda v: (v[0], -v[1]))[1:] if p else None


def clock_error(y: np.ndarray, seq: Sequence, start: float, eps: float = 0.0) -> float:
    """The recording's rate over the generator's, minus 1, from the distance between the bookends.
    start, eps: what is known so far."""
    pair = bookends(seq)
    if pair is None:
        raise MeasError("no channel plays twice in this sequence, so the recording's clock can't "
                        "be compared with the generator's")
    n = seq.sweep_len + seq.gap // 2
    at = [round(start + (seq.starts[k] - seq.starts[0]) * (1 + eps)) - 2000 for k in pair]
    parts = [resample(y, a, 1.0, n + 4000) for a in at]
    dist = seq.starts[pair[1]] - seq.starts[pair[0]]
    band = max(100.0, seq.band[0]), min(20000.0, seq.band[1])
    lag, _ = delay_between(*parts, band, int(SEARCH_PPM * 1e-6 * dist) + 10)
    return (at[1] - at[0] + lag) / dist - 1


# --- the microphone's calibration ----------------------------------------------------------------

@dataclass(frozen=True)
class MicCal:
    """A calibration file: the microphone's own response, to be taken out."""
    f: np.ndarray
    db: np.ndarray
    name: str = ""
    sha256: str = ""
    serial: str = ""
    sens_db: float | None = None        # "Sens Factor": kept, not used
    text: str = ""                      # the file itself

    @classmethod
    def read(cls, path: str | Path) -> "MicCal":
        return cls.parse(Path(path).read_bytes().decode("utf-8-sig", errors="replace"), Path(path).name)

    @classmethod
    def parse(cls, text: str, name: str) -> "MicCal":
        """miniDSP's format, and REW's: lines of frequency, dB (and phase, ignored), separated by
        spaces, tabs or commas; lines that don't begin with a number are comments."""
        rows = []
        for line in text.splitlines():
            v = re.split(r"[\s,;]+", line.strip())
            try:
                rows.append((float(v[0]), float(v[1])))
            except (ValueError, IndexError):
                if re.match(r"[\d.]", line.strip()):
                    raise MeasError(f"{name}: can't read the line {line.strip()!r}") from None
        f, db = np.array(rows, dtype=float).reshape(-1, 2).T
        if len(f) < 2 or np.any(np.diff(f) <= 0) or f[0] <= 0:
            raise MeasError(f"{name}: not a calibration file (at least two frequencies, rising)")
        if not np.all(np.isfinite(db)) or np.abs(db).max() > 40:
            raise MeasError(f"{name}: a calibration value is not plausible")
        sens = re.search(r"Sens\s*Factor\s*=\s*(-?[\d.]+)\s*dB", text, re.I)
        ser = re.search(r"SERNO:?\s*([\w-]+)", text, re.I)
        return cls(f, db, name, hashlib.sha256(text.encode()).hexdigest(),
                   ser[1] if ser else "", float(sens[1]) if sens else None, text)

    def magnitude(self, f: np.ndarray) -> np.ndarray:
        """The microphone's |C| at f: straight lines in dB over log f; beyond the file its last value."""
        return 10 ** (np.interp(np.log(np.maximum(f, 1e-3)), np.log(self.f), self.db) / 20)

    def spectrum(self, n_fft: int) -> np.ndarray:
        """C on an rfft grid. Its phase is not in the file; a microphone's is close to the minimum."""
        return fdw.min_phase(self.magnitude(np.arange(n_fft // 2 + 1) * FS / n_fft))


# --- evaluation ----------------------------------------------------------------------------------------

def third_octaves(lo: float, hi: float) -> np.ndarray:
    """Centres of the 1/3-octave bands from lo to hi: 1000 * 10^(n / 10) Hz."""
    n = np.arange(np.ceil(10 * np.log10(lo / 1000) - 0.25), np.floor(10 * np.log10(hi / 1000) + 0.25) + 1)
    return 1000 * 10 ** (n / 10)


def _taper(n: int, rise: int, fall: int) -> np.ndarray:
    w = np.ones(n)
    w[:rise] = 0.5 - 0.5 * np.cos(np.pi * (np.arange(rise) + 0.5) / max(rise, 1))
    w[n - fall:] = 0.5 + 0.5 * np.cos(np.pi * (np.arange(fall) + 0.5) / max(fall, 1))
    return w


def _band_mean(p: np.ndarray, df: float, lo: float, hi: float) -> float:
    """Mean of a power spectrum over a band; the bins at its ends count in part."""
    c = np.concatenate([[0], np.cumsum(p)])
    at = lambda x: np.interp(x / df + 0.5, np.arange(len(c)), c)        # noqa: E731
    return float((at(hi) - at(lo)) / ((hi - lo) / df))


@dataclass
class Segment:
    ch: int                             # A, B, BOTH
    ir: np.ndarray                      # time zero at PRE
    harmonics: dict                     # k -> (its impulse response, windowed; the window's energy)
    spectrum: np.ndarray                # the whole deconvolution on the grid of an rfft of seq.n_fft
                                        # points, relative to time zero: times the band's edge, with
                                        # all harmonics and noise, but with nothing cut off


@dataclass
class Gate:
    name: str
    ok: bool
    text: str

    def __post_init__(self):
        self.ok = bool(self.ok)


@dataclass
class Measurement:
    seq: Sequence
    eps: float                          # the recording's clock over the generator's, minus 1
    start: float                        # where in the recording the generator's first sweep + time zero is
    segs: list
    peak: float                         # of the recording, full scale 1
    cal: MicCal | None = None
    meta: dict = field(default_factory=dict)

    def segment(self, ch: int) -> Segment:
        """The first one on these channels."""
        for s in self.segs:
            if s.ch == ch:
                return s
        raise MeasError(f"nothing was measured on {CH_NAME[ch]}")

    def ir(self, ch: int) -> np.ndarray:
        return self.segment(ch).ir

    # --- levels ---
    @property
    def _win(self) -> int:
        """Samples after time zero that count, and as many at the end count as noise."""
        return min(int(WINDOW_S * FS), (self.seq.gap - PRE) // 3)

    @staticmethod
    def _power(x: np.ndarray, n: int = 1 << 17) -> tuple[np.ndarray, float]:
        n = max(n, fft.next_fast_len(len(x), real=True))
        return np.abs(fft.rfft(x, n)) ** 2, FS / n

    def windowed(self, s: Segment) -> np.ndarray:
        """The impulse response up to WINDOW_S after time zero, and as much before it as harmonic 2
        leaves free (0.38 s with the default sweep: the band's lower edge rings that long)."""
        a = PRE - self._before
        return s.ir[a:PRE + self._win] * self._window()

    @property
    def _before(self) -> int:
        return min(PRE, int(0.5 * self.seq.octave))

    def _window(self) -> np.ndarray:
        return _taper(self._before + self._win, self._before // 2, self._win // 4)

    def _noise(self, s: Segment) -> tuple[np.ndarray, float]:
        """Spectrum of the impulse response's last part, as energy per sample of window."""
        w = _taper(self._win, self._win // 4, self._win // 4)
        p, df = self._power(s.ir[-self._win:] * w)
        return p / np.sum(w * w), df

    def _bands(self, lo: float, hi: float) -> np.ndarray:
        a, b = self.seq.band
        f = third_octaves(lo, hi)
        return f[(f * 2 ** (-1 / 6) >= a) & (f * 2 ** (1 / 6) <= b)]

    def snr(self, s: Segment, lo: float = 25.0, hi: float = 16000.0) -> tuple[np.ndarray, np.ndarray]:
        """(centres, dB) per 1/3 octave: the impulse response within its window over the noise in
        as long a window. Reverberation that lasts to the array's end counts as noise."""
        f, x = self._bands(lo, hi), self.windowed(s)
        p, df = self._power(x)
        q, dq = self._noise(s)
        r = 2 ** (1 / 6)
        n = float(np.sum(self._window() ** 2))
        return f, np.array([10 * np.log10(max(_band_mean(p, df, c / r, c * r), 1e-300)
                                          / max(n * _band_mean(q, dq, c / r, c * r), 1e-300)) for c in f])

    def distortion(self, s: Segment, k: int, lo: float = 25.0,
                   hi: float = 16000.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(centres, share, floor) per 1/3 octave of the frequency played: harmonic k's amplitude
        over the fundamental's, with the noise's power taken out, and the share that the noise alone
        would give. NaN where the harmonic lies outside the band."""
        f = self._bands(lo, hi)
        h, n = s.harmonics[k]
        p, df = self._power(self.windowed(s))
        q, dq = self._power(h)
        z, dz = self._noise(s)
        r = 2 ** (1 / 6)
        out, floor = [], []
        for c in f:
            if k * c * r > self.seq.band[1]:
                out.append(np.nan)
                floor.append(np.nan)
                continue
            fund = max(_band_mean(p, df, c / r, c * r), 1e-300)
            noise = n * _band_mean(z, dz, k * c / r, k * c * r)
            out.append(np.sqrt(max(_band_mean(q, dq, k * c / r, k * c * r) - noise, 0) / fund))
            floor.append(np.sqrt(noise / fund))
        return f, np.array(out), np.array(floor)

    # --- time ---
    def arrival(self, ch: int) -> float:
        """When the direct sound arrives, in samples after time zero."""
        return arrival(self.ir(ch)) - PRE

    def between(self) -> tuple[float, bool]:
        """(how many samples later B's direct sound arrives than A's, whether it is inverted against
        it). NoArrival if one of them has none."""
        a, b = (self.ir(c) for c in (A, B))
        ta, tb = arrival(a), arrival(b)
        ia, ib = round(ta), round(tb)
        n = 192                         # +-2 ms: 500 Hz and above, before most reflections
        w = _taper(2 * n, n, n)
        cut = [resample(x, i - n, 1.0, 2 * n) * w for x, i in ((a, ia), (b, ib))]
        d, inverted = delay_between(*cut, (1000.0, min(16000.0, self.seq.band[1])), 40, inverted=True)
        return ib - ia + d, inverted

    def sum_error(self) -> float | None:
        """How far the sweep on both channels is from A's and B's added up, in dB re their energies,
        200 Hz to 4 kHz; None if one of the three was not played. Samples that the recorder lost make
        the clock error wrong, and with it the time between the channels: then the sum does not fit."""
        if not {A, B, BOTH} <= set(self.seq.segments):
            return None
        a, b, both = (self.windowed(self.segment(c)) for c in (A, B, BOTH))
        e = [_band_mean(*self._power(x), 200.0, 4000.0) for x in (both - a - b, a, b)]
        return float(10 * np.log10(max(e[0] / max(e[1] + e[2], 1e-300), 1e-20)))

    # --- is it good enough? ---
    def gates(self) -> list[Gate]:
        """The checks of fir-plan.md section 6.4 on one run, and that no samples are missing."""
        out = []
        if self.seq.band[0] > 28 or self.seq.band[1] < 11230:
            out.append(Gate("range", False, "the sweep does not cover 30 Hz to 10 kHz: noise and distortion are "
                            f"checked only within {self.seq.band[0]:.0f} Hz to {self.seq.band[1]:.0f} Hz"))
        ppm = self.eps * 1e6
        out.append(Gate("clock", abs(ppm) < MAX_PPM, f"the recording's clock runs {ppm:+.3f} ppm against "
                        f"the box's (limit {MAX_PPM:g})"))
        pk = 20 * np.log10(max(self.peak, 1e-12))
        out.append(Gate("level", pk <= -6, f"peak of the recording {pk:.1f} dBFS (at most -6)"))
        for i, s in enumerate(self.segs):
            name = CH_NAME[s.ch] + (f" (sweep {i + 1})" if self.seq.segments.count(s.ch) > 1 else "")
            f, db = self.snr(s, 30, 10000)
            j = int(np.argmin(db))
            out.append(Gate("noise", db[j] >= 35, f"{name}: signal to noise at least {db[j]:.1f} dB, at "
                            f"{f[j]:.0f} Hz (35 dB)"))
            h2, h3 = self.distortion(s, 2), self.distortion(s, 3)
            f = h2[0]
            low = (f >= 29) & (f <= 105)
            v = np.sqrt(np.nan_to_num(h2[1]) ** 2 + np.nan_to_num(h3[1]) ** 2)
            for what, sel, x, fl, limit in (
                    ("H2+H3", low, v, np.hypot(np.nan_to_num(h2[2]), np.nan_to_num(h3[2])), 0.05),
                    ("H2", (f > 105) & (f <= 10500) & ~np.isnan(h2[1]), h2[1], h2[2], 0.01)):
                if not sel.any():
                    continue
                j = np.nonzero(sel)[0][np.argmax(x[sel])]
                out.append(Gate("distortion", x[j] < limit, f"{name}: {what} at most {x[j] * 100:.2g} %, at "
                                f"{f[j]:.0f} Hz ({limit * 100:g} %; noise alone {fl[j] * 100:.2g} %)"))
        if (d := self.sum_error()) is not None:
            out.append(Gate("sum", d < SUM_DB, f"A+B is A and B added up, within {d:.1f} dB ({SUM_DB:g} dB; more: "
                            "samples are missing in the recording, or something moved)"))
        pair = bookends(self.seq)
        if pair:
            d, at = deviation(*(self.windowed(self.segs[k]) for k in pair), self.seq.band)
            out.append(Gate("repeat", d < 0.2, f"{CH_NAME[self.segs[pair[0]].ch]}: sweeps {pair[0] + 1} and "
                            f"{pair[1] + 1} differ by at most {d:.3f} dB, at {at:.0f} Hz (0.2 dB)"))
        return out

    def compare(self, other: "Measurement") -> list[Gate]:
        """The same position measured again (limit 0.3 dB): did the room or the gear change?"""
        out = []
        for ch in (A, B, BOTH):
            if ch in self.seq.segments and ch in other.seq.segments:
                band = max(self.seq.band[0], other.seq.band[0]), min(self.seq.band[1], other.seq.band[1])
                d, at = deviation(other.windowed(other.segment(ch)), self.windowed(self.segment(ch)), band)
                out.append(Gate("again", d < 0.3, f"{CH_NAME[ch]}: differs from the other measurement by at "
                                f"most {d:.3f} dB, at {at:.0f} Hz (0.3 dB)"))
        return out or [Gate("again", False, "the other measurement has no channel in common with this one: "
                            "nothing was compared")]


def deviation(a: np.ndarray, b: np.ndarray, band: tuple[float, float], lo: float = 100.0,
              hi: float = 5000.0, frac: float = 6) -> tuple[float, float]:
    """The largest difference in dB between two impulse responses' magnitudes, 1/6 octave smoothed,
    from 100 Hz to 5 kHz, and where."""
    f = fdw.log_grid(max(lo, band[0]), min(hi, band[1]), 24)
    d = np.abs(20 * np.log10(fdw.smooth_power(b, f, frac) / fdw.smooth_power(a, f, frac)))
    j = int(np.argmax(d))
    return float(d[j]), float(f[j])


def arrival(ir: np.ndarray, share: float = 0.5) -> float:
    """Index of the direct sound, between samples too: the first peak of the envelope above 1 kHz
    that reaches `share` of its highest one (a reflection can be louder than the direct sound).
    NoArrival if none stands out. The array's ends, an eighth on each side, don't count."""
    ir = ir * _taper(len(ir), len(ir) // 8, len(ir) // 8)
    n = fft.next_fast_len(len(ir), real=True)
    f = np.arange(n // 2 + 1) * FS / n
    h = np.zeros(n, dtype=complex)
    h[:n // 2 + 1] = fft.rfft(ir, n) * _ramp((f - 700) / 600) * _ramp((18000 - f) / 6000) * 2
    e = np.abs(fft.ifft(h))[:len(ir)]
    top = e.max()
    if not top > 10 * np.median(e):
        raise NoArrival("no direct sound stands out above 1 kHz")
    i = np.nonzero((e[1:-1] >= share * top) & (e[1:-1] >= e[:-2]) & (e[1:-1] >= e[2:]))[0]
    if not len(i):
        raise NoArrival("no peak in the impulse response")
    i = int(i[0]) + 1
    # around it on a 32 times finer grid (the envelope is band-limited), then a parabola
    a, b = max(0, i - 128), min(len(ir), i + 128)
    y = np.abs(fft.ifft(h))[a:b] ** 2
    m = len(y)
    c = fft.fft(y * _taper(m, m // 4, m // 4))
    z = np.zeros(32 * m, dtype=complex)
    z[:m // 2], z[-(m // 2):] = c[:m // 2], c[-(m // 2):]
    z = fft.ifft(z).real
    j0 = 32 * (i - a)
    j = j0 - 32 + int(np.argmax(z[j0 - 32:j0 + 33]))
    d = z[j - 1] - 2 * z[j] + z[j + 1]
    return a + (j + (0.5 * (z[j - 1] - z[j + 1]) / d if d < 0 else 0.0)) / 32


def process(y: np.ndarray, seq: Sequence, cal: MicCal | None = None, eps: float | None = None,
            meta: dict | None = None) -> Measurement:
    """The measurement in a recording y (one channel, full scale 1, 48 kHz by its own clock).
    eps: the clock error, if it is known; by default it is measured."""
    y = np.asarray(y, dtype=float)
    if y.ndim != 1 or not np.all(np.isfinite(y)):
        raise MeasError("the recording must be one channel of finite samples")
    seq.check()
    start = float(find_start(y, seq))
    if eps is None:
        eps = clock_error(y, seq, start)
        eps = clock_error(y, seq, start, eps)
        if abs(eps) * 1e6 > SEARCH_PPM:
            raise MeasError(f"the recording's clock is {eps * 1e6:.0f} ppm off")
        # the same on the resampled recording, whose bookends fall on the same sampling phase
        z = _to_generator(y, seq, start, eps)
        eps = (1 + eps) * (1 + clock_error(z, seq, seq.starts[0])) - 1
    z = _to_generator(y, seq, start, eps)
    full = []
    mic = cal.spectrum(seq.n_fft) if cal else 1.0
    for s in seq.starts:
        part = z[s - PRE:s - PRE + seq.sweep_len + seq.gap]
        full.append(np.roll(fft.irfft(fft.rfft(part, seq.n_fft) * seq.inverse / mic, seq.n_fft), -PRE))
    # one time zero for all: the first arrival, on a whole sample
    look = np.arange(-4000, 4000)
    first = []
    for h in full:
        try:
            first.append(arrival(h[look]) + look[0])
        except NoArrival:                       # silent, or a subwoofer: the other channels decide
            pass
    if not first:
        raise NoArrival("no direct sound stands out above 1 kHz on any channel")
    shift = int(round(min(first)))
    segs = []
    for ch, h in zip(seq.segments, full):
        h = np.roll(h, PRE - shift)             # time zero at PRE; harmonics before it, round the end
        segs.append(Segment(ch, h[:seq.gap].copy(), _harmonics(h, seq), fft.rfft(np.roll(h, -PRE))))
    return Measurement(seq, eps, start + shift * (1 + eps), segs, float(np.abs(y).max()), cal, meta or {})


def _to_generator(y: np.ndarray, seq: Sequence, start: float, eps: float) -> np.ndarray:
    """The recording on the generator's clock; sample 0 is the sequence's first."""
    return resample(y, start - seq.starts[0] * (1 + eps), 1 + eps, seq.length)


def _harmonics(h: np.ndarray, seq: Sequence) -> dict:
    out = {}
    for k in HARMONICS:
        at = np.log2(k) * seq.octave            # before time zero
        after = int(min(0.3 * FS, 0.7 * seq.octave * np.log2(k / (k - 1))))
        before = int(min(0.02 * FS, 0.2 * seq.octave * np.log2((k + 1) / k)))
        i = PRE - int(round(at)) - before + np.arange(before + after)
        w = _taper(before + after, before // 2, after // 4)
        out[k] = h[i % len(h)] * w, float(np.sum(w * w))
    return out


# --- files ----------------------------------------------------------------------------------------------

def save(path: Path, x: np.ndarray, seq: Sequence, mix: list[float], cal: MicCal | None,
         meta: dict) -> Path:
    """Archive a raw recording, [samples, channels] of 32-bit integers, as path.wav, and all that
    is known about it as path.json (returned). mix: the factor of each channel in the signal to
    evaluate."""
    wav, js = Path(f"{path}.wav"), Path(f"{path}.json")
    if wav.exists() or js.exists():
        raise FileExistsError(f"{wav} is there already")
    wav.parent.mkdir(parents=True, exist_ok=True)
    wavfile.write(wav, FS, np.asarray(x, dtype=np.int32))
    d = {"format": 1, "sequence": asdict(seq), "mix": mix, "sha256": _sha(wav),
         "cal": {"name": cal.name, "sha256": cal.sha256, "serial": cal.serial, "text": cal.text} if cal else None}
    js.write_text(json.dumps(d | meta, indent=1, ensure_ascii=False) + "\n", "utf-8", newline="\n")
    return js


def add_result(js: Path, m: Measurement) -> None:
    """Note what process() found in the recording's .json."""
    d = json.loads(js.read_text("utf-8"))
    d["result"] = {"eps_ppm": m.eps * 1e6, "start": m.start, "peak": m.peak,
                   "gates": [asdict(g) for g in m.gates()]}
    js.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n", "utf-8", newline="\n")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load(path: str | Path, cal: MicCal | None = None, own_cal: bool = True) -> Measurement:
    """Evaluate an archived recording (its .wav or .json) again. cal: instead of the calibration it
    was made with; own_cal False: without that one."""
    wav, js = (Path(path).with_suffix(e) for e in (".wav", ".json"))
    try:
        d = json.loads(js.read_text("utf-8"))
        if d["format"] != 1:
            raise MeasError(f"{js.name}: format {d['format']} is not known here")
        seq, mix = Sequence(**d["sequence"]), np.array(d["mix"], dtype=float)
        if cal is None and own_cal and d["cal"]:
            cal = MicCal.parse(d["cal"]["text"], d["cal"]["name"])
        if _sha(wav) != d["sha256"]:
            raise MeasError(f"{wav.name} is not the recording that {js.name} describes")
    except (KeyError, TypeError, json.JSONDecodeError) as e:
        raise MeasError(f"{js.name}: not a measurement ({type(e).__name__}: {e})") from None
    fs, x = wavfile.read(wav)
    if fs != FS or x.dtype != np.int32:
        raise MeasError(f"{wav.name}: not a 48 kHz recording of 32-bit samples")
    x = x.reshape(len(x), -1)
    m = process(x @ mix / 2.0 ** 31, seq, cal, meta=d)
    m.peak = float(np.abs(x[:, mix != 0].astype(float)).max()) / 2.0 ** 31      # what can clip is a channel
    return m
