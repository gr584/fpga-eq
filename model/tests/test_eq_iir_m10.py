"""Tests of model/eq_iir_m10.py (the MAX1000's IIR EQ): filter design, quantization, and
the fixed-point engine.

The quality figures (error against the same cascade in double precision) are printed
with `uv run pytest -s model/tests/test_eq_iir_m10.py` and recorded in docs/max1000-eq-iir.md.
"""

from __future__ import annotations

import math
import random
import zlib

import numpy as np
import pytest
from scipy.signal import freqz

from model import eq_iir_m10 as eq

FS = 48000
FS_MAX = (1 << 23) - 1


def _db(bq: eq.Biquad, f) -> np.ndarray:
    _, h = freqz(bq.b, bq.a, worN=np.atleast_1d(np.asarray(f, dtype=float)), fs=FS)
    return 20 * np.log10(np.abs(h))


def _tone(f: float, n: int, dbfs: float = -1.0) -> np.ndarray:
    a = 10 ** (dbfs / 20) * FS_MAX
    return np.round(a * np.sin(2 * np.pi * f * np.arange(n) / FS)).astype(np.int64)


# --- design ----------------------------------------------------------------------------

@pytest.mark.parametrize("f,q,g", [(31, 6, -9), (100, 1, 6), (1000, 0.7, -12), (12000, 2, 3)])
def test_peak_gain_at_f0(f, q, g):
    bq = eq.peak(f, q, g)
    assert _db(bq, f)[0] == pytest.approx(g, abs=1e-6)
    assert abs(_db(bq, [5, 23900])).max() < abs(g) * 0.05 + 0.01 or f > 10000


def test_shelves_and_passes():
    ls = eq.low_shelf(120, 0.7, 6)
    hs = eq.high_shelf(5000, 0.7, -4)
    assert _db(ls, 1)[0] == pytest.approx(6, abs=0.01)
    assert _db(ls, 20000)[0] == pytest.approx(0, abs=0.01)
    assert _db(hs, 23999)[0] == pytest.approx(-4, abs=0.01)
    assert _db(hs, 10)[0] == pytest.approx(0, abs=0.01)
    s2 = 1 / math.sqrt(2)
    assert _db(eq.low_pass(1000, s2), 1000)[0] == pytest.approx(-3.0103, abs=1e-3)
    assert _db(eq.high_pass(20, s2), 20)[0] == pytest.approx(-3.0103, abs=1e-3)
    assert _db(eq.notch(50, 10), 50)[0] < -120
    ap = _db(eq.all_pass(500, 0.7), [20, 500, 5000, 20000])
    assert np.allclose(ap, 0, atol=1e-9)


def test_design_rejects_bad_input():
    with pytest.raises(ValueError):
        eq.peak(0, 1, 3)
    with pytest.raises(ValueError):
        eq.peak(24000, 1, 3)
    with pytest.raises(ValueError):
        eq.low_pass(100, 0)
    assert eq.design("peak", 63, 4, -5) == eq.peak(63, 4, -5)
    assert eq.design("notch", 50, 20) == eq.notch(50, 20)


# --- quantization ----------------------------------------------------------------------

def test_coef_range():
    assert eq.q_coef(-4.0) == -(1 << 31)
    assert eq.q_coef(4.0 - 2 ** -29) == (1 << 31) - 1
    with pytest.raises(ValueError):
        eq.q_coef(4.0)
    with pytest.raises(ValueError):
        eq.q_coef(-4.0 - 2 ** -28)
    # the largest boosts the cookbook makes still fit (|b| < 4 up to +12 dB)
    for bq in (eq.peak(20000, 0.3, 12), eq.high_shelf(15000, 0.5, 12),
               eq.low_shelf(30, 0.5, 12), eq.peak(20, 0.1, 12)):
        eq.stage_words(bq)
    assert eq.gain_word(1.0) == eq.UNITY_GAIN == 1 << 20
    assert eq.gain_word_db(-6.0206) == pytest.approx(1 << 19, abs=1)


@pytest.mark.parametrize("bq", [eq.peak(20, 10, -12), eq.peak(25, 8, 6), eq.low_shelf(30, 0.7, 6),
                                eq.high_pass(15, 0.707), eq.notch(50, 30), eq.peak(15000, 4, -6)])
