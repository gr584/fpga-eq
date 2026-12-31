"""Is a correction good, before anybody hears it? (docs/filter-design.md; docs/fir-plan.md 7.3.)

    v = Verify(d, ps)                   # a fir_design.Design and its positions
    for g in v.gates("B"): ...          # name, ok, text
    v.preamp_db("B")

Everything is computed with the quantized filters, as the box will play them.

The rule for pre-ringing (project rule, not validated by listening yet). The first idea of the plan
failed even filters without any (docs/eq-fir-design.md section 12). This one compares a filter with its
own minimum-phase twin: same magnitude, same place in time, and by definition nothing before its
time zero. In bands of an octave the energy that comes earlier than W before time zero, minus the
same of the twin, must stay 28 dB below the band's whole energy. The twin takes out what the band
filters themselves smear. W is two and a half periods, at least 1 ms; bands in which the filter
has less room than that before its peak need no check. The figures were chosen on filters known to
be good or bad: undoing a crossover at 1.8 kHz reads -34 dB and one at 300 Hz below -30; an echo of
-26 dB 5 ms early reads -26, a resonance undone (Q 8) -7 to -9, a linear-phase low-pass at 100 Hz -3.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import signal

from model import eq_iir as iir
from model import fdw
from model import fir_coef as fc
from model import fir_design as fd
from model.fir_design import FF, FS, GRID, N_FFT

PRE_LIMIT_DB = -28.0
THIRDS = 1000.0 * 2.0 ** (np.arange(-16, 11) / 3)      # 25 Hz to 10 kHz


@dataclass
class Gate:
    name: str
    ok: bool
    text: str


# --- pre-ringing ----------------------------------------------------------------------------------

def allowed_pre_ms(f: float) -> float:
    return max(1.0, 2.5e3 / f)


def pre_ringing(h: np.ndarray, delay: float, bands=tuple(62.5 * 2.0 ** np.arange(8))) -> list[tuple]:
    """(band's centre in Hz, early energy in dB re the band's) for a filter with time zero at `delay`."""
    n = 1 << 16
    if len(h) > n // 2:
        raise ValueError("the filter is too long")
    f = np.arange(n) * FS / n
    x = np.fft.fft(h, n) * np.exp(2j * np.pi * np.minimum(f, FS - f) * np.where(f <= FS / 2, 1, -1) / FS * delay)
    half = x[:n // 2 + 1]
    twin = np.zeros(n, dtype=complex)
    twin[:n // 2 + 1] = fdw.min_phase(np.maximum(np.abs(half), np.abs(half).max() * 1e-6))
    sign = np.sign(half[1:n // 2].real @ twin[1:n // 2].real + half[1:n // 2].imag @ twin[1:n // 2].imag) or 1.0
    out = []
    for c in bands:
        if allowed_pre_ms(c) >= delay / FS * 1e3:
            continue
        u = np.log2(np.maximum(f, 1e-9) / c)
        w = np.where((np.abs(u) < 1) & (f <= FS / 2), 0.5 + 0.5 * np.cos(np.pi * u), 0.0)
        e, r = (np.abs(np.fft.ifft(v * w)) ** 2 for v in (x, sign * twin))
        k = int(np.ceil(allowed_pre_ms(c) * FS / 1e3))
        early = slice(n // 2, n - k)                # negative times wrap round
        out.append((float(c), float(10 * np.log10(max(np.sum(e[early]) - np.sum(r[early]), 1e-12 * np.sum(e))
                                                  / np.sum(e)))))
    return out


# --- what the box will do -----------------------------------------------------------------------------

class Verify:
    def __init__(self, d: fd.Design, ps: list[fd.Position]):
        self.d, self.ps = d, ps
        self._h: dict = {}

    def fir(self, name: str, c: int) -> tuple[np.ndarray, float]:
        """(quantized taps as float with the scale undone, the scale)."""
        x = self.d.variants[name].taps[:, c]
        s = fc.scale(x)
        return fc.quantize(x, s) / (s * (1 << fc.TAP_F)), s

    def response(self, name: str, c: int) -> np.ndarray:
        """FIR and EQ on the FFT's frequencies, without the preamp."""
        if (name, c) not in self._h:
            self._h[name, c] = np.fft.rfft(self.fir(name, c)[0], N_FFT) \
                * fd.bands_response(self.d.variants[name].bands[c], FF)
        return self._h[name, c]

    def level(self, name: str, c: int) -> np.ndarray:
        """The same in dB on GRID, without the channel's gain."""
        return np.interp(GRID, FF, 20 * np.log10(np.maximum(np.abs(self.response(name, c)), 1e-9))) \
            - self.d.target.gain[c]

    def over(self, c: int, name: str | None = None, p: int | None = None) -> np.ndarray:
        """dB above the target on GRID: channel c's average, or position p, before or through a variant."""
        av, tg = self.d.average, self.d.target
        whole, near = (av.fine[c], av.direct[c]) if p is None else (av.each[c][p], av.near[c][p])
        return tg.over(whole, near, c, 0.0 if name is None else self.level(name, c))

    @staticmethod
    def thirds(x: np.ndarray, lo: float, hi: float) -> tuple[np.ndarray, np.ndarray]:
        f = THIRDS[(THIRDS >= lo) & (THIRDS <= hi)]
        return f, np.interp(f, GRID, fd.log_smooth(x, 3))

    # --- the preamp ---
    def preamp_db(self, name: str) -> float:
        """So low that nothing clips: 1 dB below the higher of the peak gain and what loud programme
        reaches, and at most -3 dB with a corrected phase."""
        top = -99.0
        for c in (0, 1):
            h = self.response(name, c)
            top = max(top, 20 * np.log10(np.abs(h).max()))
            for x in programme():
                y = np.fft.irfft(np.fft.rfft(x, N_FFT) * h, N_FFT)
                top = max(top, 20 * np.log10(np.percentile(np.abs(y), 99.9)))
        pre = -top - 1.0
        return float(np.floor(10 * min(pre, -3.0 if name in "AB" else 0.0)) / 10)

    def loudness_db(self, name: str, c: int) -> float:
        """Mean level of the average position, 300 Hz to 4 kHz, through a variant: to compare variants
        equally loud."""
        k = (GRID >= 300) & (GRID <= 4000)
        return float(np.mean((fd.db(self.d.average.fine[c]) + self.level(name, c) + self.d.target.gain[c])[k]))

    # --- gates ---
    def gates(self, name: str) -> list[Gate]:
        d, tg, v = self.d, self.d.target, self.d.variants[name]
        out: list[Gate] = []

        def add(what: str, ok, text: str) -> None:
            out.append(Gate(what, bool(ok), text))

        ch = "AB"
        lo = d.f_lo * 2 ** (1 / 3)
        for c in (0, 1):
            q, s = self.fir(name, c)
            x = v.taps[:, c]
            hf, hq = np.fft.rfft(x, N_FFT), np.fft.rfft(q, N_FFT)
            top = np.abs(hf).max()
            err = 20 * np.log10(max(np.sqrt(np.mean(np.abs(hq - hf) ** 2)) / top, 1e-12))
            loud = np.abs(hf) > top / 10
            dev = np.abs(20 * np.log10(np.abs(hq[loud]) / np.abs(hf[loud]))).max()
            add("quantization", err <= -70 and dev <= 0.1, f"{ch[c]}: error {err:.1f} dB rms (-70), level within {dev:.3f} dB (0.1)")
            f, w = max(pre_ringing(q, d.delay[c]) or [(0.0, -120.0)], key=lambda e: e[1])
            add("pre-ringing", w <= PRE_LIMIT_DB, f"{ch[c]}: at most {w:.1f} dB, around {f:.0f} Hz ({PRE_LIMIT_DB:g})")
            if name == "align":
                continue
            g = np.interp(GRID, FF, 20 * np.log10(np.abs(hq))) - tg.gain[c]
            band = (GRID >= 20) & (GRID <= 20000)
            narrow = float((g - fd.log_smooth(g, 1))[band].max())
            low = float(g[(GRID >= 15) & (GRID < d.f_lo)].max())
            add("limits", g[band].max() <= fd.MAX_BOOST + 0.3 and narrow <= fd.MAX_NARROW + 0.3
                and g[band].min() >= fd.MAX_CUT - 0.3 and low <= 0.5,
                f"{ch[c]}: the FIR's level {g[band].min():+.1f} to {g[band].max():+.1f} dB (-15 to +6), narrow boosts up to "
                f"{narrow:.1f} dB (3), below {d.f_lo:.0f} Hz at most {low:+.2f} dB (0.5)")
            net, edge = self.level(name, c), d.port_hz or fd.SAFE_PORT
            low = float(net[(GRID >= 10) & (GRID <= edge)].max())
            add("bass", low <= 0.3, f"{ch[c]}: FIR and EQ together at most {low:+.1f} dB below {edge:.0f} Hz (0.3), "
                + ("the port" if d.port_hz else "the port is not known")
                + (f"; high-pass at {d.high_pass_hz:.1f} Hz" if d.high_pass_hz else ""))

            f, after = self.thirds(self.over(c, name), lo, 10000)
            _, before = self.thirds(self.over(c), lo, 10000)
            _, got = self.thirds(np.abs(d.level[c] - self._asked(c)), lo, 10000)
            free = got < 0.4                        # where the correction could do what was asked
            lim = np.where(f <= tg.f_s, 1.0, 1.5)
            if not free.any():
                add("target", False, f"{ch[c]}: the limits bind everywhere")
                continue
            j = np.nonzero(free)[0][np.argmax((np.abs(after) / lim)[free])]
            add("target", np.all(np.abs(after[free]) <= lim[free]), f"{ch[c]}: off the target by at most {after[j]:+.2f} dB, at {f[j]:.0f} Hz "
                f"(1 dB, above {tg.f_s:.0f} Hz 1.5), rms {np.sqrt(np.mean(before ** 2)):.1f} -> {np.sqrt(np.mean(after ** 2)):.1f} dB; "
                f"{len(f) - free.sum()} of {len(f)} bands are held back by the limits")
            worst = (-9.0, 0.0, 0)
            for p in range(len(self.ps)):
                f, a = self.thirds(self.over(c, name, p), lo, 10000)
                _, b = self.thirds(self.over(c, None, p), lo, 10000)
                e = np.abs(a) - np.abs(b)
                worst = max(worst, (float(e.max()), float(f[np.argmax(e)]), p))
            add("positions", worst[0] <= 1.0, f"{ch[c]}: no band gets worse by more than {worst[0]:.1f} dB (1), at {worst[1]:.0f} Hz, "
                f"position {self.ps[worst[2]].name or worst[2]}")
        if name != "align":
            f, x = self.thirds(self._direct(name, 0) - self._direct(name, 1), 1500, 10000)
            _, y = self.thirds(self._direct(None, 0) - self._direct(None, 1), 1500, 10000)
            add("left/right", np.abs(x).max() <= 0.5, f"the direct sounds differ by at most {np.abs(x).max():.2f} dB, 1.5 to 10 kHz "
                f"(0.5; before {np.abs(y).max():.2f})")
        e = [d.delay[c] + self.ps[0].at[c] for c in (0, 1)]
        got = [_centre(self.fir(name, c)[0], self.d.delay[c]) for c in (0, 1)]
        late = (e[1] - e[0] + got[1] - got[0]) / FS * 1e6
        add("time", abs(late) <= 5.0, f"at the main seat B arrives {late:+.1f} us after A (5; measured: "
            f"{(self.ps[0].at[1] - self.ps[0].at[0]) / FS * 1e6:+.0f} before the correction)")
        for c in (0, 1):
            t, s = self.fir(name, c)
            w = [iir.stage_words(fd.bq.design(b["type"], b["f"], b["q"], b.get("gain_db", 0.0))) for b in v.bands[c]]
            lv = fc.levels(np.abs(np.fft.rfft(t, N_FFT))[1:] * s, w, s, FF[1:])
            add("headroom", lv["node_db"] <= fc.NODE_LIMIT_DB, f"{ch[c]}: {lv['node_db']:.1f} dB at the loudest point inside the EQ "
                f"({fc.NODE_LIMIT_DB:g})")
        return out

    def _asked(self, c: int) -> np.ndarray:
        """What the FIR would have to do to reach the target everywhere."""
        d = self.d
        peaks = [b for b in d.bands[c] if b["type"] == "peak"]
        return -d.target.over(d.average.fine[c], d.average.direct[c], c, fd.bands_db(peaks))

    def _direct(self, name: str | None, c: int) -> np.ndarray:
        """The main seat's direct sound in dB, with the channel's gain."""
        g = 0.0 if name is None else self.level(name, c) + self.d.target.gain[c]
        return fd.db(self.d.average.direct[c]) + g


