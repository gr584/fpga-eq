"""Tests of model/analysis.py against synthetic signals with known distortion and noise."""

import numpy as np
import pytest
import scipy.signal as sg

from model import analysis as an

FS = 48000.0
N = 1 << 16


def tone(f, amp=1.0, phase=0.3, n=N, fs=FS):
    t = np.arange(n) / fs
    return amp * np.cos(2 * np.pi * f * t + phase)


def test_window_shape():
    w = an.blackman_harris7(1024)
    assert w.max() == pytest.approx(1.0, abs=1e-9)
    assert w[0] == pytest.approx(0.0, abs=1e-6)
    assert np.allclose(w[1:], w[1:][::-1])  # periodic window: symmetric about n/2


@pytest.mark.parametrize("f0", [997.0, 1000.37, 10010.123, 19000.0])
def test_clean_tone_non_coherent(f0):
    r = an.analyze_tone(tone(f0, 0.7), FS)
    assert r.freq == pytest.approx(f0, abs=0.05)
    assert r.amp == pytest.approx(0.7, rel=1e-3)
    assert r.thdn_db < -150  # window side lobes must not count as noise


@pytest.mark.parametrize("snr", [60.0, 100.0, 120.0])
def test_white_noise_snr(snr):
    rng = np.random.default_rng(1)
    amp = 0.9
    # Noise rms so that the in-band (20 Hz .. 20 kHz) SNR equals `snr`.
    frac = (20000.0 - 20.0) / (FS / 2)
    sigma = np.sqrt(amp**2 / 2 / 10 ** (snr / 10) / frac)
    x = tone(1234.5, amp) + rng.normal(0.0, sigma, N)
    r = an.analyze_tone(x, FS)
    assert r.snr_db == pytest.approx(snr, abs=0.3)
    assert r.thdn_db == pytest.approx(-snr, abs=0.3)
    assert an.thdn_db(x, FS) == pytest.approx(r.thdn_db)
    assert an.snr_db(x, FS) == pytest.approx(r.snr_db)


def test_harmonic_distortion():
    # -80 dB 2nd harmonic and -90 dB 3rd: THD = 10log(1e-8 + 1e-9) = -79.59 dB.
    x = tone(1000.3) + 1e-4 * tone(2000.6, phase=1.0) + 10 ** (-90 / 20) * tone(3000.9, phase=2.0)
    r = an.analyze_tone(x, FS)
    want = 10 * np.log10(1e-8 + 1e-9)
    assert r.thd_db == pytest.approx(want, abs=0.1)
    assert r.thdn_db == pytest.approx(want, abs=0.1)
    assert r.snr_db > 140  # harmonics excluded from SNR
    assert an.max_spur_db(x, FS) == pytest.approx(-80.0, abs=0.1)


def test_out_of_band_ignored():
    x = tone(1000.0) + 1e-2 * tone(22000.0) + 1e-2 * tone(5.0) + 0.3
    assert an.thdn_db(x, FS) < -140  # 22 kHz, 5 Hz and DC are outside 20 Hz..20 kHz


def test_spur_between_bins():
    x = tone(1000.0) + 1e-5 * tone(7777.77)
    assert an.max_spur_db(x, FS) == pytest.approx(-100.0, abs=0.1)


def test_quantized_tone_thdn():
    # 24-bit quantization of a -1 dBFS sine: theory SNR = 6.02*24 + 1.76 - 1 + band factor.
    amp = 10 ** (-1 / 20) * (2**23 - 1)
    x = np.round(tone(997.0, amp))
    expect = -(6.02 * 24 + 1.76 - 1 + 10 * np.log10(24000 / 19980))
    assert an.thdn_db(x, FS) == pytest.approx(expect, abs=1.0)


def test_sine_fit():
    rng = np.random.default_rng(2)
    x = tone(1234.567, 0.5, phase=-1.1) + 0.01 + rng.normal(0, 1e-4, N)
    f, a, ph, dc, res = an.sine_fit(x, FS)
    assert f == pytest.approx(1234.567, abs=1e-4)
    assert a == pytest.approx(0.5, rel=1e-5)
    assert ph == pytest.approx(-1.1, abs=1e-4)
    assert dc == pytest.approx(0.01, abs=1e-5)
    assert np.std(res) == pytest.approx(1e-4, rel=0.05)


