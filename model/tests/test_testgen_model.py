"""Tests of the test-signal generator's tables (model/testgen_tables.py) and bit-exact model
(model/testgen_model.py): the generated VHDL package, the old dual sine reproduced bit for
bit, sine purity, level steps, the log sweep, the noise generators and the command checks.

Quality numbers are printed (run with -s to see them).
"""

import math
import random

import numpy as np
import pytest

from model import testgen_model as tm
from model import testgen_tables as tt

M32 = (1 << 32) - 1


def frames(g: tm.TestGen, n: int) -> np.ndarray:
    """n frames as an (n, 3) array: a, b, sync."""
    return np.array([g.frame() for _ in range(n)], dtype=np.int64)


# --------------------------------------------------------------------------------------
# Tables and the generated package


def test_package_matches_generation():
    assert tt.PKG_PATH.read_text() == tt.package_text(), \
        "rtl/testgen/testgen_tables_pkg.vhd is stale: run uv run python -m model.testgen_tables"
    assert b"\r\n" not in tt.PKG_PATH.read_bytes()


def test_sine_table_is_the_old_one():
    q = tt.sine_q()
    assert tt.SINE_AMP == 7476354
    assert len(q) == 1024 and sum(q) == 4873825540
    assert (q[0], q[511], q[1023]) == (5734, 5282524, 7476352)
    w = tt.full_wave()
    assert len(w) == 4096 and all(int(w[i]) == tm.s_full(i) for i in range(4096))


def test_exp2_level_pink_tables():
    e = tt.exp2()
    assert sum(e) == 96752097 and (e[0], e[256], e[511]) == (131072, 185364, 261789)
    m, ex = tt.level_m(), tt.level_e()
    assert sum(m) == 5888703 and sum(ex) == 1281
    for a, mm, ee in ((0, 65536, 0), (1, 58409, 0), (7, 58548, 1), (20, 52429, 3),
                      (127, 61392, 21)):
        assert (m[a], ex[a]) == (mm, ee)
    assert all(32846 <= v <= 65536 for v in m) and max(ex) <= 21
    assert tt.PINK_A == [130923, 130196, 127009, 113574, 72090, -99824]
    assert tt.PINK_B == [7277, 9840, 20166, 40696, 69855, -2215]
    assert (tt.PINK_C6, tt.PINK_C7) == (15195, 70281)


def test_rate_defaults():
    table = {  # code: k_a, k_b, f_inc, sw_lo, sw_hi, sw_step
        2: (93, 139, 97391549, 42790, 63200, 1552939),
        1: (127, 193, 134217728, 43737, 63297, 2051015),
        3: (85, 129, 89478485, 42539, 62949, 1426762),
        4: (47, 69, 48695774, 40742, 61152, 776469),
        5: (43, 65, 44739243, 40491, 60901, 713381),
    }
    for c in (0, 6, 7):
        table[c] = table[2]
    for code, vals in table.items():
        d = tt.defaults(code)
        assert (d["k_a"], d["k_b"], d["f_inc"], d["sw_lo"], d["sw_hi"], d["sw_step"]) == vals


# --------------------------------------------------------------------------------------
# Sines


@pytest.mark.parametrize("code", range(8))
def test_dual_sine_is_the_old_sequence(code):
    g = tm.TestGen(code)
    d = tt.defaults(code)
    y = frames(g, 3000)
    n = np.arange(1, 3001)
    assert np.array_equal(y[:, 0], tt.full_wave()[(d["k_a"] * n) % 4096])
    assert np.array_equal(y[:, 1], tt.full_wave()[(1024 + d["k_b"] * n) % 4096])
    assert not y[:, 2].any()


def test_sine_on_table_steps_is_exact():
    g = tm.TestGen()
    assert g.command("W", tm.SINE)
    for k in (1, 93, 1001, 2047):
        assert g.command("W", tm.SINE) and g.command("F", k << 20)
        y = frames(g, 500)
        n = np.arange(1, 501)
        assert np.array_equal(y[:, 0], tt.full_wave()[(k * n) % 4096])
        assert np.array_equal(y[:, 0], y[:, 1])


