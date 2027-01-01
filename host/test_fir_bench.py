"""Tests of the FIR's bench (fir_bench.py) and upload tool (fir_load.py) on a simulated board: the
chain model behind the command frames and status records, its output as the recording."""

import json
import random
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from scipy.io import wavfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fir_bench as fb  # noqa: E402
import fir_load as fl  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import eq_iir as iir  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model.eq_fast import FastChain, White  # noqa: E402
from model.eq_fir import CHAIN, D_RESET, DLY, DRY, F0, F1, FIR_ONLY, N_TAPS  # noqa: E402


class Sim(stt.Link):
    """The board and the recording in one. Time passes in pump() alone, and a little before each
    command arrives, as on the USB."""

    def __init__(self, seed: int = 1):
        self.start(False)
        self.rng = random.Random(seed)
        self.chain = FastChain()
        self.wave, self.period, self.phase, self.noise = 0, 1500 * 64, 0, White()
        self.byp = self.mute = False
        self.ok = self.bad = self.seq = 0
        self.asked = False
        self.y = np.zeros((2, 0), dtype=np.int64)
        self.fault = None               # a function of the output blocks
        self.base = 0
        self.lag, self.eof = 0, False   # how far the recording is behind, in samples
        self.advance(100)
        self.record()

    # --- the recording ---
    def frames(self) -> int:
        return max(self.base, self.base + self.y.shape[1] - self.lag)

    def get(self, f0: int, f1: int):
        assert f0 >= self.base
        return tuple(self.y[:, f0 - self.base:f1 - self.base].copy())

    def drop(self, f: int) -> None:
        n = max(0, f - self.base)
        self.y, self.base = self.y[:, n:], self.base + n

    def problems(self) -> list:
        return []

    # --- the board ---
    def advance(self, n: int) -> None:
        if self.wave == pr.WAVE_WHITE:
            x = self.noise(n)
        elif self.wave == pr.WAVE_IMPULSES:
            x = np.where((np.arange(n) + self.phase) % self.period == 0, 1 << 22, 0) * np.ones((2, 1), int)
            self.phase += n
        else:
            x = np.zeros((2, n), dtype=np.int64)
        y = np.array(self.chain.run_fast(*x))
        if self.fault:
            y = self.fault(y)
        self.y = np.concatenate([self.y, y], axis=1)

    def send_raw(self, data: bytes) -> None:
        self.advance(self.rng.randrange(1, 900))
        for i in range(0, len(data), 7):
            fr = data[i:i + 7]
            c, d = chr(fr[1]), int.from_bytes(fr[2:6], "little")
            good = (~sum(fr[1:6]) & 0xFF) == fr[6] and self.command(c, d)
            self.ok, self.bad = self.ok + good, self.bad + (not good)

    def command(self, c: str, d: int) -> bool:
        if c in "ADXYVHJZ":
            return self.chain.command(c, d)
        if c == "W":
            self.wave, self.phase, self.noise = d, 0, White()
        elif c == "P":
            self.period = d * 64
        elif c == "I":
            self.byp, self.wave = d == pr.INPUT_GEN_BYPASS, pr.WAVE_SILENCE
        elif c == "C":
            self.chain.iir.n_out_sat = self.chain.iir.n_node_sat = 0
        elif c == "M":
            self.mute = bool(d & 1)
        self.asked |= c == "T"
        return True

    def pump(self, seconds: float) -> None:
        self.advance(max(1, round(seconds * fb.FS)))
        self.record()

    def record(self) -> None:
        c, p = self.chain.ctl, bytearray(pr.LEN_STATUS)
        bank, src, d_a, d_b, tap = c.path
        for at, v, n in (
                (0, pr.ST_VERSION, 1), (1, 0x0B | self.asked << 4 | self.mute << 5, 1), (2, 0x33, 1),
                (3, 3 | self.byp << 2, 1), (4, 90_625_000, 4), (8, self.base + self.y.shape[1], 4), (40, self.ok, 4), (44, self.bad, 4),
                (53, self.wave | 0x30, 1), (75, 0x0D, 1), (76, c.crcs[0], 4), (80, c.crcs[1], 4), (84, c.commits, 4),
                (88, tap | bank << 2 | c.change << 3 | src << 4 | c.open << 6
                 | (c.fopen is not None) << 7, 1),
                (89, 0x20 | c.fvalid[0] | c.fvalid[1] << 1, 1), (90, N_TAPS, 2), (92, d_a, 2),
                (94, d_b, 2), (96, c.fcrc[0], 4), (100, c.fcrc[1], 4), (104, c.seals, 4),
                (124, self.chain.iir.n_out_sat, 4), (128, self.chain.iir.n_node_sat, 4), (138, 0x80, 1)):
            p[at:at + n] = int(v).to_bytes(n, "little")
        self.asked = False
        body = bytes([pr.T_STATUS, self.seq % 256, len(p)]) + bytes(p)
        crc = pr.crc16(body)
        self.seq += 1
        self.take(pr.SYNC + body + bytes([crc >> 8, crc & 0xFF]))


