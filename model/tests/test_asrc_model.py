"""Tests of the bit-exact ASRC model (model/asrc_model.py): self-consistency, error bounds
against float references, and the quality targets of docs/rx-asrc-design.md.

Quality numbers are printed (run with -s to see them) and recorded in docs/asrc-numerics.md.
"""

from fractions import Fraction

import numpy as np
import pytest

from model import analysis as an
from model import asrc_design as ad
from model import asrc_model as am

CF = am.load_coefs()
FS_OUT = 48000
N_OUT = 1 << 16
AMP = 10 ** (-1 / 20) * am.SMAX  # -1 dBFS


def sine_int(f, fs, n, amp=AMP, phase=0.1):
    t = np.arange(n)
    return np.round(amp * np.sin(2 * np.pi * f * t / fs + phase)).astype(np.int64)


# --------------------------------------------------------------------------------------
# Self-consistency


def test_phase_and_mu():
    assert am.phase_and_mu(0) == (0, 0)
    p, mu = am.phase_and_mu((1 << 24) - 1)
    assert p == CF.l - 1 and mu == (1 << CF.mu_w) - 1
    for frac in (1, 12345, 1 << 23, 9_999_999):
        p, mu = am.phase_and_mu(frac)
        pl = frac * CF.l
        assert p == pl >> 24 and mu == (pl % (1 << 24)) >> (24 - CF.mu_w)
    with pytest.raises(ValueError):
        am.phase_and_mu(1 << 24)