def _centre(h: np.ndarray, delay: float) -> float:
    """By how many samples the sound that a filter lets through at 2 to 8 kHz comes later than
    `delay`, over what its minimum-phase part and the crossover's correction do alike in both channels."""
    x = np.fft.rfft(h, N_FFT) * np.exp(2j * np.pi * FF / FS * delay)
    m = fdw.min_phase(np.maximum(np.abs(x), 1e-6))
    k = (FF >= 2000) & (FF <= 8000)
    p = np.unwrap(np.angle((x / m)[k]))
    return float(-np.polyfit(2 * np.pi * FF[k] / FS, p, 1)[0])


_programme: list = []


def programme() -> list[np.ndarray]:
    """Loud signals at full scale: clipped pink noise and square waves. No substitute for music, but
    harder on the peaks than most of it."""
    if not _programme:
        n = 1 << 16
        g = np.random.default_rng(1)
        f = np.fft.rfftfreq(n, 1 / FS)
        x = np.fft.irfft(np.fft.rfft(g.normal(size=n)) / np.sqrt(np.maximum(f, 20)), n)
        _programme.append(np.clip(x / x.std() * 0.25, -1, 1))       # -12 dBFS rms, clipped at full scale
        t = np.arange(n) / FS
        _programme.extend(0.89 * signal.square(2 * np.pi * v * t) for v in (55.0, 110.0, 440.0))
    return _programme


def leave_one_out(ps: list[fd.Position], **kw) -> list[tuple]:
    """For each position (channel): the rms distance from the target, 30 Hz to 1 kHz, before and after a
    design that does not know this position. [(position, channel, before, after)]"""
    out = []
    for i in range(len(ps)):
        rest = ps[:i] + ps[i + 1:]
        d = fd.design(rest, firs=False, **kw)
        one = fd.Average([ps[i]])
        k = (GRID >= max(30.0, d.f_lo)) & (GRID <= 1000)
        for c in (0, 1):
            g = d.level[c] + fd.bands_db(d.bands[c])
            b, a = (fd.log_smooth(d.target.over(one.fine[c], one.direct[c], c, x), 3)[k] for x in (0.0, g))
            # a position's own loudness is no fault of the filter
            out.append((i, c, float(np.std(b)), float(np.std(a))))
    return out
