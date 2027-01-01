"""Tests of the measurement tool (measure.py, measure_bench.py) on a simulated box, microphone and REW."""

import base64
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np
import pytest
from scipy.io import wavfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import measure as me  # noqa: E402
import measure_bench as mb  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model import meas as ms  # noqa: E402

FS = ms.FS
SEQ = ms.Sequence.make(seconds=3.0, gap=1.0, segments=(ms.A, ms.B, ms.A), atten=19)
LINE = ["--seconds", "3", "--gap", "1", "--pattern", "A,B,A"]


class Box(stt.Link):
    """The box: commands change its state, time passes in pump(), and the sound goes into `air`."""

    def __init__(self, **state):
        self.start(False)
        self.s = dict(input_sel=1, asrc_byp=False, tap=0, mute=False, wave=5, seq_run=False, seq_count=3,
                      seq_seg=0, sw_count=9, atten=0, sw_lo=1, sw_hi=2, sw_step=3, gen_gap=1500, seq_pattern=0x79,
                      route=3, locked=True, losses=2, out_sat=7, node_sat=4, out_peak=1 << 19) | state
        self.deaf = ""                  # commands it ignores
        self.broken = 0                 # so many sends fail from now on
        self.late = 0                   # B's sound, samples
        self.log, self.t, self.now, self.asked = [], 0.0, 0, False
        self.air = np.zeros((2, 0), dtype=np.int64)
        self.playing, self.at = None, 0
        self.event = None               # (seconds after the sequence's start, state)
        self.committed = True
        self.record()

    def send(self, cmd, value=0):
        if self.broken:
            self.broken -= 1
            raise TimeoutError("timed out")
        self.log.append((cmd, value))
        if cmd in self.deaf:
            return
        s = self.s
        if cmd == "I":
            s["input_sel"], s["asrc_byp"] = value & 3, value == 0x13
            if value & 3 == 3:
                s["wave"], s["seq_run"], self.playing = 5, False, None
        elif cmd == "Y" and (self.committed or value & 3 == 1):
            s["tap"] = value & 3
        elif cmd == "W":
            s["wave"], s["seq_run"], self.playing = value, value == 7, None
            if value == 7:
                q = self.sequence()
                self.playing, self.at = q.signal(), 0
                self.playing[1] = np.roll(self.playing[1], self.late)
                self.starts, s["seq_seg"] = q.starts, 0
                self.sweeps = s["sw_count"]
                s["seq_count"] += 1
        elif cmd in "LSPO":
            s[{"L": "atten", "S": "sw_step", "P": "gen_gap", "O": "seq_pattern"}[cmd]] = value
        elif cmd == "E":
            s["sw_lo"], s["sw_hi"] = value & 0xFFFF, value >> 16
        elif cmd == "K":
            s["route"] = value
        self.asked |= cmd == "T"

    def sequence(self):
        s = self.s
        seg = tuple(s["seq_pattern"] >> 2 * i & 3 for i in range(8) if s["seq_pattern"] >> 2 * i & 3)
        return ms.Sequence(s["sw_lo"], s["sw_hi"], s["sw_step"], s["gen_gap"], seg, s["atten"])

    def pump(self, seconds):
        n = round(max(seconds, 0.01) * FS)
        x = np.zeros((2, n), dtype=np.int64)
        if self.playing is not None:
            part = self.playing[:, self.at:self.at + n]
            x[:, :part.shape[1]] = part
            self.at += n
            done = sum(self.at > t for t in self.starts)
            self.s["sw_count"], self.s["seq_seg"] = self.sweeps + done, min(done, len(self.starts) - 1)
            if self.event and self.at > self.event[0] * FS:
                self.s |= self.event[1]
                if "seq_run" in self.event[1]:
                    self.playing = None
            if self.playing is not None and self.at >= self.playing.shape[1]:
                self.playing, self.s["seq_run"], self.s["wave"] = None, False, 5
        self.air = np.concatenate([self.air, x], axis=1)
        self.record()

    def record(self):
        s, p = self.s, bytearray(pr.LEN_STATUS)
        for at, v, n in ((0, pr.ST_VERSION, 1), (1, (3 if s["locked"] else 4) | self.asked << 4 | s["mute"] << 5, 1),
                         (2, 0x33, 1), (3, s["input_sel"] | s["asrc_byp"] << 2, 1), (4, 90_625_000, 4),
                         (53, s["wave"] | s["route"] << 4, 1), (54, s["atten"], 1), (55, s["sw_count"] & 255, 1),
                         (68, s["sw_lo"], 2), (70, s["sw_hi"], 2), (72, s["sw_step"], 3), (75, 0x0D, 1),
                         (88, s["tap"] | 3 << 4, 1), (92, 1024, 2), (94, 1024, 2), (108, 1 << 20, 4),
                         (116, s["out_peak"], 4), (124, s["out_sat"], 4), (128, s["node_sat"], 4), (132, s["gen_gap"], 2),
                         (134, s["seq_seg"] | s["seq_run"] << 3, 1), (135, s["seq_count"] & 255, 1),
                         (136, s["seq_pattern"] & 0xFFFF, 2), (138, 0x80, 1), (188, 0xC1234567, 4),
                         (200, s["losses"], 4)):
            p[at:at + n] = int(v).to_bytes(n, "little")
        self.asked = False
        body = bytes([pr.T_STATUS, self.parser_seq(), len(p)]) + bytes(p)
        self.take(b"\xA5\x5A" + body + pr.crc16(body).to_bytes(2, "big"))

    def parser_seq(self):
        self.now += 1
        return self.now % 256

    def wait_status(self, pred, timeout):
        for _ in range(3):
            self.pump(0.02)
            if pred(self.status):
                return self.status
        return None