@pytest.fixture
def xiao(monkeypatch):
    """The XIAO's part, in turn with the USB's instead of beside it."""
    b = Sim()
    monkeypatch.setattr(fb, "xiao_post", lambda host, cmds: b.send_raw(fb.frames(cmds)))
    monkeypatch.setattr(fb.threading, "Thread", lambda target: types.SimpleNamespace(
        start=target, join=lambda: None))
    return b


def test_bench_passes(xiao, capsys):
    assert fb.bench(xiao, xiao)
    text = capsys.readouterr().out
    assert "FAIL" not in text and "16384 of 16384 taps read back, three times" in text
    assert "through the XIAO in the middle of a FIR upload" in text
    assert xiao.wave == pr.WAVE_SILENCE and xiao.chain.ctl.path[1:] == (DLY, D_RESET, D_RESET, DRY)


def _follower(seed: int = 3):
    b = Sim(seed)
    f = fb.Follower(b, b)
    f.begin()
    f.start()
    return b, f


def test_begins_while_an_eq_plays():
    """A set-up in the middle of a soak: the slot that played before must not come back unknown."""
    b, f = _follower()
    eq = fb.random_eq(random.Random(4), 5)
    f.change(fb.eq_cmds(eq, eq, (DLY, 9, 9)), "an EQ without a FIR")
    f.link.send("W", pr.WAVE_SILENCE)
    f = fb.Follower(b, b)
    f.begin()
    f.start()
    f.change([("V", pr.switch_data(1 - f.model.iir.cur_bank))], "to the other slot")


def test_random_rounds():
    """The soak's rounds, every kind of them, and the saturation counters at the end."""
    b, f = _follower()
    rng, kinds = random.Random(5), set()
    for _ in range(55):
        kinds.add(fb.random_round(f, rng, ""))
        f.steady()
    assert kinds == {"refused FIR", "tap", "EQ, handoff", "EQ, cleared", "source", "new FIR", "other slot"}
    f.end()
    assert f.compared > 30 * fb.FS and f.n_changes > 35


@pytest.mark.parametrize("what", ["lost", "twice", "one bit"])
def test_a_wrong_sample_is_found(what, tmp_path, monkeypatch):
    """One sample lost, repeated or off by its lowest bit, in the steady state and in a change."""
    def fault(y):
        n = y.shape[1]
        if n < 3000 or done:
            return y
        done.append(1)
        if what == "lost":
            return np.delete(y, 2000, axis=1)
        if what == "twice":
            return np.insert(y, 2000, y[:, 2000], axis=1)
        y[1, 2000] ^= 1
        return y

    for step in ("steady", "change"):
        b, f = _follower()
        done: list = []
        b.fault = fault
        with pytest.raises(fb.Mismatch):
            if step == "steady":
                b.pump(0.3)
                f.steady()
            else:
                f.change([("Y", fc.tap_data(DRY, 12))], "to dry")
            b.pump(0.3)
            f.steady()
        assert done


