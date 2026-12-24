"""Tests of the host protocol of the board core's UART ports (status v5, helpers).

    uv run pytest host/test_selftest_proto.py

The generator's sine table and arithmetic are tested in model/tests/test_testgen_model.py.
"""

import sys
import zlib
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import selftest_proto as pr  # noqa: E402
from model import eq_iir  # noqa: E402
from model import testgen_model as tm  # noqa: E402
from model import testgen_tables as tt  # noqa: E402


def _packet(kind: int, seq: int, payload: bytes) -> bytes:
    body = bytes([kind, seq, len(payload)]) + payload
    c = pr.crc16(body)
    return pr.SYNC + body + bytes([c >> 8, c & 0xFF])


def _stereo(seq: int, a, b, flags: int = 0b0110) -> bytes:
    """A format 2 stereo audio packet ('S', len 97), which version 3 hosts skip."""
    p = bytearray()
    for x, y in zip(a, b):
        p += int(x & 0xFFFFFF).to_bytes(3, "little") + int(y & 0xFFFFFF).to_bytes(3, "little")
    return _packet(0x53, seq, bytes(p) + bytes([flags]))


def test_crc16_check_value():
    assert pr.crc16(b"123456789") == 0x29B1     # CRC-16/CCITT-FALSE


def test_command_checksum():
    c = pr.command("R", 5)
    assert c[0] == 0x5A and c[1] == ord("R") and c[2] == 5 and len(c) == 7
    assert (sum(c[1:6]) + c[6]) & 0xFF == 0xFF
    c = pr.command("E", pr.edges(42790, 63200))
    assert c[2:6] == (42790 | 63200 << 16).to_bytes(4, "little")
    assert (sum(c[1:6]) + c[6]) & 0xFF == 0xFF


def test_parser_resync_and_crc():
    assert pr.LEN_STATUS == 63 and pr.ST_VERSION == 5
    st = _packet(pr.T_STATUS, 3, bytes(63))
    bad = bytearray(_packet(pr.T_STATUS, 4, bytes(63)))
    bad[20] ^= 1
    v1 = bytearray(42)
    v1[0], v1[37] = 0b11, 1                         # locked; format version 1
    old = _packet(pr.T_STATUS, 5, bytes(v1))         # a v1 record (old bitstream)
    odd = _packet(pr.T_STATUS, 6, bytes(50))         # no such length: skipped
    aud = _stereo(7, np.arange(16), -np.arange(16))  # a format 2 audio packet: skipped
    v3 = bytearray(57)
    v3[0], v3[37] = 0b1, 3                           # rx locked; format version 3
    old3 = _packet(pr.T_STATUS, 8, bytes(v3))
    v4 = bytearray(62)
    v4[37], v4[61] = 4, 9                            # format version 4: no byte 62
    old4 = _packet(pr.T_STATUS, 9, bytes(v4))
    stream = b"\x00\xA5\x13" + st + bytes(bad) + aud + old + odd + old3 + old4 + st
    p = pr.Parser()
    out = []
    for i in range(0, len(stream), 37):              # arbitrary chunking
        out += p.feed(stream[i:i + 37])
    assert [x.seq for x in out] == [3, 5, 8, 9, 3]
    assert p.crc_errors == 1
    assert p.skipped >= len(aud) + len(odd)
    assert out[0].version == 0 and out[1].version == 1     # the caller reports v1
    assert out[1].rx_locked and out[1].track_locked and out[1].input_sel == 0
    assert out[2].version == 3 and out[2].eq_crc == 0 and out[2].eq_commits == 0
    assert out[3].version == 4 and out[3].eq_commits == 9
    assert (out[3].eq_kind, out[3].eq_stage_log2, out[3].eq_change) == (0, 4, False)
    assert pr.eq_bank_words(out[3].eq_kind, out[3].eq_stage_log2) == 0     # no upload


