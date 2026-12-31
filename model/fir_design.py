"""From measured impulse responses to a correction: IIR cuts for the room modes and FIR filters for
the rest (docs/filter-design.md; the reasons in docs/fir-plan.md section 3).

    ps = [Position.of(meas.load(p)) for p in files]     # the main seat first
    d = design(ps)
    d.variants["A"].taps                                # [8192, 2], float

What it does, on a grid of 1/48 octave:
1. averages the positions' power: the whole response, and above 1 kHz the direct sound (a window of
   6 periods);
2. target: flat up to f_s, above it the whole response's own slope (a straight line), the same for
   both speakers. Above 1 kHz only the speaker is corrected: what counts there is how far the direct sound
   is from a straight line of its own (its slope is another one, for the room adds nothing to it);
3. cuts the room's peaks below f_s with up to ten peaking filters per channel (never boosts);
4. what remains goes into the FIR: broad, limited boosts, nothing below the speakers' range nor above
   12 to 16 kHz, no position made worse by more than 1 dB anywhere, and above 1 kHz only
   what the positions agree on;
5. time: the FIR brings the nearer speaker's sound to the same moment as the other's.

The variants have the same magnitude and differ in the phase: "min" minimum phase; "B" also takes
out the crossover's phase turn; "A" also that of the speaker's low end from 100 Hz up (only if the
frequency of its port is given: the room's own bass hides it); "align"
corrects level and time only, for comparisons by ear.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import optimize

from model import biquad as bq
from model import eq_iir as iir
from model import fdw
from model import fir_coef as fc
from model.eq_fir import N_TAPS

FS = 48000
N_FFT = 1 << 17
GRID = fdw.log_grid(10.0, 23900.0, 48)
FF = np.arange(N_FFT // 2 + 1) * FS / N_FFT

DELAY = 1024                # samples: where the later speaker's sound sits
F_TOP = (12000.0, 16000.0)  # above this the FIR does nothing: full, none
MAX_CUTS = 10               # of the 32 biquads per channel; two more for the high-pass
MAX_BOOST, MAX_NARROW, MAX_CUT = 6.0, 3.0, -15.0
SAFE_PORT = 50.0            # Hz: below its port a woofer has no load; so low if the port is not known
FEW = 3                     # fewer positions can't tell the speaker from a reflection
MAX_HIGH = 3.0              # above 1 kHz, up or down
BW4_Q = (0.5411961, 1.3065630)
F_LIN = (70.0, 100.0)       # variant A: linear phase from here up: none, full


class DesignError(ValueError):
    """Nothing sensible can be designed from this."""


@dataclass
class Position:
    """The two speakers' impulse responses at one microphone position, on one time axis."""
    ir: list                    # of A and B
    at: list                    # samples: when each one's direct sound arrives
    name: str = ""
    weight: float = 1.0

    @classmethod
    def of(cls, m, name: str = "", weight: float = 1.0) -> "Position":
        """From a model.meas.Measurement."""
        from model import meas  # noqa: PLC0415
        irs = [m.ir(c) for c in (meas.A, meas.B)]
        return cls(irs, [meas.arrival(x) for x in irs], name, weight)


def inverted(p: Position) -> bool:
    """One speaker's direct sound is the other's upside down (1 ms around the arrival, above 300 Hz)."""
    n, x = 96, []
    for h, at in zip(p.ir, p.at):
        a = int(round(at))
        y = np.array(h[max(0, a - n):a + n], dtype=float)
        if len(y) < 2 * n:
            return False
        x.append(np.fft.rfft(y * np.hanning(2 * n), 4 * n))
    x = [v * (np.arange(len(v)) * FS / (4 * n) >= 300) for v in x]
    r = np.fft.irfft(x[0] * np.conj(x[1]))
    r = np.r_[r[-24:], r[:25]]                      # up to half a millisecond apart
    return bool(-r.min() > 1.2 * r.max())


# --- averages ----------------------------------------------------------------------------------------

def log_smooth(p: np.ndarray, frac: float) -> np.ndarray:
    """The mean over 1/frac octave of values on GRID."""
    n = max(1, int(round(48 / frac / 2)))
    k = np.ones(2 * n + 1)
    k[0] = k[-1] = 0.5
    return np.convolve(np.pad(p, n, mode="edge"), k / k.sum(), mode="valid")


