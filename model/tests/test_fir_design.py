"""Tests of the filter design (model/fir_design.py) and its checks (model/fir_verify.py) on a
synthetic room, where the right answer is known."""

from __future__ import annotations

import numpy as np
import pytest
from scipy.signal import firwin

from model import eq_iir as iir
from model import fir_design as fd
from model import fir_verify as fv
from model import meas, sim_room
from model.fir_design import FF, GRID


def positions(n, **kw):
    room, spk, mics = sim_room.listening_room(n, **kw)
    out = []
    for i, m in enumerate(mics):
        irs = [room.ir(s, m) for s in spk]
        out.append(fd.Position(irs, [meas.arrival(x) for x in irs], f"p{i}", 1.0 if i else 2.0))
    return out


@pytest.fixture(scope="module")
def ps():
    return positions(5)


@pytest.fixture(scope="module")
def d(ps):
    return fd.design(ps, port_hz=40.0)


@pytest.fixture(scope="module")
def v(d, ps):
    return fv.Verify(d, ps)


def anechoic(faults=(), gain=0.0, delay=400.0, crossover=1800.0, port=40.0, n=1 << 15):
    s = sim_room.Speaker((0, 0, 0), gain, port, crossover, list(faults))
    f = np.fft.rfftfreq(n, 1 / fd.FS)
    return np.fft.irfft(s.response(f) * np.exp(-2j * np.pi * f / fd.FS * (sim_room.PRE + delay)), n)


# --- the whole design --------------------------------------------------------------------------------

def test_all_checks_pass(d, v):
    assert set(d.variants) == {"min", "B", "A", "align"}
    bad = [(n, g.name, g.text) for n in d.variants for g in v.gates(n) if not g.ok]
    assert not bad


def test_every_position_gains_without_knowing_it(ps):
    r = fv.leave_one_out(ps, port_hz=40.0)
    assert len(r) == 2 * len(ps) and all(after < before for _, _, before, after in r)


def test_nothing_where_nothing_belongs(d):
    for c in (0, 1):
        assert np.all(d.level[c][GRID < d.f_lo] == 0) and np.all(np.abs(d.level[c][GRID > 17000]) < 0.05)
        assert d.f_lo >= 40 * 2 ** (1 / 3) - 0.01 and all(g < 0 for *_, g in d.cuts[c])


def test_variants_have_one_magnitude(d, v):
    k = (GRID > 60) & (GRID < 15000)
    for c in (0, 1):
        a = v.level("min", c)
        for n in "AB":
            assert np.abs(v.level(n, c) - a)[k].max() < 0.35, n


def test_no_port_no_variant_a(ps):
    e = fd.design(ps)
    assert "A" not in e.variants and "min" in e.variants
    assert e.high_pass_hz is None and max(g[GRID <= fd.SAFE_PORT].max() for g in e.level) == 0
    assert all(g.ok for g in fv.Verify(e, ps).gates("min") if g.name == "bass")


def test_less_boost(ps):
    e = fd.design(ps, port_hz=40.0, max_boost=2.0, firs=False)
    assert max(g.max() for g in e.level) <= 2.0 and not e.variants
    with pytest.raises(fd.DesignError):
        fd.design(ps, max_boost=9.0, firs=False)


def test_a_silent_bass_and_a_far_speaker_are_refused():
    x = anechoic(port=600.0)
    with pytest.raises(fd.DesignError, match="bass"):
        fd.design([fd.Position([x, x], [sim_room.PRE + 400] * 2)])
    x = anechoic()
    with pytest.raises(fd.DesignError, match="5 ms"):
        fd.design([fd.Position([x, np.roll(x, 400)], [5200, 5600])])


# --- known faults of a speaker without a room -----------------------------------------------------------

