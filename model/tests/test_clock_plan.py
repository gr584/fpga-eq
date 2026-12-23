"""Tests of model/clock_plan.py: the planned clock settings and the searches behind them."""

from fractions import Fraction as F

import pytest

from model import clock_plan as cp


@pytest.mark.parametrize("plan", cp.PLANS, ids=lambda p: p.name.split(":")[0])
def test_plans_within_limits(plan):
    assert plan.problems() == []


def test_step1_is_the_bring_up_clock():
    """The Cmod A7's bring-up: 12 MHz x 213/26 = 98.3077 MHz, 2048 clocks per output."""
    assert cp.STEP1.core == F(12_000) * 213 / 26
    assert cp.STEP1.fs_ppm == pytest.approx(37.56, abs=0.01)


def test_step2_and_step3_share_the_rtl():
    for p in (cp.STEP2, cp.STEP3):
        assert p.out_div == 1888 and p.setting.fout(0) == 4 * p.core
        # 1888 core clocks x 4 serializer bits = 7552 = 128 UI x 59 bits
        assert p.out_div * 4 == 128 * 59
    assert cp.STEP3.core == F(90_625) and cp.STEP3.setting.fout(0) == F(362_500)
    assert not cp.STEP3.setting.fractional
    assert cp.STEP3.fs_ppm == pytest.approx(11.03, abs=0.01)
    assert cp.STEP2.fs_ppm == pytest.approx(-678.7, abs=0.1)


def test_option_a():
    assert cp.OPTION_A.core == F(295_000, 3)
    assert cp.OPTION_A.fs_ppm == pytest.approx(298.39, abs=0.01)


def test_no_whole_number_single_tile_beats_step3():
    """From 50 MHz, k = 59 (362.5 MHz) is the closest whole-number setting for any
    k x 6.144 MHz up to the BUFG limit, and k = 16 cannot do better than +298 ppm."""
    best = cp.best_per_multiple(F(50_000), range(16, 76))
    errs = {k: abs(cp.ppm(s.fout(0), k * cp.UI_RATE)) for k, s in best.items()}
    assert min(errs, key=errs.get) == 59
    assert errs[59] == pytest.approx(11.03, abs=0.01)
    assert errs[16] == pytest.approx(298.39, abs=0.01)


def test_step2_is_the_best_pair_from_12mhz():
    s = cp.best_pair(F(12_000), 1888 * cp.FS)
    assert s.fout(1) == cp.STEP2.core and s.fout(0) == 4 * s.fout(1)


def test_limits_are_enforced():
    # 12 MHz cannot drive a PLL (input >= 19 MHz)
    assert cp.Setting(cp.PLL, F(12_000), 1, F(64), ((0, F(8)),)).problems()
    # fractional CLKOUT1 is not allowed
    assert cp.Setting(cp.MMCM, F(50_000), 1, F(14), ((1, F(29, 4)),)).problems()
    # VCO above 1200 MHz on the MMCM
    assert cp.Setting(cp.MMCM, F(50_000), 1, F(29), ((0, F(4)),)).problems()
