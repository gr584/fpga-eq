"""Tests of the host protocol of the MAX1000 UART link (status v2, audio flags, helpers).

    uv run pytest max1000/host/test_selftest_proto.py

The generator's sine table and arithmetic are tested in model/tests/test_testgen_model.py.
"""

import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import selftest_proto as pr  # noqa: E402
from model import testgen_model as tm  # noqa: E402
from model import testgen_tables as tt  # noqa: E402


def _packet(kind: int, seq: int, payload: bytes) -> bytes:
    body = bytes([kind, seq, len(payload)]) + payload
    c = pr.crc16(body)
    return pr.SYNC + body + bytes([c >> 8, c & 0xFF])


def _stereo(seq: int, a, b, flags: int = 0b0110) -> bytes:
    p = bytearray()
    for x, y in zip(a, b):
        p += int(x & 0xFFFFFF).to_bytes(3, "little") + int(y & 0xFFFFFF).to_bytes(3, "little")
    return _packet(pr.T_STEREO, seq, bytes(p) + bytes([flags]))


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
    assert pr.LEN[pr.T_STATUS] == 57 and pr.ST_VERSION == 2
    a = np.arange(16) * 1000 - 8000
    b = -a
    good = _stereo(7, a, b)
    bad = bytearray(_stereo(8, a, b))
    bad[20] ^= 1
    st = _packet(pr.T_STATUS, 3, bytes(57))
    v1 = bytearray(42)
    v1[0], v1[37] = 0b11, 1                         # locked; format version 1
    old = _packet(pr.T_STATUS, 4, bytes(v1))         # a v1 record (old bitstream)
    odd = _packet(pr.T_STATUS, 5, bytes(50))         # no such length: skipped
    stream = b"\x00\xA5\x13" + good + bytes(bad) + st + old + odd + _stereo(9, a, b)
    p = pr.Parser()
    out = []
    for i in range(0, len(stream), 37):              # arbitrary chunking
        out += p.feed(stream[i:i + 37])
    kinds = [type(x).__name__ for x in out]
    assert kinds == ["Audio", "Status", "Status", "Audio"]
    assert p.crc_errors == 1
    assert out[1].version == 0 and out[2].version == 1     # the caller reports v1
    assert out[2].rx_locked and out[2].track_locked and out[2].input_sel == 0
    out = [out[0], None, out[3]]
    np.testing.assert_array_equal(out[0].a, a)
    np.testing.assert_array_equal(out[0].b, b)
    assert out[0].rx_locked and out[0].track_locked and not out[0].muted
    tr = pr.AudioTrack()
    tr.add(out[0])
    tr.add(out[2])
    assert tr.lost_packets == 1                      # seq 8 was lost
    assert len(tr.runs) == 2


def test_audio_flags():
    a = np.zeros(16, dtype=int)
    # b6..5 input 3, b4 sweep start, b3 source on, b2/b1 locked
    pk = pr.Parser().feed(_stereo(1, a, a, flags=0b0111_1110))[0]
    assert pk.input_sel == 3 and pk.sweep_start and pk.src_on and not pk.muted
    pk = pr.Parser().feed(_stereo(1, a, a, flags=0b0010_0110))[0]
    assert pk.input_sel == 1 and not pk.sweep_start and not pk.src_on
    # a run ends where the selected input changes
    tr = pr.AudioTrack()
    for seq, fl in ((1, 0b0010_0110), (2, 0b0010_0110), (3, 0b0100_0110), (4, 0b0100_0110),
                    (5, 0b0100_0110)):
        tr.add(pr.Parser().feed(_stereo(seq, a + seq, a, flags=fl))[0])
    assert [(r[3], len(r[0])) for r in tr.runs] == [(1, 2), (2, 3)]
    assert len(tr.longest(pr.T_STEREO, input_sel=1)[0]) == 32
    assert len(tr.longest(pr.T_STEREO)[0]) == 48


def test_status_fields():
    p = bytearray(57)
    p[0] = 0b0000_1011            # rx locked, tracker locked, source on
    p[1] = (5 << 4) | 5
    p[2:6] = (2048 << 16).to_bytes(4, "little")
    p[16:21] = (0b1010 << 24 | 4).to_bytes(5, "little")
    p[21:25] = (1 << 30).to_bytes(4, "little")
    p[25:27] = (43).to_bytes(2, "little")
    p[27:29] = (65).to_bytes(2, "little")
    p[37] = 2
    p[38:42] = (98_307_692).to_bytes(4, "little")
    p[42] = 0b0010_0011            # input 3, activity on J6-7 only
    p[43] = 0b0001_0100            # pink, channel A only
    p[44] = 20
    p[45:49] = (0x89ABCDEF).to_bytes(4, "little")
    p[49:52] = (0xFEDCBA).to_bytes(3, "little")
    p[52:54] = (40491).to_bytes(2, "little")
    p[54:56] = (60901).to_bytes(2, "little")
    p[56] = 200
    s = pr.Status.parse(0, bytes(p))
    assert s.rx_locked and s.track_locked and not s.muted and s.src_on
    assert s.rx_rate == 5 and s.src_rate == 5 and s.cs_fs_code == pr.CS_FS[96000]
    assert s.period == 2048 << 16 and s.clk_hz == 98_307_692 and s.version == 2
    assert s.expected_period() == 128 * 4 * 2        # 96 kHz: decimated by 2
    assert s.k_a == 43 and s.k_b == 65
    assert s.input_sel == pr.INPUT_GEN and not s.act1 and s.act2
    assert s.wave == pr.WAVE_PINK and s.route_a and not s.route_b and s.atten == 20
    assert s.f_inc == 0x89ABCDEF and s.sw_step == 0xFEDCBA
    assert s.sw_lo == 40491 and s.sw_hi == 60901 and s.sw_count == 200
    assert "in 3" in s.line() and "pink" in s.line()
    # 2^30 / 2^32 * clk / 128 frames per second; dual-sine tone = k << 20 increment
    assert s.frame_rate() == 98_307_692 / 512
    assert s.tone_cycles_per_output(43) == s.inc_cycles_per_output(43 << 20) == 43 / 2 ** 10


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