def db(p: np.ndarray) -> np.ndarray:
    return 10 * np.log10(np.maximum(p, 1e-30))


def ramp(f: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """0 up to lo, 1 from hi on, half a cosine in log f between."""
    x = np.clip(np.log(f / lo) / np.log(hi / lo), 0, 1)
    return 0.5 - 0.5 * np.cos(np.pi * x)


def _windowed(ir: np.ndarray, at: float) -> tuple[np.ndarray, float]:
    """From 50 ms before the direct sound to 0.45 s after it."""
    a = max(0, int(at) - 2400)
    x = np.array(ir[a:int(at) + 21600], dtype=float)
    k = min(4800, len(x) // 4)
    x[-k:] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(1, k + 1) / k)
    x[:600] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(600) / 600)
    return x, at - a


class Average:
    """What the design needs of a set of positions, per channel, as power on GRID."""

    def __init__(self, ps: list[Position]):
        if not ps:
            raise DesignError("no positions")
        w = np.array([p.weight for p in ps], dtype=float)
        self.w = w / w.sum()
        self.fine, self.direct, self.spread = [], [], []
        self.each, self.near = [], []               # per channel: [positions, GRID]
        for c in (0, 1):
            cut = [_windowed(p.ir[c], p.at[c]) for p in ps]
            fine = np.array([fdw.smooth_power(x, GRID, 24, n_fft=N_FFT) ** 2 for x, _ in cut])
            near = np.array([_direct(x, at) for x, at in cut])
            self.each.append(fine)
            self.near.append(near)
            self.fine.append(self.w @ fine)
            self.direct.append(self.w @ near)
            self.spread.append(self._spread(near, 1000, 10000))

    def _spread(self, p: np.ndarray, lo: float, hi: float) -> np.ndarray:
        """Standard deviation between the positions, in dB, 1/3 octave. A position's distance is no
        disagreement: each one's mean level between lo and hi is taken out."""
        d = np.array([db(log_smooth(x, 3)) for x in p])
        d = d - d[:, (GRID >= lo) & (GRID <= hi)].mean(axis=1, keepdims=True)
        return np.sqrt(self.w @ (d - self.w @ d) ** 2)


def broad(p: np.ndarray, f_s: float) -> np.ndarray:
    """A power response in dB as fine as the FIR can be: 1/2 octave at 20 Hz, 1/10 at 100 Hz, 1/3 above
    f_s."""
    out =  db(log_smooth(p, 2))
    for frac in (3, 4, 6, 8, 10):
        k = GRID >= 10.0 * frac
        out[k] = db(log_smooth(p, frac))[k]
    x = ramp(GRID, f_s, 1.5 * f_s)
    return (1 - x) * out + x * db(log_smooth(p, 3))


def _direct(x: np.ndarray, at: float) -> np.ndarray:
    """Power of the direct sound on GRID: 6 periods, from 500 Hz up (below: that at 500 Hz)."""
    k = GRID >= 500
    h = np.abs(fdw.fdw(x, at, GRID[k], 6.0, 1.0)) ** 2
    out = np.full(len(GRID), h[0])
    out[k] = h
    return out


# --- target -------------------------------------------------------------------------------------------

UPPER = (GRID >= 1000) & (GRID <= 10000)


@dataclass
class Target:
    line: tuple                 # the direct sound's own: dB at 1 kHz, dB per octave
    level: float                # dB, up to f_s
    slope: float                # dB per octave above it
    f_s: float
    f_ext: float                # the lower end of the speakers' range
    gain: tuple                 # dB per channel: the louder one is turned down

    @property
    def db(self) -> np.ndarray:
        return self.level + self.slope * np.maximum(0, np.log2(GRID / self.f_s))

    def over(self, whole: np.ndarray, direct: np.ndarray, c: int, extra=0.0) -> np.ndarray:
        """How far channel c's response is above the target, in dB: the whole one's below 1 kHz, the
        direct sound's above it. Both as power on GRID; extra: a gain in dB on top."""
        g = 10 ** (np.asarray(extra) / 10)
        low = broad(whole * g, self.f_s) + self.gain[c] - self.db
        high = db(log_smooth(direct * g, 3)) + self.gain[c] - self.line[0] - self.line[1] * np.log2(GRID / 1000)
        x = ramp(GRID, 700.0, 1400.0)
        return (1 - x) * low + x * high


