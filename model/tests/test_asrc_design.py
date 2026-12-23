"""Tests of the ASRC coefficient design (model/asrc_design.py) and the generated package."""

import numpy as np
import pytest

from model import asrc_design as ad
from model import asrc_model as am


@pytest.fixture(scope="module")
def d():
    return ad.design()


def test_package_is_up_to_date(d):
    """rtl/asrc/asrc_coef_pkg.vhd must be exactly what the generator produces."""
    assert ad.PKG_PATH.read_text() == ad.vhdl_package(d), \
        "stale package: run `uv run python -m model.asrc_design`"


def test_package_parses_back(d):
    cf = am.load_coefs()
    assert (cf.n, cf.l, cf.half) == (d.n, d.l, d.half)
    assert list(cf.rom[: d.half]) == d.rom.tolist()
    assert list(cf.rom_shl) == d.rom_shl.tolist()
    assert list(cf.hb_coef) == d.hb_coef.tolist() and list(cf.hb_shl) == d.hb_shl.tolist()
    assert cf.delay == ad.DELAY and cf.m_w == 18 and cf.mu_w == ad.MU_W


def test_parameters_within_limits(d):
    assert d.n % 2 == 0 and d.n <= 64
    assert ad.DELAY >= d.n // 2 + 8, "read point too close to the newest sample"
    assert ad.DELAY <= 40, "tracker default G_DELAY is 40"
    lim = 1 << 17
    assert -lim <= d.rom.min() and d.rom.max() < lim
    assert -lim <= d.hb_coef.min() and d.hb_coef.max() < lim
    assert np.all(np.diff(d.rom_shl) <= 0), "segment shifts must be non-increasing"
    fg = d.figures
    assert fg["interp_delta_max"] < lim               # 18-bit signed delta
    assert -lim <= fg["interp_m_min"] and fg["interp_m_max"] < lim  # 18-bit mantissa
    assert fg["interp_aligned_max"] < 1 << 23         # 24-bit signed aligned values / c
    assert fg["interp_acc_w"] <= 49 and fg["hb_acc_w"] <= 49


def test_memory_budget(d):
    # Coefficient ROM 2560 x 18 bit = 5 units of 512x18 (the size budget the ASRC was
    # designed to), + 2 for the buffer (256 x 24 bit x 2 ch) + 1 for the decimator delay
    # lines (127 x 24 bit x 2 ch). On the Cmod A7 the datapath takes 3 block RAM tiles
    # (docs/rx-asrc-design.md, "Resources").
    assert d.figures["rom_blocks"] == 5
    assert d.figures["rom_blocks"] + 2 + 1 <= 9


def test_interpolator_response(d):
    fg = d.figures
    hi, lo = fg["rom_ripple_db"]
    assert -0.01 <= lo and hi <= 0.01
    assert fg["rom_stop_db"] <= -95.0
    # Images of a 1 kHz tone at 44.1 kHz: summed power far below the -100 dB target.
    assert fg["rom_img_1k_44k1"][0] <= -110.0
    # Worst single image of a 20 kHz tone (sits at the stopband edge).
    assert fg["rom_img_20k_44k1"][1] <= -90.0


def test_halfband_response(d):
    fg = d.figures
    hi, lo = fg["hb_q_ripple_db"]
    assert -0.001 <= lo and hi <= 0.001
    assert fg["hb_q_stop_db"] <= -95.0
    taps = ad.hb_full_taps(d.hb_coef, d.hb_shl)
    assert len(taps) == ad.HB_LEN and np.array_equal(taps, taps[::-1])
    c = ad.HB_LEN // 2
    assert np.all(taps[c + 2::2] == 0) and taps[c] == 1 << 23  # half-band structure


def test_interp_bounds_match_brute_force(d):
    """The accumulator / mantissa bounds hold for the actual coefficient sets."""
    cf = am.load_coefs()
    rng = np.random.default_rng(0)
    p = np.concatenate([np.arange(d.l), rng.integers(0, d.l, 200)])
    mu = np.concatenate([np.zeros(d.l, int), rng.integers(0, 1 << ad.MU_W, 200)])
    p = np.concatenate([p, p]); mu = np.concatenate([mu, np.full(len(mu), (1 << ad.MU_W) - 1)])
    m, s = am.coef_arrays(p, mu, cf)
    assert m.min() >= -(1 << 17) and m.max() < 1 << 17
    sum_abs = np.abs(m << s).sum(axis=0).max()
    assert sum_abs <= d.figures["interp_sum_abs_c"]
    assert (1 << 23) * sum_abs < 1 << (cf.acc_w - 1)
