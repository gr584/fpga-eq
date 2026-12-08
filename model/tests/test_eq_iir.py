"""Tests of model/eq_iir.py (the Cmod A7's IIR EQ): quantization, the upload format, the
fixed-point engine, crossfaded changes and the command layer.

The quality figures (quantization error, error against the same cascade in double
precision, change transients) are printed with
`uv run pytest -s model/tests/test_eq_iir.py` and recorded in docs/eq-iir-design.md.
The filter designs themselves are tested in model/tests/test_eq_iir_m10.py (shared
module model/biquad.py).
"""

from __future__ import annotations

import random
import zlib

import numpy as np
import pytest
from scipy.signal import freqz

from model import eq_iir as eq
from model import eq_iir_m10 as m10
from model.eq_iir import Request as Rq

FS = 48000
FS_MAX = (1 << 23) - 1


def _db(bq: eq.Biquad, f) -> np.ndarray:
    _, h = freqz(bq.b, bq.a, worN=np.atleast_1d(np.asarray(f, dtype=float)), fs=FS)
    return 20 * np.log10(np.abs(h))


def _tone(f: float, n: int, dbfs: float = -1.0, phase: float = 0.0) -> np.ndarray:
    a = 10 ** (dbfs / 20) * FS_MAX
    return np.round(a * np.sin(2 * np.pi * f * np.arange(n) / FS + phase)).astype(np.int64)


def _engine(a: eq.ChannelEq, b: eq.ChannelEq | None = None, sl: int = 2,
            bypass: bool = False) -> eq.EqIir:
    """An engine with (a, b) live in bank 1 (restarted cleared), bypass as given; no
    change running and the next sample the first with these filters."""
    e = eq.EqIir(sl)
    eq.load(e, 1, a, b or eq.ChannelEq())
    assert e.request(Rq(True, clear=True))
    e.sample(0, 0)                       # starts the change (fade 0: g = 1 at once)
    if not bypass:
        e.sample(0, 0)                   # the change ends (bank 1 is cur)
        assert e.request(Rq(False, bypass=False))
        e.sample(0, 0)
    e.sample(0, 0)
    assert not e.busy and e.cur_bank == 1 and e.cur_bypass == bypass
    e.bank[1].zero()                     # as if the filters started now (inputs were 0)
    return e


# --- quantization ------------------------------------------------------------------------

def test_coef_range():
    assert eq.q_coef(-8.0) == -(1 << 47)
    assert eq.q_coef(8.0 - 2 ** -44) == (1 << 47) - 1
    with pytest.raises(ValueError):
        eq.q_coef(8.0)
    with pytest.raises(ValueError):
        eq.q_coef(-8.0 - 2 ** -43)
    # boosts up to +18 dB per band fit (|b| < 8), also the shelves
    for bq in (eq.peak(20000, 0.3, 18), eq.high_shelf(15000, 0.5, 18),
               eq.low_shelf(30, 0.5, 18), eq.peak(20, 0.1, 18)):
        eq.stage_words(bq)
    assert eq.gain_word(1.0) == eq.UNITY_GAIN == 1 << 44
    assert eq.gain_word_db(-6.0206) == pytest.approx(1 << 43, rel=1e-6)


EXTREME = [eq.peak(20, 10, -12), eq.peak(20, 10, 12), eq.peak(12, 16, -10), eq.peak(30, 20, 6),
           eq.low_shelf(20, 0.7, 6), eq.high_pass(10, 0.5), eq.high_pass(15, 0.707),
           eq.notch(15, 30), eq.notch(50, 30), eq.peak(15000, 4, -6)]


@pytest.mark.parametrize("bq", EXTREME)
def test_quantized_response(bq):
    """48-bit Q4.44 coefficients keep the response within 0.001 dB (10 Hz .. 20 kHz) of
    the unquantized design, also for the low-frequency, high-Q filters whose poles sit
    closest to z = 1; the MAX1000's Q3.29 words are printed for comparison (up to
    0.05 dB, and several dB in the null of a 15 Hz Q 30 notch)."""
    f = np.geomspace(10, 20000, 2000)
    ref = _db(bq, f)
    d = np.abs(_db(eq.words_biquad(eq.stage_words(bq)), f) - ref)
    d10 = np.abs(_db(m10.words_biquad(m10.stage_words(bq)), f) - ref)
    print(f"{bq}: max quantization error {d.max():.2e} dB (MAX1000's Q3.29: {d10.max():.2e} dB)")
    assert d.max() < 1e-3
    assert d.max() <= d10.max()