def find_target(av: Average, f_s: float) -> Target:
    s = [broad(p, f_s) for p in av.fine]
    mid = (GRID >= 300) & (GRID <= 3000)
    lv = [float(np.mean(x[mid])) for x in s]
    gain = tuple(min(lv) - v for v in lv)
    m = np.mean([x + g for x, g in zip(s, gain)], axis=0)
    k = (GRID >= f_s) & (GRID <= 10000)
    slope, level = np.polyfit(np.log2(GRID[k] / f_s), m[k], 1)
    if slope > 0 or slope < -2:                     # no real room does that
        slope = float(np.clip(slope, -2, 0))
        level = float(np.mean(m[k] - slope * np.log2(GRID[k] / f_s)))
    t = level + slope * np.maximum(0, np.log2(GRID / f_s))
    ext = []
    for x, g in zip(s, gain):
        y = db(log_smooth(10 ** ((x + g) / 10), 1.5)) - t
        most = float(y[(GRID >= 30) & (GRID <= f_s)].max())
        if most < -15:
            raise DesignError(f"no bass: below {f_s:.0f} Hz the response stays {-most:.0f} dB under the target (a speaker "
                              "missing? If the bass is only weak in this room, try another --room-below)")
        usual = float(np.median(y[(GRID >= 50) & (GRID <= 0.6 * f_s)])) if f_s > 90 else most
        ext.append(GRID[np.nonzero(y >= min(0.0, most, usual) - 3)[0][0]])  # a bass that is weak as a whole counts, too
    q = np.mean([db(log_smooth(p, 3)) + g for p, g in zip(av.direct, gain)], axis=0)
    b, a = np.polyfit(np.log2(GRID[UPPER] / 1000), q[UPPER], 1)
    return Target((float(a), float(b)), float(level), float(slope), f_s, float(max(ext)), gain)


# --- the room's peaks -----------------------------------------------------------------------------------

def _peak_db(p: np.ndarray, f: np.ndarray) -> np.ndarray:
    """A peaking filter's level in dB (the analog one: equal below 1 kHz). p: ln f0, ln Q, dB."""
    x = 1j * f / np.exp(p[0])
    a, q = 10 ** (p[2] / 40), np.exp(p[1])
    return 20 * np.log10(np.abs((x * x + x * a / q + 1) / (x * x + x / (a * q) + 1)))


def modal_cuts(over: np.ndarray, lo: float, hi: float, n: int = MAX_CUTS, least: float = 3.0) -> list[tuple]:
    """Peaking cuts (f, Q, dB) that take the peaks of `over` (dB above the target, on GRID) down to
    it between lo and hi, without digging holes. A peak under `least` dB stays."""
    k = (GRID >= lo / 1.2) & (GRID <= hi * 1.2)
    f, r0 = GRID[k], over[k]
    inside = (f >= lo) & (f <= hi)
    ps: list[np.ndarray] = []

    def left(x):
        return r0 + sum((_peak_db(p, f) for p in np.reshape(x, (-1, 3))), np.zeros(len(f)))

    def cost(x):
        r = left(x)
        deeper = np.maximum(0, -r) - np.maximum(0, -r0)
        return np.concatenate([np.maximum(r, 0) * np.where(inside, 1.0, 0.3), np.maximum(deeper, 0)])

    def bounds(x):
        x = np.reshape(x, (-1, 3))
        a = np.column_stack([np.maximum(x[:, 0] - 0.12, np.log(20.0)), np.full(len(x), np.log(1.4)), np.full(len(x), MAX_CUT)])
        b = np.column_stack([np.minimum(x[:, 0] + 0.12, np.log(1.1 * hi)), np.full(len(x), np.log(20.0)), np.zeros(len(x))])
        return a.ravel(), b.ravel()

    best = np.sum(cost([]) ** 2)
    while len(ps) < n:
        r = np.where(inside, left(np.ravel(ps)), -99.0)
        i = int(np.argmax(r))
        if r[i] < least:
            break
        half = np.nonzero(r < r[i] / 2)[0]          # its width at half its height, for a first Q
        a = f[max([0, *half[half < i]])]
        b = f[min([len(f) - 1, *half[half > i]])]
        new = [np.log(max(f[i], 20.5)), np.log(np.clip(f[i] / max(b - a, 0.5), 1.5, 19)), max(-r[i], -14.5)]
        x0 = np.ravel([*ps, new])
        lo_b, hi_b = bounds(x0)
        s = optimize.least_squares(cost, np.clip(x0, lo_b + 1e-9, hi_b - 1e-9), bounds=(lo_b, hi_b), x_scale="jac",
                                   max_nfev=60)
        if 2 * s.cost > 0.97 * best:                # it does not help
            break
        best, ps = 2 * s.cost, list(np.reshape(s.x, (-1, 3)))
    return sorted((round(float(np.exp(p[0])), 2), round(float(np.exp(p[1])), 3), round(float(p[2]), 2))
                  for p in ps if p[2] < -0.5)


