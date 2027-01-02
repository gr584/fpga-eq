"""Tests of the soak's audio check (no board needed).

    uv run pytest host/test_soak.py
"""

import sys
import types
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import selftest_proto as pr  # noqa: E402
import soak  # noqa: E402
from test_selftest import Board  # noqa: E402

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

    def __init__(self, wifi=False):
        self.args, self.offline = types.SimpleNamespace(wifi=wifi), False
        self.log = soak.Log()
        self.xiao = type("X", (), {"recent": []})()
        self.last, self.last_t, self.n_rec, self.n_api = None, 0.0, 0, 0
        self.rails, self.outside = soak.collections.deque(maxlen=soak.RAILS_N), set()
        self.expect_ok, self.reset_seen, self.api_last = True, False, None
        self.losses, self.api_losses, self.api_events = pr.LossLog(), set(), None
        self.api_up = None
        self.reset_t, self.link, self.ref_runs = float("-inf"), object(), None
        self.r = {k: soak.Range() for k in ("dip15", "ref", "temp", "vu", "v33", "rssi")}


def _status(seq: int, **kw) -> pr.Status:
    p = bytearray(pr.LEN_STATUS)
    p[0], p[1] = pr.ST_VERSION, 0x03
    p[4:8] = (90_625_000).to_bytes(4, "little")
    p[138], p[139] = 0x83, 26
    p[140:142] = (2570 << 4).to_bytes(2, "little")                     # 43 C
    p[146:148] = (600).to_bytes(2, "little")
    f = {"up": 100, "since": 100, "loss": 0, "dip": 4051} | kw
    for i, c in enumerate((f["dip"], 1365, 2451, 1365)):             # 3.28, 1.0, 1.8, 1.0 V
        for at, v, n in ((148 + 4 * i, (c - 1) << 4, 2), (150 + 4 * i, (c + 1) << 4, 2),
                         (164 + 4 * i, 600 * (c << 4), 4)):
            p[at:at + n] = v.to_bytes(n, "little")
    for at, v in ((180, 8_886_120), (184, 48_000_000), (192, f["up"]), (196, f["since"]),
                  (200, f["loss"]), (212, f["loss"]), (216, f["up"]), (224, 453)):
        p[at:at + 4] = v.to_bytes(4, "little")
    return pr.Status.parse(seq, bytes(p))


def test_records_judged():
    s = _Quiet()
    for r in (_status(254), _status(255), _status(0)):
        s.on_record(r)
    assert not s.log.problems and not s.reset_seen
    s.on_record(_status(3))
    assert s.log.problems == {"usb records lost": 2 - 1}             # one event, two records
    s.on_record(_status(4, dip=3830))                                # 3.10 V, below its limit
    s.on_record(_status(5, dip=3900))
    s.on_record(_status(6))
    assert s.log.problems == {"usb records lost": 1, "reading": 1}
    s.on_record(_status(0, up=101, since=0, loss=1))                 # seq starts again: no loss
    assert s.reset_seen
    assert s.log.problems == {"usb records lost": 1, "reading": 1, "fpga reset": 1}


def test_counters_judged():
    s = _Quiet()
    s.on_record(_status(1))
    for i, f in enumerate(("late", "out_sat", "node_sat")):
        x = _status(2 + i)
        setattr(x, f, 1)
        s.on_record(x)
        s.last = _status(2 + i)
    assert s.log.problems == {"fpga counters": 3}


def test_set_up_after_a_reset():
    """The board is in its defaults, with no bank committed: the bypass goes off after the
    upload, not before it."""
    s = _Quiet()
    s.link = b = Board()
    s.pump = b.pump
    s.rec = types.SimpleNamespace(eof=False, frames=lambda: 0, drop=lambda _: None)
    assert s.configure() and not s.log.problems and b.bad == 0
    assert not b.request().eq_bypass


def _answer(events=(), losses=(), state="running", ref=(12e6, 0.5), up=100, xiao_up=9, **kw):
    k = {"crc_errors": 0, "bytes_skipped": 0, "wrong_format": 0, "records_lost": 0, "age_ms": 50,
         "stale": False} | kw
    v = lambda x: {"min": x - 0.01, "avg": x, "max": x + 0.01}       # noqa: E731
    return {"xiao": {"uptime_s": xiao_up, "last_reset": "power-on", "rail_5v_v": v(4.76),
                     "rail_3v3_v": v(3.28)},
            "link": k, "wifi": {"rssi_dbm": -60},
            "monitor": {"state": state, "events_total": len(events)},
            "events": {"events_total": len(events), "events": list(events),
                       "losses_total": len(losses), "losses": list(losses)},
            "fpga_sensors": {"uptime_s": up, "dip15_v": v(3.28), "temperature_c": 43.0, "ref_12mhz_hz": ref[0],
                             "ref_12mhz_ppm": ref[1]}}