class FakeSd:
    """sounddevice with one UMIK that hears the box's air."""

    class PortAudioError(Exception):
        pass

    def __init__(self, box=None, names=("Microphone (Umik-1  Gain: 18dB  )",), formats=("int24",), shift=0,
                 noise=1e-5, channels=2):
        self.box, self.names, self.formats, self.shift, self.noise = box, names, formats, shift, noise
        self.channels, self.opened = channels, []
        self.trouble_at = None

    def query_hostapis(self):
        return ({"name": "MME"}, {"name": "Windows WASAPI"})

    def query_devices(self):
        return [{"name": n, "hostapi": api, "max_input_channels": self.channels, "default_samplerate": 48000.0}
                for api in (0, 1) for n in self.names] + [
            {"name": "Speakers", "hostapi": 1, "max_input_channels": 0, "default_samplerate": 48000.0}]

    @staticmethod
    def WasapiSettings(**kw):
        return kw

    def RawInputStream(self, **kw):
        self.opened.append(kw)
        if kw["dtype"] not in self.formats or not kw["extra_settings"]["exclusive"]:
            raise self.PortAudioError("Invalid sample format")
        return Stream(self, kw)


class Stream:
    """Delivers what has come through the air whenever the recorder's counter is read."""

    def __init__(self, sd, kw):
        self.sd, self.kw, self.active, self.n = sd, kw, False, sd.box.air.shape[1]
        self.rng = np.random.default_rng(1)
        pump = sd.box.pump

        def pumped(seconds):
            pump(seconds)
            if self.active:
                self.deliver()
        sd.box.pump = pumped

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    close = stop

    def deliver(self):
        x = self.sd.box.air[:, self.n:]
        self.n += x.shape[1]
        y = 0.5 * x.sum(axis=0) / 2 ** 23 + self.sd.noise * self.rng.standard_normal(x.shape[1])
        v = (np.rint(y * 2 ** 23).astype(np.int64) >> self.sd.shift << self.sd.shift).astype("<i4")
        v = np.repeat(v[:, None], self.kw["channels"], axis=1)
        raw = (v << 8).tobytes() if self.kw["dtype"] == "int32" else \
            v.copy().view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
        bad = self.sd.trouble_at is not None and self.n > self.sd.trouble_at
        self.kw["callback"](raw, len(v), None, "input overflow" if bad else "")


def _run(box, sd, path="dry", seq=SEQ):
    rec = me.Mic("umik", sd)
    try:
        return me.record(box, rec, seq, path, say=lambda *_: None)
    finally:
        rec.close()


