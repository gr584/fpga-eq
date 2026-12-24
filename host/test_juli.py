"""Tests of the analysis helpers in juli.py (no test bed needed).

    uv run pytest host/test_juli.py
"""

import sys
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import juli  # noqa: E402

FS = 48000


def _sweep(n_sweeps: int, seconds: float, f_lo: float, f_hi: float, seed: int = 1,
           ph0: float = 0.3):
    """A phase-continuous log sweep at -1 dBFS that restarts every `seconds`, with a few
    LSB of noise, and the restart indices."""
    n = int(seconds * FS)
    t = (np.arange(n_sweeps * n) % n) / n
    f = f_lo * (f_hi / f_lo) ** t
    ph = 2 * np.pi * np.cumsum(f) / FS + ph0
    rng = np.random.default_rng(seed)
    x = np.round(7e6 * np.sin(ph)) + rng.normal(0, 3.0, len(ph))
    return x, [k * n for k in range(1, n_sweeps)]


def test_sweep_starts_found_once_each():
    x, true = _sweep(4, 0.5, 20.0, 20000.0)
    got = juli.sweep_starts(x)
    assert len(got) == len(true)
    assert all(abs(g - t) <= 4 for g, t in zip(got, true))


def test_sweep_starts_15k_and_restart_phases():
    """15 kHz top (32 kHz source rate); the phase at the restart decides whether the
    restart itself makes a crossing."""
    for seed, ph0 in ((2, 0.0), (3, 1.0), (4, 2.5), (5, 4.0)):
        x, true = _sweep(3, 0.4, 20.0, 15000.0, seed, ph0)
        got = juli.sweep_starts(x)
        assert len(got) == len(true) and all(abs(g - t) <= 4 for g, t in zip(got, true))


def test_no_starts_in_tones():
    t = np.arange(FS) / FS
    for f in (20.0, 25.0, 1000.0, 19000.0):
        x = np.round(7e6 * np.sin(2 * np.pi * f * t)) + np.random.default_rng(5).normal(0, 3.0, FS)
        assert juli.sweep_starts(x) == []


def test_only_the_first_long_interval_counts():
    """After a restart the first few slow half periods also have a short interval within
    the 5 before them; only the first one is the start (the bug of the first version,
    found on hardware: starts every ~900 samples after each restart)."""
    x, true = _sweep(2, 1.0, 20.0, 20000.0)
    s = np.signbit(x)
    c = np.nonzero(s[1:] != s[:-1])[0] + 1
    iv = np.diff(c)
    k = int(np.searchsorted(c, true[0]))
    # the rule of the first version would also take the next long intervals
    assert np.sum((iv[k:k + 4] > 20) & [np.any(iv[max(0, i - 5):i] < 8) for i in range(k, k + 4)]) >= 2
    got = juli.sweep_starts(x)
    assert len(got) == 1 and abs(got[0] - true[0]) <= 4


def test_max_zero_run():
    a = np.array([1, 0, 0, 0, 5, 0, 0])
    b = np.array([0, 0, 0, 0, 0, 0, 3])
    assert juli.max_zero_run(a, b) == 3
    assert juli.max_zero_run(np.ones(4), np.zeros(4)) == 0
    assert juli.max_zero_run(np.zeros(5), np.zeros(5)) == 5


def test_drop_keeps_frame_numbers():
    """A recording that frees what was checked still returns the right frames."""
    import threading
    r = juli.JuliRec.__new__(juli.JuliRec)
    x = np.arange(2000, dtype="<i4").reshape(-1, 2) << 8
    r.buf, r.lock, r.cut, r.base = bytearray(x.tobytes()), threading.Lock(), 0, 100
    assert r.frames() == 900
    want = r.get(400, 500)
    r.drop(300)
    r.drop(200)                             # already gone: nothing happens
    assert r.frames() == 900 and len(r.buf) == 600 * 8
    for a, b in zip(r.get(400, 500), want):
        assert np.array_equal(a, b)
    with pytest.raises(ValueError):
        r.get(299, 500)
