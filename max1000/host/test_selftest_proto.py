"""Tests of the self-test host protocol and the generated sine table.

    uv run pytest max1000/host/test_selftest_proto.py
"""

import re
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gen_sine_pkg  # noqa: E402
import selftest_proto as pr  # noqa: E402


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


def test_parser_resync_and_crc():
    a = np.arange(16) * 1000 - 8000
    b = -a
    good = _stereo(7, a, b)
    bad = bytearray(_stereo(8, a, b))
    bad[20] ^= 1
    st = _packet(pr.T_STATUS, 3, bytes(42))
    stream = b"\x00\xA5\x13" + good + bytes(bad) + st + _stereo(9, a, b)
    p = pr.Parser()
    out = []
    for i in range(0, len(stream), 37):              # arbitrary chunking
        out += p.feed(stream[i:i + 37])
    kinds = [type(x).__name__ for x in out]
    assert kinds == ["Audio", "Status", "Audio"]
    assert p.crc_errors == 1
    np.testing.assert_array_equal(out[0].a, a)
    np.testing.assert_array_equal(out[0].b, b)
    assert out[0].rx_locked and out[0].track_locked and not out[0].muted
    tr = pr.AudioTrack()
    tr.add(out[0])
    tr.add(out[2])
    assert tr.lost_packets == 1                      # seq 8 was lost
    assert len(tr.runs) == 2


def test_status_fields():
    p = bytearray(42)
    p[0] = 0b0000_1011            # rx locked, tracker locked, source on
    p[1] = (5 << 4) | 5
    p[2:6] = (2048 << 16).to_bytes(4, "little")
    p[16:21] = (0b1010 << 24 | 4).to_bytes(5, "little")
    p[21:25] = (1 << 30).to_bytes(4, "little")
    p[37] = 1
    p[38:42] = (98_307_692).to_bytes(4, "little")
    s = pr.Status.parse(0, bytes(p))
    assert s.rx_locked and s.track_locked and not s.muted and s.src_on
    assert s.rx_rate == 5 and s.src_rate == 5 and s.cs_fs_code == pr.CS_FS[96000]
    assert s.period == 2048 << 16 and s.clk_hz == 98_307_692
    assert s.expected_period() == 128 * 4 * 2        # 96 kHz: decimated by 2


def test_sine_table_matches_vhdl_package():
    text = (HERE.parent / "rtl" / "selftest_sine_pkg.vhd").read_text()
    body = text.split("SINE_Q : sine_q_t := (", 1)[1].split(");", 1)[0]
    vals = np.array([int(v) for v in re.findall(r"-?\d+", body)])
    np.testing.assert_array_equal(vals, gen_sine_pkg.table())
    assert f"SINE_AMP   : natural := {pr.SINE_AMP};" in text
    w = gen_sine_pkg.full_wave()
    # quarter-wave symmetry gives an odd-symmetric, DC-free 4096-point sine
    assert abs(w.sum()) == 0 and np.max(np.abs(w)) < 2 ** 23
    n = np.arange(4096)
    ref = pr.SINE_AMP * np.sin(2 * np.pi * (n + 0.5) / 4096)
    assert np.max(np.abs(w - ref)) <= 0.5