def test_quantized_response(bq):
    """32-bit coefficients keep the response within 0.02 dB (20 Hz .. 20 kHz) even for
    the low-frequency, high-Q filters whose poles sit closest to z = 1 (worst: 0.009 dB
    at 20 Hz for the 20 Hz Q 10 peak)."""
    f = np.geomspace(20, 20000, 400)
    q = eq.words_biquad(eq.stage_words(bq))
    d = np.abs(_db(q, f) - _db(bq, f))
    if bq.b0 == eq.notch(50, 30).b0:
        d = d[np.abs(f - 50) > 2]          # the null itself: both are far below -100 dB
    print(f"{bq}: max quantization error {d.max():.4f} dB")
    assert d.max() < 0.02


# --- RAM layout ------------------------------------------------------------------------

def test_layout():
    w = eq.bank_writes(1, eq.ChannelEq(), eq.ChannelEq(), 4)
    addrs = [a for a, _ in w]
    assert len(addrs) == len(set(addrs)) == 2 * (16 * 5 + 1)
    assert all(256 <= a < 512 for a in addrs)
    assert eq.coef_addr(1, 1, 15, 5, 4) == 0b1_1_1111_101
    assert eq.coef_addr(0, 1, 0, eq.K_GAIN, 4) == 128 + 5
    init = eq.coef_ram_init(4)
    for bank in (0, 1):
        for ch in (0, 1):
            for s in range(16):
                base = eq.coef_addr(bank, ch, s, 0, 4)
                assert init[base:base + 5] == list(eq.IDENTITY)
                assert init[base + 5] == (eq.UNITY_GAIN if s == 0 else 0)
                assert init[base + 6:base + 8] == [0, 0]
    with pytest.raises(ValueError):
        eq.bank_writes(0, eq.ChannelEq([eq.IDENTITY] * 3), eq.ChannelEq(), 1)


# --- engine ----------------------------------------------------------------------------

def test_bank_image_and_crc():
    """The upload image: address order ch & stage & k, unused words 0, the words as
    unsigned 32-bit values; its CRC is zlib's over the little-endian bytes."""
    st = eq.stage_words(eq.peak(1000, 1, -6))
    a = eq.ChannelEq([st], eq.gain_word_db(-6))
    b = eq.ChannelEq([eq.IDENTITY, st])
    img = eq.bank_image(a, b)
    assert len(img) == 256
    assert img[0:5] == [w & 0xFFFFFFFF for w in st]
    assert img[5] == eq.gain_word_db(-6) and img[6] == img[7] == 0
    assert img[8:13] == list(eq.IDENTITY) and img[13] == 0       # stage 1: no gain word
    assert img[128:133] == list(eq.IDENTITY) and img[133] == eq.UNITY_GAIN
    assert img[136:141] == [w & 0xFFFFFFFF for w in st]
    # the image is the bank half of the RAM: bank_writes at bank 1 hits the same words
    mem = eq.coef_ram_init()
    for ad, w in eq.bank_writes(1, a, b):
        mem[ad] = w & 0xFFFFFFFF
    assert [x & 0xFFFFFFFF for x in mem[256:]] == img
    assert eq.bank_crc([0x34333231, 0x38373635]) == zlib.crc32(b"12345678")
    assert eq.bank_crc(img) != eq.bank_crc(img[::-1])
    small = eq.bank_image(eq.ChannelEq(), eq.ChannelEq(), stage_log2=1)
    assert len(small) == 32 and small[5] == small[21] == eq.UNITY_GAIN


def test_eq_ctl_model():
    """The command layer's rules (max1000/rtl/eq/eq_ctl_m10.vhd)."""
    m = eq.EqCtl(stage_log2=1)
    assert (m.bank, m.bypass, m.open, m.crc, m.commits) == (0, True, False, 0, 0)
    assert m.word(1) == (False, None) and not m.commit(eq.bank_crc([]))
    w = list(range(100, 132))
    m.start(clear=True)
    assert [m.word(x)[1] for x in w] == list(range(32, 64))     # into bank 1 (shadow)
    assert not m.commit(eq.bank_crc(w) ^ 1) and not m.open and m.bank == 0
    m.start()
    for x in w:
        m.word(x)
    assert m.word(5) == (False, None) and not m.open            # one too many: closed
    assert not m.commit(eq.bank_crc(w))
    m.start()
    for x in w[:-1]:
        m.word(x)
    assert not m.commit(eq.bank_crc(w[:-1]))                    # one short
    m.start()
    for x in w:
        m.word(x)
    assert m.commit(eq.bank_crc(w)) and m.bank == 1 and m.crc == eq.bank_crc(w)
    assert m.commits == 1 and not m.open
    m.start()
    assert m.word(7) == (True, 0)                               # now into bank 0
    assert m.set_bypass(False) and not m.bypass