def test_a_late_change_is_found():
    """The board accepts a change and begins it half a second later."""
    b, f = _follower()
    f.change(fb.eq_cmds(iir.ChannelEq([], 1 << 42, 1 << 43), iir.ChannelEq(), fade=3), "in time")
    ctl = b.chain.ctl
    hand_over, until = ctl.hand_over, b.frames() + 24000

    def late():
        if b.frames() > until:
            hand_over()
    ctl.hand_over = late
    with pytest.raises(fb.Mismatch, match="right, but it began"):
        f.change([("Y", fc.tap_data(DRY, 4))], "late")


def test_a_lagging_recording_is_waited_for():
    """A stall of the network is not the board's fault; one that doesn't end isn't, either."""
    b, f = _follower()
    pump, left = b.pump, []

    def stall(s):
        pump(s)
        if left:
            left.pop()
            b.lag = 30000 if left else 0
    b.pump = stall
    eq = fb.eq_cmds(iir.ChannelEq([], 1 << 42), iir.ChannelEq(), fade=14)
    left[:] = [1] * 12
    f.change(eq, "during a stall")
    f.steady()
    b.eof = True
    b.lag = 1 << 30
    with pytest.raises(fb.NoRecording):
        f.recorded(f.status())


def test_set_up_again_in_loud_noise():
    """What still saturates of the noise before does not count (the soak of 2026-12-27)."""
    b, f = _follower()
    f.load(0, fb.small_taps(3), fb.small_taps(4))
    big = iir.ChannelEq([(iir.q_coef(7.9), 0, 0, 0, 0)] * 2, iir.gain_word(7.9))
    f.change(fb.eq_cmds(big, big, (F0, 0, 0), fade=0), "loud")
    g = fb.Follower(b, b)
    g.begin()
    st = g.status()
    assert (st.out_sat, st.node_sat) == (0, 0)
    g.start()
    g.end()


def test_network_failures_are_not_the_boards(xiao, monkeypatch):
    f = fb.Follower(xiao, xiao)
    f.begin()
    f.start()

    def gone(*_):
        raise TimeoutError("gone")
    monkeypatch.setattr(fb, "xiao_post", gone)
    with pytest.raises(fb.NoRecording, match="the XIAO"):
        fb.both_ports(f, "x", 0, fb.small_taps(1), fb.small_taps(2),
                      fb.eq_cmds(iir.ChannelEq(), iir.ChannelEq()), "both")


def test_wrong_hardware_is_found():
    """A tap, a delay, a fade and a warm-up that are not what was asked for."""
    e = [iir.ChannelEq([iir.stage_words(iir.peak(500.0, 2.0, 5.0))], iir.gain_word_db(-9.0))] * 2
    taps = fb.small_taps(3), fb.small_taps(4)

    def spoil_tap(b):
        b.chain.fir.coef[0][1][5000] += 1

    def spoil(letter, change):
        def f(b):
            old = b.chain.command
            b.chain.command = lambda c, d: old(c, change(d) if c == letter else d)
        return f

    for bad in (spoil_tap, spoil("A", lambda d: d ^ 0x10), spoil("A", lambda d: d + (1 << 16))):
        b, f = _follower()
        f.load(0, *taps)
        bad(b)
        with pytest.raises(fb.Mismatch):
            f.change(fb.eq_cmds(*e, (F0, 100, 200), fade=9, warm=30), "spoiled")
    b, f = _follower()
    b.chain.ctl.d[b.chain.iir.cur_bank][0] += 1
    b.pump(0.1)
    with pytest.raises(fb.Mismatch):
        f.steady()
    b, f = _follower()                                  # a change that does not come
    b.command = lambda c, d: True
    with pytest.raises(fb.Mismatch):
        f.change([("Y", fc.tap_data(FIR_ONLY))], "ignored")


def test_an_inaudible_change_is_followed():
    """On the flat path that begin() leaves, the bypass sounds like the chain."""
    b, f = _follower()
    f.change([("Y", fc.tap_data(DRY, 9))], "to the same sound")
    assert f.model.ctl.path[4] == DRY and f.n_changes == 1
    f.steady()
    f.change([("Y", fc.tap_data(CHAIN, 3))], "and back")
    f.end()


# --- fir_load ----------------------------------------------------------------------------------

def _peak(n: int, at: int, g: float) -> np.ndarray:
    h = np.zeros(n)
    h[at], h[at + 1] = g, g / 4
    return h


