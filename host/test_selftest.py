"""Tests of the self-test's capture and link check (no board needed).

    uv run pytest host/test_selftest.py
"""

import sys
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402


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