# --- a run ---

@pytest.mark.parametrize("formats, channels", [(("int24",), 2), (("int32",), 1)])
def test_a_measurement(tmp_path, formats, channels):
    box = Box()
    sd = FakeSd(box, formats=formats, channels=channels)
    raw, info = _run(box, sd)
    assert raw.dtype == np.int32 and raw.shape[1] == channels
    js = ms.save(tmp_path / "x", raw, SEQ, [1.0] + [0.0] * (channels - 1), None, info)
    m = ms.load(js)
    assert all(g.ok for g in m.gates()), m.gates()
    f = np.array([50.0, 1000.0, 10000.0])
    assert np.abs(20 * np.log10(np.abs(me.fdw.response(m.ir(ms.A), f, ms.PRE))) + 6.02).max() < 0.02
    # in exclusive mode at 48 kHz, and the archive says so
    assert sd.opened[-1]["samplerate"] == 48000
    assert sd.opened[-1]["extra_settings"]["exclusive"] and "exclusive" in info["device"]["host_api"]
    assert info["box"]["path"] == "dry" and info["box"]["build"] == "1234567"
    assert info["box"]["peak_out_dbfs"][0] == round(pr.dbfs(1 << 19), 2)
    # silent before the path changes, the settings before the start, everything as before at the end
    log = [c for c in box.log if c[0] != "T"]
    assert log[:2] == [("I", 0x13), ("Y", fc.tap_data(pr.TAP_DRY, 10))]
    assert log[2:9] == SEQ.commands()
    assert log[9:] == [("W", 5), ("Y", fc.tap_data(pr.TAP_CHAIN, 10)), ("I", 1)]


@pytest.mark.parametrize("state, last", [(dict(input_sel=3, asrc_byp=True, tap=1), ("I", 0x13)),
                                         (dict(input_sel=2, tap=1), ("I", 2))])
def test_the_box_is_left_as_it_was(state, last):
    box = Box(**state)
    with me.Box(box, "keep"):
        pass
    assert [c for c in box.log if c[0] != "T"] == [("I", 0x13), ("W", 5), last]


@pytest.mark.parametrize("event, text", [
    ({"locked": False}, "lost its input"), ({"losses": 3}, "PLL"), ({"mute": True}, "muted"),
    ({"input_sel": 1, "asrc_byp": False}, "another input"), ({"seq_run": False}, "cut short"),
    ({"out_sat": 8}, "clips"), ({"node_sat": 5}, "clips"), ({"out_peak": 1 << 22 | 1 << 17}, "louder")])
def test_trouble_during_the_sequence(event, text):
    box = Box()
    box.event = (5.0, event)
    with pytest.raises(me.MeasureError, match=text):
        _run(box, FakeSd(box))
    if event.get("seq_run", True):
        assert box.at < 7 * FS                          # at once, not at the end
    log = [c for c in box.log if c[0] != "T"]
    assert log[-3:] == [("W", 5), ("Y", fc.tap_data(pr.TAP_CHAIN, 10)), ("I", 1)]


@pytest.mark.parametrize("deaf, text", [("W", "did not start"), ("S", "settings"), ("O", "settings"),
                                        ("L", "settings"), ("I", "no lock")])
def test_a_box_that_does_not_listen(monkeypatch, deaf, text):
    monkeypatch.setattr(me, "RESTORE_S", 0.0)
    box = Box()
    box.deaf = deaf
    with pytest.raises(me.MeasureError, match=text):
        _run(box, FakeSd(box))
    assert box.playing is None


def test_a_sequence_that_does_not_end():
    box = Box()
    real = box.pump

    def slow(seconds):                      # its sweeps never finish
        real(seconds)
        if box.playing is not None and box.at > 2 * FS:
            box.at = 2 * FS
    box.pump = slow
    t = iter(range(10 ** 6))
    old, me.time = me.time, types.SimpleNamespace(monotonic=lambda: next(t) * 0.1, sleep=lambda _: None)
    try:
        with pytest.raises(me.MeasureError, match="did not end in time"):
            _run(box, FakeSd(box))
    finally:
        me.time = old


