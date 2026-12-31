"""latency_clock.py's analysis on made-up cards with a known latency (no hardware)."""

import numpy as np
import pytest

import latency as lt
import latency_clock as lc

FS = lc.FS


def rows(rng, start, rate, first_frame_at, n, burst):
    """Readings every 0.3 ms or so of a DMA that moves in bursts and is read late at times."""
    t = start + np.cumsum(3e-4 + rng.exponential(5e-5, n))
    pos = np.floor((t - first_frame_at) * rate / burst) * burst
    return np.column_stack([t, pos, np.zeros(n), np.full(n, 3e-6)])


@pytest.mark.parametrize("latency", [49.7, 1073.8, 4146.5])
@pytest.mark.parametrize("ppm", [(18.0, -2.0), (-60.0, 40.0)])
def test_finds_a_known_latency(latency, ppm):
    rng = np.random.default_rng(3)
    x = lt.noise(5.0, FS, seed=5)
    fp, fr = (FS * (1 + p * 1e-6) for p in ppm)
    t_play, t_rec = 1000.0100, 1000.0031              # when frame 0 passes each card's memory
    n = int(3.5 * FS)
    # recorded frame f passes at t_rec + f / fr and holds what was played `latency` output samples before
    at = (t_rec - t_play + np.arange(n) / fr - latency / FS) * fp
    t = np.arange(len(x))
    k = np.clip(np.floor(at).astype(int), 40, len(x) - 41)      # windowed-sinc interpolation
    y = np.zeros((n, 2))
    for j in range(-32, 33):
        u = at - (k + j)
        y += (np.sinc(u) * np.cos(np.pi * u / 68) ** 2)[:, None] * x[t[k + j]]
    y[at < 40] = 0
    play = rows(rng, 1000.06, fp, t_play, 9000, 1)
    rec = rows(rng, 1000.06, fr, t_rec, 9000, 4)
    r = lc.total(play, rec, np.rint(y).astype(np.int32), x.astype(float))
    assert r["samples"] == pytest.approx(latency, abs=0.3)
    assert r["wander"] < 0.1
    assert r["ppm"] == pytest.approx(ppm, abs=1.0)


def test_refuses_a_stalled_card():
    rng = np.random.default_rng(4)
    play, rec = (rows(rng, 1000.06, FS, 1000.0, 9000, 1) for _ in range(2))
    rec[6000:, 1] -= 762
    with pytest.raises(lt.Failed, match="stalled"):
        lc.total(play, rec, np.zeros((FS * 3, 2), np.int32), lt.noise(4.0, FS).astype(float))


def test_parse_is_the_c_programs_layout():
    a, b, y = np.arange(8.0).reshape(2, 4), np.arange(12.0).reshape(3, 4), np.array([[256, -256], [512, 0]], "<i4")
    raw = np.array([2, 3, 2], "<i8").tobytes() + a.astype("<f8").tobytes() + b.astype("<f8").tobytes() + y.tobytes()
    p, r, z = lc.parse(raw)
    assert (p == a).all() and (r == b).all() and z.tolist() == [[1, -1], [2, 0]]
