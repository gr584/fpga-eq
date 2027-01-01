"""Tests of the host protocol of the board core's UART ports (status format 11, helpers).

    uv run pytest host/test_selftest_proto.py

The generator's sine table and arithmetic are tested in model/tests/test_testgen_model.py.
"""

import sys
import types
import zlib
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import selftest_proto as pr  # noqa: E402
from model import eq_iir  # noqa: E402
from model import fir_coef  # noqa: E402
from model import testgen_model as tm  # noqa: E402
from model import testgen_tables as tt  # noqa: E402


def _packet(kind: int, seq: int, payload: bytes) -> bytes:
    body = bytes([kind, seq, len(payload)]) + payload
    c = pr.crc16(body)
    return pr.SYNC + body + bytes([c >> 8, c & 0xFF])


def _record(**kw) -> bytearray:
    """A format 12 payload of zeros, with bytes set by offset: b12=b".."."""
    p = bytearray(pr.LEN_STATUS)
    p[0] = pr.ST_VERSION
    for k, v in kw.items():
        i = int(k[1:])
        p[i:i + len(v)] = v
    return p


def test_crc16_check_value():
    assert pr.crc16(b"123456789") == 0x29B1     # CRC-16/CCITT-FALSE


def test_command_checksum():
    c = pr.command("R", 5)
    assert c[0] == 0x5A and c[1] == ord("R") and c[2] == 5 and len(c) == 7
    assert (sum(c[1:6]) + c[6]) & 0xFF == 0xFF
    assert pr.mute_data(True) == 0xA1 and pr.mute_data(False, 0) == 0
    c = pr.command("E", pr.edges(42790, 63200))
    assert c[2:6] == (42790 | 63200 << 16).to_bytes(4, "little")
    assert (sum(c[1:6]) + c[6]) & 0xFF == 0xFF


def test_parser_resync_and_crc():
    assert pr.LEN_STATUS == 232 and pr.ST_VERSION == 12
    st = _packet(pr.T_STATUS, 3, bytes(_record()))
    bad = bytearray(_packet(pr.T_STATUS, 4, bytes(_record())))
    bad[20] ^= 1
    old = _packet(pr.T_STATUS, 5, bytes([9]) + bytes(179))  # format 9: another length
    new = _packet(pr.T_STATUS, 6, bytes([12]) + bytes(227)) # a later one of the same length
    sens = _packet(0x56, 7, bytes(28))                      # the old sensor packet: skipped
    longest = _packet(pr.T_STATUS, 8, bytes(255))
    stream = b"\x00\xA5\x13" + st + bytes(bad) + sens + old + new + longest + st
    p = pr.Parser()
    out = []
    for i in range(0, len(stream), 37):              # arbitrary chunking
        out += p.feed(stream[i:i + 37])
    assert [x.seq for x in out] == [3, 3]
    assert p.crc_errors == 1 and p.wrong_format == 3
    assert p.skipped == 3 + len(bad) + len(sens)
    assert p.n_packets == 5 and not p.buf
    assert out[0].version == 12 and out[0].sensors is None    # flag clear: no sensors


def test_resampler_bypass():
    p = _record(b3=bytes([0x07]), b4=(90_625_000).to_bytes(4, "little"),
                b56=(123_456_789).to_bytes(4, "little"))
    s = pr.Status.parse(0, bytes(p))
    assert s.input_sel == 3 and s.asrc_byp and "resampler bypassed" in s.line()
    # the source runs from the output's clock, whatever the NCO is set to
    assert s.expected_period() == 1888 and s.frame_rate() == 90_625_000 / 1888
    assert s.inc_cycles_per_output(1 << 31) == 0.5
    p[3] = 0x03
    s = pr.Status.parse(0, bytes(p))
    assert not s.asrc_byp and s.expected_period() != 1888
    assert pr.command("I", pr.INPUT_GEN_BYPASS)[2] == 0x13