LOST = {"id": 1, "ago_s": 0, "outage_us": 6.85, "wire_us": None}


def test_wifi_records():
    """Through the XIAO only some records are seen: gaps in their numbers mean nothing, a lost
    lock is still found, and an outage is one problem however long it lasts."""
    s = _Quiet(wifi=True)
    s.on_record(_status(1))
    s.on_record(_status(5))
    assert not s.log.problems
    s.on_record(_status(9, loss=1, since=0))
    assert s.log.problems == {"fpga reset": 1} and s.reset_seen

    def down():
        raise OSError("gone")
    s.link = types.SimpleNamespace(poll=down)
    s.fetch(0)
    s.fetch(0)
    assert s.log.problems["wifi"] == 1 and s.offline
    s.link.poll = lambda: True
    s.fetch(0)
    assert not s.offline


def test_xiao_judged():
    s = _Quiet()
    s.on_api(_answer())
    s.on_api(_answer())
    assert not s.log.problems
    s.on_api(_answer(age_ms=5000))                                   # the UART went quiet
    s.on_api(_answer(crc_errors=1))
    s.on_api(soak.http.client.IncompleteRead(b""))
    assert s.log.problems == {"xiao uart": 2, "xiao no answer": 1}


def test_a_loss_is_one_problem():
    """With USB the records report the loss; what the XIAO saw of it is only a line."""
    s = _Quiet()
    s.on_api(_answer())
    s.on_api(_answer((), [LOST], crc_errors=1, bytes_skipped=80))
    assert not s.log.problems


def test_xiao_only():
    s = _Quiet()
    s.link = None
    s.on_api(_answer())
    s.on_api(_answer((), [LOST], crc_errors=1))
    s.on_api(_answer((), [LOST], crc_errors=1, ref=(0, None)))       # the 12 MHz stops: no problem
    assert s.log.problems == {"fpga event": 1} and s.ref_runs is False
    stopped = {"kind": "records_stopped", "ago_s": 0, "state": "no_power"}
    s.on_api(_answer([stopped], [LOST], state="no_power", crc_errors=1, age_ms=2000, stale=True))
    assert s.log.problems == {"fpga event": 2, "xiao uart": 1}
    # configured again: the losses are numbered from 1 again, so this one is another
    s.on_api(_answer([{"kind": "configured", "ago_s": 0}, stopped], [LOST], crc_errors=1))
    assert s.log.problems == {"fpga event": 4, "xiao uart": 1}


def test_wifi_outage():
    """It is no fault of the FPGA's; the requests that failed meanwhile are the problem."""
    s = _Quiet()
    s.link = None
    s.on_api(_answer())
    s.on_api(_answer([{"kind": "wifi_outage", "ago_s": 0.1, "lasted_s": 12.3, "cause": "not_joined", "reason": 200}]))
    assert not s.log.problems and s.api_events == 1


def test_losses_before_the_start():
    """The XIAO's list from before the soak is no problem; the rest of a burst that arrives with a
    later poll is one each."""
    s = _Quiet()
    s.link = None
    old, x, y = ({"id": n, "ago_s": 0} for n in (1, 2, 3))
    s.on_api(_answer([{"kind": "configured", "ago_s": 9}], [old]))
    s.on_api(_answer([{"kind": "configured", "ago_s": 9}], [y, old]))
    s.on_api(_answer([{"kind": "configured", "ago_s": 9}], [y, x, old]))
    assert s.log.problems == {"fpga event": 2}


def test_both_boards_restarted():
    """The XIAO, restarted too, has no 'configured' event; the FPGA's loss 1 is still a new one."""
    s = _Quiet()
    s.link = None
    s.on_api(_answer())
    s.on_api(_answer((), [LOST], up=101))
    s.on_api(_answer(up=2, xiao_up=1))
    s.on_api(_answer(up=3, xiao_up=2))
    s.on_api(_answer((), [LOST], up=4, xiao_up=3))
    assert s.log.problems == {"fpga event": 2, "xiao restarted": 1}