def test_going_back_is_tried_again(monkeypatch):
    """The link fails in the middle of a sweep, and once more for the first commands back."""
    box, said = Box(), []
    real, n = box.pump, [0]

    def pump(seconds):
        real(seconds)
        if box.playing is not None and box.at > 5 * FS and not n[0]:
            n[0], box.broken = 1, 3
            raise TimeoutError("timed out")
    box.pump = pump
    rec = me.Mic("umik", FakeSd(box))
    with pytest.raises(TimeoutError):
        me.record(box, rec, SEQ, say=said.append)
    assert (box.s["wave"], box.s["tap"], box.s["input_sel"]) == (5, 0, 1)
    assert not [x for x in said if "WARNING" in x]


def test_a_dead_link_is_said_and_loses_nothing(monkeypatch):
    """The link dies after the last sweep: the recording is there, and what was not undone is said."""
    monkeypatch.setattr(me, "RESTORE_S", 0.0)
    box, said = Box(), []
    play = me.Box.play

    def then_dead(self, *a):
        out = play(self, *a)
        box.broken = 10 ** 6
        return out
    monkeypatch.setattr(me.Box, "play", then_dead)
    raw, _ = me.record(box, me.Mic("umik", FakeSd(box)), SEQ, say=said.append)
    assert len(raw) > SEQ.length
    warn = [x for x in said if "WARNING" in x]
    assert len(warn) == 3 and "sweeps may still be playing" in warn[0] and "chain path" in warn[1] \
        and "input 1" in warn[2]


def test_ctrl_c_twice(monkeypatch):
    """The second one, while the box is set back, waits."""
    import signal as sg
    box = Box()
    seen = []
    real = box.request

    def request(timeout=1.0):
        if box.log[-1:] == [("W", 5)]:
            seen.append(sg.getsignal(sg.SIGINT))
        return real(timeout)
    box.request = request
    before = sg.getsignal(sg.SIGINT)
    with pytest.raises(KeyboardInterrupt):
        with me.Box(box):
            raise KeyboardInterrupt
    assert seen == [sg.SIG_IGN] and sg.getsignal(sg.SIGINT) == before
    assert box.s["input_sel"] == 1 and box.s["tap"] == 0


def test_a_hole_in_the_recording():
    box = Box()
    sd = FakeSd(box)
    sd.trouble_at = 6 * FS
    with pytest.raises(me.MeasureError, match="hole.*overflow"):
        _run(box, sd)
    assert ("W", 5) in box.log and box.s["input_sel"] == 1


def test_ctrl_c_silences_the_box():
    box = Box()

    class Rec(me.Wire):
        def __init__(self):
            self.info, self.n = {}, 0

        def frames(self):
            self.n += FS
            return self.n

        def problems(self):
            if box.s["seq_run"]:
                raise KeyboardInterrupt
            return []

    with pytest.raises(KeyboardInterrupt):
        me.record(box, Rec(), SEQ, say=lambda *_: None)
    assert box.s["wave"] == 5 and box.s["input_sel"] == 1 and box.s["tap"] == 0


def test_a_muted_box_is_refused_untouched():
    box = Box(mute=True)
    with pytest.raises(me.MeasureError, match="muted"):
        me.Box(box)
    assert {c for c, _ in box.log} == {"T"}


def test_the_chain_needs_an_eq():
    box = Box(tap=1)
    box.committed = False
    with pytest.raises(me.MeasureError, match="chain"):
        with me.Box(box, "chain"):
            raise AssertionError
    assert [c for c in box.log if c[0] != "T"][-1] == ("I", 1) and ("W", 7) not in box.log


# --- the microphone ---

@pytest.mark.parametrize("kw, text", [
    (dict(names=()), "no microphone"), (dict(names=("Umik-1 a", "UMIK-1 b")), "several"),
    (dict(formats=("int16", "float32")), "can't be opened")])
def test_microphones_that_are_refused(kw, text):
    with pytest.raises(me.MeasureError, match=text):
        me.Mic("umik", FakeSd(Box(), **kw))