def bands_db(bands: list[dict], f: np.ndarray = GRID) -> np.ndarray:
    return 20 * np.log10(np.abs(bands_response(bands, f)))


def bands_response(bands: list[dict], f: np.ndarray) -> np.ndarray:
    """The response of API bands, as the FPGA has them (quantized)."""
    w = [iir.stage_words(bq.design(b["type"], b["f"], b["q"], b.get("gain_db", 0.0))) for b in bands]
    return np.prod(fc.stage_responses(w, f), axis=0) if w else np.ones(len(f), dtype=complex)


# --- the FIR's magnitude ----------------------------------------------------------------------------------

WORSE = 0.7                 # dB: the most that a position may lose anywhere (the check allows 1)


def correction(over: np.ndarray, each: list, spread: np.ndarray, f_lo: float, boost: float = MAX_BOOST) -> np.ndarray:
    """The FIR's level in dB on GRID that takes `over` (dB above the target) to 0, within all
    limits. each: the same of every position. spread: between the positions' direct sounds, in dB.
    f_lo: below it 0 dB. boost: the most it may add, dB."""
    hi = ramp(GRID, 700.0, 1400.0)
    up, down = (1 - hi) * boost + hi * min(MAX_HIGH, boost), (1 - hi) * MAX_CUT - hi * MAX_HIGH
    w = ramp(GRID, f_lo, f_lo * 2 ** (1 / 3)) * (1 - ramp(GRID, *F_TOP))
    w = w * (1 - hi * np.clip((spread - 1.0) / 1.5, 0, 1))
    # |x + g| <= |x| + WORSE for each position's x
    up = np.minimum(up, WORSE + 2 * np.min([np.maximum(-x, 0) for x in each], axis=0))
    down = np.maximum(down, -WORSE - 2 * np.min([np.maximum(x, 0) for x in each], axis=0))
    g = np.clip(-over, down, up) * w
    for _ in range(3):
        g = np.minimum(g, log_smooth(g, 1) + MAX_NARROW)    # no filling of narrow dips
    for _ in range(4):                                      # smooth, but within the positions' limits
        g = np.clip(log_smooth(g, 8), np.minimum(down, 0), np.maximum(up, 0))
    return np.where(GRID < f_lo, 0.0, g) * np.where(GRID < f_lo * 1.1, ramp(GRID, f_lo, f_lo * 1.1), 1.0)


# --- phase -------------------------------------------------------------------------------------------------

def high_pass_phase(f: np.ndarray, fc_: float) -> np.ndarray:
    """The phase lead of a 4th-order Butterworth high-pass, 0 at high frequencies."""
    x = fc_ / np.maximum(f, 1e-3)
    return sum(np.arctan2(x / q, 1 - x * x) for q in BW4_Q)


def crossover_phase(f: np.ndarray, fx: float) -> np.ndarray:
    """The phase of a 4th-order Linkwitz-Riley crossover's sum: 0 at low, -2 pi at high frequencies."""
    x = np.asarray(f, dtype=float) / fx
    return -2 * np.arctan2(x * np.sqrt(2), 1 - x * x)


@dataclass
class Crossover:
    hz: float
    error_ms: float             # rms between the speakers' group delay and the model's
    spread_ms: float            # between the positions
    ok: bool


def excess_delay(p: Position, c: int, f: np.ndarray, cycles: float = 4.0) -> np.ndarray:
    """Group delay in ms of the direct sound that no minimum-phase filter explains, at f."""
    x, at = _windowed(p.ir[c], p.at[c])
    g = fdw.log_grid(150.0, 20000.0, 48)
    h = fdw.fdw(x, at, g, cycles, 1.0)
    mag = np.interp(np.log(np.maximum(FF, 1.0)), np.log(g), np.abs(h))
    mp = np.unwrap(np.angle(fdw.min_phase(mag)))
    e = np.unwrap(np.angle(h)) - np.interp(g, FF, mp)
    d = -np.gradient(e, 2 * np.pi * g) * 1e3
    k = np.ones(17) / 17
    return np.interp(f, g, np.convolve(np.pad(d, 8, mode="edge"), k, mode="valid"))