def test_burst_in_the_records():
    """Three losses between two records: one problem, and each loss written once."""
    s, lines = _Quiet(), []
    s.log.line = lines.append
    s.on_record(_status(1))
    s.on_record(_status(0, up=101, since=0, loss=3))
    later = _status(1, up=101, since=0, loss=3)
    for n in (2, 1, 3):
        later.sensors.loss = pr.LockLoss(n, 101, 0, 453, 0, False)
        s.on_record(later)
        later = _status(later.seq + 1, up=101, since=0, loss=3)
    assert s.log.problems == {"fpga reset": 1}
    assert [x.split(":")[0].strip() for x in lines if "stored" in x] == \
        [f"stored lock loss {n} of 3" for n in (3, 2, 1)]


def test_usb_lost_and_back(monkeypatch):
    """A failing serial port does not end the run, and the records missed meanwhile are not
    counted as lost; a lock loss in that time is still found."""
    s = _Quiet()
    s.on_record(_status(10))

    def gone(*_):
        raise soak.serial.SerialException("gone")
    s.link = types.SimpleNamespace(pump=gone, open=gone, parser=pr.Parser(),
                                   ser=types.SimpleNamespace(close=lambda: None))
    s.args.port, s.crc = "COM99", 0
    s.xiao.take, s.xiao.ident = list, None
    monkeypatch.setattr(soak.time, "sleep", lambda _: None)
    s.pump(0.1)
    s.pump(0.1)
    assert s.usb_down and s.log.problems == {"usb": 1}
    s.link.open = lambda *_: None
    s.pump(0.1)
    assert not s.usb_down
    s.on_record(_status(99))
    assert s.log.problems == {"usb": 1}
    s.usb_gap = True
    s.on_record(_status(3, loss=1, since=0))
    assert s.log.problems == {"usb": 1, "fpga reset": 1}


def test_keep_alive():
    """The generator's settings are sent again now and then, without USB through the XIAO."""
    s, sent = _Quiet(), []
    s.link = types.SimpleNamespace(send=lambda *a: sent.append(a))
    s.xiao.get = lambda path, body: sent.append((path, body))
    s.usb_down = False
    assert s.keep_alive()
    s.usb_down = True
    assert s.keep_alive()
    assert sent == [("L", 0), ("/api/debug/commands", {"commands": [["L", 0]]})]

    def gone(*_):
        raise OSError("gone")
    s.xiao.get = gone
    assert not s.keep_alive()
    assert soak.KEEP_S * soak.FS < pr.GEN_LIMIT / 4


def test_data_files(tmp_path, signal):
    """Every column that is written has a place in its file, and the saved audio starts with
    the block before."""
    s = _Quiet()
    s.data = soak.Data(tmp_path / "run")
    s.on_record(_status(1))
    a = _answer()
    a["xiao"]["temperature_c"], a["link"]["records"] = 40.0, 5
    a["monitor"]["lock_wire"] = {"high": True, "driven": True, "dips": 0, "last_us": None,
                                 "longest_us": None}
    s.data.answer(1.0, 0.02, a)
    s.data.answer(2.0, 8.0, OSError("gone"))
    x = signal[:2 * N]
    s.tone = [soak.ToneCheck(NUM, 20 * np.log10(0.5)) for _ in range(2)]
    s.r |= {k: soak.Range() for k in ("err", "rms", "level", "shift")}
    s.pos, s.seen, s.seen_t, s.n_blocks, s.prev = 0, 0, 0.0, 0, None
    s.rec = types.SimpleNamespace(eof=False, frames=lambda: 2 * N, drop=lambda _: None,
                                  get=lambda f, g: (y[f:g], y[f:g]))
    y = x.copy()
    y[N + 777] += 400
    old, soak.BLOCK_S = soak.BLOCK_S, 1
    try:
        assert not s.audio()
    finally:
        soak.BLOCK_S = old
    rows = {k: (tmp_path / "run" / f"{k}.csv").read_text().splitlines() for k in soak.COLUMNS}
    assert [len(v) for v in rows.values()] == [2, 3, 5]
    f, = (tmp_path / "run").glob("audio_*.npz")
    with np.load(f) as z:
        assert z["start"] == -N and np.array_equal(z["a"], y)


def test_wifi_commands_wait_for_the_lock(monkeypatch):
    """503: the XIAO sent nothing, because the FPGA's lock is not steady yet. The command is tried
    again; after any other error it is not, because it may have arrived."""
    ln = object.__new__(soak.stt.WifiLink)
    monkeypatch.setattr(soak.stt.time, "sleep", lambda _: None)
    codes = [503, 503, 200, 502]
    ln.api = lambda *_: (codes.pop(0), {"error": "x"})
    ln.send_raw(pr.command("I", 3))
    assert codes == [502]
    with pytest.raises(RuntimeError):
        ln.send_raw(pr.command("I", 3))
    assert not codes


# --- --optical ---------------------------------------------------------------------------------------