def test_coef_scalar_vs_vector():
    rng = np.random.default_rng(3)
    p = rng.integers(0, CF.l, 50)
    mu = rng.integers(0, 1 << CF.mu_w, 50)
    m, s = am.coef_arrays(p, mu)
    for j, k in enumerate(range(-CF.n // 2 + 1, CF.n // 2 + 1)):
        for i in range(0, 50, 7):
            assert am.interp_coef(k, int(p[i]), int(mu[i])) == (m[j, i], s[j, i])


def test_coef_at_exact_table_points():
    """With mu = 0 the coefficient is the table value at index |kL - p| (rounded to m)."""
    for p in (0, 1, CF.l // 2, CF.l - 1):
        for k in (-CF.n // 2 + 1, -1, 0, 1, 2, CF.n // 2):
            m, s = am.interp_coef(k, p, 0)
            c = CF.aligned(abs(k * CF.l - p))
            assert m == (c if s == 0 else (c + (1 << (s - 1))) >> s)
    # Outermost taps: k = N/2 with p = 0 hits the zero at index N*L/2.
    assert am.interp_coef(CF.n // 2, 0, 0) == (0, CF.rom_shl[CF.half >> CF.seg_bits])


def test_circular_equals_linear():
    """interp_sample (circular buffer, all wrap cases) == vectorized interp_linear."""
    rng = np.random.default_rng(4)
    buf = rng.integers(am.SMIN, am.SMAX + 1, 256)
    lin = np.concatenate([buf, buf, buf])  # position 256 + i == buffer index i
    idx = np.concatenate([np.arange(256), rng.integers(0, 256, 100)])
    frac = np.concatenate([rng.integers(0, 1 << 24, 256), np.full(50, 0), np.full(50, (1 << 24) - 1)])
    want = am.interp_linear(lin, idx + 256, frac)
    got = [am.interp_sample(list(buf), int(i), int(f)) for i, f in zip(idx, frac)]
    assert np.array_equal(want, got)


def test_dc_and_saturation():
    buf = [am.SMAX] * 256
    for f in (0, 1, 1 << 23, (1 << 24) - 1):
        y, acc = am.interp_sample(buf, 7, f, return_acc=True)
        assert abs(y - am.SMAX) <= 2 ** 23 * 0.002  # DC gain ~1 (passband ripple)
    # Worst-case sign pattern: |acc| >> full scale -> saturates, accumulator bound holds.
    p, mu = am.phase_and_mu(1 << 23)
    buf = [0] * 256
    for k in range(-CF.n // 2 + 1, CF.n // 2 + 1):
        m, _ = am.interp_coef(k, p, mu)
        buf[(100 + k) % 256] = am.SMAX if m >= 0 else am.SMIN
    y, acc = am.interp_sample(buf, 100, 1 << 23, return_acc=True)
    assert y == am.SMAX and acc > 2 * (1 << 46)
    y = am.interp_sample([am.SMIN if v == am.SMAX else am.SMAX for v in buf], 100, 1 << 23)
    assert y == am.SMIN


def test_fixed_vs_float_error_bound():
    """Bit-exact output vs float evaluation of the same quantized table at the exact
    position rd_frac/2^24: |error| <= analytic bound (mu truncation, c and m rounding,
    final rounding), and the rms error is tiny."""
    rng = np.random.default_rng(5)
    n = 4000
    x = rng.integers(am.SMIN, am.SMAX + 1, 600)
    idx = rng.integers(30, 560, n)
    frac = np.concatenate([rng.integers(0, 1 << 24, n - 4), [0, 1, (1 << 24) - 2, (1 << 24) - 1]])
    y = am.interp_linear(x, idx, frac)
    yf = am.interp_float(x, idx, frac, h=am.rom_prototype(), n=CF.n, l=CF.l)
    # Bound per read.
    pl = frac * CF.l
    p = pl >> 24
    al = CF.aligned_table
    shl = np.array(CF.rom_shl)
    bound = np.full(n, 0.5)
    for k in range(-CF.n // 2 + 1, CF.n // 2 + 1):
        a = k * CF.l - p
        ia, ib = np.abs(a), np.abs(a - 1)
        delta = np.abs(al[ib] - al[ia])
        s = shl[np.minimum(ia, ib) >> CF.seg_bits]
        err_c = delta / 2.0 ** CF.mu_w + 0.5 + np.where(s > 0, 2.0 ** (s - 1), 0.0)
        bound += np.abs(x[idx + k]) * err_c / 2.0 ** 23
    err = y - np.clip(yf, am.SMIN, am.SMAX)  # saturation is part of both
    assert np.all(np.abs(err) <= bound + 1e-6)
    rms = np.sqrt(np.mean(err**2))
    print(f"\nfixed vs float (same table): max |err| {np.abs(err).max():.1f} LSB, rms {rms:.2f} LSB "
          f"(random full-scale data), max bound {bound.max():.1f}")
    assert rms < 40.0  # ~ -112 dB re full-scale rms of random data


def test_fixed_vs_design_float():
    """Against the unquantized design (float table, exact position): small error."""
    x = sine_int(1000, 44100, 3000)
    idx, frac = am.ideal_positions(2000, Fraction(441, 480), Fraction(40))
    y = am.interp_linear(x, idx, frac)
    yf = am.interp_float(x, idx, frac)
    err = y - yf
    assert np.sqrt(np.mean(err**2)) / (AMP / np.sqrt(2)) < 10 ** (-105 / 20)


# --------------------------------------------------------------------------------------
# Decimator


def test_hb_streaming_equivalence():
    rng = np.random.default_rng(6)
    x = rng.integers(am.SMIN, am.SMAX + 1, 700)
    y = am.hb_decimate(x)
    assert len(y) == 350
    assert np.array_equal(am.hb_decimate_np(x), y)
    # Split stream with history == one stream.
    assert am.hb_decimate(x[300:], history=x[:300]) == y[150:]
    # DatapathModel (one sample at a time, both channels) == hb_decimate.
    dm = am.DatapathModel(decimate=True)
    for v in x:
        dm.write(int(v), int(-v - 1))
    assert dm.widx == 350 % 256
    assert dm.buf[0][:350 - 256] == y[256:] and dm.buf[0][350 - 256:] == y[350 - 256:256]
    assert dm.buf[1][:350 - 256] == am.hb_decimate(-x - 1)[256:]


def test_hb_vs_float():
    rng = np.random.default_rng(7)
    x = rng.integers(am.SMIN, am.SMAX + 1, 2000)
    y = am.hb_decimate_np(x)
    yf = am.hb_decimate_float(x, CF.hb_taps / 2.0**CF.hb_frac)
    assert np.abs(np.clip(yf, am.SMIN, am.SMAX) - y).max() <= 0.5 + 1e-6
    # Saturation: sign-of-taps pattern drives the output past full scale.
    pat = np.where(CF.hb_taps >= 0, am.SMAX, am.SMIN)
    out = am.hb_decimate_np(np.concatenate([[0], pat]))  # window x[1..127] ends at n=127 (odd)
    assert out[63] == am.SMAX


def test_hb_dc_gain_and_alias_rejection():
    dc = am.hb_decimate_np(np.full(400, 1 << 22))
    assert abs(dc[-1] / (1 << 22) - 1) < 2e-5  # DC gain 1 within 0.0002 dB
    for fs_in, f_in in ((96000, 26300.0), (96000, 30000.0), (96000, 47000.0), (88200, 24150.0),
                        (88200, 30000.0)):
        x = sine_int(f_in, fs_in, 40000)
        y = am.hb_decimate_np(x)[200:]
        f_alias = fs_in / 2 - f_in
        _, a, *_ = an.sine_fit(y.astype(float), fs_in / 2, f0=f_alias)
        att = 20 * np.log10(max(a, 1e-3) / AMP)
        print(f"\nHB alias {fs_in} Hz in, {f_in} Hz -> {f_alias} Hz: {att:.1f} dB")
        assert att <= -90.0


# --------------------------------------------------------------------------------------
# Quality targets (ideal read positions)


def _thdn(fs_in, f0, ppm=0.0, decimate=False, start=40):
    n_in = int(N_OUT * fs_in / FS_OUT * 1.01) + 400
    x = sine_int(f0, fs_in, n_in)
    if decimate:
        x = am.hb_decimate_np(x)[100:]
        fs_in = fs_in / 2
    y = am.resample(x, fs_in, FS_OUT, N_OUT, ppm=ppm, start=start)
    return an.analyze_tone(y[512:], FS_OUT), y


@pytest.mark.parametrize("fs_in,ppm,decimate", [
    (44100, 0.0, False), (44100, 200.0, False),
    (48000, 200.0, False), (48000, -200.0, False),
    (32000, 0.0, False), (32000, -200.0, False),
    (88200, 200.0, True), (96000, 0.0, True), (96000, -200.0, True),
])
def test_thdn_1k(fs_in, ppm, decimate):
    r, _ = _thdn(fs_in, 997.0 if fs_in != 44100 else 1000.0, ppm, decimate)
    print(f"\nTHD+N {fs_in} Hz{'(dec)' if decimate else ''} {ppm:+.0f} ppm -> 48k, -1 dBFS 1 kHz: "
          f"{r.thdn_db:.1f} dB (SNR {r.snr_db:.1f}, THD {r.thd_db:.1f})")
    assert r.thdn_db <= -100.0
    assert r.amp == pytest.approx(AMP, rel=0.002)


@pytest.mark.parametrize("f0,limit", [(5000.0, -100.0), (10000.0, -97.0), (15000.0, -93.0),
                                      (19000.0, -87.0)])
def test_thdn_higher_tones(f0, limit):
    """Not a stated target; records how the summed images of higher tones grow
    (every image folds back somewhere into the output band)."""
    r, _ = _thdn(44100, f0)
    print(f"\nTHD+N 44.1k -> 48k, -1 dBFS {f0:.0f} Hz: {r.thdn_db:.1f} dB")
    assert r.thdn_db <= limit


def test_passband_ripple_measured():
    """Amplitude of tones through the bit-exact model, 44.1k -> 48k: within +/-0.01 dB."""
    gains = []
    for f0 in (20.0, 100.0, 1000.0, 5000.0, 9000.0, 13000.0, 17000.0, 19000.0, 20000.0):
        x = sine_int(f0, 44100, 20000)
        y = am.resample(x, 44100, FS_OUT, 16384, start=40)
        _, a, *_ = an.sine_fit(y.astype(float), FS_OUT, f0=f0)
        gains.append(20 * np.log10(a / AMP))
    print("\npassband gains (dB): " + ", ".join(f"{g:+.4f}" for g in gains))
    assert max(gains) <= 0.01 and min(gains) >= -0.01


@pytest.mark.parametrize("f0", [1000.0, 10000.0, 20000.0])
def test_image_rejection(f0):
    """Largest spurious line anywhere in 0..24 kHz (not only the audio band), 44.1k -> 48k."""
    _, y = _thdn(44100, f0)
    spur = an.max_spur_db(y[512:], FS_OUT, f_lo=20.0, f_hi=23990.0)
    print(f"\nworst spur 0..24 kHz, {f0:.0f} Hz tone: {spur:.1f} dB")
    assert spur <= -90.0


# --------------------------------------------------------------------------------------
# Test vectors


def _parse_stream(path):
    w, r = [], []
    for line in path.read_text().splitlines():
        v = [int(t) for t in line.split()]
        if v[0] == 0:
            assert len(v) == 3
            w.append(v[1:])
        else:
            assert v[0] == 1 and len(v) == 5
            r.append(v[1:])
    return np.array(w), np.array(r)


def test_vectors(tmp_path):
    counts = am.write_all_vectors(tmp_path)
    w, r = _parse_stream(tmp_path / "asrc_interp_vectors.txt")
    assert counts["asrc_interp_vectors.txt"] == len(r) > 1500
    assert set(r[:, 0]) == set(range(256))                       # every rd_idx (wrap cases)
    assert {0, (1 << 24) - 1} <= set(r[:, 1])                    # extreme fracs
    assert np.all((w >= am.SMIN) & (w <= am.SMAX))
    assert np.any(r[:, 2] == am.SMAX) and np.any(r[:, 2] == am.SMIN)  # saturation exercised
    assert np.any(np.abs(r[:, 2]) < 4)                            # rounding near zero
    w2, r2 = _parse_stream(tmp_path / "asrc_dp_hb_vectors.txt")
    assert len(w2) > 1500 and len(r2) > 1000
    hin = np.loadtxt(tmp_path / "asrc_hb_in.txt", dtype=np.int64)
    hout = np.loadtxt(tmp_path / "asrc_hb_out.txt", dtype=np.int64)
    assert len(hout) == len(hin) // 2 and np.array_equal(hout[:, 0], np.arange(len(hout)))
    assert np.array_equal(hout[:, 1], am.hb_decimate_np(hin[:, 0]))
    assert np.array_equal(hout[:, 2], am.hb_decimate_np(hin[:, 1]))
    # Deterministic.
    am.write_interp_vectors(tmp_path / "again.txt")
    assert (tmp_path / "again.txt").read_text() == (tmp_path / "asrc_interp_vectors.txt").read_text()


@pytest.mark.parametrize("decimate", [False, True])
def test_stream_vectors_independent_of_reset_state(decimate):
    """Expected outputs must not depend on buffer RAM / decimator delay-line reset contents."""
    ops = am.interp_vector_ops(seed=11, n_random=50, decimate=decimate)
    rng = np.random.default_rng(12)
    clean = am.DatapathModel(decimate)
    dirty = am.DatapathModel(decimate)
    dirty.buf = [[int(v) for v in rng.integers(am.SMIN, am.SMAX + 1, 256)] for _ in range(2)]
    dirty.hist = [[int(v) for v in rng.integers(am.SMIN, am.SMAX + 1, len(h))] for h in dirty.hist]
    for op in ops[:2500]:
        if op[0] == "w":
            clean.write(op[1], op[2])
            dirty.write(op[1], op[2])
        else:
            assert clean.read(op[1], op[2]) == dirty.read(op[1], op[2])


def test_stream_vectors_replay(tmp_path):
    """Replaying the stream file with an independent circular buffer reproduces the outputs."""
    p = tmp_path / "v.txt"
    am.write_interp_vectors(p)
    buf = [[0] * 256, [0] * 256]
    j = 0
    for line in p.read_text().splitlines()[:3000]:
        v = [int(t) for t in line.split()]
        if v[0] == 0:
            buf[0][j % 256], buf[1][j % 256] = v[1], v[2]
            j += 1
        else:
            assert am.interp_sample(buf[0], v[1], v[2]) == v[3]
            assert am.interp_sample(buf[1], v[1], v[2]) == v[4]