@pytest.mark.parametrize("f_hz", [997.3, 12300.0, 19000.0])
def test_sine_spurs(f_hz):
    """Error against an ideal sine: the worst FFT bin (Blackman, 65536 points) <= -130 dBc."""
    fs, n = 44100, 1 << 16
    g = tm.TestGen()
    inc = tm.sine_inc(f_hz, fs)
    assert g.command("W", tm.SINE) and g.command("F", inc)
    y = frames(g, n)[:, 0].astype(float)
    p = (inc * np.arange(1, n + 1, dtype=np.int64)) & M32
    ideal = tt.SINE_AMP * np.sin(2 * np.pi * (p / 2 ** 32 + 0.5 / 4096))
    err = y - ideal
    w = np.blackman(n)
    carrier = np.abs(np.fft.rfft(y * w)).max()
    spur = 20 * np.log10(np.abs(np.fft.rfft(err * w)).max() / carrier)
    print(f"\n{f_hz} Hz: error peak {np.abs(err).max():.2f} LSB, rms {err.std():.2f} LSB, "
          f"worst error bin {spur:.1f} dBc")
    assert np.abs(err).max() <= 3.5
    assert spur <= -130


def test_sine_phase_continuous_on_f_change():
    g = tm.TestGen()
    g.command("W", tm.SINE)
    g.command("F", 1000 << 12)
    frames(g, 10)
    p = g.p_a
    g.command("F", 12345678)
    g.frame()
    assert g.p_a == (p + 12345678) & M32


# --------------------------------------------------------------------------------------
# Level


def test_level():
    rng = random.Random(5)
    xs = [rng.randrange(-(1 << 23), 1 << 23) for _ in range(2000)] + [-(1 << 23), (1 << 23) - 1]
    assert all(tm.level(x, 0) == x for x in xs)
    worst = 0.0
    for a in range(128):
        g = tt.level_m()[a] / 2 ** (16 + tt.level_e()[a])
        worst = max(worst, abs(20 * math.log10(g) + a))
    print(f"\nlevel: worst gain error {worst:.6f} dB")
    assert worst <= 0.001
    assert abs(tm.level(7476354, 20) - 7476354 / 10) < 4


# --------------------------------------------------------------------------------------
# Sweep


def test_exp2_inc_accuracy():
    rng = random.Random(3)
    top = tm.SW_HI_MAX << 24            # lam >> 24 < sw_hi <= SW_HI_MAX in every frame
    lo_def = min(tt.defaults(c)["sw_lo"] for c in range(8))     # n >= 19 in every default
    worst = 0.0
    for _ in range(20000):
        lam = rng.randrange(lo_def << 24, top)
        exact = 2 ** (lam / 2 ** 35)
        worst = max(worst, abs(tm.exp2_inc(lam) / exact - 1))
    print(f"\nexp2_inc: worst relative error {worst:.2e} (default range)")
    assert worst <= 1e-5
    for _ in range(20000):           # whole range: mantissa error plus truncation to 1 LSB
        lam = rng.randrange(tm.SW_LO_MIN << 24, top)
        exact = 2 ** (lam / 2 ** 35)
        assert abs(tm.exp2_inc(lam) - exact) <= exact * 7.7e-6 + 1
    # table edges: k = 0 is exact; the highest reachable lam (n = 30, k = 511) stays < 2^31
    assert tm.exp2_inc(20 << 35) == 1 << 20
    assert tm.exp2_inc(top - 1) < 1 << 31