def _free(f, seconds, ppm=20.0, amp=0.4, jump_at=None, jump=0.0, seed=1):
    """A tone from a clock `ppm` off, with 24-bit rounding; from sample jump_at on `jump` samples late."""
    n = np.arange(int(seconds * soak.FS), dtype=float)
    if jump_at is not None:
        n[jump_at:] -= jump
    return np.rint(2 ** 23 * amp * np.sin(2 * np.pi * f * (1 + ppm * 1e-6) * n / soak.FS + 0.3)).astype(np.int32)


def test_free_tone():
    level = 20 * np.log10(0.4)
    for f in (997.0, 1499.0):
        t, x = soak.FreeTone(f, level), _free(f, 15)
        for i in range(3):
            m = t.block(x[i * 5 * soak.FS:(i + 1) * 5 * soak.FS])
            assert not soak.bad_block(m, soak.OPTICAL) and m["rms_db"] < -140 and abs(m["shift"]) < 1e-3
        assert abs(t.ppm - 20.0) < 0.01
        assert t.good_until(x[:soak.FS]) < 100 or f != 997.0      # not the continuation
        assert t.good_until(_free(f, 16)[15 * soak.FS:]) == soak.FS


@pytest.mark.parametrize("fault", ["lost sample", "click", "level", "seam"])
def test_free_tone_finds(fault):
    level, x = 20 * np.log10(0.4), _free(997.0, 10)
    k = 7 * soak.FS + 1000
    if fault == "lost sample":
        x = np.r_[x[:k], x[k + 1:], x[:1]]
    elif fault == "click":
        x[k] += 500                                             # -84.5 dBFS, -76.5 dB re the tone
    elif fault == "level":
        x[5 * soak.FS:] = np.rint(x[5 * soak.FS:] * 1.01)
    else:                                                       # lost exactly between two seconds
        x = _free(997.0, 10, jump_at=7 * soak.FS, jump=1.0)
    t = soak.FreeTone(997.0, level)
    assert not soak.bad_block(t.block(x[:5 * soak.FS]), soak.OPTICAL)
    assert soak.bad_block(t.block(x[5 * soak.FS:]), soak.OPTICAL)


def test_optical_filter_is_a_full_one():
    p = soak.optical_set()
    assert all(len(e.stages) == 32 for e in p.eq) and all(np.count_nonzero(t) > 7500 for t in p.taps)
    x = soak.optical_tones()
    assert x.shape == (soak.FS, 2) and abs(int(x[0, 0])) == 0
    assert all(-40 < v < 0 for v in soak.optical_levels(p))


def test_optical_asks_the_xiao_only_when_needed(monkeypatch):
    """A gap in the recording must not wait for the Wi-Fi; a muted box is unmuted; a wrong filter replaced."""
    s = soak.Soak.__new__(soak.Soak)
    s.args, s.optical = types.SimpleNamespace(host="h"), True
    s.log, s.n_blocks, s.set = soak.Log(), 3, soak.optical_set()
    s.crcs = [(1, 2), (3, 4)]
    good = dict(input_sel=1, tap=soak.CHAIN, mute=False, src=soak.F0 + 1, fir_valid=(False, True), fir_crc=(0, 3),
                eq_crc=4, rx_locked=True, track_locked=True, muted=False, line=lambda: "")
    now = types.SimpleNamespace(**good)
    s.last, s.link = now, types.SimpleNamespace(wait_status=lambda pred, _: now if pred(now) else None)
    s.src = types.SimpleNamespace(problem=lambda: "", p=types.SimpleNamespace(poll=lambda: None))
    s.pump, s.start_audio, asked = lambda _: None, lambda tones: True, []

    def xiao(host, method, path, body=None, timeout=20.0):
        asked.append((method, path))
        if path == "/api/mute":
            now.mute = False
        return {"settings": {"state": "idle", "restores": 1, "last_restore_ms": 9, "set": 0}, "sets": [{"name": "Default", "id": 0}]}
    monkeypatch.setattr(soak.fl, "xiao", xiao)
    monkeypatch.setattr(soak.sets, "put", lambda host, x: asked.append("put") or 3)
    monkeypatch.setattr(soak.sets, "play", lambda host, n: (asked.append(("play", n)), now.__dict__.update(good)))
    assert s.configure_optical() and asked == [] and not s.log.problems
    now.mute = True
    assert s.configure_optical() and ("PUT", "/api/mute") in asked and "put" not in asked
    now.eq_crc = 5
    assert s.configure_optical() and asked[-3:] == ["put", ("PUT", "/api/input"), ("play", 3)] and s.log.problems == {"settings": 1}