def test_status_fields():
    le = lambda v, n: v.to_bytes(n, "little")   # noqa: E731
    p = _record(
        b1=bytes([0b0101_1011, (5 << 4) | 5, 0b1110_0011]),  # rx, tracker locked, source on,
                                                             # requested, fading; 96k; input 3,
                                                             # activity 2, idle, auto idle
        b4=le(90_625_000, 4), b8=le(0x01020304, 4), b12=le(1888 << 16, 4),
        b16=le(0x91000001, 4), b20=le(0x92000002, 4), b24=le(0x93000003, 4),
        b28=le(0x94000004, 4),
        b32=le(0x01020317, 4), b36=le(0x11223350, 4),
        b40=le(0xA1B2C3D4, 4), b44=le(0xFFFFFFFF, 4), b48=le(0b1010 << 24 | 4 | 1 << 39, 5),
        b53=bytes([0b0001_0100, 20, 200]),                   # pink, channel A only; dB; sweeps
        b56=le(1 << 30, 4), b60=le(0x89ABCDEF, 4), b64=le(43, 2), b66=le(65, 2),
        b68=le(40491, 2), b70=le(60901, 2), b72=le(0xFEDCBA, 3), b75=bytes([0b1101]),
        b76=le(0xCBF43926, 4), b80=le(0xFFFF0001, 4), b84=le(0x95000005, 4), b88=bytes([0b1000]))
    s = pr.Status.parse(9, bytes(p))
    assert s.seq == 9 and s.version == 12 and s.sensors is None
    assert s.rx_locked and s.track_locked and not s.muted and s.src_on and s.requested
    assert not s.late and not s.mute and s.mute_fade and "(fading)" in s.line() and "MUTE ON" not in s.line()
    assert s.rx_rate == 5 and s.src_rate == 5 and s.cs_fs_code == pr.CS_FS[96000]
    assert s.cs == 0b1010 << 24 | 4 | 1 << 39
    assert s.input_sel == pr.INPUT_GEN and not s.act1 and s.act2
    assert s.opt_off and s.auto_idle and "auto idle, optical out IDLE" in s.line()
    assert s.out_count == 0x01020304 and s.period == 1888 << 16 and s.clk_hz == 90_625_000
    assert (s.parity_err, s.frame_err, s.rx_unlocks, s.track_unlocks) == \
        (0x91000001, 0x92000002, 0x93000003, 0x94000004)
    assert (s.frames_p1, s.frames_p2, s.cmd_ok, s.cmd_bad) == \
        (0x01020317, 0x11223350, 0xA1B2C3D4, 0xFFFFFFFF)       # 32 bits each
    assert s.wave == pr.WAVE_PINK and s.route_a and not s.route_b and s.atten == 20
    assert s.f_inc == 0x89ABCDEF and s.sw_step == 0xFEDCBA and s.k_a == 43 and s.k_b == 65
    assert s.sw_lo == 40491 and s.sw_hi == 60901 and s.sw_count == 200
    assert (s.eq_kind, s.eq_stage_log2, s.eq_change) == (pr.EQ_KIND_A7, 5, True)
    assert s.eq_crc == 0xCBF43926 and s.slot_crc == (0xCBF43926, 0xFFFF0001) and s.eq_commits == 0x95000005
    assert "eq A7/32" in s.line() and "CHANGE" in s.line()
    assert "in 3" in s.line() and "pink" in s.line() and "requested" in s.line()
    assert "crc cbf43926/ffff0001" in s.line() and f"commits {0x95000005}" in s.line()
    p[1] = 0b0010_0000
    x = pr.Status.parse(0, bytes(p))
    assert x.mute and not x.mute_fade and not x.muted and not x.requested and "MUTE ON" in x.line()
    assert s.expected_period() == 128 * 4 * 2        # 96 kHz: decimated by 2
    # 2^30 / 2^32 * clk / 128 frames per second; dual-sine tone = k << 20 increment
    # clock plan D: 90.625 MHz, 1888 clocks per output sample
    assert s.frame_rate() == 90_625_000 / 512
    assert s.out_div == 1888
    assert s.tone_cycles_per_output(43) == s.inc_cycles_per_output(43 << 20) \
        == 43 * 2 ** 30 * 1888 / 2 ** 51