def test_identity_and_bypass_are_exact():
    rng = random.Random(1)
    e = eq.EqIir(2)
    xs = [FS_MAX, -FS_MAX - 1, 0, 1, -1] + [rng.randint(-FS_MAX - 1, FS_MAX) for _ in range(200)]
    for i, x in enumerate(xs):                       # start contents: identity, unity gain
        assert e.sample(x, -x - 1, i & 1, i % 3 == 0, i % 7 == 0) == (x, -x - 1)
    # real filters loaded: bypass still passes the input unchanged at unity gain
    a = eq.ChannelEq([eq.stage_words(eq.peak(100, 2, 6)), eq.stage_words(eq.low_pass(3000, 0.7))])
    for ad, w in eq.bank_writes(0, a, a, 2):
        e.write(ad, w)
    for x in xs:
        assert e.sample(x, x, 0, True) == (x, x)


def test_fixed_point_error():
    """Fixed point against the same quantized cascade in double precision: the error
    is little more than the final rounding to 24 bits (0.29 LSB rms), also for the
    filters whose rounding noise a plain Direct Form I would amplify by up to 84 dB."""
    x = _tone(1000, 12000, -3) + _tone(41, 12000, -14)
    cases = {
        "20 Hz Q10 -12 dB": [eq.peak(20, 10, -12)],
        "20 Hz Q10 +12 dB": [eq.peak(20, 10, 12)],
        "15 Hz high pass": [eq.high_pass(15, 0.707)],
        "8-band room EQ": [eq.peak(25, 8, -10), eq.peak(45, 5, -6), eq.low_shelf(80, 0.7, 4),
                           eq.peak(120, 4, -8), eq.peak(300, 2, 3), eq.peak(2000, 1, -3),
                           eq.high_shelf(8000, 0.7, -2), eq.notch(60, 30)],
    }
    for name, bqs in cases.items():
        w = [eq.stage_words(b) for b in bqs]
        g = eq.gain_word_db(-12)
        y = eq.run_mono(w, x, g)
        ref = eq.float_cascade(w, x.astype(float), g)
        err = y - ref
        rms = float(np.sqrt(np.mean(err ** 2)))
        print(f"{name:18s} error rms {rms:.3f} LSB ({20 * np.log10(rms / FS_MAX):.1f} dBFS),"
              f" max {np.max(np.abs(err)):.2f} LSB")
        assert rms < 0.40
        assert np.max(np.abs(err)) < 1.5


def test_no_limit_cycles():
    """After a signal stops the output decays to exactly 0 and stays there (no limit
    cycle), with poles close to z = 1. The filters' time constants (up to ~1300
    samples: a boost's poles are A times narrower, 2QA/w0) fit 30 times into the wait;
    single stages leave at most a few node LSBs (2^-9 sample LSB), which round to 0."""
    w = [eq.stage_words(eq.peak(100, 2, 12)), eq.stage_words(eq.notch(60, 5)),
         eq.stage_words(eq.high_pass(15, 0.707))]
    x = np.concatenate([_tone(30, 4000, -14), np.zeros(40000, dtype=np.int64)])
    y = eq.run_mono(w, x)
    assert np.all(y[-2000:] == 0)


def _engine(a: eq.ChannelEq, b: eq.ChannelEq, sl: int = 2, bank: int = 0) -> eq.EqIir:
    e = eq.EqIir(sl)
    for ad, w in eq.bank_writes(bank, a, b, sl):
        e.write(ad, w)
    return e


def test_clear_restarts_the_filters():
    """A bank switch with clear: from then on the output equals that of a fresh engine
    fed from the switch on. Without clear the history of the old filters makes a
    low-frequency resonator ring at full scale."""
    old = eq.ChannelEq([eq.stage_words(eq.peak(900, 0.7, 6)), eq.stage_words(eq.peak(200, 1, -6))])
    new = eq.ChannelEq([eq.stage_words(eq.notch(50, 20)), eq.stage_words(eq.peak(42, 8, -12))])
    x = _tone(61, 3000, -4) + _tone(997, 3000, -12)
    n0 = 1000
    worst = {}
    for clear in (False, True):
        e = _engine(old, old)
        for ad, w in eq.bank_writes(1, new, new, 2):
            e.write(ad, w)
        y = [e.sample(int(v), int(v), 0 if i < n0 else 1, False, clear and i == n0)[0]
             for i, v in enumerate(x)]
        worst[clear] = max(abs(v) for v in y[n0:])
        if clear:
            fresh = _engine(new, new)
            ref = [fresh.sample(int(v), int(v))[0] for v in x[n0:]]
            assert y[n0:] == ref
    assert worst[False] >= FS_MAX            # saturated: the transient without clear
    assert worst[True] < FS_MAX


