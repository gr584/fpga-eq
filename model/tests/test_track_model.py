"""Tests of the asrc_track reference model (model/track_model.py).

The VHDL is checked bit-exactly against this model by the VUnit post_check in
sim/tb/track/vunit_cfg.py; these tests check the model's behaviour and numbers.
"""

import random

import numpy as np
import pytest

from model.track_model import (
    CLK_HZ, Source, TrackModel, TrackParams, corner_hz, divide_restoring, make_stimulus,
    position_errors, run_case,
)

FAST = TrackParams(kp_last=10, dwell_ofs=1)


def final_gear_s(fs: float, prm: TrackParams) -> float:
    n = (1 << prm.init_log2) + sum(1 << (k + prm.dwell_ofs) for k in range(prm.kp_first, prm.kp_last))
    return n / fs


def test_divider_is_floor_division():
    rng = random.Random(1)
    for _ in range(2000):
        p16 = rng.randrange(512 << 16, 4096 << 16)
        n = rng.randrange(0, 32 * p16)
        assert divide_restoring(n, p16) == (n << 24) // p16


@pytest.mark.parametrize("fs", [32000.0, 44100.0, 48000.0, 96000.0])
@pytest.mark.parametrize("ppm", [-1000.0, 0.0, 1000.0])
def test_lock_within_30ms_and_error_below_001(fs, ppm):
    r = run_case(fs, ppm, jitter_ns=2.0, duration_s=0.04)
    assert r.lock_ms is not None and r.lock_ms < 30.0
    assert r.max_err_locked < 0.01
    assert r.n_unlock == 0


@pytest.mark.parametrize("fs,ppm", [(32000.0, -1000.0), (32000.0, -300.0), (44100.0, 450.0),
                                    (44100.0, 1000.0), (48000.0, -300.0), (48000.0, 0.5)])
def test_final_gear_jitter_below_minus_100_db(fs, ppm):
    """Default (hardware) gears, 2 ns RMS source jitter + timestamp rounding."""
    prm = TrackParams()
    dur = 4 * 2.0 ** (prm.kp_last + prm.dwell_ofs) / fs + 0.05
    r = run_case(fs, ppm, jitter_ns=2.0, duration_s=dur)
    assert r.final_gear_ms is not None
    assert r.max_err_locked < 0.01 and r.n_unlock == 0
    # 20 log10(2 pi 20 kHz sigma_t) < -104 dB  <=>  sigma_t < 50 ps
    assert r.rms_final / fs < 50e-12
    assert r.sideband_db < -104.0


def test_jitter_corner_is_about_1_to_3_hz():
    prm = TrackParams()
    for fs in (32000.0, 44100.0, 48000.0, 96000.0):
        fc, peak = corner_hz(prm.kp_last, 2 * prm.kp_last + prm.ki_ofs, fs)
        assert 0.8 < fc < 3.0
        assert peak < 2.5


def test_timebase_wrap_is_transparent():
    """Same stimulus with the timebase starting at 0 and just before 2^32."""
    src = Source(44100.0, 300.0, 2.0)
    outs = []
    for tb0 in (0, (1 << 32) - 1_000_000):
        samples, ticks, _ = make_stimulus(src, 0.05, tb0=tb0, seed=3)
        outs.append([(o.cycle, o.rd_idx, o.rd_frac, o.locked, o.period)
                     for o in TrackModel(FAST).run(samples, ticks, [(200, 1)])])
    assert outs[0] == outs[1]
    assert any(o[3] for o in outs[0])


def test_rd_latency_is_fixed():
    src = Source(48000.0, 0.0, 2.0)
    samples, ticks, _ = make_stimulus(src, 0.01)
    outs = TrackModel().run(samples, ticks, [(200, 1)])
    assert all(o.cycle - o.tick_cycle == TrackParams().l_div for o in outs)
    assert TrackParams().l_div <= 64


@pytest.mark.parametrize("fs,p0,p1", [(48000.0, 0.0, 500.0), (32000.0, 1000.0, -1000.0)])
def test_rate_step_relocks(fs, p0, p1):
    prm = TrackParams()
    ks = int((final_gear_s(fs, prm) + 0.02) * fs)
    r = run_case(fs, p0, 2.0, duration_s=final_gear_s(fs, prm) + 0.08, steps=[(ks, p1)])
    t_step = Source(fs, p0).times(ks + 1)[ks]
    lk = np.array([o.locked for o in r.outs], dtype=bool)
    cyc = np.array([o.cycle for o in r.outs])
    rises = cyc[1:][np.diff(lk.astype(int)) > 0]
    rises = rises[rises > t_step]
    assert lk[-1]
    assert len(rises) >= 1 and (rises[-1] - t_step) / CLK_HZ < 0.03
    assert np.nanmax(np.abs(r.err[lk])) < 0.01