def test_path_and_fir_fields():
    le = lambda v, n: v.to_bytes(n, "little")   # noqa: E731
    names = ("tap", "eq_bank", "eq_change", "src", "eq_open", "fir_open")
    for bits, want in ((0, (0, 0, False, 0, False, False)), (1, (1, 0, False, 0, False, False)),
                       (2, (2, 0, False, 0, False, False)), (4, (0, 1, False, 0, False, False)),
                       (8, (0, 0, True, 0, False, False)), (0x10, (0, 0, False, 1, False, False)),
                       (0x20, (0, 0, False, 2, False, False)), (0x40, (0, 0, False, 0, True, False)),
                       (0x80, (0, 0, False, 0, False, True))):
        x = pr.Status.parse(0, bytes(_record(b88=bytes([bits]))))
        assert tuple(getattr(x, n) for n in names) == want
        assert x.eq_bypass == (x.tap == pr.TAP_DRY)
    for bits, want in ((1, ((True, False), 0, 0)), (2, ((False, True), 0, 0)),
                       (4, ((False, False), 1, 0)), (0x20, ((False, False), 0, 2))):
        x = pr.Status.parse(0, bytes(_record(b89=bytes([bits]))))
        assert (x.fir_valid, x.fir_bank, x.latency) == want

    p = _record(b1=bytes([0x80]), b53=bytes([0x0F]), b88=bytes([0x35]), b90=le(8192, 2),
                b92=le(0x1234, 2), b94=le(0x0FED, 2), b96=le(0x89ABCDEF, 4), b100=le(0xFEDCBA98, 4),
                b104=le(0x91000001, 4), b108=le(1 << 23, 4), b112=le(1 << 22, 4), b116=le(1, 4),
                b124=le(0x92000002, 4), b128=le(0x93000003, 4), b132=le(0xABCD, 2),
                b134=bytes([0b1_1101, 200]), b136=le(0x8079, 2))
    s = pr.Status.parse(0, bytes(p))
    assert s.late and s.wave == 15 and not s.route_a
    assert (s.tap, s.eq_bank, s.src) == (pr.TAP_DRY, 1, pr.SRC_DLY) and s.eq_bypass
    assert (s.fir_taps, s.d_a, s.d_b) == (8192, 0x1234, 0x0FED)
    assert s.fir_crc == (0x89ABCDEF, 0xFEDCBA98) and s.fir_seals == 0x91000001
    assert s.in_peak == (1 << 23, 1 << 22) and s.out_peak == (1, 0)
    assert (s.out_sat, s.node_sat) == (0x92000002, 0x93000003)
    assert (s.gen_gap, s.seq_seg, s.seq_run, s.seq_loud, s.seq_count, s.seq_pattern) == \
        (0xABCD, 5, True, True, 200, 0x8079)
    assert "tap dry source DLY D 4660/4077" in s.line() and "LATE" in s.line()
    assert "peak in 0.0/-6.0 out -138.5/-inf dBFS" in s.line() and "SATURATED" in s.line()