def test_filter_helpers():
    h = sg.firwin(101, 0.2, window=("kaiser", 8.0), fs=1.0)
    f, mag = an.freq_response(h, fs=1.0)
    hi, lo = an.passband_ripple_db(f, mag, 0.1)
    assert -0.01 < lo <= hi < 0.01
    assert an.stopband_atten_db(f, mag, 0.3) < -75
    assert an.stopband_atten_db(f, mag, 0.3, 0.35) <= an.stopband_atten_db(f, mag, 0.3) + 1e-9


def test_stereo_txt_roundtrip(tmp_path):
    a = [0, 1, -1, 2**23 - 1, -(2**23)]
    b = [5, -6, 7, -8, 9]
    p = tmp_path / "x.txt"
    an.write_stereo_txt(p, a, b)
    assert p.read_text().splitlines()[1] == "1 -6"
    ra, rb = an.read_stereo_txt(p)
    assert ra.tolist() == a and rb.tolist() == b
    # mono shorthand, comments and blank lines
    p.write_text("# header\n3\n\n4 5  # trailing\n")
    ra, rb = an.read_stereo_txt(p)
    assert ra.tolist() == [3, 4] and rb.tolist() == [3, 5]
    with pytest.raises(ValueError):
        an.write_stereo_txt(p, [1, 2], [3])


# --- thdn_fit_db: sine-fit residual THD+N (sees close-in spurs that analyze_tone hides)


def test_thdn_fit_clean_and_noise():
    rng = np.random.default_rng(3)
    x = tone(1000.0, 0.8, n=1024)
    assert an.thdn_fit_db(x, FS, f0=1000.0) < -200
    frac = (20000.0 - 20.0) / (FS / 2)
    sigma = np.sqrt(0.8**2 / 2 / 10 ** (95 / 10) / frac)   # -95 dB in band
    y = x + rng.normal(0.0, sigma, 1024)
    assert an.thdn_fit_db(y, FS, f0=1000.0) == pytest.approx(-95.0, abs=0.7)


@pytest.mark.parametrize("fm", [100.0, 250.0, 3000.0])
def test_thdn_fit_sees_close_in_sidebands(fm):
    # phase modulation: two sidebands at +/-fm, each -86 dBc (total -83 dBc)
    n = 1024
    beta = 2 * 10 ** (-86 / 20)
    t = np.arange(n) / FS
    x = 0.8 * np.sin(2 * np.pi * 1000.0 * t + 0.3 + beta * np.sin(2 * np.pi * fm * t))
    got = an.thdn_fit_db(x, FS, f0=1000.0)
    assert got == pytest.approx(-83.0, abs=1.0)
    if fm < 375:   # inside analyze_tone's main-lobe exclusion: hidden there
        assert an.analyze_tone(x, FS).thdn_db < -100


def test_thdn_fit_additive_spur_and_band_limit():
    n = 2048
    x = tone(1000.0, 0.8, n=n)
    spur = 0.8 * 10 ** (-80 / 20)
    y = x + tone(1250.0, spur, phase=1.0, n=n)
    assert an.thdn_fit_db(y, FS, f0=1000.0) == pytest.approx(-80.0, abs=0.5)
    z = x + tone(22000.0, spur, phase=1.0, n=n)               # out of band
    assert an.thdn_fit_db(z, FS, f0=1000.0) < -120


@pytest.mark.parametrize("n", [1, 64, 256])
def test_fade_check(n):
    cyc, amp, start = 0.0217, 7476354.0, 3000
    k = np.arange(6000)
    gain = np.clip(1 - (k - start + 1) / n, 0, 1)
    x = np.floor(amp * np.sin(2 * np.pi * cyc * k + 0.4) * gain + 0.5)
    r = an.fade_check(x, cyc, n)
    assert r.end == start + n - 1 and r.zeros == 6000 - r.end and r.resid < 5
    # an unmute, in reverse; a fade of another length and a click in the silence show
    assert an.fade_check(np.concatenate([np.zeros(100), x[::-1]])[::-1], cyc, n).resid < 5
    assert an.fade_check(x, cyc, 2 * n + 30).resid > 0.05 * amp
    x[start + n + 500] = 9.0
    assert an.fade_check(x, cyc, n).zeros == 501
    with pytest.raises(ValueError):
        an.fade_check(x[:start], cyc, n)