@pytest.mark.parametrize("kw, text", [(dict(shift=8, noise=1e-3), "16 bits"), (dict(noise=0), "only zeros")])
def test_signals_that_are_refused(kw, text):
    box = Box()
    with pytest.raises(me.MeasureError, match=text):
        _run(box, FakeSd(box, **kw))
    assert ("W", 7) not in box.log and box.s["input_sel"] == 1


def test_a_microphone_that_does_not_start():
    sd, closed = FakeSd(Box()), []

    class Dead(Stream):
        def start(self):
            raise sd.PortAudioError("device in use")

        def close(self):
            closed.append(1)
    sd.RawInputStream = lambda **kw: Dead(sd, kw)
    with pytest.raises(me.MeasureError, match="in use"):
        me.Mic("umik", sd)
    assert closed


def test_the_programme_before_is_not_background_noise():
    """What played before the box went silent does not count."""
    box = Box()
    sd = FakeSd(box)
    rec = me.Mic("umik", sd)
    box.air = np.concatenate([box.air, np.full((2, 3 * FS), 1 << 20) * (-1) ** np.arange(3 * FS)], axis=1)
    _, info = me.record(box, rec, SEQ, say=lambda *_: None)
    assert "background -100." in info["silence"] and info["remarks"] == []


def test_remarks_about_the_silence():
    x = np.random.default_rng(1).standard_normal((96000, 1)) * 2 ** 14
    assert me.check_silence(x.astype(np.int32))[1] == []
    y = x.copy()
    y[60000:] *= 10
    assert "not steady" in me.check_silence(y.astype(np.int32))[1][0]
    assert "offset" in me.check_silence((x + 2 ** 26).astype(np.int32))[1][0]


# --- the command line ---

@pytest.mark.parametrize("argv, text", [
    (["--level", "-5"], "--loud"), (["--level", "0"], "at most -1"), (["--sweep", "10,22000"], "15 Hz"),
    (["--pattern", "A,B"], "twice"), (["--seconds", "1"], "too fast"), (["--gap", "0.2"], "gaps"),
    (["--sweep", "14.5,22000"], "15 Hz"), (["--sweep", "20,30000"], ""), (["--seconds", "0"], "no sequence"),
    (["--gap", "inf"], "no sequence"), (["--seconds", "1e-9"], ""), (["--out", str(HERE / "juli.py" / "x")], "")])
def test_settings_that_are_refused(argv, text, capsys, monkeypatch):
    monkeypatch.setattr(me, "connect", lambda _: pytest.fail("the box was touched"))
    assert me.main(argv) == 2
    assert text in capsys.readouterr().out


def test_settings():
    assert me.sequence(me.parse([])) == ms.Sequence()
    q = me.sequence(me.parse(["--level", "-3", "--loud", "--pattern", "a,ab,a"]))
    assert q.segments == (1, 3, 1) and q.commands()[5] == ("O", 0b011101 | 1 << 16) and q.peak_dbfs == -3
    for argv in (["--pattern", "A,C"], ["--name", "a/b"], ["--sweep", "15"]):
        with pytest.raises(SystemExit):
            me.parse(argv)


def test_the_whole_command(tmp_path, capsys, monkeypatch):
    box = Box()
    monkeypatch.setattr(me, "connect", lambda _: box)
    monkeypatch.setattr(me, "_sounddevice", lambda: FakeSd(box))
    cal = tmp_path / "7001234.txt"
    cal.write_text('"Sens Factor =-1.2dB, SERNO: 7001234"\n20 0\n1000 0\n20000 0\n')
    argv = ["--name", "main", "--out", str(tmp_path), *LINE, "--cal", str(cal), "--note", "AVR: direct", "--table", "--export"]
    assert me.main(argv) == 0
    text = capsys.readouterr().out
    assert "would not be noticed" in text           # (no sweep on A+B)
    assert "PASS" in text and "B's direct sound arrives 0.0 us" in text and "1/3 octave" in text
    js, = tmp_path.glob("main_*.json")
    d = json.loads(js.read_text("utf-8"))
    assert d["notes"] == ["AVR: direct"] and d["cal"]["serial"] == "7001234" and d["result"]["gates"]
    fs, h = wavfile.read(tmp_path / f"{js.stem}_ir_A.wav")
    assert fs == FS and h.dtype == np.float32 and np.argmax(np.abs(h)) == ms.PRE
    # again from the file, against itself and against a changed one
    assert me.main(["--evaluate", str(js), "--against", str(js)]) == 0
    assert "differs from the other measurement by at most 0.000 dB" in capsys.readouterr().out
    # a calibration given now holds for both; REW that is not there does not undo the measurement
    cal.write_text("20 0\n1000 0\n4000 3\n20000 0\n")
    assert me.main(["--evaluate", str(js), "--against", str(js), "--cal", str(cal)]) == 0
    assert "at most 0.000 dB" in capsys.readouterr().out
    assert me.main(["--evaluate", str(js), "--rew", "http://127.0.0.1:9"]) == 3
    assert "== PASS" in capsys.readouterr().out
    js.with_suffix(".wav").write_bytes(b"RIFF")
    assert me.main(["--evaluate", str(js)]) == 2
    assert me.main(["--evaluate", str(tmp_path / "none.wav")]) == 2