def test_sensors():
    """The board sensors at the end of the record; the 12 MHz counted by the X501 clock."""
    le = lambda v, n: v.to_bytes(n, "little")   # noqa: E731
    clk_hz = 90_625_000
    gate_s = 2 ** 26 / clk_hz
    # the 12 MHz 10 ppm fast against X501, CFGMCLK at 66 MHz
    ref, mon = round(12e6 * (1 + 10e-6) * gate_s), round(66e6 * gate_s)
    lohi = [4040, 4051, 1364, 1366, 2450, 2460, 1360, 1370]
    sums = [600 * 4048 * 16, 600 * 1365 * 16, 600 * 2455 * 16 + 300 * 16, 600 * 1365 * 16]
    p = _record(b138=bytes([0b1000_0011, 26]), b140=le(2553 << 4, 2), b142=le(1234 << 4, 2),
                b144=le(3, 2), b146=le(600, 2), b148=b"".join(le(v << 4, 2) for v in lohi),
                b164=b"".join(le(v, 4) for v in sums), b180=le(ref, 4), b184=le(mon, 4),
                b188=le(0xD0EC0E0E, 4), b192=le(100_000, 4), b196=le(70, 4),
                b200=le(0x01020301, 4), b204=le(0x0A0B0C02, 4), b208=le(66_000, 4),
                b212=b"".join(le(v, 4) for v in (0x01020300, 99_000, 0xF1F2F3F4, 453)),
                b228=le(0x1234, 2), b230=le(1, 2))
    sn = pr.Status.parse(0, bytes(p)).sensors
    assert sn.xadc_ok and sn.count_ok and sn.gate_log2 == 26
    assert (sn.ref_count, sn.mon_count) == (ref, mon)
    assert abs(sn.ref_ppm(clk_hz) - 10) < 0.2               # count quantisation: 0.11 ppm
    assert abs(sn.ref_hz(clk_hz) / 12e6 - 1 - 10e-6) < 0.2e-6
    assert abs(sn.mon_hz(clk_hz) / 66e6 - 1) < 1e-6
    assert abs(sn.outage_s(sn.max_out, clk_hz) - 1e-3) < 1e-8
    assert abs(sn.temp_c - 41.0) < 0.1 and abs(sn.dip16_v - 1.0002) < 1e-3
    assert (sn.lock_tests, sn.readings) == (3, 600)
    d = sn.rail("dip15")
    assert abs(d.lo - 3.2746) < 1e-3 and abs(d.avg - 3.2811) < 1e-3 and abs(d.hi - 3.2835) < 1e-3
    assert not d.full_scale
    a = sn.rail("vccaux")
    assert (a.lo, a.hi) == (2450 / 4096 * 3, 2460 / 4096 * 3)
    assert abs(a.avg - 2455.5 / 4096 * 3) < 1e-9            # an average is finer than a code
    assert abs(sn.rail("vccint").avg - 1.0) < 1e-3 and abs(sn.rail("vccbram").avg - 1.0) < 1e-3
    assert (sn.build_id, sn.build) == (0xD0EC0E0E, "0ec0e0e-dirty")
    assert (sn.uptime_s, sn.since_reset_s) == (100_000, 70)
    assert (sn.pll_losses, sn.wd_resets) == (0x01020301, 0x0A0B0C02)     # 32 bits each
    assert sn.max_out == 66_000
    assert sn.loss == pr.LockLoss(0x01020300, 99_000, 0xF1F2F3F4, 453, 0x1234, True)
    line = sn.line(clk_hz)
    assert "build 0ec0e0e-dirty" in line and "70 s since the last reset" in line
    assert f"{0x01020301} lock losses" in line

    p[230] = 0xFE                                     # only bit 0 says that it was a test
    assert not pr.Status.parse(0, bytes(p)).sensors.loss.test
    p[212:216] = bytes(4)                             # number 0: an empty slot
    assert pr.Status.parse(0, bytes(p)).sensors.loss is None
    p[150:152] = le(4095 << 4, 2)                      # the highest reading at the range's end
    assert pr.Status.parse(0, bytes(p)).sensors.rail("dip15").full_scale
    p[180:184] = bytes(4)                            # the 12 MHz stands still
    x = pr.Status.parse(0, bytes(p)).sensors
    assert x.ref_hz(clk_hz) == 0 and x.ref_ppm(clk_hz) is None
    p[146:148] = bytes(2)                              # no reading since the record before
    assert pr.Status.parse(0, bytes(p)).sensors.rail("vccint") is None
    # each flag alone; not counted yet
    for bit, name in ((0, "xadc_ok"), (1, "count_ok")):
        p[138] = 0x80 | 1 << bit
        x = pr.Status.parse(0, bytes(p)).sensors
        assert [n for n in ("xadc_ok", "count_ok") if getattr(x, n)] == [name]
    p[138] = 0x81
    x = pr.Status.parse(0, bytes(p)).sensors
    assert x.ref_hz(clk_hz) is None and x.mon_hz(clk_hz) is None
    assert x.outage_s(5, clk_hz) is None and "not counted yet" in x.line(clk_hz)
    p[138] = 0b0000_0011                              # b7 clear: the board has no sensors
    assert pr.Status.parse(0, bytes(p)).sensors is None


