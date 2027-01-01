"""Tests of the self-test's capture and checks (no board needed).

    uv run pytest host/test_selftest.py
"""

import sys
import types
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import testgen_model as tm  # noqa: E402
from model.eq_fir import DRY, Chain  # noqa: E402


def _record(seq: int, requested: bool = False) -> bytes:
    p = bytearray(pr.LEN_STATUS)
    p[0], p[1] = pr.ST_VERSION, 0x03 | (0x10 if requested else 0)    # rx and tracker locked
    body = bytes([pr.T_STATUS, seq % 256, len(p)]) + bytes(p)
    c = pr.crc16(body)
    return pr.SYNC + body + bytes([c >> 8, c & 0xFF])


class FakeSerial:
    """Sends `before` at once, and `answer` when a command is written."""

    def __init__(self, before: bytes, answer: bytes):
        self.buf, self.answer = before, answer

    @property
    def in_waiting(self) -> int:
        return len(self.buf)

    def read(self, n: int) -> bytes:
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def write(self, _data: bytes) -> None:
        self.buf += self.answer

    def flush(self) -> None:
        pass


def _capture(monkeypatch, before: bytes, answer: bytes) -> stt.Capture:
    monkeypatch.setattr(stt.serial, "Serial", lambda *a, **k: FakeSerial(before, answer))
    monkeypatch.setattr(FakeSerial, "reset_input_buffer", lambda self: None, raising=False)
    return stt.capture(stt.Link("fake", 1_000_000, False), None, 0.02, clear=False)


@pytest.mark.parametrize("answer, n_stats, ok", [
    ([(1, True)], 2, True),
    ([(1, False), (2, True)], 3, True),                 # a periodic record just before it
    ([(1, True), (2, False)], 2, True),                 # and one just after it
    ([(2, True)], 2, False),                            # record 1 really lost
])
def test_records_around_the_requested_one(monkeypatch, answer, n_stats, ok):
    cap = _capture(monkeypatch, _record(255) + _record(0),
                   b"".join(_record(s, r) for s, r in answer))
    assert cap.st.requested and len(cap.stats) == n_stats
    seen = []
    stt.link_ok(lambda cond, what: seen.append(bool(cond)), cap, None)
    assert seen == [ok]


def test_exact_match():
    want = np.array([[0, 0], [5, 0], [0, 7], [-3, 2], [9, 9]])
    a, b = (np.concatenate([np.zeros(6, int), want[:, k], [1, 1]]) for k in (0, 1))
    assert stt.exact_match(a, b, want) == (5, 0, 6)
    b[8] += 1
    assert stt.exact_match(a, b, want) == (5, 1, 6)
    assert stt.exact_match(a[:9], b[:9], want) == (3, 1, 6)         # recording too short
    assert stt.exact_match(np.zeros(9), np.zeros(9), want) == (0, 0, -1)