def fit_crossover(ps: list[Position], c: int, lo: float = 500.0, hi: float = 8000.0) -> Crossover:
    """The crossover that explains the direct sound's excess group delay best. ok: only if it does
    so well and at every position alike, and beats having none."""
    f = fdw.log_grid(lo, hi, 24)
    d = np.array([excess_delay(p, c, f) for p in ps])
    d = d - np.median(d[:, f > 5000], axis=1, keepdims=True)        # the arrival's own error
    w = np.array([p.weight for p in ps]) / sum(p.weight for p in ps)
    m = w @ d
    spread = float(np.sqrt(np.mean(w @ (d - m) ** 2)))

    def err(lx):
        q = -np.gradient(crossover_phase(f, np.exp(lx)), 2 * np.pi * f) * 1e3
        r = m - q
        return float(np.sqrt(np.mean((r - np.mean(r)) ** 2)))
    xs = np.log(fdw.log_grid(600.0, 6000.0, 12))
    x = xs[int(np.argmin([err(v) for v in xs]))]
    s = optimize.minimize_scalar(err, bounds=(x - 0.1, x + 0.1), method="bounded")
    none = float(np.std(m))
    return Crossover(float(np.exp(s.x)), float(s.fun), spread, s.fun < 0.05 and s.fun < 0.6 * none and spread < 0.2)


# --- the filter --------------------------------------------------------------------------------------------

def to_fft(g: np.ndarray) -> np.ndarray:
    """Values on GRID on the FFT's frequencies (the ends hold)."""
    return np.interp(np.log(np.maximum(FF, 1.0)), np.log(GRID), g)


