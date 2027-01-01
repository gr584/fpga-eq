"""Does the box's latency stay the same? Known noise from the test bed's VT1708S (optical, input 1)
goes through the box and is recorded on the Juli@ (coax output) while paths, filters, delays and
the input change.

    uv run python host/latency.py                   # 48 kHz, about a minute
    uv run python host/latency.py --rate 44100
    uv run python host/latency.py --relocks 100     # more of the input's relocks

Wiring (docs/test-rig.md): VT1708S optical out -> U201 (input 1), J304 -> Juli@ coax in, USB.

What it can say. The two sound cards have a crystal each and start when they like, so the time from
a sample's arrival to its departure is known only up to one constant per run: the ABSOLUTE latency is
not measured here (docs/fir-plan.md, 9.5). But within one run the noise goes on without a break, so every
change of the latency shows. Input and output run on different clocks here, as with the TV: their
relative phase slides through all positions during a run.

How. For each path the output is computed from the noise with the path's own response (FIR, biquads
and delay as uploaded). What is left between that and the recording is the constant, plus the
drift of the two crystals (about 19 ppm: 0.9 samples a second), a straight line over a few seconds.
A change of the latency that the path does not account for is a step in this line. Each step
is measured from the lags in the second before and the one after the change; the limit is 0.1 samples.
The box counts its delay in output samples, the prediction in the source's: with 8,191 samples and
20 ppm that alone is 0.16 samples, which is taken into account.

It ends with the settings that the box had in the FPGA's reset state: bypass, delay 0, input 1.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
from scipy import signal

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fir_bench as fb  # noqa: E402
import fir_load as fl  # noqa: E402
import juli  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import eq_iir as iir  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model.eq_fir import CHAIN, D_FILTER, D_RESET, DLY, DRY, F0, F1, FIR_ONLY  # noqa: E402

FS = juli.FS
LEVEL = 0.2                 # the noise's rms; its peaks are clipped at 0.9
WINDOW = 4096               # samples of one lag
SPAN_S = 1.0                # of lags on each side of a change
SETTLE_S = 1.0              # after a change: its fade, the tracker's gears (0.7 s), the FIR's history
LIMIT = 0.1                 # samples
BAND = (300.0, 18000.0)     # Hz used for the lag
ON_IN = pr.INPUT_OPTICAL


# --- signal processing (tested in test_latency.py) -------------------------------------------------

def noise(seconds: float, fs: int, seed: int = 1) -> np.ndarray:
    """The played samples, 24 bits, [frames, 2]; the channels differ."""
    g = np.random.default_rng(seed)
    x = np.clip(g.normal(0, LEVEL, (int(seconds * fs), 2)), -0.9, 0.9)
    return np.rint(x * (1 << 23)).astype(np.int32)


def at_output_rate(x: np.ndarray, fs: int) -> np.ndarray:
    """The played signal as the output's rate would sample it, first sample at the same time."""
    x = np.asarray(x, dtype=float)
    if fs == FS:
        return x
    g = np.gcd(FS, fs)
    return signal.resample_poly(x, FS // g, fs // g, axis=0, window=("kaiser", 12.0))


class PathModel:
    """What a path does to one channel, as a float impulse response."""

    N = 1 << 15

    def __init__(self, tap: int, src: int, delay: int, eq: iir.ChannelEq, taps=None):
        h = np.zeros(self.N)
        if tap == DRY or src == DLY:
            h[delay] = 1.0
        else:
            h[:len(taps)] = np.asarray(taps, dtype=float) / (1 << fc.TAP_F)
        if tap == CHAIN:
            for w in eq.stages:
                b = [v / iir.ONE for v in w]
                h = signal.lfilter(b[:3], [1.0, -b[3], -b[4]], h)
        self.h = h
        self.delay = int(np.argmax(np.abs(h)))      # its bulk, in output samples


def lag(want: np.ndarray, got: np.ndarray) -> tuple[float, float]:
    """(by how many samples `got` is later than `want`, less than half a sample or so; the share of
    `got` that this and a gain don't explain, in dB). Equal lengths."""
    w = signal.windows.hann(len(want), sym=False)
    a, b = np.fft.rfft(want * w), np.fft.rfft(got * w)
    f = np.fft.rfftfreq(len(want), 1 / FS)
    k = (f > BAND[0]) & (f < BAND[1])
    c, om = (b * np.conj(a))[k], 2 * np.pi * f[k] / FS
    d = 0.0
    for _ in range(4):          # phase slope, weighted; the phase must not wrap
        p = np.angle(c * np.exp(1j * om * d))
        d -= float(np.sum(np.abs(c) * om * p) / np.sum(np.abs(c) * om * om))
    e = a[k] * np.exp(-1j * om * d)
    g = np.vdot(e, b[k]).real / np.vdot(e, e).real
    r = np.sum(np.abs(b[k] - g * e) ** 2) / np.sum(np.abs(b[k]) ** 2)
    return d, 10 * np.log10(max(float(r), 1e-30))


def find(x: np.ndarray, got: np.ndarray) -> int:
    """Where `got` begins in x."""
    c = signal.fftconvolve(x, got[::-1], mode="valid")
    i = int(np.argmax(np.abs(c)))
    rest = np.delete(np.abs(c), np.arange(max(0, i - 50), min(len(c), i + 51)))
    if np.abs(c[i]) < 8 * np.sqrt(np.mean(rest ** 2)):
        raise RuntimeError("the noise is not in the recording")
    return i


def step(t0: np.ndarray, d0: np.ndarray, t1: np.ndarray, d1: np.ndarray) -> tuple[float, float, float]:
    """(jump between two stretches of one straight line, its standard error, the slope)."""
    t, d = np.concatenate([t0, t1]), np.concatenate([d0, d1])
    m = np.column_stack([np.ones(len(t)), t - t.mean(), np.r_[np.zeros(len(t0)), np.ones(len(t1))]])
    c, *_ = np.linalg.lstsq(m, d, rcond=None)
    r = d - m @ c
    s = np.sqrt(np.sum(r * r) / max(1, len(t) - 3) * np.linalg.inv(m.T @ m)[2, 2])
    return float(c[2]), float(s), float(c[1])


# --- the run ------------------------------------------------------------------------------------

class Failed(RuntimeError):
    pass


class Run:
    def __init__(self, link: stt.Link, rec, src, x: np.ndarray):
        self.link, self.rec, self.src, self.x = link, rec, src, x
        self.shift: int | None = None       # recording frame of the noise's sample 0, about
        self.drift = 0.0                    # samples per sample
        self.results: list[tuple] = []
        self.path: list[PathModel] = []
        self.pred: list[np.ndarray] = []

    def set_path(self, path: list[PathModel]) -> None:
        self.path = path
        self.pred = [signal.fftconvolve(self.x[:, c], p.h)[:len(self.x)] for c, p in enumerate(path)]

    def lags(self, f0: int, f1: int) -> tuple[np.ndarray, np.ndarray, float]:
        """(frames, lags of A and B [frames, 2], the worst unexplained share in dB) of the recording's frames f0 .. f1."""
        y = [v.astype(float) for v in self.rec.get(f0, f1)]
        if self.shift is None:
            i = find(self.pred[0], y[0][:FS // 2])
            self.shift, self.at = f0 - i, f0
        t, d, left = [], [], -300.0
        for k in range(0, f1 - f0 - WINDOW + 1, WINDOW // 2):
            mid = f0 + k + WINDOW / 2
            off = int(round(self.shift + self.drift * (mid - self.at)))     # within a sample
            i = f0 + k - off
            if i < 0 or i + WINDOW > len(self.x):
                raise Failed("the noise is over")
            both = [lag(p[i:i + WINDOW], v[k:k + WINDOW]) for p, v in zip(self.pred, y)]
            for (v, r), p in zip(both, self.path):
                left = max(left, r)
                d.append(v + off + self.drift * p.delay)    # (docstring: two clocks)
            t.append(mid)
        return np.array(t), np.reshape(d, (-1, 2)), left

    def stretch(self) -> tuple[np.ndarray, np.ndarray, float]:
        """SPAN_S of lags from now on."""
        n = int(SPAN_S * FS)
        f0 = self.rec.frames()
        end = time.monotonic() + SPAN_S + 3.0
        while self.rec.frames() < f0 + n:
            if self.rec.eof or time.monotonic() > end:
                raise Failed("the recording stopped: " + (self.rec.stderr() or "no more audio"))
            self.link.pump(0.05)
        if self.src.problem():
            raise Failed("the player: " + self.src.problem())
        r = self.lags(f0, f0 + n)
        self.rec.drop(f0 + n)
        return r

    def begin(self, path: list[PathModel]) -> None:
        self.set_path(path)
        t, d, _ = self.stretch()
        # the drift, from the first stretch; the first lags may be off by a few samples of it
        line = np.polyfit(t, d.mean(axis=1), 1)
        self.drift, self.shift, self.at = float(line[0]), int(round(np.polyval(line, t[0]))), t[0]
        self.last = self.stretch()

    def change(self, what: str, do, path: list[PathModel] | None = None) -> None:
        """do() changes the box; path: what it plays then (None: as before)."""
        t0, d0, _ = self.last
        do()
        st = stt.eq_wait(self.link, 6.0)
        if st is None or st.eq_change:
            raise Failed(f"{what}: the board doesn't answer")
        self.link.pump(SETTLE_S)
        if path is not None:
            self.set_path(path)
        t1, d1, left = self.stretch()
        both = [step(t0, d0[:, c], t1, d1[:, c]) for c in (0, 1)]       # each channel by itself
        j, s, slope = max(both, key=lambda x: abs(x[0]))
        s = max(x[1] for x in both)
        ok = bool(abs(j) <= LIMIT and s <= LIMIT / 10 and left < -30.0)
        self.results.append((what, j, s, left, ok))
        self.drift = slope
        self.shift, self.at = int(round(np.polyval(np.polyfit(t1, d1.mean(axis=1), 1), t1[-1]))), t1[-1]
        print(f"  {'ok  ' if ok else 'FAIL'} {what:<52} {j:+9.4f} +- {s:.4f} samples, "
              f"drift {slope * 1e6:+.2f} ppm, rest {left:.0f} dB", flush=True)
        self.last = t1, d1, left


def run(link: stt.Link, rate: int, relocks: int) -> list[tuple]:
    send = lambda cmds: (link.send_raw(fb.frames(cmds)),                        # noqa: E731
                         link.pump(len(cmds) * fb.FRAME_S + 0.02))
    flat = iir.ChannelEq()
    plan = fl.plan([fc.example_filter(4096, 1024), fc.example_filter(2048, 700)],
                   {"channels": {"L": [{"type": "peak", "f": 63.0, "q": 4.0, "gain_db": -8.0, "on": True},
                                       {"type": "high_shelf", "f": 6000.0, "q": 0.7, "gain_db": -3.0,
                                        "on": True}],
                                 "R": [{"type": "peak", "f": 2500.0, "q": 2.0, "gain_db": 4.0, "on": True}]},
                    "link": False, "preamp_db": -8.0})
    warm = iir.warm_code(plan.eq[0].stages, plan.eq[1].stages, 90.0)
    eq = plan.eq

    def model(tap, src, d, e, taps=(None, None)):
        return [PathModel(tap, src, d[c], e[c], taps[c]) for c in (0, 1)]

    def commit(e, src, d, w=0):
        return lambda: send(fb.eq_cmds(e[0], e[1], (src, *d), warm=w))

    def tap(t):
        return lambda: send([("Y", fc.tap_data(t, 10))])

    def relock():
        clean("before a relock")
        link.send("I", pr.INPUT_GEN)
        if link.wait_status(lambda s: s.input_sel == pr.INPUT_GEN, 2.0) is None:
            raise Failed("the input did not change")
        link.pump(0.1)
        link.send("I", ON_IN)
        if link.wait_status(lambda s: s.input_sel == ON_IN and s.track_locked and not s.muted, 3.0) is None:
            raise Failed("no lock on input 1 again")
        link.send("C")          # the switch itself may cut a pulse short: a coding error

    def clean(what):
        st = link.request()
        if st is None or st.late or any((st.parity_err, st.frame_err, st.rx_unlocks, st.track_unlocks)):
            faults.append(f"{what}: {st and st.line()}")

    faults: list[str] = []
    d0, flats = (D_FILTER,) * 2, (flat, flat)
    n_changes = 14 + relocks
    x = noise(12 + n_changes * (SPAN_S + SETTLE_S + 1.6), rate)
    print(f"playing {len(x) / rate:.0f} s of noise at {rate} Hz from the VT1708S")
    src, rec = juli.VtPlay(x, rate), None
    try:
        for c in (("I", ON_IN), ("M", pr.mute_data(False)), ("Y", fc.tap_data(DRY))):
            link.send(*c)
        if link.wait_status(lambda s: s.input_sel == ON_IN and s.rx_locked and s.track_locked
                            and not s.muted and not s.mute, 8.0) is None:
            raise Failed(f"no lock on input 1 ({src.problem() or link.status.line()})")
        send(fb.eq_cmds(*flats, (DLY, *d0), fade=0))
        stt.eq_wait(link, 5.0)
        rec = juli.JuliRec(max_seconds=int(len(x) / rate) + 60)
        link.send("C")
        link.pump(SETTLE_S)
        r = Run(link, rec, src, at_output_rate(x, rate))
        r.begin(model(DRY, DLY, d0, flats))
        r.change("nothing at all", lambda: None)
        r.change("bypass off, a flat EQ", tap(CHAIN), model(CHAIN, DLY, d0, flats))
        r.change("an EQ", commit(eq, DLY, d0, warm), model(CHAIN, DLY, d0, eq))
        r.change("bypass on", tap(DRY), model(DRY, DLY, d0, eq))
        send(fb.fir_cmds(0, *plan.taps))
        r.change("a FIR (F0) and an EQ, still bypassed", commit(eq, F0, (1024, 700), warm),
                 model(DRY, F0, (1024, 700), eq))
        r.change("bypass off: FIR and EQ", tap(CHAIN), model(CHAIN, F0, (1024, 700), eq, plan.taps))
        r.change("the FIR alone", tap(FIR_ONLY), model(FIR_ONLY, F0, (1024, 700), eq, plan.taps))
        swapped = plan.taps[::-1]
        send(fb.fir_cmds(1, *swapped))
        r.change("another FIR (F1), alone", commit(eq, F1, (700, 1024), warm),
                 model(FIR_ONLY, F1, (700, 1024), eq, swapped))
        r.change("F1 and the EQ", tap(CHAIN), model(CHAIN, F1, (700, 1024), eq, swapped))
        for d in ((0, 0), (256, 256), (4096, 4000), (8191, 8191), d0):
            r.change(f"no FIR, delay {d[0]} / {d[1]}", commit(flats, DLY, d), model(CHAIN, DLY, d, flats))
        for i in range(relocks):
            r.change(f"input 3 and back, relock {i + 1}", relock)
        clean("at the end")
        for f in faults:
            print("  FAIL " + f)
        r.results.append(("late samples or receiver errors", 0.0, 0.0, 0.0, not faults))
        return r.results
    finally:
        src.close()
        if rec:
            rec.close()


def tidy(link: stt.Link) -> None:
    """The delayed input past a flat EQ, input 1, sounding."""
    link.send("Y", fc.tap_data(DRY, 10))
    link.pump(0.05)
    stt.eq_wait(link, 5.0)
    flat = iir.ChannelEq()
    link.send_raw(fb.frames(fb.eq_cmds(flat, flat, (DLY, D_RESET, D_RESET))))
    link.pump(0.1)
    link.send("I", ON_IN)
    link.pump(0.05)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rate", type=int, default=48000, choices=(44100, 48000))
    ap.add_argument("--relocks", type=int, default=5)
    ap.add_argument("--port", help="serial port (default: found by the board's number)")
    args = ap.parse_args(argv)
    link = stt.Link(args.port or stt.find_port(), pr.BAUD, verbose=False)
    if link.wait_status(lambda s: True, 2.0) is None:
        print("FAIL: no status record from the board")
        return 1
    try:
        res = run(link, args.rate, args.relocks)
    except (Failed, juli.JuliError, RuntimeError) as e:
        print(f"FAIL: {e}")
        return 1
    finally:
        tidy(link)
    j = np.array([r[1] for r in res])
    bad = [r[0] for r in res if not r[4]]
    print(f"== latency {'FAIL: ' + '; '.join(bad) if bad else 'PASS'}: {len(res) - 1} changes, the largest "
          f"unexplained step {np.abs(j).max():.4f} samples ({np.abs(j).max() / FS * 1e9:.0f} ns)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
