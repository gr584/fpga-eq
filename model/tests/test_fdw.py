"""model/fdw.py against closed forms."""

import numpy as np
import pytest
from scipy import signal

from model import biquad as bq
from model import fdw

FS = 48000


def _ir(b: bq.Biquad, n: int = 1 << 15) -> np.ndarray:
    x = np.zeros(n)
    x[0] = 1.0
    return signal.lfilter(b.b, b.a, x)


def _true(b: bq.Biquad, f) -> np.ndarray:
    return signal.freqz(b.b, b.a, worN=f, fs=FS)[1]


F = fdw.log_grid(20, 20000, 12)


def test_grid():
    assert len(F) == 12 * 9 + 12 and F[12] == 40 and F[-1] <= 20000


def test_response_and_group_delay():
    b = bq.peak(100.0, 3.0, -9.0)
    h = np.concatenate([np.zeros(500), _ir(b)])
    assert np.abs(fdw.response(h, F, 500) - _true(b, F)).max() < 1e-9
    w, gd = signal.group_delay((b.b, b.a), w=F, fs=FS)
    assert np.abs(fdw.group_delay(h, F, 500) * FS - gd).max() < 1e-4
    assert np.abs(fdw.group_delay(h, F, 499.25) * FS - gd - 0.75).max() < 1e-4


def test_window_keeps_what_comes_in_time():
    """A reflection after 6 ms with 6 cycles: gone from 1 kHz up, there below; what comes at the
    window's centre stays whole."""
    h = np.zeros(20000)
    h[5000], h[5288] = 1.0, 0.5
    f = np.array([100.0, 500.0, 1000.0, 5000.0])
    got = fdw.fdw(h, 5000, f, 6)
    w = np.where(288 < 6 / f * FS, 0.5 + 0.5 * np.cos(np.pi * 288 / (6 / f * FS)), 0)
    assert np.abs(got - 1 - 0.5 * w * np.exp(-2j * np.pi * f / FS * 288)).max() < 1e-12
    assert got[2] == got[3] == 1
    # the same before the centre, and with a side of its own
    assert np.allclose(np.abs(fdw.fdw(h[::-1], 14999, f, 6)), np.abs(got))
    assert np.allclose(fdw.fdw(h[::-1], 14999, f, 6, left=0.01), 1)
    with pytest.raises(ValueError):
        fdw.fdw(h, 20000, f, 6)


def test_window_near_the_arrays_start():
    """There is less before the centre than the window wants: it rises over what there is."""
    h = np.zeros(4000)
    h[10] = 1.0
    assert np.allclose(fdw.fdw(h, 10, [20.0, 1000.0], 6), 1)
    assert abs(abs(fdw.fdw(h, 10.5, [1000.0], 6)[0]) - 1) < 0.01


def test_smoothing_of_simple_spectra():
    h = np.zeros(1 << 14)
    h[100] = 2.0
    for frac in (1, 3, 6, 48):
        assert np.allclose(fdw.smooth_power(h, F, frac), 2, atol=1e-9)
        assert np.allclose(fdw.smooth_complex(h, 100, F, frac), 2, atol=1e-9)
    # power that falls as 1/f^2 (6 dB per octave): the mean over the octave in log f in closed form
    f = np.arange((1 << 16) + 1) * FS / (1 << 17)
    v = np.where(f > 0, 1 / np.maximum(f, 1e-9) ** 2, 0)
    x = np.array([200.0, 1000.0, 5000.0])
    want = (2 - 0.5) / (2 * np.log(2)) / x ** 2
    assert np.abs(fdw._smooth(v, FS / (1 << 17), x, 1).real / want - 1).max() < 1e-4
    with pytest.raises(ValueError):
        fdw.smooth_power(h, [30000.0], 3)


def test_smoothing_of_two_arrivals():
    """An echo: the power adds up, the complex mean loses it once it turns fast enough."""
    h = np.zeros(1 << 14)
    h[1000], h[3400] = 1.0, 0.5                         # 50 ms
    x = np.array([5000.0])
    assert abs(fdw.smooth_power(h, x, 3)[0] ** 2 - 1.25) < 0.01
    assert abs(fdw.smooth_complex(h, 1000, x, 3)[0] - 1) < 0.01


def test_minimum_phase():
    for b in (bq.peak(50.0, 5.0, -12.0), bq.high_shelf(3000.0, 0.7, 6.0), bq.peak(1000.0, 1.0, 9.0)):
        n = 1 << 17
        f = np.arange(n // 2 + 1) * FS / n
        h = _true(b, f)
        assert np.abs(fdw.min_phase(np.abs(h)) - h).max() < 1e-6
    for bad in (np.zeros(5), np.array([1, np.nan, 1.0]), np.array([1, -1.0, 1])):
        with pytest.raises(ValueError):
            fdw.min_phase(bad)


def test_excess_phase():
    """A minimum-phase filter has none; an all-pass is nothing but that."""
    p, a = bq.peak(300.0, 2.0, -6.0), bq.all_pass(2000.0, 0.7)
    for b, want in ((None, lambda f: np.ones(len(f))), (a, lambda f: _true(a, f))):
        h = np.concatenate([np.zeros(700), _ir(p)])
        if b:
            h = signal.lfilter(b.b, b.a, h)
        f, e = fdw.excess_phase(h, 700, (20.0, 20000.0))
        k = (f > 30) & (f < 15000)
        assert np.abs(e - want(f))[k].max() < 0.01


def test_hold_band():
    m = np.arange(1.0, 102.0)                           # 240 Hz per bin
    h = fdw.hold_band(m, (2400.0, 4800.0))
    assert set(h[:11]) == {11.0} and set(h[20:]) == {21.0} and h[15] == 16
    with pytest.raises(ValueError):
        fdw.hold_band(m, (4800.0, 2400.0))