def test_files(tmp_path):
    h = np.stack([_peak(600, 100, 0.5), _peak(600, 90, -0.25)], axis=1)
    wavfile.write(tmp_path / "f.wav", 48000, h.astype(np.float32))
    wavfile.write(tmp_path / "i.wav", 48000, (h * (1 << 31)).astype(np.int32))
    wavfile.write(tmp_path / "s.wav", 48000, (h * (1 << 15)).astype(np.int16))
    np.save(tmp_path / "n.npy", h)
    np.savetxt(tmp_path / "a.txt", h[:, 0])
    np.savetxt(tmp_path / "b.txt", h[:, 1])
    (tmp_path / "unity.txt").write_text("1.0")
    assert fl.filters([tmp_path / "unity.txt"])[1].tolist() == [1.0]
    for files in (["f.wav"], ["i.wav"], ["s.wav"], ["n.npy"], ["a.txt", "b.txt"]):
        a, b = fl.filters([tmp_path / x for x in files])
        assert np.allclose(a, h[:, 0], atol=1e-9) and np.allclose(b, h[:, 1], atol=1e-9), files
    a, b = fl.filters([tmp_path / "a.txt"])
    assert np.array_equal(a, b)
    wavfile.write(tmp_path / "44.wav", 44100, h.astype(np.float32))
    np.save(tmp_path / "long.npy", np.zeros(N_TAPS + 1))
    np.save(tmp_path / "nan.npy", np.array([1.0, np.nan]))
    np.save(tmp_path / "three.npy", np.zeros((9, 3)))
    (tmp_path / "words.txt").write_text("one two")
    for files in (["44.wav"], ["long.npy"], ["nan.npy"], ["three.npy"], ["words.txt"],
                  ["f.wav", "a.txt"]):
        with pytest.raises(fl.LoadError):
            fl.filters([tmp_path / x for x in files])


def test_plan():
    h = [_peak(600, 100, 0.5), _peak(600, 90, -2.0)]
    bands = [{"type": "peak", "f": 1000.0, "q": 1.0, "gain_db": 6.0}]
    p = fl.plan(h, {"channels": {"L": [], "R": bands}})
    # B: 2.5 at most, times 2: the safe preamp brings it to -1 dB
    want = -20 * np.log10(2.5 * 10 ** 0.3) - 1.0
    k = np.abs(np.fft.rfft(np.asarray(p.taps[1]) / (1 << 17), 1 << 16)) * p.eq[1].gain / iir.ONE
    assert p.delays == (100, 90) and abs(20 * np.log10(k.max()) - (want + 20 * np.log10(2.5))) < 0.02
    # both channels get the same preamp, and the bypass too
    assert p.eq[0].dry == p.eq[1].dry == iir.gain_word_db(
        20 * np.log10(p.eq[0].dry / iir.ONE)) and abs(20 * np.log10(p.eq[0].dry / iir.ONE) - want) < 0.2
    assert any("warning" in t for t in fl.plan(h, None, 0.0).text)
    assert not any("warning" in t for t in p.text)
    for bad in (dict(settings={"channels": {"L": [{"type": "peak", "f": 0}]}}),
                dict(settings={"channels": {"L": bands * 33}}), dict(delays=(0, N_TAPS)),
                dict(preamp_db=40.0)):
        with pytest.raises(fl.LoadError):
            fl.plan(h, **bad)
    with pytest.raises(fl.LoadError):
        fl.plan([np.zeros(5), h[0]])


