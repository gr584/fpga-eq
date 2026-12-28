"""Measure the speakers and the room: the box plays the measurement sequence, a microphone records it.

    uv run python host/measure.py --list                            # the microphones
    uv run python host/measure.py --cal 7001234_90deg.txt --name main --level -40    # quiet, first
    uv run python host/measure.py --cal 7001234_90deg.txt --name main                # -20 dBFS
    uv run python host/measure.py --cal ... --name main --path chain --wifi          # corrected, over Wi-Fi
    uv run python host/measure.py --juli --name wire                # the Juli@ as a perfect microphone
    uv run python host/measure.py --evaluate measurements/main_....wav --table       # an old recording
    uv run python host/measure.py --evaluate A.wav --against B.wav  # the same place, measured twice
    uv run python host/measure.py --evaluate A.wav --export --rew   # impulse responses, to files and REW

IT PLAYS LOUD SWEEPS. Set the amplifier with a quiet run first. The default, -20 dBFS peak, is 42 s
long: A, B, both, A again, each sweep 15 Hz to 22 kHz in 8 s, with 2 s of silence between. More than
-6 dBFS needs --loud. Ctrl+C silences the box.

What it does (docs/measurement.md):
  * selects the generator past the resampler ('I' 0x13), which is silent then, and the path: --path dry
    (default, the bypass: the room as it is), chain (FIR and EQ, to check a correction) or keep;
  * records 2 s of silence and looks whether the microphone delivers a real 24-bit signal;
  * plays the sequence while it watches the box's status records;
  * restores the input and the path, saves the raw recording (.wav) with everything known about it
    (.json) in --out, then evaluates it (model/meas.py) and checks its quality.

The microphone is opened in WASAPI's exclusive mode at 48 kHz with 24 bits or more, and nothing else is
accepted: Windows' shared mode may resample and process the sound. Close REW and other programs that
use the microphone.

Exit status: 0 every check passed, 1 a check failed or the recording can't be evaluated (it is kept),
2 no measurement, 3 the measurement is fine to use as the checks say, but the export or REW failed.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import signal
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
from scipy.io import wavfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import juli  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import fdw  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model import meas as ms  # noqa: E402

FS = ms.FS
OUT = HERE.parent / "measurements"
REW = "http://127.0.0.1:4735"
TAIL = 0.5                          # s recorded after the sequence's last gap
LOUDEST = -6                        # dBFS without --loud
FADE = 10                           # path changes: 1,024 samples
RESTORE_S = 6.0                     # how long each step back is tried
LINK_ERRORS = (OSError, http.client.HTTPException, RuntimeError)
PATHS = {"dry": pr.TAP_DRY, "chain": pr.TAP_CHAIN, "keep": None}


class MeasureError(RuntimeError):
    """No measurement: the box, the microphone or a setting."""


# --- recorders --------------------------------------------------------------------------------------
# Both: frames() so far, problems() so far (texts), stop() -> [samples, channels] of 32-bit integers,
# close() at any time, `mix` (each channel's factor in the signal), `info` for the archive.

class Mic:
    """A microphone through WASAPI, exclusive mode."""

    pre_roll = 2.0                  # s of silence recorded first
    # (sample format, explicit): the last lets PortAudio choose the container
    FORMATS = (("int24", True), ("int32", True), ("int24", False))

    def __init__(self, name: str, sd=None):
        self.sd = sd or _sounddevice()
        i, dev = self.find(name)
        self.blocks: list[bytes] = []
        self.n = 0
        self.bad: list[str] = []
        errors = []
        self.stream = None
        for ch in dict.fromkeys((dev["max_input_channels"], 2, 1)):
            for fmt, explicit in self.FORMATS:
                try:
                    self.stream = self.sd.RawInputStream(
                        samplerate=FS, device=i, channels=ch, dtype=fmt, callback=self._take,
                        latency="high", extra_settings=self.sd.WasapiSettings(
                            exclusive=True, explicit_sample_format=explicit))
                    self.ch, self.fmt = ch, fmt
                    self.stream.start()
                except (self.sd.PortAudioError, ValueError) as e:
                    errors.append(f"{ch} x {fmt}: {e}")
                    if self.stream is not None:
                        self.stream.close()
                    self.stream = None
                    continue
                self.mix = [1.0] + [0.0] * (ch - 1)
                self.info = {"device": dev["name"], "host_api": "Windows WASAPI, exclusive", "rate": FS,
                             "format": fmt + ("" if explicit else " (container chosen by PortAudio)"),
                             "channels": ch}
                return
        raise MeasureError(f"{dev['name']} can't be opened in exclusive mode at 48 kHz with 24 bits: "
                           + "; ".join(dict.fromkeys(errors)))

    def find(self, name: str) -> tuple[int, dict]:
        mics = microphones(self.sd)
        hit = [(i, d) for i, d in mics if name.lower() in d["name"].lower()]
        if len(hit) != 1:
            raise MeasureError(f"{'no microphone' if not hit else 'several microphones'} with "
                               f"{name!r} in the name; Windows (WASAPI) has: "
                               + (", ".join(d["name"] for _, d in mics) or "none"))
        return hit[0]

    def _take(self, data, frames, _time, status) -> None:
        if status:
            self.bad.append(f"after {self.n / FS:.2f} s: {status}")
        self.blocks.append(bytes(data))
        self.n += frames

    def frames(self) -> int:
        return self.n

    def problems(self) -> list[str]:
        """What PortAudio reports. Its WASAPI part never reports lost samples: those show only in the
        evaluation (Measurement.sum_error)."""
        return list(self.bad) + ([] if self.stream.active else ["the stream stopped"])

    def so_far(self) -> np.ndarray:
        raw = np.frombuffer(b"".join(self.blocks[:]), dtype=np.uint8)
        if self.fmt == "int24":             # packed, little-endian: into the upper three bytes
            x = np.zeros((len(raw) // 3, 4), dtype=np.uint8)
            x[:, 1:] = raw.reshape(-1, 3)
            raw = x.reshape(-1)
        return raw.view("<i4").reshape(-1, self.ch)

    def stop(self) -> np.ndarray:
        self.stream.stop()
        return self.so_far()

    def close(self) -> None:
        self.stream.close()


class Wire:
    """The box's own output, recorded by the Juli@ on the test bed: a perfect microphone that hears
    both channels at once."""

    mix = [1.0, 1.0]
    pre_roll = 0.3

    def __init__(self, host: str = juli.HOST, user: str = juli.USER, rec=None):
        self.rec = rec or juli.JuliRec(host, user)
        self.info = {"device": "Juli@ (test bed)", "host_api": "ALSA hw, S/PDIF", "rate": FS,
                     "format": "24 bits", "channels": 2}
        self.f0 = self.rec.frames()

    def frames(self) -> int:
        return self.rec.frames() - self.f0

    def problems(self) -> list[str]:
        return self.rec.problems() + (["the recording ended"] if self.rec.eof else [])

    def so_far(self) -> np.ndarray:
        return np.stack(self.rec.get(self.f0, self.rec.frames()), axis=1).astype(np.int32) << 8

    stop = so_far

    def close(self) -> None:
        self.rec.close()


def _sounddevice():
    try:
        import sounddevice  # noqa: PLC0415
    except (ImportError, OSError) as e:
        raise MeasureError(f"sounddevice does not load ({e}); run 'uv sync'") from None
    return sounddevice


def microphones(sd) -> list[tuple[int, dict]]:
    """Windows' recording devices, as WASAPI names them."""
    api = [k for k, a in enumerate(sd.query_hostapis()) if "WASAPI" in a["name"]]
    return [(i, d) for i, d in enumerate(sd.query_devices())
            if d["hostapi"] in api and d["max_input_channels"] > 0]