def _newest_at(samples, cycles):
    """Index (mod 256) and count of the newest sample delivered before each cycle."""
    sc = np.array([c for c, _, _ in samples])
    j = np.searchsorted(sc, cycles, side="left") - 1
    return j


def test_dropout_unlocks_holds_then_relocks():
    """40 samples missing (source stalls): the extrapolated read point would run into
    unwritten data, so the tracker unlocks and holds the read point G_MARGIN+ samples
    behind the newest real sample, then re-acquires."""
    prm = FAST
    fs = 44100.0
    k0 = int(0.02 * fs)
    src = Source(fs, -500.0, 2.0)
    samples, ticks, (t, _) = make_stimulus(src, 0.05, drop=(k0, k0 + 40))
    outs = TrackModel(prm).run(samples, ticks, [(200, 1)])
    err = position_errors(outs, t, prm.delay)
    lk = np.array([o.locked for o in outs], dtype=bool)
    assert np.sum(np.diff(lk.astype(int)) < 0) == 1 and lk[-1]
    assert np.nanmax(np.abs(err[lk])) < 0.01
    # the read point never comes closer than G_MARGIN to the newest delivered sample
    cyc = np.array([o.tick_cycle for o in outs])
    j = _newest_at(samples, cyc)
    ok = j >= 300
    newest = np.array([samples[x][2] for x in j])
    dist = (newest - np.array([o.rd_idx for o in outs])) % 256
    assert np.all(dist[ok] >= prm.margin) and np.all(dist[ok] <= prm.delay + 1)
    # during the gap (no new samples since the unlock) the read point is frozen at
    # newest - G_DELAY with no fraction
    first_after = next(c for c, _, i in samples if c > t[k0])          # first sample after the gap
    unl = [o for o, c in zip(outs, cyc) if not o.locked and t[k0] < c < first_after]
    assert unl, "the tracker must unlock before samples resume"
    assert all(o.rd_frac == 0 for o in unl)
    assert len({o.rd_idx for o in unl}) == 1


def test_enable_low_unlocks_and_reacquires():
    prm = FAST
    src = Source(48000.0, 100.0, 2.0)
    samples, ticks, (t, _) = make_stimulus(src, 0.04)
    off, on = int(0.015 * CLK_HZ), int(0.016 * CLK_HZ)
    outs = TrackModel(prm).run(samples, ticks, [(200, 1), (off, 0), (on, 1)])
    lk = np.array([o.locked for o in outs], dtype=bool)
    cyc = np.array([o.cycle for o in outs])
    assert lk[cyc < off].any()
    assert not lk[(cyc >= off) & (cyc < on)].any()
    rises = cyc[1:][np.diff(lk.astype(int)) > 0]
    assert len(rises) == 2 and (rises[1] - on) / CLK_HZ < 0.03
    err = position_errors(outs, t, prm.delay)
    assert np.nanmax(np.abs(err[lk])) < 0.01


def test_phase_jump_restarts():
    """A 2000-clock timing jump (>= 512) restarts acquisition and relocks."""
    fs, ppm = 48000.0, 100.0
    src = Source(fs, ppm, 2.0)
    samples, ticks, _ = make_stimulus(src, 0.04)
    k0 = int(0.02 * fs)
    samples = [(c + (2000 if i >= k0 else 0), (s + (2000 if i >= k0 else 0)) % (1 << 32), x)
               for i, (c, s, x) in enumerate(samples)]
    outs = TrackModel(FAST).run(samples, ticks, [(200, 1)])
    lk = np.array([o.locked for o in outs], dtype=int)
    assert np.sum(np.diff(lk) < 0) == 1 and lk[-1] == 1


def test_bad_input_period_never_locks():
    """192 kHz-like (period 512 clocks is the lower bound) and 20 kHz are rejected."""
    for fs in (200000.0, 20000.0):
        r = run_case(fs, 0.0, 0.0, duration_s=0.02, latency=100)
        assert r.lock_ms is None


def test_index_gap_restarts():
    """A skipped buffer index (datapath restarted / sample lost) restarts acquisition."""
    src = Source(48000.0, -200.0, 2.0)
    samples, ticks, _ = make_stimulus(src, 0.04)
    k0 = int(0.02 * 48000)
    samples = [(c, s, (i + 5) % 256 if n >= k0 else i) for n, (c, s, i) in enumerate(samples)]
    outs = TrackModel(FAST).run(samples, ticks, [(200, 1)])
    lk = np.array([o.locked for o in outs], dtype=int)
    assert np.sum(np.diff(lk) < 0) == 1 and lk[-1] == 1