def test_short_sequence():
    """The generator takes its settings, and the whole sequence fits into the recorded time."""
    setup, seconds = stt.short_sequence()
    g = tm.TestGen(3)
    assert all(g.command(c, v) for c, v in (*setup, ("W", tm.SEQUENCE)))
    n, d = 0, (setup[4][1], setup[3][1])
    sweep = -(-((d[1] >> 16) - (d[1] & 0xFFFF)) * (1 << 24) // d[0]) + 256
    n = 5 * g.gap * tm.GAP_UNIT + 4 * sweep
    assert seconds - 0.2 < n / 48000 < seconds


def test_capture_keeps_the_generator_running():
    b, sent = Board(), []
    b.pump(0.1)
    b.pump = lambda s: (sent.append(s), stt.Link.take(b, b""))
    b.send = lambda c, v=0: sent.append((c, v))
    b.request = lambda: b.status
    assert stt.capture(b, None, 150.0, clear=False).seconds == 150.0
    assert sent == [60.0, ("L", 0), 60.0, ("L", 0), 30.0]
    assert stt.KEEP_S * 96000 < pr.GEN_LIMIT / 2


class Board(stt.Link):
    """A board just after a reset, on the dual sine at 44.1 kHz: the models' FIR, EQ and
    commands (4 biquads, 2048 taps), and status records with what they make of it."""

    INC = stt.ui_increment(44100, 0, 90_625_000)
    K = (93, 139)

    def __init__(self):
        self.start(False)
        self.chain, self.bad, self.ok, self.seq, self.n = Chain(2, 2048), 0, 0, 0, 0
        self.asked, self.peaks = False, np.zeros(4, dtype=np.int64)
        self.w = 2 * np.pi * self.INC * 1888 / 2.0 ** 51 * np.array(self.K)

    def send_raw(self, frames: bytes) -> None:
        for i in range(0, len(frames), 7):
            c, d = chr(frames[i + 1]), int.from_bytes(frames[i + 2:i + 6], "little")
            self.asked |= c == "T"
            if c not in "ADXYHJZ" or self.chain.command(c, d):
                self.ok += 1
            else:
                self.bad += 1

    def pump(self, seconds: float) -> None:
        for _ in range(3 if seconds > 0.05 else 1):
            for _ in range(500):
                x = np.round(pr.SINE_AMP * np.sin(self.w * self.n)).astype(int).tolist()
                self.peaks = np.maximum(self.peaks, np.abs([*x, *self.chain.sample(*x)]))
                self.n += 1
            self.record()

    def record(self) -> None:
        c, p = self.chain.ctl, bytearray(pr.LEN_STATUS)
        bank, src, d_a, d_b, tap = c.path
        for at, v, n in (
                (0, pr.ST_VERSION, 1), (1, 0x0B | self.asked << 4, 1), (2, 0x22, 1), (3, 3, 1),
                (4, 90_625_000, 4), (40, self.ok, 4), (44, self.bad, 4), (56, self.INC, 4),
                (64, self.K[0], 2), (66, self.K[1], 2), (75, 0x0A, 1), (76, c.crcs[0], 4), (80, c.crcs[1], 4),
                (84, c.commits, 4), (88, tap | bank << 2 | c.change << 3 | src << 4, 1),
                (89, 0x20, 1), (90, 2048, 2), (92, d_a, 2), (94, d_b, 2),
                *((108 + 4 * i, int(x), 4) for i, x in enumerate(self.peaks)),
                (124, self.chain.iir.n_out_sat, 4), (128, self.chain.iir.n_node_sat, 4)):
            p[at:at + n] = int(v).to_bytes(n, "little")
        self.asked, self.peaks[:] = False, 0
        body = bytes([pr.T_STATUS, self.seq % 256, len(p)]) + bytes(p)
        crc = pr.crc16(body)
        self.seq += 1
        self.take(pr.SYNC + body + bytes([crc >> 8, crc & 0xFF]))


def test_eq_flow_after_a_reset():
    """The EQ checks with no audio, from a reset on: no command but the incomplete upload is
    refused, and the peaks are what the filters and both gain words make of the tones."""
    b, failed = Board(), []
    assert b.request().tap == DRY and not b.chain.iir.committed[0]
    assert stt.eq_reset(b, stt.EqBoard(b.status)) and b.bad == 0
    args = types.SimpleNamespace(level_tol=0.1)
    assert stt.eq_checks(b, None, args, lambda ok, what: ok or failed.append(what)), failed
    assert b.bad == 1 and b.request().eq_bypass


def test_peaks_ok():
    b, seen = Board(), []
    b.pump(1.0)
    cap = stt.capture(b, None, 1.0)
    for gains in ((0.0, 0.0), (0.0, 0.2)):
        stt.peaks_ok(lambda ok, what: seen.append(bool(ok)), cap, "", 0.1, gains)
    cap.st.out_sat = 1
    stt.peaks_ok(lambda ok, what: seen.append(bool(ok)), cap, "", 0.1)
    assert seen == [True, False, False]