def check_silence(x: np.ndarray) -> tuple[str, list[str]]:
    """The microphone's signal before the sequence: (its levels, what is worth a remark).
    MeasureError if it is no real 24-bit signal."""
    x = x[len(x) // 4:, 0].astype(np.int64)             # (the start may click)
    if not len(x) or not x.any():
        raise MeasureError("the microphone delivers only zeros: muted, or blocked by Windows' privacy "
                           "settings (Settings > Privacy & security > Microphone)?")
    if not np.any(x & 0xFFFF):
        raise MeasureError("the microphone delivers only 16 bits")
    y = x / 2.0 ** 31
    db = lambda v: 20 * np.log10(max(float(v), 1e-12))                          # noqa: E731
    halves = [db(np.std(h)) for h in np.array_split(y, 2)]
    notes = []
    if abs(halves[0] - halves[1]) > 6:
        notes.append(f"the background noise is not steady ({halves[0]:.1f}, then {halves[1]:.1f} dBFS)")
    if abs(np.mean(y)) > 0.01:
        notes.append(f"the microphone has an offset of {np.mean(y):.3f} of full scale")
    return f"background {db(np.std(y)):.1f} dBFS rms, offset {db(abs(np.mean(y))):.0f} dBFS", notes


# --- the box ------------------------------------------------------------------------------------------

def _healthy(s: pr.Status, before: pr.Status, bypass: bool, loudest: float | None) -> str | None:
    """What is wrong with a record while the sequence plays; None: nothing. before: a record from
    just before it; loudest: the limit for the output, dBFS."""
    if s.sensors is not None and before.sensors is not None and s.sensors.pll_losses != before.sensors.pll_losses:
        return "the PLL lost its lock"
    if not (s.rx_locked and s.track_locked) or s.muted:
        return "the box lost its input and muted itself"
    if s.input_sel != pr.INPUT_GEN or s.asrc_byp != bypass:
        return "somebody selected another input"
    if s.mute:
        return "somebody muted the box"
    if s.out_sat != before.out_sat or s.node_sat != before.node_sat:
        return "the box clips the sweeps: its path has too much gain for this level"
    if loudest is not None and pr.dbfs(max(s.out_peak)) > loudest + 0.1:
        return (f"the path makes the sweeps louder than {loudest:g} dBFS ({pr.dbfs(max(s.out_peak)):.1f}): "
                "lower --level, or allow it with --loud")
    return None


class Box:
    """The box set up for a measurement, and back as it was: use it with `with`. bypass False: the
    generator goes through the resampler, on a clock of its own (host/measure_bench.py). Going back
    never raises: what could not be done is said."""

    def __init__(self, link: stt.Link, path: str = "dry", bypass: bool = True, say=print):
        self.link, self.bypass, self.say = link, bypass, say
        st = stt.eq_wait(link, 5.0)
        if st is None or st.eq_change:
            raise MeasureError("the box doesn't answer, or a change goes on for seconds")
        if st.mute:
            raise MeasureError("the box is muted; switch the mute off first (its web page)")
        self.before, self.tap = st, PATHS[path]
        if self.tap is None:
            self.tap = st.tap

    def __enter__(self) -> "Box":
        try:
            # silent first, so that the path changes unheard
            self.link.send("I", pr.INPUT_GEN_BYPASS if self.bypass else pr.INPUT_GEN)
            st = self.link.wait_status(lambda s: s.input_sel == pr.INPUT_GEN and s.asrc_byp == self.bypass
                                       and s.rx_locked and s.track_locked and not s.muted
                                       and s.wave == pr.WAVE_SILENCE, 5.0)
            if st is None:
                raise MeasureError("no lock on the generator")
            if self._switch(self.tap) != self.tap:
                raise MeasureError(f"the box did not switch to its {pr.TAP_NAME[self.tap]} path (after a "
                                   "reset it does so only once an EQ is loaded)")
        except BaseException:
            self.__exit__()
            raise
        return self

    def _switch(self, tap: int) -> int | None:
        st = self.link.status
        if st.tap != tap or st.eq_change:
            self.link.send("Y", fc.tap_data(tap, FADE))
            self.link.pump(0.05)
            st = stt.eq_wait(self.link, 5.0)
        return st.tap if st and not st.eq_change else None

    def __exit__(self, *_) -> None:
        """Silence at once, then the path and the input as before, each tried for some seconds. Ctrl+C
        waits until it is done."""
        main = threading.current_thread() is threading.main_thread()
        old = signal.signal(signal.SIGINT, signal.SIG_IGN) if main else None
        b = self.before
        try:
            self._insist("the sweeps may still be playing (they end by themselves)", lambda: self._set(
                "W", pr.WAVE_SILENCE, lambda s: s.wave == pr.WAVE_SILENCE))
            self._insist(f"the box is not back on its {pr.TAP_NAME[b.tap]} path",
                         lambda: self._switch(b.tap) == b.tap)
            self._insist(f"the box is not back on input {b.input_sel}", lambda: self._set(
                "I", pr.INPUT_GEN_BYPASS if b.asrc_byp else b.input_sel,
                lambda s: (s.input_sel, s.asrc_byp) == (b.input_sel, b.asrc_byp)))
        finally:
            if main:
                signal.signal(signal.SIGINT, old)

    def _set(self, cmd: str, value: int, done) -> bool:
        self.link.send(cmd, value)
        self.link.pump(0.05)
        st = self.link.request()
        return st is not None and done(st)

    def _insist(self, otherwise: str, step) -> None:
        """Repeat a step (they may all be sent twice) until it succeeds or RESTORE_S are over."""
        end = time.monotonic() + RESTORE_S
        while True:
            why = "no answer"
            try:
                if step():
                    return
            except LINK_ERRORS as e:
                why = f"{type(e).__name__}: {e}"
            if time.monotonic() > end:
                self.say(f"WARNING: {otherwise}: {why}")
                return
            time.sleep(0.1)

    def play(self, seq: ms.Sequence, rec, loudest: float | None = LOUDEST) -> dict:
        """Play the sequence to its end, watching the box and the recorder. loudest: stop when the
        box's output exceeds this, dBFS (None: only when it clips). Returns what the records said:
        levels and state, for the archive."""
        cmds = seq.commands()
        for c in cmds[:-1]:
            self.link.send(*c)
        self.link.pump(0.05)
        st = self.link.request()
        want = (seq.atten, seq.lo, seq.hi, seq.step, seq.gap_units, cmds[-2][1] & 0xFFFF, True, True)
        if st is None or want != (st.atten, st.sw_lo, st.sw_hi, st.sw_step, st.gen_gap, st.seq_pattern,
                                  st.route_a, st.route_b):
            raise MeasureError("the generator did not take the sequence's settings")
        stats: list[pr.Status] = []
        self.link.status_sink = stats.append
        try:
            self.link.send(*cmds[-1])
            self.link.pump(0.2)
            now = self.link.request()
            if now is None or not now.seq_run or now.seq_count != (st.seq_count + 1) & 0xFF:
                raise MeasureError("the sequence did not start")
            end = time.monotonic() + seq.length / FS + 3.0
            seen = 0
            while True:
                for s in stats[seen:]:
                    if (bad := _healthy(s, st, self.bypass, loudest)) is not None:
                        raise MeasureError(bad)
                seen = len(stats)
                if (p := rec.problems()):
                    raise MeasureError(f"the recording has a hole: {p[0]}")
                if seen and not stats[-1].seq_run:
                    break
                if time.monotonic() > end:
                    raise MeasureError("the sequence did not end in time")
                self.link.pump(0.1)
        finally:
            self.link.status_sink = None
        last = stats[-1]
        if last.seq_seg != len(seq.segments) - 1 or (last.sw_count - st.sw_count) & 0xFF != len(seq.segments):
            raise MeasureError("the sequence was cut short: another program sent a command")
        top = [[max(getattr(s, k)[c] for s in stats) for c in (0, 1)] for k in ("in_peak", "out_peak")]
        info = {"path": pr.TAP_NAME[last.tap], "source": pr.SRC_NAME.get(last.src), "delay": [last.d_a, last.d_b],
                "eq_crc": f"{last.eq_crc:08x}", "fir_crc": [f"{c:08x}" for c in last.fir_crc],
                "peak_in_dbfs": [round(pr.dbfs(v), 2) if v else None for v in top[0]],
                "peak_out_dbfs": [round(pr.dbfs(v), 2) if v else None for v in top[1]]}
        if last.sensors:
            info |= {"build": last.sensors.build, "temperature_c": round(last.sensors.temp_c, 1)}
        return info


def record(link: stt.Link, rec, seq: ms.Sequence, path: str = "dry", bypass: bool = True,
           loudest: float | None = LOUDEST, say=print) -> tuple[np.ndarray, dict]:
    """The whole run: (raw recording, facts for the archive). The box is as before afterwards."""
    with Box(link, path, bypass, say) as box:
        end = time.monotonic() + rec.pre_roll + 3.0
        f0 = rec.frames()
        while rec.frames() - f0 < rec.pre_roll * FS:
            link.pump(0.05)
            if (p := rec.problems()):
                raise MeasureError(f"the recording has a hole: {p[0]}")
            if time.monotonic() > end:
                raise MeasureError("the microphone delivers no samples")
        info = {"device": rec.info}
        if isinstance(rec, Mic):
            info["silence"], info["remarks"] = check_silence(rec.so_far()[f0:])
            say(f"  {info['silence']}")
            for n in info["remarks"]:
                say(f"  note: {n}")
        say(f"  playing {seq.length / FS:.0f} s at {seq.peak_dbfs} dBFS: "
            + ", ".join(ms.CH_NAME[c] for c in seq.segments) + " ...")
        info["box"] = box.play(seq, rec, loudest)
        try:
            link.pump(TAIL)
        except LINK_ERRORS:                         # all is recorded: the link matters no more
            time.sleep(TAIL)
        if (p := rec.problems()):
            raise MeasureError(f"the recording has a hole: {p[0]}")
        return rec.stop(), info


# --- results ---------------------------------------------------------------------------------------------

def report(m: ms.Measurement, other: ms.Measurement | None = None, table: bool = False, say=print) -> bool:
    ok = True
    for g in m.gates() + (m.compare(other) if other else []):
        say(f"  {'ok  ' if g.ok else 'FAIL'} {g.text}")
        ok &= g.ok
    if m.cal is None and "Juli" not in m.meta.get("device", {}).get("device", ""):
        say("  note: no calibration file (--cal): the microphone's own response is in the result")
    if {ms.A, ms.B} <= set(m.seq.segments):
        try:
            d, inverted = m.between()
            say(f"  B's direct sound arrives {abs(d) / FS * 1e6:.1f} us ({abs(d) / FS * 343e3:.1f} mm of air) "
                f"{'later' if d >= 0 else 'earlier'} than A's")
            if inverted:
                say("  WARNING: B is inverted against A: are one speaker's wires swapped?")
        except ms.NoArrival:
            say("  A or B has no direct sound above 1 kHz: no time between them")
    if m.sum_error() is None:
        say("  note: without sweeps on A, B and A+B, samples that Windows lost would not be noticed, and "
            "the time between the channels would be wrong")
    if table:
        f = m._bands(20, 20000)
        cols = list(dict.fromkeys(m.seq.segments))
        r = [20 * np.log10(np.maximum(fdw.smooth_power(m.windowed(m.segment(c)), f, 3), 1e-12)) for c in cols]
        say("  1/3 octave, dB re the generator's level\n        Hz" + "".join(f"{ms.CH_NAME[c]:>9}" for c in cols))
        for i, x in enumerate(f):
            say(f"  {x:8.0f}" + "".join(f"{v[i]:9.2f}" for v in r))
    return ok


def export(m: ms.Measurement, stem: Path, say=print) -> None:
    """Each channel's impulse response as a 32-bit float WAV file, time zero after PRE samples."""
    for c in dict.fromkeys(m.seq.segments):
        p = Path(f"{stem}_ir_{ms.CH_NAME[c].replace('+', '')}.wav")
        wavfile.write(p, FS, m.ir(c).astype(np.float32))
        say(f"  {p} (time zero at sample {ms.PRE})")


def rew_body(m: ms.Measurement, ch: int, name: str, spl_offset: float | None) -> dict:
    """REW's ImpulseResponseData: samples as big-endian 32-bit floats in base64. The microphone's
    calibration is in the data already. startTime: taken as seconds (REW's help does not say).
    splOffset is what REW adds to the data's level. That is relative to the sweep, so with the
    microphone's spl_offset it shows the SPL that the sweep had."""
    return {"identifier": f"{name} {ms.CH_NAME[ch]}", "startTime": -ms.PRE / FS, "sampleRate": FS,
            "splOffset": 0.0 if spl_offset is None else spl_offset + m.seq.peak_dbfs, "applyCal": False,
            "data": base64.b64encode(m.ir(ch).astype(">f4").tobytes()).decode("ascii")}


def to_rew(m: ms.Measurement, name: str, spl_offset: float | None = None, url: str = REW, say=print) -> None:
    """The impulse responses into a running REW, through its API (Preferences > API > Start)."""
    for c in dict.fromkeys(m.seq.segments):
        rq = urllib.request.Request(f"{url}/import/impulse-response-data",
                                    json.dumps(rew_body(m, c, name, spl_offset)).encode(),
                                    {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(rq, timeout=15) as r:
                say(f"  REW took {name} {ms.CH_NAME[c]} ({r.status})")
        except urllib.error.HTTPError as e:
            raise MeasureError(f"REW refused the impulse response: {e.code} {e.read()[:200]!r}") from None
        except OSError as e:
            raise MeasureError(f"no REW at {url} ({e}): start its API in Preferences > API") from None


# --- command line ------------------------------------------------------------------------------------------

def _pattern(text: str) -> tuple:
    names = {"A": ms.A, "B": ms.B, "AB": ms.BOTH, "BOTH": ms.BOTH}
    try:
        return tuple(names[x.strip().upper()] for x in text.split(","))
    except KeyError as e:
        raise argparse.ArgumentTypeError(f"{e.args[0]!r}: a list of A, B and AB") from None


def sequence(args) -> ms.Sequence:
    if args.level > -1:
        raise MeasureError("the sweep's peak is at most -1 dBFS")
    if args.level > LOUDEST and not args.loud:
        raise MeasureError(f"{args.level} dBFS needs --loud: it is loud, and can harm tweeters and ears")
    if args.sweep[0] < 15:
        raise MeasureError("a sweep from below 15 Hz can harm speakers")
    try:
        q = ms.Sequence.make(*args.sweep, args.seconds, args.gap, args.pattern, -1 - args.level)
        q.check()
    except ValueError as e:                             # (MeasError too)
        raise MeasureError(str(e)) from None
    except (ArithmeticError, AssertionError):           # 0, infinite or absurdly short
        raise MeasureError("no sequence can have this sweep and gap") from None
    if ms.bookends(q) is None:
        raise MeasureError("one channel must play twice, to compare the microphone's clock with the box's")
    return q


def connect(args) -> stt.Link:
    try:
        link = (stt.WifiLink(args.wifi, verbose=False) if args.wifi else
                stt.Link(args.port or stt.find_port(), pr.BAUD, verbose=False))
    except SystemExit as e:
        raise MeasureError(str(e)) from None
    if link.wait_status(lambda s: True, 2.0) is None:
        raise MeasureError("no status record from the box within 2 s")
    return link


def measure(args, cal: ms.MicCal | None) -> Path:
    """Play, record and save; returns the recording's .json."""
    seq = sequence(args)
    args.out.mkdir(parents=True, exist_ok=True)         # can it be written? Better known before
    with tempfile.TemporaryFile(dir=args.out):
        pass
    link = connect(args)
    rec = Wire(args.juli_host) if args.juli else Mic(args.mic)
    try:
        print(f"recording with {rec.info['device']} ({rec.info['host_api']}, {rec.info['format']})")
        raw, info = record(link, rec, seq, args.path, loudest=None if args.loud else LOUDEST)
    finally:
        rec.close()
    name = f"{args.name}_{time.strftime('%Y%m%d_%H%M%S')}"
    facts = {"name": args.name, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "notes": args.note,
             "spl_offset_db": args.spl_offset} | info
    try:
        js = ms.save(args.out / name, raw, seq, rec.mix, cal, facts)
    except OSError as e:                                # a full disk, say: not lost for that
        print(f"  WARNING: {args.out}: {e}")
        js = ms.save(Path(tempfile.mkdtemp(prefix="measure_")) / name, raw, seq, rec.mix, cal, facts)
    print(f"  saved {js.with_suffix('.wav')} and .json")
    return js


def compared(m: ms.Measurement, args, cal: ms.MicCal | None) -> ms.Measurement:
    """The --against recording, corrected for the microphone as m is: with --cal both by that file, and
    if only one of the two has a calibration, both by m's or both not at all."""
    other = ms.load(args.against, cal)
    if (other.cal is None) != (m.cal is None):
        other = ms.load(args.against, m.cal, own_cal=False)
    return other


def parse(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list", action="store_true", help="list the microphones and exit")
    ap.add_argument("--evaluate", type=Path, default=None, metavar="FILE", help="an old recording; plays nothing")
    ap.add_argument("--against", type=Path, default=None, metavar="FILE",
                    help="compare with an earlier recording of the same place (limit 0.3 dB)")
    ap.add_argument("--name", default="measurement", help="the microphone's position, for the file names")
    ap.add_argument("--note", action="append", default=[], help="settings of TV, AVR, ... for the archive; repeatable")
    ap.add_argument("--out", type=Path, default=OUT, help=f"folder (default {OUT.name}/, ignored by git)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--mic", default="umik", help="part of the microphone's name (default: umik)")
    src.add_argument("--juli", action="store_true", help="record the box's own output on the test bed")
    ap.add_argument("--juli-host", default=juli.HOST, help="test bed address")
    ap.add_argument("--cal", type=Path, default=None, help="the microphone's calibration file")
    ap.add_argument("--spl-offset", type=float, default=None, metavar="DB",
                    help="dB SPL of a tone that the microphone delivers at 0 dBFS, for the archive and REW, "
                         "which then shows the SPL at the level played")
    ap.add_argument("--path", choices=PATHS, default="dry", help="what the sweeps go through (default: dry)")
    ap.add_argument("--level", type=int, default=-20, metavar="DBFS", help="the sweeps' peak ahead of the filters (default -20)")
    ap.add_argument("--loud", action="store_true", help=f"allow more than {LOUDEST} dBFS")
    ap.add_argument("--sweep", type=lambda t: tuple(float(x) for x in t.split(",")), default=(15.0, 22000.0),
                    metavar="HZ,HZ", help="default 15,22000")
    ap.add_argument("--seconds", type=float, default=8.0, help="one sweep (default 8)")
    ap.add_argument("--gap", type=float, default=2.0, help="silence between the sweeps (default 2 s)")
    ap.add_argument("--pattern", type=_pattern, default=(ms.A, ms.B, ms.BOTH, ms.A), metavar="A,B,AB,A",
                    help="the sweeps' channels")
    ap.add_argument("--table", action="store_true", help="print the 1/3-octave levels")
    ap.add_argument("--export", action="store_true", help="write the impulse responses as WAV files")
    ap.add_argument("--rew", nargs="?", const=REW, default=None, metavar="URL",
                    help=f"send the impulse responses to REW (default {REW})")
    ap.add_argument("--port", default=None, help="serial port (default: found by the board's number)")
    ap.add_argument("--wifi", nargs="?", const="eq.local", default=None, metavar="HOST",
                    help="control the box through the XIAO (default eq.local) instead of USB")
    args = ap.parse_args(argv)
    if len(args.sweep) != 2:
        ap.error("--sweep takes two frequencies")
    if not args.name or set(args.name) & set('<>:"/\\|?*'):
        ap.error("--name becomes a file name")
    return args


def main(argv=None) -> int:
    args = parse(argv)
    try:
        if args.list:
            for i, d in microphones(_sounddevice()):
                print(f"{d['name']} ({d['max_input_channels']} channels, {d['default_samplerate']:.0f} Hz)")
            return 0
        cal = ms.MicCal.read(args.cal) if args.cal else None
        if args.against:
            ms.load(args.against)                       # a bad file shows before anything plays
        js = args.evaluate or measure(args, cal)
    except KeyboardInterrupt:
        print("stopped")
        return 2
    except (MeasureError, ms.MeasError, *LINK_ERRORS) as e:
        print(f"FAIL: {e}")
        return 2
    try:
        m = ms.load(js, cal)
        if not args.evaluate:
            ms.add_result(js, m)
        ok = report(m, compared(m, args, cal) if args.against else None, args.table)
    except (ms.MeasError, OSError) as e:
        print(f"FAIL: {js} can't be evaluated: {e}")
        return 2 if args.evaluate else 1
    print("== " + ("PASS" if ok else "FAIL: measure again, or see docs/measurement.md"))
    try:
        stem = js.with_suffix("")
        if args.export:
            export(m, stem)
        if args.rew:
            spl = m.meta.get("spl_offset_db") if args.spl_offset is None else args.spl_offset
            to_rew(m, stem.name, spl, args.rew)
    except (MeasureError, OSError) as e:
        print(f"the measurement stands, but: {e}")
        return 3
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