def test_known_faults_are_taken_back():
    """Speakers with a peak and a dip, 1.5 dB and 20 samples apart: the correction is their inverse."""
    fa, fb = [(3000.0, 1.0, 2.5)], [(3000.0, 1.0, 2.5), (6000.0, 1.5, -2.0)]
    ps = [fd.Position([anechoic(fa), anechoic(fb, -1.5, 420.0)], [sim_room.PRE + 400.0, sim_room.PRE + 420.0])]
    e = fd.design(ps, port_hz=40.0, few_ok=True)
    assert e.delay == [pytest.approx(1044), pytest.approx(1024)] and e.target.gain[0] == pytest.approx(-1.4, abs=0.2)
    w = fv.Verify(e, ps)
    k = (GRID > 1500) & (GRID < 10000)
    out = [np.fft.rfft(p, fd.N_FFT) * w.response("min", c) for c, p in enumerate(ps[0].ir)]
    lv = [np.interp(GRID, FF, 20 * np.log10(np.abs(x) + 1e-12))[k] for x in out]
    assert np.abs(lv[0] - lv[1]).max() < 0.4                    # equal
    assert all(np.ptp(x) < 1.3 for x in lv)                     # and flat (they were 3 and 4.5 dB)
    assert abs(e.crossover[0].hz / 1800 - 1) < 0.08 and e.crossover[0].ok


def test_variants_linearize_the_phase():
    ps = [fd.Position([anechoic()] * 2, [sim_room.PRE + 400.0] * 2)]
    e = fd.design(ps, port_hz=40.0, crossover_hz=1800.0)
    f = fd.fdw.log_grid(280.0, 8000.0, 12)
    eq = np.fft.irfft(fd.bands_response(e.bands[0], FF), fd.N_FFT)[:16384]
    spread = {}
    for n in ("min", "B", "A"):
        h = np.convolve(np.convolve(ps[0].ir[0][4000:12000], e.variants[n].taps[:, 0]), eq)
        spread[n] = np.ptp(fd.fdw.group_delay(h, f, 1200.0 + 1024.0)) * 1e3
    assert spread["min"] > 0.5 and spread["B"] < spread["min"] - 0.15 and spread["A"] < 0.25, spread     # (the fade at 70 to 100 Hz)


# --- the parts ------------------------------------------------------------------------------------------------

def test_modal_cuts_find_the_modes():
    want = [(35.0, 8.0, 9.0), (62.0, 12.0, 6.0), (120.0, 6.0, 5.0)]
    x = sum(fd._peak_db(np.array([np.log(f), np.log(q), g]), GRID) for f, q, g in want)
    got = fd.modal_cuts(x, 20.0, 200.0)
    assert len(got) == 3
    for (f, q, g), (fw, qw, gw) in zip(got, want):
        assert f == pytest.approx(fw, rel=0.01) and q == pytest.approx(qw, rel=0.15) and g == pytest.approx(-gw, abs=0.6)
    assert fd.modal_cuts(-x, 20.0, 200.0) == [] and fd.modal_cuts(x * 0.2, 20.0, 200.0) == []


def test_narrow_dips_stay_and_no_position_loses():
    dip = fd._peak_db(np.array([np.log(300.0), np.log(12.0), -12.0]), GRID)
    zero = np.zeros(len(GRID))
    g = fd.correction(dip, [dip], zero, 40.0)
    assert (g - fd.log_smooth(g, 1)).max() < fd.MAX_NARROW + 0.2 and g.max() < 5.0      # of 12 dB
    over = np.full(len(GRID), 5.0)                          # 5 dB too loud on average, one seat is not
    g = fd.correction(over, [over, zero], zero, 40.0)
    k = (GRID > 80) & (GRID < 600)
    assert -fd.WORSE - 0.01 <= g[k].min() and fd.correction(over, [over], zero, 40.0)[k].min() < -4.9
    k = (GRID > 2000) & (GRID < 8000)                       # and where the direct sounds differ, nothing
    assert np.abs(fd.correction(over, [over], np.full(len(GRID), 3.0), 40.0))[k].max() < 0.05


def test_bands_are_the_box_s():
    b = [{"type": "peak", "f": 100.0, "q": 2.0, "gain_db": -6.0}, {"type": "high_pass", "f": 20.0, "q": 0.7}]
    y = np.asarray(iir.float_cascade([iir.stage_words(iir.design(x["type"], x["f"], x["q"], x.get("gain_db", 0.0))) for x in b],
                                     np.eye(1, 48000)[0]))
    assert np.abs(np.fft.rfft(y)[100]) == pytest.approx(np.abs(fd.bands_response(b, np.array([100.0])))[0], abs=1e-6)


# --- pre-ringing ----------------------------------------------------------------------------------------------

