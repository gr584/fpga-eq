"""Tests of model/eq_coef.py: EQ settings to coefficient words, and its golden vectors
(model/golden/eq_coef.json) for the XIAO's C filter design."""

from __future__ import annotations

import copy
import json
import math
import random
import sys
import zlib
from pathlib import Path

import numpy as np
import pytest

from model import biquad, eq_coef as ec, eq_iir, eq_iir_m10

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "max1000" / "host"))
import selftest_proto as sp  # noqa: E402


@pytest.fixture(scope="module")
def golden_file() -> dict:
    return json.loads(ec.GOLDEN.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def fresh() -> dict:
    return ec.golden()


# --- the golden file ------------------------------------------------------------------------

def test_golden_file_is_current(golden_file, fresh):
    """The committed vectors agree with the model under the rule the C code is held to
    (exact, except words whose reference lies at a rounding boundary within this
    platform's libm difference). If this fails after a model change, regenerate:
    uv run python -m model.eq_coef"""
    assert ec.compare(golden_file, fresh) == []


def test_reference_doubles_quantize_to_the_words(golden_file):
    """Check (1) of the C test, here in Python: the reference doubles give the words."""
    for b in golden_file["bands"]:
        if "error" in b:
            continue
        bq = biquad.Biquad(*(float.fromhex(x) for x in b["double"]))
        for kind in ec.ENGINES:
            try:
                got = list(ec.biquad_words(bq, kind))
            except ec.EqCoefError as e:
                got = e.code
            assert got == b[kind], b["band"]
    for p in golden_file["preamp"]:
        g = float.fromhex(p["linear"])
        for kind, m in ec.ENGINES.items():
            try:
                got = m.gain_word(g)
            except ValueError:
                got = "range"
            assert got == p[kind], p


def test_settings_images_rebuild_from_the_reference_doubles(golden_file):
    """The image of each settings case from its reference doubles (no design step):
    layout, gain words and CRC exactly; the CRC also as the FPGA link computes it."""
    for s in golden_file["settings"]:
        if "doubles" not in s:
            continue
        d = s["doubles"]
        for kind, m in ec.ENGINES.items():
            if "error" in s[kind]:
                continue
            gain = m.gain_word(float.fromhex(d["preamp"]))
            chans = []
            for name in ("L", "R"):
                stages = [ec.biquad_words(biquad.Biquad(*(float.fromhex(x) for x in c)), kind)
                          for c in d[name]]
                chans.append(m.ChannelEq(stages, gain))
            img = m.bank_image(chans[0], chans[1], m.STAGE_LOG2)
            assert ec.image_hex(img) == s[kind]["image"], (s["name"], kind)
            assert f"{sp.eq_crc(img):08x}" == s[kind]["crc"]
            assert f"{zlib.crc32(bytes.fromhex(s[kind]['image'])):08x}" == s[kind]["crc"]
            assert len(img) == ec.golden()["engines"][kind]["bank_words"]


def test_golden_covers_every_type_error_and_both_engines(golden_file):
    types = {b["band"].get("type") for b in golden_file["bands"]}
    assert set(ec.DESIGN_TYPES) | {"biquad"} <= types
    codes = {b.get("error") for b in golden_file["bands"]}
    for b in golden_file["bands"]:
        codes |= {b.get(k) for k in ec.ENGINES if isinstance(b.get(k), str)}
    assert {"type", "frequency", "q", "gain", "coefficients", "range", "unstable"} <= codes
    errs = {s[k].get("error") for s in golden_file["settings"] for k in ec.ENGINES}
    assert {"stages", "range", "q"} <= errs
    # cases where only one engine refuses, both ways
    assert any(b.get("m10") == "range" and isinstance(b.get("a7"), list)
               for b in golden_file["bands"])
    # the MAX1000's gain word reaches +-2048, the Cmod A7's only +-8 (Q4.44)
    assert any(isinstance(p["m10"], int) and p["a7"] == "range" for p in golden_file["preamp"])
    assert any(p["m10"] == p["a7"] == "range" for p in golden_file["preamp"])


# --- compare() ---------------------------------------------------------------------------------

def test_compare_catches_a_changed_word(golden_file):
    bad = copy.deepcopy(golden_file)
    i = next(i for i, b in enumerate(bad["bands"]) if isinstance(b.get("a7"), list))
    bad["bands"][i]["a7"][0] += 1
    assert any("a7" in p for p in ec.compare(golden_file, bad))
    bad = copy.deepcopy(golden_file)
    s = next(s for s in bad["settings"] if "crc" in s["m10"] and s["doubles"]["L"])
    img = ec.image_from_hex(s["m10"]["image"])
    img[0] ^= 4
    s["m10"]["image"] = ec.image_hex(img)
    assert any("settings" in p for p in ec.compare(golden_file, bad))


def test_compare_allows_only_a_boundary_flip():
    """A word may differ by one only when the reference lies within the double's
    difference of k + 1/2."""
    scale = float(eq_iir.ONE)
    ref = (12345 + 0.5) / scale                         # a value exactly at a boundary
    assert ec.near_boundary(ref, math.nextafter(ref, 1.0), scale)
    far = (12345 + 0.25) / scale
    assert not ec.near_boundary(far, math.nextafter(far, 1.0), scale)
    assert ec.doubles_close(1.0, 1.0 + 2.0 ** -50)
    assert not ec.doubles_close(1.0, 1.0 + 2.0 ** -40)


# --- the rules ------------------------------------------------------------------------------------

def _peak(f, q, g, **kw):
    return {"type": "peak", "f": f, "q": q, "gain_db": g, **kw}


def test_bands_that_are_off_are_skipped_and_unchecked():
    on = [_peak(100.0, 1.0, 3.0), _peak(1000.0, 2.0, -3.0)]
    mixed = [on[0], _peak(500.0, 0.0, 1.0, on=False), on[1]]
    for kind in ec.ENGINES:
        a = ec.settings_image({"channels": {"L": on}}, kind)
        b = ec.settings_image({"channels": {"L": mixed}}, kind)
        assert a == b


def test_link_uses_left_for_both_channels():
    left = [_peak(100.0, 1.0, 3.0)]
    for kind, m in ec.ENGINES.items():
        img = ec.settings_image({"link": True, "channels": {"L": left, "R": [_peak(50.0, 1.0, 9.0)]}}, kind)
        same = ec.settings_image({"channels": {"L": left, "R": left}}, kind)
        assert img == same


def test_settings_image_matches_the_engine_modules():
    """The design doc's example, built by hand from the engines' own functions."""
    s = {"preamp_db": -6.0, "channels": {"L": [_peak(63.0, 4.0, -5.0),
                                                {"type": "low_shelf", "f": 120.0, "q": 0.7,
                                                 "gain_db": 2.0}], "R": []}}
    for kind, m in ec.ENGINES.items():
        stages = [m.stage_words(m.peak(63.0, 4.0, -5.0)), m.stage_words(m.low_shelf(120.0, 0.7, 2.0))]
        g = m.gain_word_db(-6.0)
        want = m.bank_image(m.ChannelEq(stages, g), m.ChannelEq([], g), m.STAGE_LOG2)
        assert ec.settings_image(s, kind) == want


def test_error_order_and_location():
    with pytest.raises(ec.EqCoefError) as e:
        ec.band_biquad({"type": "peak", "f": 24000.0, "q": 0.0})
    assert e.value.code == "frequency"
    with pytest.raises(ec.EqCoefError) as e:
        ec.settings_image({"preamp_db": float("nan"), "channels": {"L": [{"type": "x"}]}}, "a7")
    assert e.value.code == "gain"                       # the preamp first
    with pytest.raises(ec.EqCoefError) as e:
        ec.settings_image({"channels": {"L": [_peak(100.0, 1.0, 1.0), {"type": "x"}],
                                        "R": [{"type": "y"}]}}, "m10")
    assert (e.value.code, e.value.channel, e.value.band) == ("type", "L", 1)
    many = [_peak(100.0, 1.0, 1.0)] * 17
    with pytest.raises(ec.EqCoefError) as e:
        ec.settings_image({"channels": {"L": many[:15] + [{"type": "x"}]}, "R": []}, "m10")
    assert e.value.code == "type"                       # 16 on: fits, then the bad band
    with pytest.raises(ec.EqCoefError) as e:
        ec.settings_image({"channels": {"L": many + [{"type": "x"}]}}, "m10")
    assert (e.value.code, e.value.band) == ("stages", None)   # count before the bands


def test_stable_matches_the_poles():
    """stable() on the integer words agrees with the pole radius, away from the edge."""
    rng = random.Random(3)
    for kind, m in ec.ENGINES.items():
        one = m.ONE
        for _ in range(2000):
            w3 = rng.randint(-2 * one, 2 * one)
            w4 = rng.randint(-one - one // 4, one + one // 4)
            r = float(np.max(np.abs(np.roots([1.0, -w3 / one, -w4 / one]))))
            if abs(r - 1.0) < 1e-9:
                continue
            assert ec.stable((one, 0, 0, w3, w4), kind) == (r < 1.0)


def test_engine_sizes_and_ranges(fresh):
    assert fresh["engines"]["m10"] == {"coef_bits": 32, "coef_frac": 29, "gain_unity": 20,
                                       "stages": 16, "bank_words": 256}
    assert fresh["engines"]["a7"] == {"coef_bits": 48, "coef_frac": 44, "gain_unity": 44,
                                      "stages": 32, "bank_words": 1024}
    assert sp.eq_bank_words(sp.EQ_KIND_M10, 4) == 256
    assert sp.eq_bank_words(sp.EQ_KIND_A7, 5) == 1024
    assert eq_iir.EQ_KIND == sp.EQ_KIND_A7
    assert eq_iir_m10.STAGE_LOG2 == 4