@pytest.mark.parametrize("code", [1, 2, 3, 4, 5])
def test_default_sweep_edges_and_duration(code):
    d, fs = tt.defaults(code), tt.FS[code]
    f_hi = 15000 if fs == 32000 else 20000
    n = -(-(d["sw_hi"] - d["sw_lo"]) * (1 << 24) // d["sw_step"])     # frames per sweep
    f0 = tm.exp2_inc(d["sw_lo"] << 24) / 2 ** 32 * fs
    f1 = tm.exp2_inc((d["sw_lo"] << 24) + (n - 1) * d["sw_step"]) / 2 ** 32 * fs
    print(f"\ncode {code}: {f0:.3f} Hz .. {f1:.1f} Hz in {n / fs:.6f} s")
    assert abs(f0 / 20 - 1) < 1e-3
    assert abs(f1 / f_hi - 1) < 1e-3
    assert abs(n / fs / 5 - 1) < 1e-4


def test_sweep_sync_count_and_wrap():
    g = tm.TestGen()
    lo, hi = 40000, 40100
    step = (1 << 24) - 1
    assert g.command("E", lo | hi << 16) and g.command("S", step) and g.command("W", tm.SWEEP)
    per = -(-(hi - lo) * (1 << 24) // step)
    y = frames(g, 3 * per + 5)
    assert list(np.flatnonzero(y[:, 2])) == [0, per, 2 * per, 3 * per]
    assert g.count == 4
    # the phase stays continuous: B = A, and both equal the sine of the accumulated phase
    assert np.array_equal(y[:, 0], y[:, 1])
    # 'W' 2 restarts at the low edge with a new sync, count keeps counting
    g.frame()
    assert g.command("W", tm.SWEEP)
    assert g.lam == lo << 24 and g.p_a == 0
    a, _, s = g.frame()
    assert s and g.count == 5
    # 'E' below the current position: wraps after the next frame
    frames(g, 50)
    assert g.command("E", 39000 | 39050 << 16)
    assert g.frame()[2] is False
    assert g.lam == 39000 << 24 and g.frame()[2] is True
    # count wraps at 256
    g.count = 255
    g.command("W", tm.SWEEP)
    assert g.frame()[2] and g.count == 0


# --------------------------------------------------------------------------------------
# Noise


def _gf2_mul(a: list[int], b: list[int]) -> list[int]:
    """32 x 32 GF(2) matrices as lists of column bit masks: (a @ b)."""
    out = []
    for col in b:
        v = 0
        j = 0
        while col:
            if col & 1:
                v ^= a[j]
            col >>= 1
            j += 1
        out.append(v)
    return out


def _gf2_pow(m: list[int], e: int) -> list[int]:
    r = [1 << j for j in range(32)]
    while e:
        if e & 1:
            r = _gf2_mul(r, m)
        m = _gf2_mul(m, m)
        e >>= 1
    return r


def test_lfsr_is_maximal():
    """The step map has order exactly 2^32 - 1 (factors 3, 5, 17, 257, 65537)."""
    t = [tm.lfsr_step(1 << j) for j in range(32)]
    ident = [1 << j for j in range(32)]
    order = (1 << 32) - 1
    assert _gf2_pow(t, order) == ident
    for p in (3, 5, 17, 257, 65537):
        assert _gf2_pow(t, order // p) != ident


@pytest.fixture(scope="module")
def white():
    g = tm.TestGen(3)
    g.command("W", tm.WHITE)
    return frames(g, 1 << 16)


def test_white_noise(white):
    a, b = white[:, 0].astype(float), white[:, 1].astype(float)
    rms = 20 * np.log10(np.sqrt(np.mean(a ** 2)) / 2 ** 23)
    corr = np.corrcoef(a, b)[0, 1]
    print(f"\nwhite: rms {rms:.3f} dBFS, mean {a.mean():.0f}, corr {corr:.4f}")
    assert a.min() >= -(1 << 22) and a.max() < 1 << 22
    assert abs(a.mean()) < 0.01 * 2 ** 22 and abs(b.mean()) < 0.01 * 2 ** 22
    assert abs(rms + 10.79) < 0.05
    assert abs(corr) < 0.01


def _pink_response_db(fs: float, f: np.ndarray) -> np.ndarray:
    z1 = np.exp(-2j * np.pi * f / fs)
    h = sum(b / 2 ** 17 / (1 - a / 2 ** 17 * z1) for a, b in zip(tt.PINK_A, tt.PINK_B))
    h = (h + tt.PINK_C7 / 2 ** 17 + tt.PINK_C6 / 2 ** 17 * z1) / 8
    return 20 * np.log10(np.abs(h))


@pytest.mark.parametrize("fs", [32000, 44100, 48000, 96000])
def test_pink_response(fs):
    f_hi = 14400 if fs == 32000 else 20000
    f = np.geomspace(20, f_hi, 2000)
    dev = _pink_response_db(fs, f) + 10 * np.log10(f)      # flat for -3 dB/octave
    dev -= (dev.max() + dev.min()) / 2
    print(f"\npink at {fs} Hz: {dev.min():+.3f} .. {dev.max():+.3f} dB")
    assert np.abs(dev).max() <= 0.05


def test_pink_noise_bands_and_no_clamp():
    fs, n = 48000, 1 << 18
    g = tm.TestGen(3)
    g.command("W", tm.PINK)
    y = frames(g, n)
    assert np.abs(y[:, :2]).max() < tm.SAT                  # never clamped
    centres = 31.5 * 2.0 ** np.arange(9)                    # 31.5 Hz .. 8 kHz
    f = np.fft.rfftfreq(n, 1 / fs)
    bands = np.zeros(len(centres))
    for ch in (0, 1):
        p = np.abs(np.fft.rfft(y[:, ch].astype(float))) ** 2
        for i, fc in enumerate(centres):
            bands[i] += p[(f >= fc / 2 ** 0.5) & (f < fc * 2 ** 0.5)].sum()
    db = 10 * np.log10(bands)
    db -= db.mean()
    rms = 20 * np.log10(np.sqrt(np.mean(y[:, 0].astype(float) ** 2)) / 2 ** 23)
    print(f"\npink: rms {rms:.2f} dBFS; octave bands (dB re mean) " +
          " ".join(f"{v:+.2f}" for v in db))
    assert np.abs(db).max() <= 0.5


def test_noise_restart_reproduces():
    for wave in (tm.WHITE, tm.PINK):
        g = tm.TestGen()
        g.command("W", wave)
        y1 = frames(g, 200)
        g.command("L", 0)
        g.command("W", wave)
        y2 = frames(g, 200)
        assert np.array_equal(y1, y2)
        assert not np.array_equal(y1[:, 0], y1[:, 1])       # A and B differ


# --------------------------------------------------------------------------------------
# Commands


def test_command_validation():
    cases = [
        ("R", 0, True), ("R", 7, True), ("R", 8, False), ("R", 1 << 31, False),
        ("W", 0, True), ("W", 6, True), ("W", 7, False), ("W", 8, False), ("W", 1 << 16, False),
        ("F", 0, True), ("F", (1 << 31) - 1, True), ("F", 1 << 31, False), ("F", M32, False),
        ("L", 0, True), ("L", 127, True), ("L", 128, False), ("L", 1 << 24, False),
        ("S", 0, False), ("S", 1, True), ("S", (1 << 24) - 1, True), ("S", 1 << 24, False),
        ("E", tm.SW_LO_MIN | (tm.SW_LO_MIN + 1) << 16, True),
        ("E", (tm.SW_LO_MIN - 1) | 40000 << 16, False),
        ("E", (tm.SW_HI_MAX - 1) | tm.SW_HI_MAX << 16, True),
        ("E", 40000 | (tm.SW_HI_MAX + 1) << 16, False),
        ("E", 40000 | 40000 << 16, False), ("E", 40001 | 40000 << 16, False),
        ("K", 0, True), ("K", 3, True), ("K", 4, False),
        ("P", 0, False), ("P", 1, True), ("P", 65535, True), ("P", 1 << 16, False),
        ("O", 1, True), ("O", 0x1FFFF, True), ("O", 0, False), ("O", 0x7C, False),
        ("O", 1 << 17 | 1, False),
        ("Q", 0, False), ("I", 1, False), ("w", 1, False), ("\x00", 0, False),
    ]
    for letter, v, ok in cases:
        g = tm.TestGen()
        before = g.status()
        assert g.command(letter, v) is ok, (letter, v)
        if not ok:
            assert g.status() == before, (letter, v)
    g = tm.TestGen(pink=False)
    assert not g.command("W", tm.PINK) and g.command("W", tm.WHITE)


def test_rate_command_keeps_wave_route_level():
    g = tm.TestGen()
    g.command("W", tm.SINE)
    g.command("K", 2)
    g.command("L", 9)
    frames(g, 5)
    p = g.p_a
    assert g.command("R", 5)
    d = tt.defaults(5)
    assert (g.wave, g.route, g.atten) == (tm.SINE, 2, 9)
    assert (g.k_a, g.k_b, g.f_inc, g.sw_lo, g.sw_hi, g.sw_step) == \
        (d["k_a"], d["k_b"], d["f_inc"], d["sw_lo"], d["sw_hi"], d["sw_step"])
    assert g.p_a == p                                          # no restart


def test_routing_and_silence():
    g = tm.TestGen()
    g.command("K", 1)
    y = frames(g, 50)
    assert y[:, 0].any() and not y[:, 1].any()
    g.command("K", 2)
    y = frames(g, 50)
    assert not y[:, 0].any() and y[:, 1].any()
    g.command("K", 3)
    g.command("W", tm.SILENCE)
    assert not frames(g, 50).any()


# --------------------------------------------------------------------------------------
# Impulses, the measurement sequence, the time limit


def test_impulses():
    g = tm.TestGen(3)
    assert g.command("P", 2) and g.command("W", tm.IMPULSES)
    y = frames(g, 700)
    assert set(np.flatnonzero(y[:, 0])) == set(range(0, 700, 128))
    assert np.array_equal(y[:, 0], y[:, 1]) and y[0, 0] == 1 << 22 and not y[:, 2].any()
    # a new period from the next impulse on; W starts again with one
    assert g.command("W", tm.IMPULSES)
    frames(g, 10)
    assert g.command("P", 1)
    assert list(np.flatnonzero(frames(g, 300)[:, 0]) + 10) == [128, 192, 256]
    # one tap m of a FIR (2^-17) on it is exactly 32 m
    assert all(tm.IMPULSE * m % (1 << 17) == 0 and tm.IMPULSE * m >> 17 == 32 * m
               for m in (-131072, -1, 1, 12345, 131071))


def _measure(g: tm.TestGen) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """The whole sequence and its sweeps as (start, end)."""
    y, sw = [], []
    while g.running:
        on = g.sweeping
        if on and (not sw or sw[-1][1] != len(y)):
            sw.append((len(y), len(y)))
        y.append(g.frame())
        if on:
            sw[-1] = (sw[-1][0], len(y))
    return np.array(y, dtype=np.int64), sw


def test_sequence_shape():
    """Gaps, channels, one start each at phase 0, the envelope, silence at the end."""
    g = tm.TestGen(3)
    lo, hi, step = 42000, 52000, (1 << 24) - 1
    n = -(-(hi - lo) * (1 << 24) // step)
    for c, v in (("L", 6), ("P", 5), ("E", lo | hi << 16), ("S", step), ("W", tm.SEQUENCE)):
        assert g.command(c, v)
    y, sw = _measure(g)
    assert g.wave == tm.SILENCE and (g.count, g.seq_count, g.seg) == (4, 1, 3)
    assert not frames(g, 500).any()
    gap = 5 * 64
    assert sw == [(gap + i * (gap + n + 256), (i + 1) * (gap + n + 256)) for i in range(4)]
    assert len(y) == 5 * gap + 4 * (n + 256)
    assert list(np.flatnonzero(y[:, 2])) == [a for a, _ in sw]
    ref = tm.TestGen(3)                                  # the same sweep, without an envelope
    for c, v in (("E", lo | 60000 << 16), ("S", step), ("W", tm.SWEEP)):
        assert ref.command(c, v)
    x = frames(ref, n)[:, 0]
    for (a, b), (on_a, on_b) in zip(sw, ((1, 0), (0, 1), (1, 1), (1, 0))):
        assert y[a:b, 0].any() == on_a and y[a:b, 1].any() == on_b
        z = y[a:b, 0] if on_a else y[a:b, 1]
        g_n = np.minimum(np.arange(n), 8192) / 8192
        assert np.abs(z[:n] - 10 ** (-6 / 20) * x * g_n).max() < 60      # L: gain error 1e-5
        fade = np.abs(z[n:]) / (tt.SINE_AMP * 10 ** (-6 / 20))
        assert np.all(fade <= 1 - np.arange(1, 257) / 256 + 1e-4) and z[-1] == 0
        assert np.array_equal(z[:n], (y[sw[0][0]:sw[0][1], 0])[:n])      # all alike
    outside = np.ones(len(y), bool)
    for a, b in sw:
        outside[a:b] = False
    assert not y[outside, :2].any()


def _played(o: int, k: int) -> list[tuple[bool, bool]]:
    """Which channels sound in each sweep of a sequence with 'O' o and 'K' k."""
    g = tm.TestGen(3)
    for c, v in (("L", 6), ("P", 1), ("E", 50000 | 50100 << 16), ("S", (1 << 24) - 1), ("K", k),
                 ("O", o), ("W", tm.SEQUENCE)):
        assert g.command(c, v)
    y, sw = _measure(g)
    return [(bool(y[a:b, 0].any()), bool(y[a:b, 1].any())) for a, b in sw]


def test_sequence_patterns():
    """Written out by hand: a 0 ends the pattern, 8 segments all play, 'K' applies on top."""
    A, B, AB, NONE = (True, False), (False, True), (True, True), (False, False)
    assert _played(0b01_00_10_01, 3) == [A, B]
    assert _played(0b10_01_11_10_01_11_10_01, 3) == [A, B, AB, A, B, AB, A, B]
    assert _played(0x79, 1) == [A, NONE, A, A]
    assert _played(0x79, 2) == [NONE, B, B, NONE]
    assert _played(0x79, 0) == [NONE] * 4


@pytest.mark.parametrize("n", [1, 20, 201, 8192, 8193, 9000])
def test_sequence_envelope(n):
    """Every sample of a sweep of n samples against its gain, written out."""
    g_n = [min(i, 8192) for i in range(n)]
    x = max(g_n[-1] - 32, 0)
    while True:
        g_n.append(x)
        if x == 0:
            break
        x = max(x - 32, 0)
    assert len(g_n) - n == {1: 1, 20: 1, 201: 7, 8192: 256, 8193: 256, 9000: 256}[n]
    g = tm.TestGen(3)
    lo, step = 45000, (1 << 24) - 1
    for c, v in (("E", lo | (lo + n - 1 or 1) << 16 if n > 1 else lo | (lo + 1) << 16),
                 ("S", step), ("P", 1), ("O", 1 << 16 | 1), ("W", tm.SEQUENCE)):
        assert g.command(c, v)
    y, sw = _measure(g)
    # step is just below one unit of 'E', so a span of d units takes d + 1 samples
    got = y[sw[0][0]:sw[0][1], 0]
    first = len(got) - (len(g_n) - n)
    assert first == max(n, 2)
    if n == 1:                                   # (one sample needs a larger step than 'S' has)
        g_n = [0, 1, 0]
    lam, p, want = lo << 24, 0, []
    for i, gain in enumerate(g_n):
        p = (p + tm.exp2_inc(lam)) & M32
        want.append((tm.sine(p) * gain + 4096) >> 13)
        if i < max(n, 2):
            lam += step
    assert got.tolist() == want


def test_default_measurement_length():
    """docs/eq-fir-design.md section 8: sweeps of 384,001 + 256 samples, 42.0 s in all."""
    lo, hi = tm.sweep_q11(15, 48000), tm.sweep_q11(22000, 48000)
    step = tm.sweep_step(lo, hi, 8.0, 48000)
    assert (lo, hi, step) == (41689, 63231, 941184)
    n = -(-(hi - lo) * (1 << 24) // step)
    assert n == 384001
    assert abs((5 * 1500 * 64 + 4 * (n + 256)) / 48000 - 42.0) < 0.05
    assert tm.seq_options([1, 2, 3, 1]) == tm.PATTERN_DEFAULT == 0x79
    f = tm.exp2_inc((lo << 24) + 8192 * step) / 2 ** 32 * 48000
    assert abs(f - 17.5) < 0.1                          # the fade-in ends there


def test_sequence_commands():
    """What would change a running sequence, or make it too loud, is refused; W, R and silence()
    end it."""
    def start(loud=False):
        g = tm.TestGen(3)
        assert g.command("L", 6) and g.command("O", tm.PATTERN_DEFAULT | loud << 16)
        assert g.command("W", tm.SEQUENCE)
        frames(g, 20)
        return g
    g = start()
    before = g.status()
    for c, v in (("E", 40000 | 50000 << 16), ("S", 5), ("K", 3), ("P", 7), ("O", 1), ("L", 5),
                 ("W", 8)):
        assert not g.command(c, v)
    assert g.status() == before and g.running
    assert g.command("L", 9) and g.command("F", 5) and g.running
    assert g.command("W", tm.SEQUENCE) and g.seq_count == 2
    assert g.command("R", 3) and g.wave == tm.SILENCE and g.command("K", 1)
    for end in (lambda g: g.command("W", tm.SINE), lambda g: g.silence()):
        g = start()
        end(g)
        assert not g.running and g.command("S", 5)
    assert start(loud=True).command("L", 0)
    g = tm.TestGen(3)
    assert not g.command("W", tm.SEQUENCE) and g.wave == tm.DUAL        # L 0


def test_sweep_position_at_the_highest_edge():
    """In a fade-out the position stays past the edge; at the highest one the increment can be
    2^31, half the rate, and no more."""
    assert max(tm.exp2_inc((tm.SW_HI_MAX << 24) + x) for x in (0, (1 << 24) - 2, (1 << 24) - 1)) \
        == 1 << 31


@pytest.mark.parametrize("wave", [w for w in range(8) if w != tm.SILENCE])
def test_time_limit(wave):
    g = tm.TestGen(3, limit_log2=10)
    assert g.command("L", 6) and g.command("W", wave)
    frames(g, 1023)
    assert g.wave == wave and g.command("L", 6)         # an accepted command starts it again
    frames(g, 1000)
    assert not g.command("L", 200)                      # a refused one doesn't
    frames(g, 23)
    assert g.wave == wave
    g.frame()
    assert g.wave == tm.SILENCE and not frames(g, 50).any()


def test_time_limit_every_command_restarts_it():
    g = tm.TestGen(3, limit_log2=8)
    assert g.command("W", tm.SINE)
    assert {c for c, _ in tm.LIMIT_RESTARTS} == set("WFLSEKPOR")
    for c, v in tm.LIMIT_RESTARTS:
        frames(g, 255)
        assert g.command(c, v) and g.wave == tm.SINE
    frames(g, 255)
    assert g.wave == tm.SINE
    g.frame()
    assert g.wave == tm.SILENCE


def test_time_limit_is_minutes():
    assert tm.TestGen().limit == 1 << 24 and round((1 << 24) / 48000 / 60, 1) == 5.8


@pytest.mark.parametrize("name", ["dual_44k1", "sine_level_route", "noise", "no_pink"])
def test_write_vectors(tmp_path, name):
    p = tmp_path / f"{name}.txt"
    n = tm.write_vectors(p, name, 2, name != "no_pink")
    lines = p.read_text().splitlines()
    assert n == sum(1 for ln in lines if ln.startswith("1 "))
    assert lines[0] == "2" and lines[1].startswith("3 ")