# --- layout and upload ---------------------------------------------------------------------

def test_layout_and_init():
    w = eq.bank_writes(1, eq.ChannelEq(), eq.ChannelEq(), 5)
    addrs = [a for a, _ in w]
    assert len(addrs) == len(set(addrs)) == 2 * (32 * 5 + 1)
    assert all(512 <= a < 1024 for a in addrs)
    assert eq.coef_addr(1, 1, 31, 5, 5) == 0b1_1_11111_101
    init = eq.coef_ram_init(5)
    for bank in (0, 1):
        for ch in (0, 1):
            for s in range(32):
                base = eq.coef_addr(bank, ch, s, 0, 5)
                assert init[base:base + 5] == list(eq.IDENTITY)
                assert init[base + 5] == (eq.UNITY_GAIN if s == 0 else 0)
    with pytest.raises(ValueError):
        eq.bank_writes(0, eq.ChannelEq([eq.IDENTITY] * 3), eq.ChannelEq(), 1)
    with pytest.raises(ValueError):
        eq.bank_writes(0, eq.ChannelEq([(1 << 47, 0, 0, 0, 0)]), eq.ChannelEq(), 1)


def test_bank_image_and_crc():
    """Two words per RAM word, low first, the 64-bit sign extension; 1024 words for 32
    biquads; image_value inverts it."""
    st = eq.stage_words(eq.peak(1000, 1, -6))
    g = eq.gain_word_db(-6)
    a = eq.ChannelEq([st], g)
    b = eq.ChannelEq([eq.IDENTITY, st])
    img = eq.bank_image(a, b)
    assert len(img) == eq.bank_words() == 1024
    vals = [eq.image_value(img[2 * i], img[2 * i + 1]) for i in range(512)]
    assert vals[0:5] == list(st) and vals[5] == g and vals[6] == vals[7] == 0
    assert vals[8:13] == list(eq.IDENTITY) and vals[13] == 0
    assert vals[256:261] == list(eq.IDENTITY) and vals[261] == eq.UNITY_GAIN
    assert vals[264:269] == list(st)
    neg = next(w for w in st if w < 0)
    i = st.index(neg)
    assert img[2 * i + 1] == 0xFFFFFFFF if neg >= -(1 << 32) else (img[2 * i + 1] >> 16) == 0xFFFF
    assert img[2 * i] == neg & 0xFFFFFFFF
    # the image is the bank half of the RAM
    mem = eq.coef_ram_init()
    for ad, w in eq.bank_writes(1, a, b):
        mem[ad] = w
    assert mem[512:] == vals
    assert eq.bank_crc([0x34333231, 0x38373635]) == zlib.crc32(b"12345678")
    assert len(eq.bank_image(eq.ChannelEq(), eq.ChannelEq(), 1)) == 64
    assert eq.start_data(True, 8, 3) == 1 | 8 << 4 | 3 << 16
    assert eq.bypass_data(True, 15) == 0xF1
    with pytest.raises(ValueError):
        eq.start_data(fade=16)


# --- engine: exactness and noise -----------------------------------------------------------

def test_identity_bypass_and_equal_fades_are_exact():
    """Start contents (identity, unity gain, bypass on) pass every input; bypass passes
    the input with real filters loaded; a crossfade between two sides that carry the same
    signal with unity gain is exact too (the weights add up to exactly 2^44)."""
    rng = random.Random(1)
    xs = [FS_MAX, -FS_MAX - 1, 0, 1, -1] + [rng.randint(-FS_MAX - 1, FS_MAX) for _ in range(300)]
    e = eq.EqIir(2)
    reqs = {20: Rq(False, bypass=False, fade=3), 40: Rq(True, clear=True, fade=4, warm=1),
            90: Rq(True, clear=False, fade=2), 120: Rq(False, bypass=True, fade=5)}
    for i, x in enumerate(xs):
        if i in reqs:
            assert e.request(reqs[i])
        assert e.sample(x, -x - 1) == (x, -x - 1)
    a = eq.ChannelEq([eq.stage_words(eq.peak(100, 2, 6)), eq.stage_words(eq.low_pass(3000, 0.7))])
    e = _engine(a, a, bypass=True)
    for x in xs:
        assert e.sample(x, x) == (x, x)