def test_plan_sees_narrow_peaks_and_the_fir_alone():
    """A peak between the 480 points of the XIAO's check, and one that only the EQ takes back."""
    n = np.arange(N_TAPS)
    narrow = 0.02 * np.cos(2 * np.pi * 8017.0 / 48000 * n) * np.exp(-n / 1500.0)
    p = fl.plan([narrow, narrow])
    k = np.abs(np.fft.rfft(np.asarray(p.taps[0]) / (1 << 17), 1 << 18)).max() * p.eq[0].gain / iir.ONE
    assert abs(20 * np.log10(k) + 1.0) < 0.1
    from scipy.signal import lfilter  # noqa: PLC0415
    bq = iir.peak(100.0, 1.0, 12.0)
    boost = lfilter(bq.b, bq.a, np.eye(1, N_TAPS)[0])
    cut = {"channels": {"L": [{"type": "peak", "f": 100.0, "q": 1.0, "gain_db": -12.0}]}, "link": True}
    p = fl.plan([boost, boost], cut)
    assert any("--tap fir" in t for t in p.text) and p.eq[0].dry == iir.gain_word_db(
        20 * np.log10(p.eq[0].dry / iir.ONE)) and p.eq[0].dry > iir.gain_word_db(-1.1)
    p = fl.plan([boost, boost], cut, tap=FIR_ONLY)
    assert abs(20 * np.log10(p.eq[0].dry / iir.ONE) + 13.0) < 0.05
    assert not any("--tap fir" in t or "warning" in t for t in p.text)


def test_wifi_requests_are_small_enough():
    """The XIAO takes 1,100 commands and 40,000 bytes at once (esp32/main/web.c)."""
    ln, sent = object.__new__(stt.WifiLink), []
    ln.api = lambda m, path, body: (sent.append(body["commands"]), (200, {}))[1]
    cmds = fb.fir_cmds(1, [-1] * N_TAPS, fb.small_taps(2))
    ln.send_raw(fb.frames(cmds))
    assert [tuple(c) for part in sent for c in part] == cmds
    assert max(map(len, sent)) <= 1100
    assert max(len(json.dumps({"commands": x})) for x in sent) < 40000


def test_load_twice_and_switch():
    """The second filter goes into the other bank; the output is the filter's."""
    b = Sim()
    with pytest.raises(fl.LoadError):                   # nothing is loaded yet
        fl.switch(b, CHAIN)
    h = [_peak(600, 100, 0.5), _peak(600, 90, -0.25)]
    p = fl.plan(h)
    assert fl.load(b, p).src == F0
    st = fl.load(b, p)
    assert (st.src, st.d_a, st.d_b, st.tap) == (F1, 100, 90, CHAIN)
    b.pump(0.3)
    f0 = b.frames()
    b.send("P", 129)
    b.send("W", pr.WAVE_IMPULSES)
    b.pump(0.1)
    y = np.array(b.get(f0, b.frames())) / (1 << 22)
    i = int(np.argmax(np.abs(y[0])))
    assert np.allclose(y[0, i:i + 2], [0.5, 0.125], atol=1e-4)
    assert np.allclose(y[1, i - 10:i - 8], [-0.25, -0.0625], atol=1e-4)
    assert fl.switch(b, DRY).tap == DRY


def test_load_notices_a_refusal():
    b = Sim()
    p = fl.plan([_peak(60, 10, 0.5)] * 2)
    old = b.chain.command
    for letter in "ZX":
        b.chain.command = lambda c, d, x=letter: c != x and old(c, d)
        with pytest.raises(fl.LoadError):
            fl.load(b, p)


def test_command_line(tmp_path, monkeypatch, capsys):
    b = Sim()
    monkeypatch.setattr(fl.stt, "Link", lambda *a, **k: b)
    np.save(tmp_path / "h.npy", _peak(60, 10, 0.5))
    (tmp_path / "eq.json").write_text(json.dumps({"preamp_db": -3, "link": True, "channels": {
        "L": [{"type": "peak", "f": 100.0, "q": 1.0, "gain_db": -3.0}]}}))
    f, eq = str(tmp_path / "h.npy"), str(tmp_path / "eq.json")
    assert fl.main([f, "--dry-run"]) == 0 and b.chain.ctl.commits == 0
    assert fl.main([f, "--eq", eq, "--delay", "5,6", "--port", "X"]) == 0
    assert b.chain.ctl.path[2:] == (5, 6, CHAIN) and "preamp -3.0 dB" in capsys.readouterr().out
    assert fl.main(["--tap", "dry", "--port", "X"]) == 0 and b.chain.ctl.path[4] == DRY
    (tmp_path / "eq.json").write_text("{")
    assert fl.main([f, "--eq", eq, "--port", "X"]) == 1
    assert fl.main([str(tmp_path / "none.npy")]) == 1