def test_reset_clears():
    a = eq.ChannelEq([eq.stage_words(eq.peak(42, 8, -12)), eq.stage_words(eq.low_shelf(100, 0.7, 4))])
    x = _tone(200, 600, -3)
    e = _engine(a, a)
    e.run(x[:333], x[:333])
    e.reset()
    y = e.run(x[333:], x[333:])[0]
    fresh = _engine(a, a).run(x[333:], x[333:])[0]
    assert np.array_equal(y, fresh)


def test_output_saturation():
    """An output beyond full scale clamps to the 24-bit limits: it equals the double-
    precision result clipped (within rounding), no wrap-around."""
    boost = [eq.stage_words(eq.low_shelf(2000, 0.7, 10))]       # nodes stay < 4 FS
    g = eq.gain_word(3.9)
    sq = np.array([FS_MAX if (i // 24) % 2 else -FS_MAX - 1 for i in range(600)])
    e = _engine(eq.ChannelEq(boost, g), eq.ChannelEq())
    y = e.run(sq, sq)[0]
    ref = np.clip(eq.float_cascade(boost, sq.astype(float), g), -FS_MAX - 1, FS_MAX)
    assert e.sat[eq.SAMPLE_W] > 100 and e.sat[eq.STATE_W] == 0
    assert np.max(np.abs(y - ref)) <= 1


def test_node_saturation():
    """A node clamps at +/-4 full scale (2^34 in node units): two stages of gain 3.9
    (x 15.21) and an output gain of 0.2 give 0.2 * clip(15.21 x, +/-4 FS), no wrap."""
    g39 = (eq.q_coef(3.9), 0, 0, 0, 0)
    e = _engine(eq.ChannelEq([g39, g39], eq.gain_word(0.2)), eq.ChannelEq())
    x = np.linspace(-FS_MAX - 1, FS_MAX, 501).round().astype(np.int64)
    y = e.run(x, x)[0]
    k = (eq.q_coef(3.9) / eq.ONE) ** 2
    ref = 0.2 * np.clip(k * x, -4.0 * (1 << 23), 4.0 * (1 << 23) - 2 ** -9) * (eq.gain_word(0.2) / eq.UNITY_GAIN / 0.2)
    assert e.sat[eq.STATE_W] > 100
    assert np.max(np.abs(y - ref)) <= 1


def test_random_words_never_overflow_the_accumulator():
    """Any coefficient words, any input: the 52-bit accumulator cannot overflow (the
    model asserts it)."""
    rng = random.Random(7)
    e = eq.EqIir(1)
    for ad, _ in eq.bank_writes(0, eq.ChannelEq(), eq.ChannelEq(), 1):
        e.write(ad, rng.choice([-(1 << 31), (1 << 31) - 1, rng.randint(-(1 << 31), (1 << 31) - 1)]))
    for _ in range(3000):
        x = rng.choice([FS_MAX, -FS_MAX - 1, rng.randint(-FS_MAX - 1, FS_MAX)])
        e.sample(x, -x - 1)
    assert e.sat[eq.STATE_W] > 0


def test_write_vectors(tmp_path):
    ops = [("w", eq.coef_addr(0, 0, 0, eq.K_GAIN, 1), eq.gain_word(0.5)),
           ("s", 1000, -1000, 0, False),
           ("wb", eq.coef_addr(1, 0, 0, 0, 1), -1),
           ("s", 3, 4, 0, True, True),
           ("r",)]
    n, sat = eq.write_vectors(tmp_path / "v.txt", ops, 1)
    assert n == 2 and sat == {eq.STATE_W: 0, eq.SAMPLE_W: 0}
    lines = (tmp_path / "v.txt").read_text().splitlines()
    assert lines == [f"0 {eq.coef_addr(0, 0, 0, eq.K_GAIN, 1)} {1 << 19}",
                     "2 1000 -1000 0 0 0 500 -1000",          # gain 0.5 on A only
                     f"1 {eq.coef_addr(1, 0, 0, 0, 1)} -1",
                     "2 3 4 0 1 1 2 4",                       # 1.5 rounds up
                     "3"]
