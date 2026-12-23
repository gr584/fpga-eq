"""Tests of model/biquad.py: the RBJ filter designs in double precision (the EQ's
quantization and engine are tested in model/tests/test_eq_iir.py)."""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy.signal import freqz

from model import biquad as bq

FS = 48000


def _db(b: bq.Biquad, f) -> np.ndarray:
    _, h = freqz(b.b, b.a, worN=np.atleast_1d(np.asarray(f, dtype=float)), fs=FS)
    return 20 * np.log10(np.abs(h))


@pytest.mark.parametrize("f,q,g", [(31, 6, -9), (100, 1, 6), (1000, 0.7, -12), (12000, 2, 3)])
def test_peak_gain_at_f0(f, q, g):
    b = bq.peak(f, q, g)
    assert _db(b, f)[0] == pytest.approx(g, abs=1e-6)
    assert abs(_db(b, [5, 23900])).max() < abs(g) * 0.05 + 0.01 or f > 10000


def test_shelves_and_passes():
    ls = bq.low_shelf(120, 0.7, 6)
    hs = bq.high_shelf(5000, 0.7, -4)
    assert _db(ls, 1)[0] == pytest.approx(6, abs=0.01)
    assert _db(ls, 20000)[0] == pytest.approx(0, abs=0.01)
    assert _db(hs, 23999)[0] == pytest.approx(-4, abs=0.01)
    assert _db(hs, 10)[0] == pytest.approx(0, abs=0.01)
    s2 = 1 / math.sqrt(2)
    assert _db(bq.low_pass(1000, s2), 1000)[0] == pytest.approx(-3.0103, abs=1e-3)
    assert _db(bq.high_pass(20, s2), 20)[0] == pytest.approx(-3.0103, abs=1e-3)
    assert _db(bq.notch(50, 10), 50)[0] < -120
    ap = _db(bq.all_pass(500, 0.7), [20, 500, 5000, 20000])
    assert np.allclose(ap, 0, atol=1e-9)


def test_design_rejects_bad_input():
    with pytest.raises(ValueError):
        bq.peak(0, 1, 3)
    with pytest.raises(ValueError):
        bq.peak(24000, 1, 3)
    with pytest.raises(ValueError):
        bq.low_pass(100, 0)
    assert bq.design("peak", 63, 4, -5) == bq.peak(63, 4, -5)
    assert bq.design("notch", 50, 20) == bq.notch(50, 20)