def _archive(tmp_path, name, y, cal=None):
    return ms.save(tmp_path / name, np.rint(y * 2 ** 31)[:, None], SEQ, [1.0], cal, {"spl_offset_db": None})


def _sound(late=0, gain=(0.3, 0.3)):
    x = SEQ.signal() / 2 ** 23
    x = np.pad(x, ((0, 0), (3000, 3000)))
    return gain[0] * x[0] + gain[1] * np.roll(x[1], late)


def test_verdicts(tmp_path, capsys):
    """Status 1 if any check fails, not only the last one; which speaker is later; inversion."""
    noise = 2e-3 * np.random.default_rng(1).standard_normal(SEQ.length + 6000)
    js = _archive(tmp_path, "noisy", _sound(gain=(0.3, 0.001)) + noise)
    assert me.main(["--evaluate", str(js)]) == 1
    text = capsys.readouterr().out
    assert "FAIL B: signal to noise" in text and "== FAIL" in text and "ok   A: sweeps 1 and 3" in text
    for late, gain, words in ((48, (0.3, 0.3), "1000.0 us (343.0 mm of air) later"),
                              (-48, (0.3, 0.3), "1000.0 us (343.0 mm of air) earlier"),
                              (48, (0.3, -0.3), "B is inverted against A")):
        js = _archive(tmp_path, f"t{late}{gain[1]}", _sound(late, gain))
        assert me.main(["--evaluate", str(js)]) == 0
        assert words in capsys.readouterr().out


def test_one_calibration_for_a_comparison(tmp_path):
    """Only one of two recordings was made with a calibration: it must not show as a change."""
    cal = ms.MicCal.parse("20 0\n1000 0\n4000 3\n20000 0\n", "mic")
    a, b = _archive(tmp_path, "a", _sound(), cal), _archive(tmp_path, "b", _sound())
    for x, y in ((a, b), (b, a)):
        assert me.main(["--evaluate", str(x), "--against", str(y)]) == 0


def test_a_recording_that_cannot_be_evaluated_is_kept(tmp_path, capsys, monkeypatch):
    box = Box()
    monkeypatch.setattr(me, "connect", lambda _: box)
    monkeypatch.setattr(me, "_sounddevice", lambda: FakeSd(box))
    real = Stream.deliver

    def deaf(self):                         # the microphone hears nothing of it
        self.sd.box.air[:] = 0
        real(self)
    monkeypatch.setattr(Stream, "deliver", deaf)
    assert me.main(["--name", "x", "--out", str(tmp_path / "m"), *LINE]) == 1
    assert "can't be evaluated" in capsys.readouterr().out and len(list((tmp_path / "m").glob("x_*.wav"))) == 1


def test_a_full_disk_does_not_lose_the_recording(tmp_path, capsys, monkeypatch):
    box = Box()
    monkeypatch.setattr(me, "connect", lambda _: box)
    monkeypatch.setattr(me, "_sounddevice", lambda: FakeSd(box))
    monkeypatch.setattr(me.tempfile, "mkdtemp", lambda prefix: str(tmp_path / "rescue"))
    real = ms.save

    def save(path, *a):
        if "rescue" not in str(path):
            raise OSError("no space left")
        return real(path, *a)
    monkeypatch.setattr(ms, "save", save)
    assert me.main(["--name", "x", "--out", str(tmp_path / "m"), *LINE]) == 0
    assert "no space left" in capsys.readouterr().out and list((tmp_path / "rescue").glob("x_*.json"))