def make_fir(g: np.ndarray, phase: np.ndarray, delay: float, n: int = N_TAPS) -> np.ndarray:
    """Taps with the level g (dB on GRID) and its minimum phase plus `phase` (radians at FF), whose
    time zero sits at `delay`. Cut to n taps, which costs resolution at low frequencies; two rounds make
    up for that where they can."""
    want, now = to_fft(g), to_fft(g)
    post = max(1, (n - int(delay)) // 8)
    w = np.ones(n)
    w[-post:] = 0.5 + 0.5 * np.cos(np.pi * np.arange(1, post + 1) / post)
    pre = max(1, int(delay) // 8)
    w[:pre] = 0.5 - 0.5 * np.cos(np.pi * (np.arange(pre) + 0.5) / pre)
    shift = np.exp(-2j * np.pi * FF / FS * delay)
    for i in range(3):
        h = np.fft.irfft(fdw.min_phase(10 ** (now / 20)) * np.exp(1j * phase) * shift, N_FFT)[:n] * w
        if i < 2:
            real = 20 * np.log10(np.maximum(np.abs(np.fft.rfft(h, N_FFT)), 1e-6))
            now = now + np.clip(want - real, -1.0, 1.0)
    return h


@dataclass
class Variant:
    name: str
    taps: np.ndarray            # [n, 2]
    bands: list                 # per channel: the control API's bands (none for "align")
    phase: str                  # what it does to the phase, in words
    preamp_db: float = 0.0


@dataclass
class Design:
    target: Target
    average: Average
    cuts: list                  # per channel: (f, Q, dB)
    bands: list                 # per channel: API bands, the cuts and the high-pass
    level: list                 # per channel: the FIR's level in dB on GRID, without the channel's gain
    delay: list                 # samples, per channel; not whole ones
    crossover: list             # per channel
    f_lo: float                 # the FIR does nothing below it
    high_pass_hz: float | None
    port_hz: float | None
    variants: dict = field(default_factory=dict)

    @property
    def delays(self) -> tuple:
        """The delay of the bypass, whole samples."""
        return tuple(int(round(d)) for d in self.delay)


def design(ps: list[Position], f_s: float = 200.0, crossover_hz: float | None = None,
           port_hz: float | None = None, delay: int = DELAY, n: int = N_TAPS, max_boost: float = MAX_BOOST, firs: bool = True, few_ok: bool = False) -> Design:
    """ps[0] is the main seat: the arrival times count there. crossover_hz: from the speaker's data, instead
    of what the measurements suggest. port_hz: its port's frequency; below it nothing is boosted, a
    high-pass goes there if there is a boost within an octave above it, and variant A needs it. Without it
    nothing is boosted below SAFE_PORT: the room's bass says nothing about the port. max_boost: dB; less costs
    less level. firs=False: no taps and no phase, to try many designs. few_ok: correct above 1 kHz even if
    there are fewer than FEW positions."""
    for p in ps:
        if inverted(p):
            raise DesignError(f"{p.name or 'a position'}: one speaker is connected the wrong way round (plus and minus)")
    av = Average(ps)
    tg = find_target(av, f_s)
    base = max(tg.f_ext, port_hz or SAFE_PORT)
    f_lo = base * 2 ** (1 / 3)
    # the later sound sits at `delay`, the earlier one waits for it
    late = max(ps[0].at)
    if late - min(ps[0].at) > 0.005 * FS:
        raise DesignError("the speakers' sounds arrive over 5 ms apart: that is no stereo pair")
    at = [delay + late - a for a in ps[0].at]

    cuts, level = [], []
    for c in (0, 1):
        cuts.append(modal_cuts(db(av.fine[c]) + tg.gain[c] - tg.db, max(20.0, 0.8 * tg.f_ext), f_s))
        b = [{"type": "peak", "f": f, "q": q, "gain_db": g} for f, q, g in cuts[c]]
        x = bands_db(b)
        each = [tg.over(p, q, c, x) for p, q in zip(av.each[c], av.near[c])]
        far = av.spread[c] if len(ps) >= FEW or few_ok else np.full(len(GRID), 99.0)
        level.append(correction(tg.over(av.fine[c], av.direct[c], c, x), each, far, f_lo, max_boost))
    low = (GRID >= 0.5 * base) & (GRID <= 2 * base)
    high_pass = port_hz is not None and any(np.any((g + bands_db([{"type": "peak", "f": f, "q": q, "gain_db": x} for f, q, x in cu]))[low]
                               > 0.05) for g, cu in zip(level, cuts))
    corner = round(port_hz or 0.0, 2)
    bands = []
    for cu in cuts:
        b = [{"type": "peak", "f": f, "q": q, "gain_db": g} for f, q, g in cu]
        if high_pass:
            b += [{"type": "high_pass", "f": corner, "q": round(q, 5)} for q in BW4_Q]
        bands.append(b)
    d = Design(tg, av, cuts, bands, level, at, [], f_lo, corner if high_pass else None, port_hz)
    if not 0 <= max_boost <= MAX_BOOST:
        raise DesignError(f"max_boost must be 0 to {MAX_BOOST:g} dB")
    if not firs:
        return d
    cross = [Crossover(crossover_hz, 0.0, 0.0, True) if crossover_hz else fit_crossover(ps, c) for c in (0, 1)]
    d.crossover = cross

    # both speakers are of one kind: one crossover for both
    good = [x.hz for x in cross if x.ok]
    fx = float(np.exp(np.mean(np.log(good)))) if len(good) == 2 and max(good) < 1.15 * min(good) else None
    zero = np.zeros(len(FF))
    turn = zero if fx is None else -crossover_phase(FF, fx)
    say = "no crossover found that explains the measurements" if fx is None else f"crossover at {fx:.0f} Hz taken out"
    kinds = [("min", zero, "minimum phase")]
    if fx is not None:
        kinds.append(("B", turn, say))
    if port_hz:
        lead = high_pass_phase(FF, port_hz) + (high_pass_phase(FF, corner) if high_pass else 0.0)  # the EQ's too
        lin = -ramp(np.maximum(FF, 1.0), *F_LIN) * lead
        kinds.append(("A", turn + lin, f"{say}; the low end's phase ({port_hz:.0f} Hz) from 100 Hz up"))
    for name, ph, text in kinds:
        taps = np.stack([make_fir(level[c], ph, at[c], n) * 10 ** (tg.gain[c] / 20) for c in (0, 1)], axis=1)
        d.variants[name] = Variant(name, taps, bands, text)
    flat = np.zeros(len(GRID))
    d.variants["align"] = Variant("align", np.stack([make_fir(flat, zero, at[c], n) * 10 ** (tg.gain[c] / 20)
                                                     for c in (0, 1)], axis=1), [[], []], "level and time only")
    return d
