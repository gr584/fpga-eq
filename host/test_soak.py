"""Tests of the soak's audio check (no board needed).

    uv run pytest host/test_soak.py
"""

import sys
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import selftest_proto as pr  # noqa: E402
import soak  # noqa: E402

NUM = 93 * 267_500_000 * 1888 + 12_345       # about 0.0209 cycles per sample
N = 48_000


def _signal(first: int, n: int) -> np.ndarray:
    ph = np.array([(NUM * (first + i)) % (1 << 51) for i in range(n)]) / 2.0 ** 51
    return np.round(0.5 * pr.SINE_AMP * np.sin(2 * np.pi * ph + 0.7)).astype(np.int32)


@pytest.fixture(scope="module")
def signal():
    return _signal(10 ** 6, 3 * N + 1)


def _check(blocks) -> list[bool]:
    t = soak.ToneCheck(NUM, 20 * np.log10(0.5))
    return [soak.bad_block(t.block(b)) for b in blocks]


def test_clean(signal):
    assert _check([signal[:N], signal[N:2 * N], signal[2 * N:3 * N]]) == [False] * 3


def test_lost_sample_between_blocks(signal):
    assert _check([signal[:N], signal[N + 1:2 * N + 1]]) == [False, True]


def test_lost_sample_inside_a_block(signal):
    assert _check([signal[:N], np.delete(signal[N:2 * N + 1], 30_000)]) == [False, True]


def test_click(signal):
    x = signal[N:2 * N].copy()
    x[777] += 400                               # -86 dBFS, one sample
    assert _check([signal[:N], x]) == [False, True]


def test_level_change(signal):
    assert _check([signal[:N], signal[N:2 * N] * 1.004]) == [False, True]      # 0.035 dB


def test_long_run_stays_exact():
    """Two hours in, the expected phase is still exact."""
    t = soak.ToneCheck(NUM, 20 * np.log10(0.5))
    assert not soak.bad_block(t.block(_signal(0, N)))
    t.n = 2 * 3600 * 48_000
    m = t.block(_signal(t.n, N))
    assert abs(m["shift"]) < 1e-4 and not soak.bad_block(m)


def test_tail_after_a_reset(signal):
    """The audio stops inside a block: right up to the sample where it did."""
    t = soak.ToneCheck(NUM, 20 * np.log10(0.5))
    t.block(signal[:N])
    x = signal[N:2 * N].copy()
    x[12_345:] = 0
    assert 12_345 <= t.good_until(x) <= 12_347
    assert t.good_until(signal[N:2 * N]) == N


class _Quiet(soak.Soak):
    """A Soak with no hardware: only the parts that judge what was read."""

    def __init__(self):
        self.log = soak.Log()
        self.xiao = type("X", (), {"recent": []})()
        self.last, self.last_t, self.n_rec, self.n_api = None, 0.0, 0, 0
        self.rails, self.outside = soak.collections.deque(maxlen=36), set()
        self.expect_ok, self.reset_seen, self.api_last = True, False, None
        self.r = {k: soak.Range() for k in ("dip15", "osc", "temp", "vu", "v33", "rssi")}


def _status(seq: int, **kw) -> pr.Status:
    p = bytearray(pr.LEN_STATUS)
    p[0], p[1] = pr.ST_VERSION, 0x03
    p[4:8] = (90_625_000).to_bytes(4, "little")
    p[62], p[63] = 0x87, 26
    codes = [2570, 1365, 2451, 1365, 4051, 15]                       # 43 C, 1.0, 1.8, 1.0, 3.28 V
    p[64:76] = b"".join((c << 4).to_bytes(2, "little") for c in codes)
    p[76:80] = (8_886_120).to_bytes(4, "little")
    f = {"up": 100, "since": 100, "loss": 0} | kw
    for at, v in ((84, f["up"]), (88, f["since"]), (92, f["loss"])):
        p[at:at + 4] = v.to_bytes(4, "little")
    return pr.Status.parse(seq, bytes(p))


def test_records_judged():
    s = _Quiet()
    for r in (_status(254), _status(255), _status(0)):
        s.on_record(r)
    assert not s.log.problems and not s.reset_seen
    s.on_record(_status(3))
    assert s.log.problems == {"usb records lost": 2 - 1}             # one event, two records
    s.on_record(_status(0, up=101, since=0, loss=1))                 # seq starts again: no loss
    assert s.reset_seen and s.log.problems == {"usb records lost": 1, "fpga reset": 1}


def test_xiao_judged():
    def answer(**kw):
        k = {"crc_errors": 0, "bytes_skipped": 0, "wrong_format": 0, "age_ms": 50} | kw
        return {"xiao": {"uptime_s": 9, "rail_5v_v": 4.76, "rail_3v3_v": 3.28}, "link": k,
                "wifi": {"rssi_dbm": -60}}
    s = _Quiet()
    s.on_api(answer())
    s.on_api(answer())
    assert not s.log.problems
    s.on_api(answer(age_ms=5000))                                    # the UART went quiet
    s.on_api(answer(crc_errors=1))
    s.on_api(soak.http.client.IncompleteRead(b""))
    assert s.log.problems == {"xiao uart": 2, "xiao no answer": 1}
