"""Tests of latency.py's signal processing: known delays, clocks and paths, no board."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import signal

import latency as lt
from model import eq_iir as iir
from model.eq_fir import CHAIN, DLY, DRY, F0


def shifted(x, d):
    """x delayed by d samples (a circular shift, far from the ends)."""
    f = np.fft.rfftfreq(len(x))
    return np.fft.irfft(np.fft.rfft(x) * np.exp(-2j * np.pi * f * d), len(x))


@pytest.mark.parametrize("d", [0.0, 0.3, -0.45, 0.8])
def test_lag(d):
    x = lt.noise(0.5, 48000)[:, 0].astype(float)
    y = 0.5 * shifted(x, d)
    v, left = lt.lag(x[4000:8096], y[4000:8096])
    assert v == pytest.approx(d, abs=2e-3) and left < -30


def test_lag_sees_another_filter():
    x = lt.noise(0.5, 48000)[:, 0].astype(float)
    y = signal.lfilter([1, 0.8], [1], x)
    assert lt.lag(x[4000:8096], y[4000:8096])[1] > -20


def test_find():
    x = lt.noise(2, 48000)[:, 0].astype(float)
    assert lt.find(x, x[30000:54000] * 0.3) == 30000
    with pytest.raises(RuntimeError):
        lt.find(x, lt.noise(0.5, 48000, seed=2)[:, 0].astype(float))


def test_step():
    t = np.arange(0, 40.0)
    jump, err, slope = lt.step(t[:20], 3 - 0.02 * t[:20], t[20:], 3.5 - 0.02 * t[20:])
    assert (jump, slope) == (pytest.approx(0.5), pytest.approx(-0.02)) and err < 1e-9


def test_path_model():
    eq = iir.ChannelEq([iir.stage_words(iir.peak(1000, 1, -6))])
    x = np.zeros(4096)
    x[0] = 1.0
    p = lt.PathModel(CHAIN, DLY, 100, eq)
    assert p.delay == 100 and not p.h[:100].any()
    want = iir.float_cascade(eq.stages, x)
    np.testing.assert_allclose(p.h[100:1100], np.asarray(want)[:1000], atol=1e-9)
    assert lt.PathModel(DRY, F0, 77, eq, [1, 2, 3]).h[77] == 1.0       # dry: the delay alone
    taps = np.zeros(50, int)
    taps[7] = 1 << 16
    assert lt.PathModel(CHAIN, F0, 0, iir.ChannelEq(), taps).h[7] == 0.5


class Rec:
    eof = False

    def __init__(self, y):
        self.y, self.n = y, 0

    def frames(self):
        return self.n

    def get(self, a, b):
        return self.y[a:b, 0], self.y[a:b, 1]

    def drop(self, f):
        pass

    def stderr(self):
        return ""


class Link:
    def __init__(self, rec):
        self.rec = rec

    def pump(self, seconds):
        self.rec.n += int(seconds * lt.FS)


class Src:
    def problem(self):
        return ""


@pytest.mark.parametrize("extra, ok", [((0.0, 0.0), True), ((0.5, 0.5), False), ((0.15, 0.0), False),
                                       ((1.0, -1.0), False)])
def test_run_on_two_clocks(monkeypatch, extra, ok):
    """A source 20 ppm fast; the box goes from a delay of 100 to 8,000 of its own samples, with
    faults of `extra` samples in A and B."""
    ppm, n = 20e-6, 6 * lt.FS
    x = lt.noise(8, 48000)
    change = 3 * lt.FS
    k = np.arange(n, dtype=float)

    def at(pos, c):         # x between its samples, by a windowed sinc
        i = np.floor(pos).astype(int)
        out = np.zeros(len(pos))
        for j in range(-24, 25):
            u = pos - (i + j)
            out += x[np.clip(i + j, 0, len(x) - 1), c] * np.sinc(u) * np.cos(np.pi * u / 50) ** 2 * (abs(u) < 25)
        return out
    y = np.empty((n, 2))
    for c in (0, 1):
        d = np.where(k < change, 100.0, 8000.0 + extra[c])
        y[:, c] = at(9000.0 + (k - d) * (1 + ppm), c)
    rec = Rec(y)
    monkeypatch.setattr(lt, "SETTLE_S", 0.2)
    monkeypatch.setattr(lt.stt, "eq_wait", lambda *_: type("S", (), {"eq_change": False}))
    r = lt.Run(Link(rec), rec, Src(), x.astype(float))
    flat = iir.ChannelEq()
    r.begin([lt.PathModel(DRY, DLY, 100, flat)] * 2)
    monkeypatch.setattr(rec, "n", change)
    r.change("delay", lambda: None, [lt.PathModel(DRY, DLY, 8000, flat)] * 2)
    _, jump, _, _, good = r.results[0]
    assert abs(jump) == pytest.approx(max(map(abs, extra)), abs=0.01) and good is ok