def test_fixed_point_error():
    """Fixed point against the same quantized cascade in double precision: the error is
    the final rounding to 24 bits alone (0.289 LSB rms), also for the filters a plain
    Direct Form I would make noisy, and for a 32-band cascade."""
    x = _tone(1000, 12000, -3) + _tone(41, 12000, -14)
    room = [eq.peak(25, 8, -10), eq.peak(45, 5, -6), eq.low_shelf(80, 0.7, 4),
            eq.peak(120, 4, -8), eq.peak(300, 2, 3), eq.peak(2000, 1, -3),
            eq.high_shelf(8000, 0.7, -2), eq.notch(60, 30)]
    cases = {
        "20 Hz Q10 -12 dB": [eq.peak(20, 10, -12)],
        "20 Hz Q10 +12 dB": [eq.peak(20, 10, 12)],
        "12 Hz Q16 -10 dB": [eq.peak(12, 16, -10)],
        "10 Hz high pass": [eq.high_pass(10, 0.5)],
        "8-band room EQ": room,
        "32 bands": room * 4,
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
        assert rms < 0.30
        assert np.max(np.abs(err)) < 0.51


def test_engine_matches_run_mono():
    """run_mono (the fast single-channel path) computes what the engine computes."""
    w = [eq.stage_words(eq.peak(60, 4, -6)), eq.stage_words(eq.high_shelf(5000, 0.7, 3))]
    x = _tone(200, 500, -4) + _tone(53, 500, -12)
    e = _engine(eq.ChannelEq(w, eq.gain_word(0.7)))
    assert np.array_equal(e.run(x, x)[0], eq.run_mono(w, x, eq.gain_word(0.7)))


def test_no_limit_cycles():
    """After a signal stops the output decays to exactly 0 and stays there (no limit
    cycle), with poles close to z = 1: the wait is 1.2 times the slowest pole's 160 dB
    settling time (settle_samples), from a signal at most 140 dB above 1 LSB."""
    w = [eq.stage_words(eq.peak(100, 2, 12)), eq.stage_words(eq.notch(60, 5)),
         eq.stage_words(eq.high_pass(15, 0.707)), eq.stage_words(eq.peak(20, 10, -12))]
    wait = int(1.2 * eq.settle_samples(w, 160))
    x = np.concatenate([_tone(30, 4000, -14), np.zeros(wait, dtype=np.int64)])
    y = eq.run_mono(w, x)
    assert np.all(y[-2000:] == 0)


def test_settle_samples():
    """The settling time of the slowest pole: a peak's poles decay by 1 / e in about
    2 Q A / sin(w0) samples; cuts are faster than boosts."""
    boost = [eq.stage_words(eq.peak(32, 6, 9))]
    t = 2 * 6 * 10 ** (9 / 40) / np.sin(2 * np.pi * 32 / FS)
    assert eq.settle_samples(boost, 20 * np.log10(np.e)) == pytest.approx(t, rel=0.01)
    assert eq.settle_samples([eq.stage_words(eq.peak(32, 6, -9))]) < eq.settle_samples(boost)
    assert eq.settle_samples([eq.IDENTITY]) == 0
    assert eq.warm_code(boost) == -(-eq.settle_samples(boost) // eq.WARM_UNIT)
    with pytest.raises(ValueError):
        eq.settle_samples([(eq.ONE, 0, 0, 2 * eq.ONE, -eq.ONE)])      # a pole on z = 1


def test_headroom_inside_the_cascade():
    """+18 dB, then -18 dB at the same frequency on a full-scale tone: the node between
    them holds 8 x full scale (+24 dB headroom), so nothing clips and the tone comes out
    at its own level (the MAX1000's +12 dB nodes clip here)."""
    up, down = eq.peak(1000, 1, 18), eq.peak(1000, 1, -18)
    x = _tone(1000, 4000, -0.1)
    e = _engine(eq.ChannelEq([eq.stage_words(up), eq.stage_words(down)]))
    y = e.run(x, x)[0]
    assert e.sat[eq.NODE_W] == 0 and e.sat[eq.SAMPLE_W] == 0
    assert np.max(np.abs(y[1000:] - x[1000:])) <= 2
    up10, down10 = m10.peak(1000, 1, 11.9), m10.peak(1000, 1, -11.9)
    em = m10.EqIir(1)
    for ad, w in m10.bank_writes(0, m10.ChannelEq([m10.stage_words(up10), m10.stage_words(down10),
                                                   m10.stage_words(up10)]), m10.ChannelEq(), 2):
        em.write(ad, w)
    em = m10.EqIir(2)
    for ad, w in m10.bank_writes(0, m10.ChannelEq([m10.stage_words(up10)] * 2), m10.ChannelEq(), 2):
        em.write(ad, w)
    em.run(x, x)
    assert em.sat[m10.STATE_W] > 0


def test_output_and_node_saturation():
    """Outputs beyond full scale clamp to the 24-bit limits, nodes beyond 16 x full scale
    to the 48-bit limits: equal to the clipped ideal, no wrap-around."""
    boost = [eq.stage_words(eq.low_shelf(2000, 0.7, 10))]
    g = eq.gain_word(3.9)
    sq = np.array([FS_MAX if (i // 24) % 2 else -FS_MAX - 1 for i in range(600)])
    e = _engine(eq.ChannelEq(boost, g))
    y = e.run(sq, sq)[0]
    ref = np.clip(eq.float_cascade(boost, sq.astype(float), g), -FS_MAX - 1, FS_MAX)
    assert e.sat[eq.SAMPLE_W] > 100 and e.sat[eq.NODE_W] == 0
    assert np.max(np.abs(y - ref)) <= 1
    g79 = (eq.q_coef(7.9), 0, 0, 0, 0)
    e = _engine(eq.ChannelEq([g79, g79], eq.gain_word(0.05)))
    x = np.linspace(-FS_MAX - 1, FS_MAX, 501).round().astype(np.int64)
    y = e.run(x, x)[0]
    k = (eq.q_coef(7.9) / eq.ONE) ** 2
    lim = 16.0 * (1 << 23)
    ref = np.clip(k * x, -lim, lim - 2 ** -20) * eq.gain_word(0.05) / eq.ONE
    assert e.sat[eq.NODE_W] > 100
    assert np.max(np.abs(y - ref)) <= 1


def test_random_words_never_overflow_the_accumulator():
    """Any coefficient words, any input: the 98-bit accumulator cannot overflow (the
    model asserts it)."""
    rng = random.Random(7)
    e = eq.EqIir(1)
    lim = (1 << 47) - 1
    for ad, _ in eq.bank_writes(1, eq.ChannelEq(), eq.ChannelEq(), 1):
        e.write(ad, rng.choice([-lim - 1, lim, rng.randint(-lim - 1, lim)]))
    assert e.request(Rq(True, clear=True))
    for _ in range(3000):
        x = rng.choice([FS_MAX, -FS_MAX - 1, rng.randint(-FS_MAX - 1, FS_MAX)])
        e.sample(x, -x - 1)
    assert e.sat[eq.NODE_W] > 0 and e.sat[eq.SAMPLE_W] > 0


# --- changes -------------------------------------------------------------------------------

def _sides(old: eq.ChannelEq, new: eq.ChannelEq, x: np.ndarray, n0: int):
    """Steady-state outputs of the old and the new filters on x (both running from the
    start), channel A, in double precision."""
    return (eq.float_cascade(old.stages, x.astype(float), old.gain),
            eq.float_cascade(new.stages, x.astype(float), new.gain))


def test_change_timing_and_status():
    """A request waits for the next sample; warm-up samples keep the output on cur; the
    fade takes 2^fade samples; the next side becomes cur in the sample after; busy
    covers all of it; requests while busy are ignored; a late request counts one sample
    later."""
    a = eq.ChannelEq([eq.stage_words(eq.peak(1000, 1, -6))], eq.gain_word(0.5))
    e = eq.EqIir(1)
    eq.load(e, 1, a, a)
    assert e.request(Rq(True, clear=True, warm=1, fade=2))
    assert e.busy and not e.request(Rq(False, bypass=False))
    gs = []
    for i in range(16 + 4 + 2):
        e.sample(1000, 1000)
        gs.append((e.g if e.trans else 0, e.cur_bank, e.busy))
    assert [g for g, _, _ in gs[:16]] == [0] * 16                 # warm-up: 16 samples
    assert [g for g, _, _ in gs[16:20]] == [1 << 14, 1 << 15, 3 << 14, 1 << 16]
    assert [b for _, b, _ in gs[:20]] == [0] * 20 and gs[20][1] == 1   # cur after the fade
    assert all(bz for _, _, bz in gs[:20]) and not gs[20][2]
    # a late request: taken one sample after the one it came with
    assert e.request(Rq(False, bypass=False, fade=0), late=True)
    e.sample(0, 0)
    assert e.busy and not e.trans
    e.sample(0, 0)
    assert e.trans and e.g == 1 << 16
    e.sample(0, 0)
    assert not e.busy and not e.cur_bypass


def test_clear_restarts_and_handoff_continues():
    """Clear: from the switch on, the new bank's output equals a fresh engine's. Handoff
    (fade 0): the same as the MAX1000's switch without clear, i.e. the new filters
    continue from the old ones' history; a big change that way rings at full scale."""
    old = eq.ChannelEq([eq.stage_words(eq.peak(900, 0.7, 6)), eq.stage_words(eq.peak(200, 1, -6))])
    new = eq.ChannelEq([eq.stage_words(eq.notch(50, 20)), eq.stage_words(eq.peak(42, 8, -12))])
    x = _tone(61, 3000, -4) + _tone(997, 3000, -12)
    n0 = 1000
    worst = {}
    for clear in (False, True):
        e = _engine(old, old)
        eq.load(e, 0, new, new)
        y = []
        for i, v in enumerate(x):
            if i == n0:
                assert e.request(Rq(True, clear=clear))
            y.append(e.sample(int(v), int(v))[0])
        worst[clear] = max(abs(v) for v in y[n0:])
        if clear:                       # fade 0: the new bank is heard from sample n0 on
            ref = eq.run_mono(new.stages, x[n0:], new.gain)
            assert y[n0:] == list(ref)
    assert worst[False] >= FS_MAX            # saturated: handoff of a big change
    assert worst[True] < FS_MAX


def _g(n: int, n0: int, warm: int, fade: int) -> np.ndarray:
    """The crossfade position of samples 0..n-1 for a change that starts at sample n0:
    warm * 16 samples at 0, then k / 2^fade for the k-th sample after them."""
    k = np.arange(n) - (n0 + warm * eq.WARM_UNIT) + 1
    return np.clip(k / (1 << fade), 0, 1)


def test_crossfade_is_the_mix_of_both_sides():
    """With clear and a warm-up longer than the new filters' settling time, the output
    during the fade is (1 - g) * old + g * new of the two EQs running in steady state,
    within the rounding (g rising linearly), and then the new EQ alone."""
    old = eq.ChannelEq([eq.stage_words(eq.peak(300, 1, 6))], eq.gain_word_db(-3))
    new = eq.ChannelEq([eq.stage_words(eq.low_shelf(150, 0.7, -6))], eq.gain_word_db(-1))
    n = 4000
    x = _tone(220, n, -6) + _tone(1700, n, -12)
    warm = eq.warm_code(new.stages, db=140)
    e = _engine(old)
    eq.load(e, 0, new, eq.ChannelEq())
    n0, fade = 400, 9
    y = []
    for i, v in enumerate(x):
        if i == n0:
            assert e.request(Rq(True, clear=True, warm=warm, fade=fade))
        y.append(e.sample(int(v), 0)[0])
    y = np.array(y)
    ya = eq.float_cascade(old.stages, x.astype(float), old.gain)
    yb = eq.float_cascade(new.stages, x.astype(float), new.gain)
    g = _g(n, n0, warm, fade)
    t1 = n0 + warm * eq.WARM_UNIT + (1 << fade)
    dev = np.abs(y - ((1 - g) * ya + g * yb))
    print(f"crossfade: warm-up {warm * eq.WARM_UNIT} samples, fade {1 << fade}: worst deviation "
          f"from the steady-state mix {dev[n0:].max():.2f} LSB")
    assert dev[:n0].max() <= 0.5 and dev[n0:].max() <= 1.0
    assert np.all(y[t1 + 1:] == np.round(yb[t1 + 1:] + 1e-9)) or dev[t1 + 1:].max() <= 0.5


NEW_EQ = [eq.peak(40, 4, 6), eq.peak(70, 4, -8)]


def _switch_transient(warm: int, fade: int, clear: bool = True) -> float:
    """Worst deviation (dBFS) of the output from the ideal crossfade of the two EQs
    running in steady state, for a preset switch on a bass-heavy signal: old = flat,
    new = a 40 Hz Q 4 boost of 6 dB and a 70 Hz Q 4 cut of 8 dB."""
    old = eq.ChannelEq()
    new = eq.ChannelEq([eq.stage_words(b) for b in NEW_EQ], eq.gain_word_db(-6))
    n = 4000 + warm * eq.WARM_UNIT + (1 << fade) + 3000
    x = _tone(33, n, -10, 0.3) + _tone(71, n, -12, 1.1) + _tone(1000, n, -20)
    e = _engine(old)
    eq.load(e, 0, new, eq.ChannelEq())
    n0 = 4000
    y = []
    for i, v in enumerate(x):
        if i == n0:
            assert e.request(Rq(True, clear=clear, warm=warm, fade=fade))
        y.append(e.sample(int(v), 0)[0])
    y = np.array(y, dtype=float)
    ya = eq.float_cascade(old.stages, x.astype(float), old.gain)
    yb = eq.float_cascade(new.stages, x.astype(float), new.gain)
    g = _g(n, n0, warm, fade)
    dev = np.max(np.abs(y[n0:] - ((1 - g) * ya + g * yb)[n0:]))
    return 20 * np.log10(max(dev, 0.5) / FS_MAX)


def test_change_transients():
    """A preset switch with clear: a hard switch (the MAX1000's way) starts the new
    filters with the transient response of a 40 Hz resonator, heard at once; a crossfade
    alone lets it in more slowly; a warm-up of the settling time (the new bank settles
    while the old one is still heard, warm_code) takes it away."""
    stages = [eq.stage_words(b) for b in NEW_EQ]
    res = {}
    for name, warm, fade in (("hard switch", 0, 0), ("fade 1024", 0, 10),
                             ("warm-up 40 dB + fade 1024", eq.warm_code(stages, db=40), 10),
                             ("warm-up 80 dB + fade 1024", eq.warm_code(stages, db=80), 10)):
        res[name] = _switch_transient(warm, fade)
        print(f"preset switch, {name} ({warm * eq.WARM_UNIT} warm-up samples): worst deviation "
              f"from the steady-state crossfade {res[name]:.1f} dBFS")
    v = list(res.values())
    assert v[0] > -30 and v[3] < -95
    assert v[3] < v[2] < v[1] < v[0]


def test_reset_clears():
    """rst: bank 0, bypass on, the change dropped; the next sample clears both banks, so
    a handoff right after it starts the new filters from silence."""
    a = eq.ChannelEq([eq.stage_words(eq.peak(42, 8, -12)), eq.stage_words(eq.low_shelf(100, 0.7, 4))])
    x = _tone(200, 600, -3)
    e = _engine(a, a)
    e.run(x[:333], x[:333])
    assert e.request(Rq(False, bypass=True, fade=8))
    e.run(x[333:340], x[333:340])
    e.reset()
    assert (e.cur_bank, e.cur_bypass, e.busy) == (0, True, False)
    assert np.array_equal(e.run(x, x)[0], x)            # bypass: the input
    e.reset()
    assert e.request(Rq(True, clear=False))             # handoff, at the clearing sample
    e.sample(0, 0)
    e.sample(0, 0)
    assert e.request(Rq(False, bypass=False))
    e.sample(0, 0)
    y = e.run(x, x)[0]
    assert np.array_equal(y, eq.run_mono(a.stages, np.concatenate([[0, 0, 0], x]), a.gain)[3:])


def test_writes_into_a_bank_in_use_are_refused():
    e = eq.EqIir(1)
    with pytest.raises(AssertionError):
        e.write(eq.coef_addr(0, 0, 0, 0, 1), 1)          # bank 0 is cur
    e.write(eq.coef_addr(1, 0, 0, 0, 1), 1)
    assert e.request(Rq(True))
    with pytest.raises(AssertionError):
        e.write(eq.coef_addr(1, 0, 0, 0, 1), 1)          # the pending switch's bank


# --- command layer -------------------------------------------------------------------------

def test_eq_ctl_model():
    """The command layer's rules (rtl/eq/eq_ctl.vhd)."""
    e = eq.EqIir(1)
    m = eq.EqCtl(e)
    nw = m.nw
    assert nw == 64
    assert (m.open, m.crc, m.commits, m.change) == (False, 0, 0, False)
    assert m.word(1) == (False, None) and not m.commit(eq.bank_crc([]))
    w = [(i * 0x01010101 + 7) & 0xFFFFFFFF for i in range(nw)]
    assert m.start(eq.start_data(clear=True, fade=2))
    writes = [m.word(x)[1] for x in w]
    assert writes[0] is None and writes[1] == (32, eq.image_value(w[0], w[1]))   # bank 1
    assert not m.commit(eq.bank_crc(w) ^ 1) and not m.open
    assert m.start(0)
    for x in w:
        m.word(x)
    assert m.word(5) == (False, None) and not m.open             # one too many: closed
    assert not m.commit(eq.bank_crc(w))
    assert m.start(eq.start_data(clear=True, fade=2))
    for x in w[:-1]:
        m.word(x)
    assert not m.commit(eq.bank_crc(w[:-1]))                     # one short
    assert m.start(eq.start_data(clear=True, fade=2))
    for x in w:
        m.word(x)
    assert m.commit(eq.bank_crc(w)) and m.crc == eq.bank_crc(w) and m.commits == 1
    assert m.change and e.pend == Rq(True, clear=True, fade=2)
    assert not m.start(0) and not m.set_bypass(0)               # a change is pending
    for _ in range(5):
        e.sample(0, 0)
    assert not m.change and e.cur_bank == 1
    assert m.start(0) and m.word(7) == (True, None)
    assert m.word(9)[1][0] == 0                                  # now into bank 0
    assert m.set_bypass(eq.bypass_data(False, 1)) and m.open     # a bypass change, open
    e.sample(0, 0)
    for x in range(nw - 2):
        m.word(x)
    assert not m.commit(eq.bank_crc([7, 9] + list(range(nw - 2))))   # still changing


def test_replay_and_vector_file(tmp_path):
    ops = [("w", eq.coef_addr(1, 0, 0, eq.K_GAIN, 1), eq.gain_word(0.5)),
           ("q", Rq(True, clear=True)),
           ("s", 1000, -1000),
           ("q", Rq(False, bypass=False), "during"),    # busy: ignored
           ("s", 3, 4),
           ("q", Rq(False, bypass=False, fade=1), "late"),
           ("r",),                                      # the late one counts after this
           ("s", 5, 6),
           ("wb", eq.coef_addr(1, 0, 0, 0, 1), -(1 << 40))]
    n, sat, nch = eq.write_vectors(tmp_path / "v.txt", ops, 1)
    assert n == 3 and nch == 1 and sat == {eq.NODE_W: 0, eq.SAMPLE_W: 0}
    lines = (tmp_path / "v.txt").read_text().splitlines()
    assert lines == [f"0 {eq.coef_addr(1, 0, 0, eq.K_GAIN, 1)} {(1 << 43) >> 32} 0",
                     "4 1 0 1 0 0 0 1",
                     "2 1000 -1000 500 -1000 0 1 1",    # bank 1 at once, gain 0.5 on A
                     "5 0 0 0 0 0 0",
                     "2 3 4 2 4 1 1 0",                 # 1.5 rounds up; bank 1 now
                     "3",
                     "4 0 0 0 0 1 1 1",
                     "2 5 6 5 6 0 1 1",                 # after the reset: bank 0, bypass
                     f"1 {eq.coef_addr(1, 0, 0, 0, 1)} {-(1 << 40) >> 32} 0"]