def test_status_fields():
    p = bytearray(63)
    p[0] = 0b0001_1011            # rx locked, tracker locked, source on, requested
    p[1] = (5 << 4) | 5
    p[2:6] = (1888 << 16).to_bytes(4, "little")
    p[16:21] = (0b1010 << 24 | 4).to_bytes(5, "little")
    p[21:25] = (1 << 30).to_bytes(4, "little")
    p[25:27] = (43).to_bytes(2, "little")
    p[27:29] = (65).to_bytes(2, "little")
    p[14], p[15] = 17, 250         # frames from port 1 / port 2
    p[37] = 5
    p[38:42] = (90_625_000).to_bytes(4, "little")
    p[42] = 0b0010_0011            # input 3, activity on DIP 21 only
    p[43] = 0b0001_0100            # pink, channel A only
    p[44] = 20
    p[45:49] = (0x89ABCDEF).to_bytes(4, "little")
    p[49:52] = (0xFEDCBA).to_bytes(3, "little")
    p[52:54] = (40491).to_bytes(2, "little")
    p[54:56] = (60901).to_bytes(2, "little")
    p[56] = 200
    p[57:61] = (0xCBF43926).to_bytes(4, "little")
    p[61] = 7
    p[62] = 0b0001_1101            # the Cmod A7's EQ, 32 biquads, a change running
    s = pr.Status.parse(0, bytes(p))
    assert (s.eq_kind, s.eq_stage_log2, s.eq_change) == (pr.EQ_KIND_A7, 5, True)
    assert "eq A7/32" in s.line() and "CHANGE" in s.line()
    assert not s.eq_bypass and s.eq_bank == 0 and not s.eq_open
    assert s.eq_crc == 0xCBF43926 and s.eq_commits == 7
    for b0, byp, bank, opn in ((0x20, True, 0, False), (0x40, False, 1, False),
                               (0x80, False, 0, True)):
        p[0] = 0b0001_1011 | b0
        x = pr.Status.parse(0, bytes(p))
        assert (x.eq_bypass, x.eq_bank, x.eq_open) == (byp, bank, opn) and x.requested
    p[0] = 0b0001_1011
    assert s.rx_locked and s.track_locked and not s.muted and s.src_on and s.requested
    assert s.frames_p1 == 17 and s.frames_p2 == 250
    assert s.rx_rate == 5 and s.src_rate == 5 and s.cs_fs_code == pr.CS_FS[96000]
    assert s.period == 1888 << 16 and s.clk_hz == 90_625_000 and s.version == 5
    assert s.expected_period() == 128 * 4 * 2        # 96 kHz: decimated by 2
    assert s.k_a == 43 and s.k_b == 65
    assert s.input_sel == pr.INPUT_GEN and not s.act1 and s.act2
    assert s.wave == pr.WAVE_PINK and s.route_a and not s.route_b and s.atten == 20
    assert s.f_inc == 0x89ABCDEF and s.sw_step == 0xFEDCBA
    assert s.sw_lo == 40491 and s.sw_hi == 60901 and s.sw_count == 200
    assert "in 3" in s.line() and "pink" in s.line() and "requested" in s.line()
    assert "crc cbf43926" in s.line() and "commits 7" in s.line()
    # 2^30 / 2^32 * clk / 128 frames per second; dual-sine tone = k << 20 increment
    # clock plan D: 90.625 MHz, 1888 clocks per output sample
    assert s.frame_rate() == 90_625_000 / 512
    assert s.out_div == 1888
    assert s.tone_cycles_per_output(43) == s.inc_cycles_per_output(43 << 20) \
        == 43 * 2 ** 30 * 1888 / 2 ** 51
    # the 12 MHz bring-up build (clock step 1): 98.3077 MHz, 2048 clocks per output sample
    s.clk_hz = 98_307_692
    assert s.out_div == 2048
    assert s.tone_cycles_per_output(43) == 43 / 2 ** 10


def test_sensors_v2():
    """Format 2 (clock plan D): the 12 MHz counted by the X501-derived clock."""
    p = bytearray(24)
    p[0] = 0b111
    p[1] = 2
    clk_hz = 90_625_000
    gate = 1 << 26
    # X501 at +10 ppm: the system clock runs 10 ppm fast, so the 12 MHz counts low
    x501 = 50e6 * (1 + 10e-6)
    clk = x501 * 29 / 16
    count = round(12e6 * gate / clk)
    p[14:18] = count.to_bytes(4, "little")
    p[18:22] = gate.to_bytes(4, "little")
    p[22], p[23] = 3, 7
    sn = pr.Sensors.parse(9, bytes(p))
    assert sn.counts_ref and sn.pll_locked and sn.osc_ok and sn.xadc_ok
    assert sn.pll_losses == 3 and sn.wd_resets == 7
    assert abs(sn.osc_hz(clk_hz) / x501 - 1) < 0.2e-6       # count quantisation: 0.11 ppm
    assert abs(sn.ref_hz(clk_hz) / 12e6 - 1 + 10e-6) < 0.2e-6
    assert "watchdog resets" in sn.line(clk_hz)
    assert sn.build_id == 0 and sn.build is None        # no identifier before format 3
    # format 1 (the 12 MHz build): the oscillator counted against the system clock
    p[1] = 1
    p[14:18] = (34_000_000).to_bytes(4, "little")
    sn = pr.Sensors.parse(9, bytes(p))
    assert not sn.counts_ref and sn.osc_hz(98_307_692) == 34_000_000 * 98_307_692 / gate


def test_sensors_v3_build():
    """Format 3 adds the build identifier; both lengths are accepted on the wire."""
    def packet(p: bytes, seq: int) -> bytes:
        body = bytes([pr.T_SENS, seq, len(p)]) + p
        return pr.SYNC + body + pr.crc16(body).to_bytes(2, "big")

    p = bytearray(range(100, 100 + pr.LEN_SENS))
    p[0], p[1] = 0b111, 3
    p[24:28] = (0xD0EC0E0E).to_bytes(4, "little")
    old = bytearray(p[:pr.LEN_SENS_V2])
    old[1] = 2
    parser = pr.Parser()
    parser.feed(packet(bytes(p), 1) + packet(bytes(old), 2))
    new, prev = parser.sensors
    assert parser.crc_errors == parser.skipped == 0
    assert (new.version, new.build_id, new.build) == (3, 0xD0EC0E0E, "0ec0e0e-dirty")
    assert new.counts_ref and "build 0ec0e0e-dirty" in new.line(90_625_000)
    assert (prev.version, prev.build) == (2, None) and "build unknown" in prev.line(90_625_000)
    assert new.raw == prev.raw and new.wd_resets == prev.wd_resets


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