def _loss(n: int, cycles: int = 450) -> pr.LockLoss:
    return pr.LockLoss(n, 10 * n, 1000 * n, cycles + n, 0, False)


def _sens(total: int, loss: pr.LockLoss | None):
    return types.SimpleNamespace(pll_losses=total, loss=loss)


def _ring(total: int):
    """What the FPGA's pointer goes through after a reset: the latest slot, the one before, ..."""
    slot = {n % 32: _loss(n) for n in range(max(1, total - 31), total + 1)}
    return [_sens(total, slot.get((total - k) % 32)) for k in range(32)]


@pytest.mark.parametrize("total", [0, 1, 3, 31, 32, 33, 70])
def test_loss_log(total):
    """Every loss that is still stored is there after 32 records, whichever comes first."""
    for start in (0, 5):
        log, ring = pr.LossLog(), _ring(total)
        new = [log.add(s) for s in ring[start:] + ring[:start]]
        want = list(range(total, max(0, total - 32), -1))
        assert [x.id for x in log.newest_first()] == want and log.complete(ring[0])
        assert sorted((x.id for x in new if x), reverse=True) == want
        assert [log.add(s) for s in ring] == [None] * 32        # round again: nothing new


def test_loss_log_goes_on():
    """A burst whose records were cut off: the missing ones come later, in any order."""
    log = pr.LossLog()
    assert log.add(_sens(1, _loss(1))).id == 1
    assert log.add(_sens(4, _loss(4))).id == 4 and not log.complete(_sens(4, None))
    assert log.add(_sens(5, _loss(5))).id == 5                  # the next loss, before 3 and 2 came
    for n in (4, 3, 2, 1):
        log.add(_sens(5, _loss(n)))
    assert [x.id for x in log.newest_first()] == [5, 4, 3, 2, 1] and log.complete(_sens(5, None))
    assert log.add(_sens(33, _loss(33))).id == 33               # takes the slot of number 1
    assert 1 not in [x.id for x in log.newest_first()]
    # numbers that can't be right are not taken
    assert log.add(_sens(33, _loss(34))) is None and log.add(_sens(33, _loss(1))) is None


def test_loss_log_configured_again():
    log = pr.LossLog()
    for s in _ring(40):
        log.add(s)
    for other in (_loss(40, cycles=9), _loss(8)):               # the same number, or a lower one
        with pytest.raises(ValueError):
            log.add(_sens(other.id, other))
    log.clear()
    assert log.add(_sens(8, _loss(8))).id == 8


def test_build_name():
    assert pr.build_name(0xC0EC0E0E) == "0ec0e0e"
    assert pr.build_name(0xD0000001) == "0000001-dirty"
    for unknown in (0, 0xFFFFFFFF, 0x00EC0E0E, 0xB0EC0E0E, 0xE0EC0E0E):
        assert pr.build_name(unknown) is None


def test_eq_upload_frames():
    assert pr.eq_crc([]) == 0
    # each word goes in as its little-endian bytes
    assert pr.eq_crc([0x34333231]) == zlib.crc32(b"1234")
    for kind, m, sl, nw in ((pr.EQ_KIND_A7, eq_iir, 5, 1024),):
        assert pr.eq_model(kind) is m and pr.eq_bank_words(kind, sl) == nw
        a = m.ChannelEq([m.stage_words(m.peak(63, 4, -5))], m.gain_word_db(-3))
        img = m.bank_image(a, m.ChannelEq(), sl)
        assert len(img) == nw
        assert pr.eq_crc(img) == m.bank_crc(img)
        fr = pr.eq_upload(img, 1, nw)
        assert len(fr) == 7 * (nw + 2)
        assert fr[:7] == pr.command("A", 1)
        assert fr[7:14] == pr.command("D", img[0])
        assert fr[-7:] == pr.command("X", m.bank_crc(img))
        assert pr.eq_upload(img)[:7] == pr.command("A", 0)
        try:
            pr.eq_upload(img[:-1], 0, nw)
        except ValueError:
            pass
        else:
            raise AssertionError("a short upload must be refused")
    # any other kind (0: before format 5, or the retired MAX1000's EQ): no upload
    assert pr.eq_bank_words(0, 4) == pr.eq_bank_words(0, 5) == 0
    assert not hasattr(pr, "EQ_KIND_M10")
    for bad in (lambda: pr.eq_model(0), lambda: pr.eq_upload([], 0, 0)):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("kind 0 must be refused")
    d = eq_iir.start_data(clear=True, fade=8, warm=3)
    assert pr.eq_upload([0], d)[:7] == pr.command("A", 1 | 8 << 4 | 3 << 16)