def test_the_loud_option(monkeypatch):
    """--loud lifts the limit on what the path makes of the sweeps."""
    box = Box()
    box.event = (5.0, {"out_peak": 1 << 23})
    me.record(box, me.Mic("umik", FakeSd(box)), SEQ, loudest=None, say=lambda *_: None)


def test_rew():
    """REW's ImpulseResponseData: big-endian floats, as in its help's example."""
    assert base64.b64encode(np.array([0.125, 0.25, 0.375, 0.5]).astype(">f4").tobytes()) == \
        b"PgAAAD6AAAA+wAAAPwAAAA=="
    got = []

    class Rew(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(202 if len(got) < 3 else 400)
            self.end_headers()

        def log_message(self, *_):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Rew)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ir = np.zeros(SEQ.gap)
    ir[ms.PRE] = 0.5
    seg = [ms.Segment(c, ir * c, {}, None) for c in SEQ.segments]
    m = ms.Measurement(SEQ, 0.0, 0.0, seg, 0.1)
    url = f"http://127.0.0.1:{srv.server_port}"
    me.to_rew(m, "main", 94.0, url, say=lambda *_: None)
    path, d = got[1]
    assert path == "/import/impulse-response-data" and d["identifier"] == "main B"
    assert (d["startTime"], d["sampleRate"], d["splOffset"], d["applyCal"]) == (-0.5, 48000, 74.0, False)
    x = np.frombuffer(base64.b64decode(d["data"]), dtype=">f4")
    assert len(x) == SEQ.gap and np.argmax(x) == ms.PRE and x.max() == 1.0
    with pytest.raises(me.MeasureError, match="refused"):
        me.to_rew(m, "main", 0.0, url, say=lambda *_: None)
    srv.shutdown()
    srv.server_close()
    with pytest.raises(me.MeasureError, match="no REW"):
        me.to_rew(m, "main", 0.0, url)


# --- the bench's comparison ---

def test_the_bench_looks_at_every_sweep():
    """A 0.1 dB peak in the first sweep on A alone."""
    y = _sound(gain=(1, 1))
    b = mb.iir.peak(1000.0, 1.0, 0.1)
    n = 3000 + SEQ.starts[1] - 1000
    y[:n] = mb.signal.lfilter(b.b, b.a, y[:n])
    flat = [mb.expected(None, None)] * 2
    e = mb.errors(ms.process(y, SEQ), flat)
    assert abs(e["db"] - 0.1) < 0.01 and abs(e["ir_db"] - 0.1) < 0.01


def test_the_bench_sees_small_errors():
    """Errors of 0.03 dB and 5 us in a filter show, a delay common to both channels does not."""
    eq = [mb.room_eq(0), mb.room_eq(1)]
    hs = [mb.expected(None, e) for e in eq]
    n = SEQ.n_fft
    f = np.arange(n // 2 + 1) * FS / n
    late = types.SimpleNamespace(a=np.exp(-2j * np.pi * f / FS * 1034))

    def errors(change):
        y = np.zeros(SEQ.length + 5000)
        x = np.fft.rfft(SEQ.sweep / 2 ** 23, n)
        for s, c in zip(SEQ.starts, SEQ.segments):
            y[s:s + n] += np.fft.irfft(x * change(hs[c - 1](f), c) * late.a, n)[:len(y) - s]
        return mb.errors(ms.process(y, SEQ), hs)

    e = errors(lambda h, c: h)
    assert e["db"] < 1e-3 and e["us"] < 0.1 and e["ir_db"] < 0.01 and e["ir_us"] < 5 and e["frac"] < 0.01
    e = errors(lambda h, c: h * (1.0035 if c == 2 else 1))
    assert 0.029 < e["db"] < 0.032
    e = errors(lambda h, c: h * (np.exp(-2j * np.pi * f * 5e-6) if c == 2 else 1))
    assert 4 < e["us"] < 6