def worst(h, delay):
    return max(e for _, e in fv.pre_ringing(h, delay))


def shifted(phase, delay=1024):
    return np.fft.irfft(np.exp(1j * phase) * np.exp(-2j * np.pi * FF / fd.FS * delay), fd.N_FFT)[:8192]


def test_pre_ringing_passes_the_harmless():
    assert worst(np.eye(1, 8192, 1024)[0], 1024) < -100
    from scipy.signal import lfilter  # noqa: PLC0415
    b = iir.peak(100.0, 4.0, 6.0)
    assert worst(np.r_[np.zeros(1024), lfilter(b.b, b.a, np.eye(1, 7168)[0])], 1024) < -60     # minimum phase
    for fx in (300.0, 1800.0, 3000.0):
        assert worst(shifted(-fd.crossover_phase(FF, fx)), 1024) < fv.PRE_LIMIT_DB, fx


def test_pre_ringing_finds_the_harmful():
    echo = np.eye(1, 8192, 1024)[0] + 0.05 * np.eye(1, 8192, 1024 - 240)[0]
    assert worst(echo, 1024) > fv.PRE_LIMIT_DB
    low = np.r_[firwin(4095, 100, fs=48000), np.zeros(4097)]
    assert worst(low, 2047) > -10
    for f0 in (200.0, 1000.0):                              # a resonance undone by its mirror image
        x = FF / f0
        assert worst(shifted(2 * np.arctan2(x / 8, 1 - x * x)), 1024) > -15, f0


# --- what a review found, 2026-12-30 -----------------------------------------------------------------------

def test_a_deep_mode_is_not_the_speakers_range():
    """A resonance of the room at 27 Hz must not let the filter boost below the port (37 Hz)."""
    room = sim_room.Room((6.51, 4.71, 2.61))
    spk = [sim_room.Speaker((0.9, y, 1.0), port_hz=37.0) for y in (1.3, 3.4)]
    ps = []
    for dy in (0.0, -0.25, 0.25):
        irs = [room.ir(s, (4.6, 2.35 + dy, 1.05)) for s in spk]
        ps.append(fd.Position(irs, [meas.arrival(x) for x in irs]))
    for kw in ({}, {"port_hz": 37.0}):
        e = fd.design(ps, **kw)
        w = fv.Verify(e, ps)
        for c in (0, 1):
            assert w.level("min", c)[(GRID >= 10) & (GRID <= 37)].max() < 0.3, kw


def test_the_bass_check_fails_for_a_boost_below_the_port(d, ps):
    import copy  # noqa: PLC0415
    e = copy.deepcopy(d)
    e.high_pass_hz = 15.0
    e.variants["min"].bands = [[{"type": "peak", "f": 32.0, "q": 1.0, "gain_db": 5.0}]] * 2
    assert any(not g.ok for g in fv.Verify(e, ps).gates("min") if g.name == "bass")


def test_a_speaker_the_wrong_way_round(ps):
    assert not any(fd.inverted(p) for p in ps)
    bad = fd.Position([ps[0].ir[0], -ps[0].ir[1]], ps[0].at, "main")
    with pytest.raises(fd.DesignError, match="wrong way"):
        fd.design([bad, *ps[1:]])


def test_few_positions_leave_the_top_alone(ps):
    e = fd.design(ps[:1], port_hz=40.0, firs=False)
    assert max(np.abs(g[GRID > 1400]).max() for g in e.level) < 0.05


def test_the_positions_limit_survives_the_smoothing():
    """A strong boost beside a frequency where one seat allows none."""
    over = np.where((GRID > 110) & (GRID < 160), -12.0, 0.0)
    seat = np.where((GRID > 85) & (GRID < 110), 0.6, over)
    g = fd.correction(over, [over, seat], np.zeros(len(GRID)), 40.0)
    assert g[(GRID > 86) & (GRID < 109)].max() <= fd.WORSE + 0.01


def test_weak_bass_is_no_missing_speaker():
    from scipy.signal import lfilter  # noqa: PLC0415
    b = iir.low_shelf(150.0, 0.7, -7.0)
    x = lfilter(b.b, b.a, anechoic())
    e = fd.design([fd.Position([x, x], [sim_room.PRE + 400.0] * 2)], port_hz=40.0, firs=False)
    assert e.target.f_ext < 60