def test_fir_upload_frames():
    img = fir_coef.fir_image([1 << 16], [-3, 5], 16)
    fr = pr.fir_upload(1, img)
    assert len(img) == 18 and len(fr) == 7 * (18 + 2)
    assert fr[:7] == pr.command("H", 1) and fr[7:14] == pr.command("J", img[0])
    assert fr[-7:] == pr.command("Z", fir_coef.fir_crc(1, img))
    assert fr[-7:] != pr.fir_upload(0, img)[-7:]        # the bank is in the checksum
    with pytest.raises(ValueError):
        pr.fir_upload(2, img)


def test_helpers_match_model():
    assert pr.sweep_q11(20, 44100) == 42790
    assert pr.sweep_step(42790, 63200, 5, 44100) == 1552939
    assert pr.edges(42790, 63200) == 42790 + 63200 * 65536
    assert pr.SW_LO_MIN == 28672 and pr.SW_HI_MAX == 63487
    for code in (1, 2, 3, 4, 5):
        d = tt.defaults(code)
        fs = pr.RATE_HZ[code]
        f_hi = 15000 if fs == 32000 else 20000
        assert pr.sweep_q11(20, fs) == tm.sweep_q11(20, fs) == d["sw_lo"]
        assert pr.sweep_q11(f_hi, fs) == tm.sweep_q11(f_hi, fs) == d["sw_hi"]
        for f in (20.0, 997.0, 1000.0, 12345.6, 19999.0):
            assert pr.sine_inc(f, fs) == tm.sine_inc(f, fs)
        assert abs(pr.sine_inc(1000, fs) - d["f_inc"]) <= 1
        for sec in (0.5, 1.0, 5.0):
            assert pr.sweep_step(d["sw_lo"], d["sw_hi"], sec, fs) == \
                tm.sweep_step(d["sw_lo"], d["sw_hi"], sec, fs)
        assert abs(pr.sweep_step(d["sw_lo"], d["sw_hi"], 5, fs) - d["sw_step"]) <= 1
    assert pr.SINE_AMP == tt.SINE_AMP


def test_generator_constants():
    """The host's names and helpers are the model's (model/testgen_model.py)."""
    assert (pr.WAVE_SILENCE, pr.WAVE_IMPULSES, pr.WAVE_SEQUENCE) == \
        (tm.SILENCE, tm.IMPULSES, tm.SEQUENCE) and len(pr.WAVE_NAME) == len(tm.WAVE_NAMES)
    assert (pr.GAP_UNIT, pr.GAP_DEFAULT, pr.SEQ_DEFAULT, pr.SEQ_MIN_ATTEN) == \
        (tm.GAP_UNIT, tm.GAP_DEFAULT, tm.PATTERN_DEFAULT, tm.SEQ_MIN_ATTEN)
    assert pr.GEN_LIMIT == tm.TestGen().limit
    assert pr.seq_options([1, 2, 3, 1]) == pr.SEQ_DEFAULT
    assert pr.seq_options([3] * 8, loud=True) == tm.seq_options([3] * 8, True) == 0x1FFFF
    assert (pr.gap_units(2.0, 48000), pr.gap_units(0, 48000), pr.gap_units(99, 96000)) == \
        (1500, 1, 65535)
    for bad in ([], [0], [4], [1] * 9):
        with pytest.raises(ValueError):
            pr.seq_options(bad)
