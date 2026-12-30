"""Board test host (Cmod A7-35T): status over the USB UART, audio from the test bed's Juli@; selects the input, drives the test generator, checks quality.

    uv run python host/selftest.py                     # input 3 (generator), current rate, 2 s
    uv run python host/selftest.py --rates 44.1k,96k   # switch the internal source, test each
    uv run python host/selftest.py --rates 48k --ppm -300 --seconds 5
    uv run python host/selftest.py --rates off,44.1k   # line dead (expect unlock), relock
    uv run python host/selftest.py --rates 48k --fir   # the FIR's bench too (fir_bench.py)
    uv run python host/selftest.py --no-gen            # skip the generator waveform checks
    uv run python host/selftest.py --no-eq             # skip the EQ command checks
    uv run python host/selftest.py --no-mute           # skip the mute checks
    uv run python host/selftest.py --no-audio          # status checks only (no test bed)
    uv run python host/selftest.py --input 1           # external source on JA-1 (optical board)
    uv run python host/selftest.py --input 2 --seconds 5   # external source on DIP 21 (coax input)
    uv run python host/selftest.py --monitor 10        # only print status lines
    uv run python host/selftest.py --select 2          # select input 2 and exit
    uv run python host/selftest.py --select 3 --wave 2 --monitor 30   # sweep, watch
    uv run python host/selftest.py --sensors           # supplies, clocks, PLL
    uv run python host/selftest.py --lock-test         # drop the PLL's lock on purpose
    uv run python host/selftest.py --wifi --rates 48k  # the board without USB: through the XIAO

The board must run its one bitstream, cmoda7/build/cmoda7_top.bit (cmoda7/build.sh,
cmoda7/program.sh); its USB UART is found by the FTDI serial number (--port overrides).
Record format and commands: selftest_proto.py and docs/uart-link.md.

--wifi [HOST]: everything above without the USB cable. The XIAO passes the commands on and
hands out its latest status record (POST /api/debug/commands, GET /api/debug/record). It
answers slower than the records come, so this side sees some of them; whether any was lost
or damaged on the UART comes from the XIAO's own counters.

Audio: since status format 3 the UART carries only status records. The 48 kHz output is
recorded by the test bed's Juli@ from the coax output (DIP pin 43 -> T301 -> panel RCA
J304 -> Juli@ coax in; docs/test-rig.md), streamed here over SSH while the test runs
(juli.py; it sets the Juli@ to `IEC958 In` and back). A capture is the stretch of that
recording between two marks; each mark comes at least 0.3 s after the last command,
which covers the recording's delay (about 20 ms), the box's own (22 ms, most of it the
FIR path's delay D) and the ASRC's transient. Mutes and
gaps show as runs of exact zeros (a -1 dBFS sine never gives more than one), and every
status record that arrives during a capture is checked for mute and lock. With
--no-audio no recording is made and only the status checks run.

--input 3 (default, test mode): selects the internal generator ('I' 3) and sets it to a
known state (dual sine 'W' 0, 0 dB 'L' 0, both channels 'K' 3, mute off). Per rate: wait for
receiver + tracker lock (and --settle seconds for the tracker's narrow gears), clear the
FPGA's error counters, capture --seconds of the 48 kHz stereo output, then check
  * the link: no CRC errors, no gap in the status records' sequence numbers; the
    recording complete (no arecord overruns, the expected number of samples);
  * the receiver: locked at the source's rate, channel status = the source's fs code, no
    parity / coding errors, no unlock of the receiver or the tracker, never muted, no late
    sample of the resampler;
  * the path: the bypass (dry tap) with the delay of 1024 samples, and the FIR's size;
  * the tracker: input period within --period-tol ppm of the NCO's exact period;
  * the status records' peaks before and after the EQ: -1 dBFS within --level-tol dB in
    every record, nothing saturated (also with --no-audio);
  * the audio, per channel: THD+N <= --thdn-limit, measured as the band-limited residual
    of a sine fit (model.analysis.thdn_fit_db, which also counts close-in phase noise and
    spurs; the windowed analyze_tone figure is printed too), frequency within
    --freq-tol ppm of the exact expected value (source and output share the clock:
    cycles per output sample = k * ui_inc * out_div / 2^51), level within --level-tol dB
    of -1 dBFS;
  * robustness (--robust, default): --glitches single glitches on the source line are
    concealed (coding errors counted, no unlock, no muted record, no run of zeros); with
    channel-status bit 1 set (non-audio) the output mutes (every recorded sample 0)
    while rx and tracker stay locked, and unmutes when it is cleared again;
  * the mute (--mute, default; see mute_checks): 'M' fades both channels to exact zeros in a
    straight line over 1024 samples and back, while receiver and tracker stay locked;
  * the generator (--gen, default; needs the audio): commanded sine (level, exact
    frequency, THD+N), channel routing, silence, white noise, pink noise and the log
    sweep (see gen_checks); afterwards the generator is set back to the dual sine and its
    F/S/E values;
  * the EQ commands (--eq, default; see eq_checks): an incomplete upload is rejected and
    changes nothing; an EQ designed at the two tones (a peak on A, a shelf and a peak on
    B, output gains) goes live with clear (status: CRC, bank, commit counter, bypass off),
    and each tone's level equals the quantized EQ's response times the gain word; with
    bypass the dry gain word alone (another one than the gain word); a small edit committed
    without clear; then flat again. Without the audio the levels are checked on the status
    records' peaks only. The EQ's size comes from the status
    record (EqBoard: 1024-word uploads for 32 biquads); the test commits with a 64-sample
    crossfade and waits for each change to end. A record that names another EQ kind
    fails the test (no upload).
Test mode starts by loading a flat EQ (identity filters, unity gain, fed by the delayed
input) with bypass on, so an EQ or a FIR left loaded by an earlier run doesn't change the
levels. This is also the commit that a board needs after a reset before it leaves the bypass.

--input 1 / 2 (an external S/PDIF source on the optical board, Pmod JA-1, or on the coax
input, DIP pin 21): selects it, waits for lock, captures --seconds and checks the link,
lock (never muted, no unlocks) and receiver errors; prints rate, channel status, tracker
period and per-channel tone figures (information only). --rates, --ppm, --robust and
--gen do not apply.

--select N: only select input N ('I' N) and leave it selected, with no checks and no lock
needed (for recordings and for the bring-up checklist). With --wave / --level / --route the
generator is set too, with --rates RATE (one rate) and --ppm the internal source; then it
exits, or prints status lines for --monitor seconds first. The generator and the source run
whatever input is selected; they reach the output only with input 3. Selecting input 3
silences the generator, so without --wave there is no sound, and every waveform goes to
silence 2^24 samples after the last generator command: 5.8 minutes at 48 kHz, 2.9 at 96 kHz.
No recording.
Exit status 0 only if every check passes.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import serial
import serial.tools.list_ports
from scipy import signal

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import juli  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import analysis as an  # noqa: E402
from model import testgen_model as tm  # noqa: E402
from model.eq_fir import D_RESET, LATENCY, N_TAPS  # noqa: E402

# The Cmod A7's USB UART: the FTDI serial number of the FT2232H's port B (COM5 on the
# development PC), and where the bitstream comes from.
FTDI_SERIAL = "210328BF9F3DB"
BITSTREAM = "cmoda7/build/cmoda7_top.bit (cmoda7/build.sh, cmoda7/program.sh)"
FS_OUT = 48000.0
RATE_CODE = {"off": 0, "32k": 1, "44.1k": 2, "48k": 3, "88.2k": 4, "96k": 5}
KEEP_S = 60.0           # longest time without a generator command in a capture
CMD_SETTLE = 0.3        # s between the last command and the start of a capture
MAX_ZERO_RUN = 2        # longest run of A = B = 0 allowed in a tone (a mute is >= 16)
FADE_RESID_DBFS = -90.0 # a sample of a mute's fade against the straight line, at most
RX_BUFFER = 1 << 18     # Windows' buffer for the port: 24 s of records


def find_port() -> str:
    for p in serial.tools.list_ports.comports():
        if p.serial_number and p.serial_number.upper() == FTDI_SERIAL:
            return p.device
    raise SystemExit(f"Cmod A7 USB UART (FTDI serial {FTDI_SERIAL}) not found: is the board "
                     f"connected? --port overrides")


class Link:
    def __init__(self, port: str, baud: int, verbose: bool):
        self.start(verbose)
        self.open(port, baud)

    def open(self, port: str, baud: int) -> None:
        self.ser = serial.Serial(port, baud, timeout=0.02)
        try:
            self.ser.set_buffer_size(rx_size=RX_BUFFER, tx_size=4096)
        except (AttributeError, serial.SerialException):
            pass
        self.ser.reset_input_buffer()

    def start(self, verbose: bool) -> None:
        self.parser = pr.Parser()
        self.status: pr.Status | None = None
        self.n_status = 0
        self.recent: list[pr.Status] = []     # the last records, oldest first
        self.verbose = verbose
        self.status_sink = None      # callable(Status) while capturing
        self._last_print = 0.0

    def send(self, cmd: str, value: int = 0) -> None:
        self.send_raw(pr.command(cmd, value))

    def send_raw(self, frames: bytes) -> None:
        self.ser.write(frames)
        self.ser.flush()

    def pump(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            n = self.ser.in_waiting
            data = self.ser.read(min(n, 1 << 16) if n else 1)
            if not data:
                continue
            self.take(data)

    def take(self, data: bytes) -> None:
        for st in self.parser.feed(data):
            self.status = st
            self.n_status += 1
            self.recent.append(st)
            del self.recent[:-256]
            if self.status_sink is not None:
                self.status_sink(st)
            now = time.monotonic()
            if self.verbose and now - self._last_print >= 0.5:
                print("  " + st.line())
                self._last_print = now

    def loss(self, n: int, timeout: float = 1.5) -> pr.LockLoss | None:
        """The FPGA's lock loss number n: from the last records, or one of the next."""
        def has(s):
            return s.sensors is not None and s.sensors.loss is not None and s.sensors.loss.id == n
        st = next((s for s in reversed(self.recent) if has(s)), None) or self.wait_status(has, timeout)
        return st.sensors.loss if st else None

    def losses(self) -> list[pr.LockLoss]:
        """All the lock losses the FPGA still holds, newest first (0.7 s of records)."""
        log = pr.LossLog()

        def complete(s):
            log.add(s.sensors)
            return log.complete(s.sensors)
        self.wait_status(complete, 1.5)
        return log.newest_first()

    def lost(self, stats: list) -> int:
        """Records lost on the way among these consecutive ones: gaps in their numbers."""
        seqs = [s.seq for s in stats]
        return sum((b - a - 1) % 256 for a, b in zip(seqs, seqs[1:]))

    def wait_status(self, pred, timeout: float) -> pr.Status | None:
        """The first record arriving from now on for which pred is true."""
        end = time.monotonic() + timeout
        seen = self.n_status
        while time.monotonic() < end:
            self.pump(0.02)
            new = self.n_status - seen
            for st in self.recent[-new:] if new else []:
                if pred(st):
                    return st
            seen = self.n_status
        return None

    def request(self, timeout: float = 1.0) -> pr.Status | None:
        """A status record taken now: 'T', then the record flagged as its answer."""
        self.send("T")
        return self.wait_status(lambda s: s.requested, timeout)


def mute_as(link: "Link", first: pr.Status) -> None:
    """The mute as it was in the record `first`. A mute of the FPGA's reset can't be set by command:
    then another reset, after which a XIAO that is there later still restores its settings."""
    if first.mute_reset:
        link.send("B", 100)
    else:
        link.send("M", pr.mute_data(first.mute))


class NoRestoring:
    """While this is open the XIAO does not restore its settings after a reset of the FPGA (it does
    so at the end, if there was one). It asks for a few minutes at a time, so that the pause runs out
    by itself if this program dies. Without a XIAO it does nothing."""

    SECONDS, EVERY = 180, 60

    def __init__(self, host: str, say=print):
        self.host, self.say, self.done = host, say, threading.Event()

    def ask(self, seconds: int) -> str:
        rq = urllib.request.Request(f"http://{self.host}/api/settings/pause", method="PUT",
                                    data=json.dumps({"seconds": seconds}).encode(),
                                    headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(rq, timeout=8.0):
                return ""
        except (OSError, http.client.HTTPException) as e:
            return f"{type(e).__name__}: {e}"

    def __enter__(self) -> "NoRestoring":
        why = self.ask(self.SECONDS)
        if why:
            self.say(f"the XIAO will restore its settings after a reset, if it is there ({why})")
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        return self

    def run(self) -> None:
        while not self.done.wait(self.EVERY):
            self.ask(self.SECONDS)

    def __exit__(self, *_) -> None:
        self.done.set()
        self.thread.join(10.0)
        for _ in range(3):
            why = self.ask(0)
            if not why:
                return
            time.sleep(1.0)
        self.say(f"the XIAO restores nothing for up to {self.SECONDS} s more ({why})")


class WifiLink(Link):
    """The same through the XIAO's debug API, for a board without USB."""

    def __init__(self, host: str, verbose: bool):
        self.start(verbose)
        self.host = host
        self.http = http.client.HTTPConnection(host, timeout=8.0)
        self.packet = b""                   # the last one taken
        self.uart = self.uart_errors()

    def api(self, method: str, path: str, body=None) -> tuple[int, dict]:
        data = None if body is None else json.dumps(body)
        if method != "GET":
            self.http.close()       # a command must not meet a connection dropped while idle
        for last in (False, True):
            try:
                self.http.request(method, path, data,
                                  {"Content-Type": "application/json"} if data else {})
                rs = self.http.getresponse()
                return rs.status, json.loads(rs.read())
            except (OSError, http.client.HTTPException):
                self.http.close()           # once more on a new connection, but
                if last or method != "GET":  # a command must not go twice
                    raise
        raise AssertionError

    def uart_errors(self) -> tuple[int, int]:
        k = self.api("GET", "/api/status")[1]["link"]
        return k["records_lost"], k["crc_errors"] + k["wrong_format"]

    CHUNK = 1000                            # commands per request; the XIAO takes 1,100

    def send_raw(self, frames: bytes) -> None:
        for i in range(0, len(frames), 7 * self.CHUNK):
            self._post(frames[i:i + 7 * self.CHUNK])

    def _post(self, frames: bytes) -> None:
        cmds = [[chr(f[1]), int.from_bytes(f[2:6], "little")]
                for f in (frames[i:i + 7] for i in range(0, len(frames), 7))]
        end = time.monotonic() + 2.0
        while True:
            code, answer = self.api("POST", "/api/debug/commands", {"commands": cmds})
            if code != 503 or time.monotonic() > end:   # 503: the FPGA's lock is not steady yet,
                break                                   # nothing was sent
            time.sleep(0.05)
        if code != 200 and cmds[0][0] != "B":   # after 'B' no record comes for a while
            raise RuntimeError(f"the XIAO answered {code} to {cmds[0]}: {answer}")

    def poll(self) -> bool:
        """Fetch the XIAO's latest record; False if it is not a new one."""
        packet = bytes.fromhex(self.api("GET", "/api/debug/record")[1]["packet"] or "")
        if packet == self.packet:
            return False
        self.packet = packet
        self.take(packet)
        return True

    def pump(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            if not self.poll():
                time.sleep(max(0.0, min(0.01, end - time.monotonic())))
            if time.monotonic() >= end:
                return

    def request(self, timeout: float = 1.0) -> pr.Status | None:
        # The answer to these commands comes after a record that is newer than them. The one
        # fetched next is that or a later one.
        self.send("T")
        end = time.monotonic() + timeout
        while not self.poll():
            if time.monotonic() >= end:
                return None
        return self.status

    def losses(self) -> list[pr.LockLoss]:
        # The records seen here are too few to put the list together: the XIAO has it.
        return [pr.LockLoss(x["id"], x["uptime_s"], x["tick"], x["outage_cycles"],
                            x["watchdog_resets"], x["lock_test"])
                for x in self.api("GET", "/api/events")[1]["losses"]]

    def loss(self, n: int, timeout: float = 1.5) -> pr.LockLoss | None:
        end = time.monotonic() + timeout
        while True:
            x = next((x for x in self.losses() if x.id == n), None)
            if x or time.monotonic() >= end:
                return x
            time.sleep(0.1)

    def lost(self, stats: list) -> int:
        before, self.uart = self.uart, self.uart_errors()
        return sum(b - a for a, b in zip(before, self.uart))


def ui_increment(fs: int, ppm: float, clk_hz: int) -> int:
    return int(round(128 * fs * (1 + ppm * 1e-6) / clk_hz * 2 ** 32))


@dataclass
class Capture:
    a: np.ndarray                # recorded output, channel A (empty with --no-audio)
    b: np.ndarray
    seconds: float
    st: pr.Status                # requested right after the capture
    crc: int                     # CRC errors during the capture
    lost: int                    # records lost on the way meanwhile
    stats: list = field(default_factory=list)   # every record from the capture's start to st

    def muted_records(self) -> int:
        """Status records during the capture that show a mute or an unlock."""
        return sum(1 for s in self.stats + [self.st]
                   if s.muted or not (s.rx_locked and s.track_locked))


def capture(link: Link, rec: juli.JuliRec | None, seconds: float, clear: bool = True) -> Capture:
    """Clear the counters (unless not clear), record `seconds` of the output; the status
    records arriving meanwhile and one requested right after come with it."""
    if clear:
        link.send("C")
        link.pump(0.1)
    stats: list = []
    whole = seconds
    crc0 = link.parser.crc_errors
    link.status_sink = stats.append
    f0 = rec.frames() if rec else 0
    while seconds > KEEP_S:         # the generator stops if it gets no command for minutes
        link.pump(KEEP_S)
        seconds -= KEEP_S
        if link.status.input_sel == pr.INPUT_GEN:
            link.send("L", link.status.atten)
    link.pump(seconds)
    f1 = rec.frames() if rec else 0
    # keep collecting until the requested record: one that arrives before it is not lost
    st = link.request() or link.status
    link.status_sink = None
    stats = stats[:next((i for i, s in enumerate(stats) if s is st), None)]
    if rec:
        a, b = rec.get(f0, f1)
    else:
        a = b = np.zeros(0, dtype=np.int32)
    return Capture(a, b, whole, st, link.parser.crc_errors - crc0, link.lost(stats + [st]), stats)


def link_ok(check, cap: Capture, rec: juli.JuliRec | None) -> None:
    n_rec = len(cap.a)
    rec_ok = rec is None or (n_rec >= 0.95 * cap.seconds * FS_OUT and not rec.problems())
    check(cap.crc == 0 and cap.lost == 0 and rec_ok,
          f"link: {len(cap.stats)} status records, CRC errors {cap.crc}, records lost {cap.lost}"
          + ("" if rec is None else
             f"; Juli@ {n_rec} samples in {cap.seconds:g} s"
             + (f", arecord: {'; '.join(rec.problems())}" if rec.problems() else "")))


def lock_ok(check, cap: Capture, code: int | None, n_in: int, tone: bool) -> None:
    """Locked (at `code`, if given) on input n_in, never muted or unlocked: no status
    record during the capture showed it and (for a tone) the recording has no run of
    zeros."""
    st = cap.st
    zr = juli.max_zero_run(cap.a, cap.b) if tone and len(cap.a) else 0
    check(st.input_sel == n_in and st.rx_locked and st.track_locked and not st.muted
          and (code is None or st.rx_rate == code) and cap.muted_records() == 0
          and zr <= MAX_ZERO_RUN and st.rx_unlocks == 0 and st.track_unlocks == 0
          and not st.late,
          f"lock: input {st.input_sel}, rx {pr.RATE_NAME.get(st.rx_rate, '?')}"
          + (f" (source {pr.RATE_NAME[code]})" if code is not None else "")
          + f", records muted/unlocked {cap.muted_records()} of {len(cap.stats) + 1}"
          + (f", longest zero run {zr} samples" if tone and len(cap.a) else "")
          + f", unlocks rx {st.rx_unlocks} tracker {st.track_unlocks}"
          + (", a LATE sample of the resampler" if st.late else ""))


def peaks_ok(check, cap: Capture, what: str, tol: float, gains=(0.0, 0.0)) -> None:
    """The peaks in every record of the capture, on the dual sine: -1 dBFS before the EQ, and
    changed by `gains` (dB, channels A and B) after it. A record covers at least 111 samples
    (about the time it takes to send the one before), whose peak is within 0.05 dB of the tone's."""
    ref = pr.dbfs(pr.SINE_AMP)
    off = [max(abs(pr.dbfs(getattr(s, name)[c]) - ref - g[c])
               for s in cap.stats + [cap.st] for c in (0, 1))
           for name, g in (("in_peak", (0.0, 0.0)), ("out_peak", gains))]
    st = cap.st
    check(max(off) <= tol and st.out_sat == st.node_sat == 0,
          f"{what}: peaks in {len(cap.stats) + 1} records within {off[0]:.3f} dB before the EQ, "
          f"{off[1]:.3f} dB after it (expected {ref + gains[0]:.2f} / {ref + gains[1]:.2f} dBFS); "
          f"saturated samples: output {st.out_sat}, nodes {st.node_sat}")


def run_rate(link: Link, rec: juli.JuliRec | None, name: str, args) -> bool:
    code = RATE_CODE.get(name, -1)          # -1 = keep the current source
    print(f"== source {name}" + (f", {args.ppm:+g} ppm" if args.ppm is not None and code > 0 else ""))
    if name != "keep":
        link.send("R", code)
        if code > 0 and args.ppm is not None:
            st0 = link.wait_status(lambda s: s.src_rate == code, 2.0)
            if st0 is None:
                print("  FAIL: no status after the rate command")
                return False
            link.send("U", ui_increment(pr.RATE_HZ[code], args.ppm, st0.clk_hz))
            time.sleep(0.05)
    if code == 0:
        st = link.wait_status(lambda s: s.input_sel == pr.INPUT_GEN and s.src_rate == 0
                              and not s.rx_locked and s.muted, args.lock_timeout)
        ok = st is not None
        if ok and rec:
            link.pump(CMD_SETTLE)
            f0 = rec.frames()
            link.pump(0.3)
            a, b = rec.get(f0, rec.frames())
            ok = len(a) > 0 and not np.any(a) and not np.any(b)
            print(f"  source off: {len(a)} recorded samples, {np.count_nonzero(a) + np.count_nonzero(b)}"
                  " non-zero (expected 0)")
        print(f"  source off: receiver {'unlocked and output muted' if ok else 'did NOT unlock/mute'}")
        if st:
            print("  " + st.line())
        return ok

    t0 = time.monotonic()
    st = link.wait_status(lambda s: s.input_sel == pr.INPUT_GEN
                          and (name == "keep" or s.src_rate == code) and s.rx_locked
                          and s.track_locked and not s.muted and s.rx_rate == s.src_rate,
                          args.lock_timeout)
    if st is None:
        print(f"  FAIL: no lock within {args.lock_timeout} s")
        if link.status:
            print("  " + link.status.line())
        return False
    code = st.src_rate
    print(f"  locked after <= {time.monotonic() - t0:.2f} s; settling {args.settle} s")
    link.pump(args.settle)

    cap = capture(link, rec, args.seconds)
    st = cap.st

    ok = True

    def check(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {what}")
        ok &= bool(cond)

    fs = pr.RATE_HZ[code]
    print("  " + st.line())
    link_ok(check, cap, rec)
    lock_ok(check, cap, code, pr.INPUT_GEN, tone=True)
    check(st.parity_err == 0 and st.frame_err == 0,
          f"receiver errors: parity {st.parity_err}, coding {st.frame_err}")
    check(st.cs_fs_code == pr.CS_FS[fs], f"channel status {st.cs:010x}: fs code "
          f"{st.cs_fs_code:04b} (expected {pr.CS_FS[fs]:04b})")
    per = st.period / 65536.0
    exp = st.expected_period()
    pppm = (per / exp - 1) * 1e6
    src_ppm = (st.ui_inc / (128 * fs / st.clk_hz * 2 ** 32) - 1) * 1e6
    check(abs(pppm) <= args.period_tol,
          f"tracker period {per:.4f} clocks, NCO {exp:.4f} ({pppm:+.3f} ppm; source offset "
          f"{src_ppm:+.1f} ppm)")
    check(st.tap == pr.TAP_DRY and st.src == pr.SRC_DLY and st.d_a == st.d_b == D_RESET
          and st.fir_taps == N_TAPS and st.latency == LATENCY,
          f"path: tap {pr.TAP_NAME.get(st.tap, '?')}, source {pr.SRC_NAME.get(st.src, '?')}, D "
          f"{st.d_a} / {st.d_b}, {st.fir_taps} taps, {st.latency} output periods of processing")
    peaks_ok(check, cap, "dual sine", args.level_tol)

    if rec is None:
        print("  (--no-audio: no tone, robustness audio or generator checks)")
    else:
        n = min(len(cap.a), args.max_samples)
        check(n >= 4096, f"recording: {len(cap.a)} samples ({len(cap.a) / FS_OUT:.2f} s)")
        if n < 4096:
            return False
        a, b = cap.a[:n].astype(float), cap.b[:n].astype(float)
        for ch, x, k in (("A", a, st.k_a), ("B", b, st.k_b)):
            cyc = st.tone_cycles_per_output(k)
            f_exp = FS_OUT * cyc
            r = an.analyze_tone(x, FS_OUT)
            thdn = an.thdn_fit_db(x, FS_OUT, f0=f_exp)
            f, amp, _, dc, _ = an.sine_fit(x, FS_OUT, f0=f_exp)
            ferr = (f / f_exp - 1) * 1e6
            lvl = 20 * np.log10(amp / pr.SINE_AMP)
            hz = cyc * st.clk_hz / st.out_div
            check(thdn <= args.thdn_limit,
                  f"{ch}: THD+N {thdn:.1f} dB (windowed {r.thdn_db:.1f} dB, SNR {r.snr_db:.1f} dB, "
                  f"THD {r.thd_db:.1f} dB) over {n} samples")
            check(abs(ferr) <= args.freq_tol,
                  f"{ch}: tone {f:.5f} Hz in 48k units (expected {f_exp:.5f}, {ferr:+.3f} ppm; "
                  f"{hz:.3f} Hz real at the nominal clock), k = {k}")
            check(abs(lvl) <= args.level_tol, f"{ch}: level {lvl:+.4f} dB re -1 dBFS, dc {dc:.1f} LSB")
        if args.save:
            out = Path(args.save)
            out.mkdir(parents=True, exist_ok=True)
            np.savez(out / f"capture_{name}.npz", a=a, b=b, fs=FS_OUT, ui_inc=st.ui_inc,
                     k_a=st.k_a, k_b=st.k_b, clk_hz=st.clk_hz)
    if args.robust:
        ok &= robustness(link, rec, args, check)
    if args.mute:
        ok &= mute_checks(link, rec, check)
    if args.eq:
        ok &= eq_checks(link, rec, args, check)
    if args.gen and rec is not None:
        ok &= gen_checks(link, rec, args, check)
    return ok


def robustness(link: Link, rec: juli.JuliRec | None, args, check) -> bool:
    """Glitches on the source line are concealed; a non-audio source mutes the output."""
    ok0 = True

    def chk(cond: bool, what: str) -> None:
        nonlocal ok0
        check(cond, what)
        ok0 &= bool(cond)

    # 1) single glitches (one coding violation each), ~40 ms apart, inside one capture
    link.send("C")
    link.pump(0.1)
    stats: list = []
    link.status_sink = stats.append
    f0 = rec.frames() if rec else 0
    for _ in range(args.glitches):
        link.send("G")
        link.pump(0.04)
    link.pump(CMD_SETTLE)
    f1 = rec.frames() if rec else 0
    link.status_sink = None
    st = link.request() or link.status
    n_mut = sum(1 for s in stats + [st] if s.muted or not (s.rx_locked and s.track_locked))
    zr = juli.max_zero_run(*rec.get(f0, f1)) if rec else 0
    chk(st.rx_locked and st.track_locked and n_mut == 0 and zr <= MAX_ZERO_RUN
        and st.rx_unlocks == 0 and st.track_unlocks == 0
        and args.glitches <= st.frame_err <= 3 * args.glitches,
        f"{args.glitches} glitches: coding errors {st.frame_err}, parity errors {st.parity_err}, "
        f"unlocks rx {st.rx_unlocks} tracker {st.track_unlocks}, records muted {n_mut} of "
        f"{len(stats) + 1}" + (f", longest zero run {zr} samples" if rec else ""))

    # 2) non-audio channel status: muted within a few blocks, tracker stays locked
    t0 = time.monotonic()
    link.send("N", 1)
    st = link.wait_status(lambda s: s.muted and (s.cs >> 1) & 1, 2.0)
    chk(st is not None and st.rx_locked and st.track_locked,
        "non-audio source (CS bit 1): output " +
        (f"muted after <= {time.monotonic() - t0:.2f} s, rx and tracker still locked"
         if st else "NOT muted"))
    link.pump(CMD_SETTLE)
    f0 = rec.frames() if rec else 0
    link.pump(0.3)
    st = link.request() or link.status
    if rec:
        a, b = rec.get(f0, rec.frames())
        nz = int(np.count_nonzero(a) + np.count_nonzero(b))
        chk(st is not None and st.muted and len(a) > 0.25 * FS_OUT and nz == 0,
            f"non-audio source: still muted 0.3 s later, {len(a)} recorded samples, {nz} non-zero")
    else:
        chk(st is not None and st.muted, "non-audio source: still muted 0.3 s later")
    t0 = time.monotonic()
    link.send("N", 0)
    st = link.wait_status(lambda s: not s.muted and not (s.cs >> 1) & 1, 2.0)
    chk(st is not None, "PCM again: output " +
        (f"unmuted after <= {time.monotonic() - t0:.2f} s" if st else "NOT unmuted"))
    link.pump(CMD_SETTLE)
    return ok0


def mute_checks(link: Link, rec: juli.JuliRec | None, check) -> bool:
    """'M' mutes and lets the output sound again, on the dual sine: the status bits; with the
    audio, both fades (each sample against the tone times a straight line) and exact zeros in
    between."""
    ok0 = True

    def chk(cond: bool, what: str) -> None:
        nonlocal ok0
        check(cond, what)
        ok0 &= bool(cond)

    link.pump(CMD_SETTLE)
    f0 = rec.frames() if rec else 0
    link.pump(CMD_SETTLE)
    code, st = pr.MUTE_FADE, None
    try:
        for on in (True, False):
            link.send("M", pr.mute_data(on, code))
            st = link.request()
            chk(st is not None and st.mute == on and not st.muted and st.rx_locked and st.track_locked,
                f"mute {'on' if on else 'off'}: in the status at once, receiver and tracker locked")
            link.pump(CMD_SETTLE + 0.1)
            st = link.request()
            chk(st is not None and st.mute == on and not st.mute_fade, "  the fade is over")
    finally:
        link.send("M", pr.mute_data(False, code))
    if rec is None or st is None:
        return ok0
    lim = 2 ** 23 * 10 ** (FADE_RESID_DBFS / 20)
    for ch, x, k in zip("AB", rec.get(f0, rec.frames()), (st.k_a, st.k_b)):
        cyc = st.tone_cycles_per_output(k)
        try:
            down, up = an.fade_check(x, cyc, 1 << code), an.fade_check(x[::-1], cyc, 1 << code)
        except ValueError as e:
            chk(False, f"mute: {ch}: {e}")
            continue
        chk(max(down.resid, up.resid) <= lim and abs(down.zeros - up.zeros) <= 2
            and down.zeros >= CMD_SETTLE * FS_OUT,
            f"mute: {ch}: straight fades over {1 << code} samples, off by at most {down.resid:.0f} "
            f"and {up.resid:.0f} LSB (limit {lim:.0f}), {down.zeros} exact zeros between")
    return ok0


class EqBoard:
    """The board's EQ, from a status record (eq_kind, eq_stage_log2): its model module,
    size and upload length. The test commits with a short crossfade (CHANGE_FADE) and
    waits for the change to end. ValueError for an EQ kind other than the Cmod A7's
    (eq_bank_words() 0: no upload)."""

    CHANGE_FADE = 6                 # crossfade over 2^6 samples (1.3 ms)

    def __init__(self, st: pr.Status):
        self.kind = st.eq_kind
        self.sl = st.eq_stage_log2
        self.nw = pr.eq_bank_words(st.eq_kind, st.eq_stage_log2)
        if self.nw == 0:
            raise ValueError(f"the status record names EQ kind {st.eq_kind}, not the Cmod "
                             f"A7's ({pr.EQ_KIND_A7}): no upload (an old bitstream? load "
                             f"{BITSTREAM})")
        self.m = pr.eq_model(st.eq_kind)

    def flat(self):
        return self.m.ChannelEq(), self.m.ChannelEq()   # identity filters, unity gain

    def start_data(self, clear: bool) -> int:
        return self.m.start_data(clear=clear, fade=self.CHANGE_FADE)


def eq_wait(link: Link, timeout: float = 1.0) -> pr.Status | None:
    """A status record requested once no EQ change (crossfade) runs any more."""
    t0 = time.monotonic()
    st = link.request()
    while st is not None and st.eq_change and time.monotonic() - t0 < timeout:
        link.pump(0.005)
        st = link.request()
    return st


def eq_upload(link: Link, eq: EqBoard, a, b, clear: bool) -> tuple[int, pr.Status | None]:
    """Load (a, b) into the bank not in use and commit it ('A', the 'D's, 'X'): 72 ms for
    1024 words at 1 Mbaud. With clear the EQ is fed by the delayed input; without, by what
    feeds it now (a handoff allows nothing else). Returns the upload's CRC and a status
    record requested after the change is over."""
    img = eq.m.bank_image(a, b, eq.sl, (pr.SRC_DLY, D_RESET, D_RESET) if clear else (0, 0, 0))
    link.send_raw(pr.eq_upload(img, eq.start_data(clear), eq.nw))
    link.pump(eq.nw * 7 * 10 / pr.BAUD + 0.01)
    return eq.m.bank_crc(img), eq_wait(link)


def eq_bypass(link: Link, on: bool) -> pr.Status | None:
    """'Y' (at once: crossfade code 0); a status record requested after the change is over.
    Off only after a commit: until then the board refuses it."""
    link.send("Y", pr.TAP_DRY if on else pr.TAP_CHAIN)
    link.pump(0.005)
    return eq_wait(link)


def eq_reset(link: Link, eq: EqBoard) -> bool:
    """A flat EQ (identity, unity gain) on the delayed input live, with clear, and bypass on.
    Works in any state of the board, also after a reset."""
    crc, _ = eq_upload(link, eq, *eq.flat(), clear=True)
    eq_bypass(link, True)
    link.pump(0.02)
    st = link.request()
    ok = (st is not None and st.eq_crc == crc and st.eq_bypass and not st.eq_open
          and not st.eq_change and st.src == pr.SRC_DLY and st.d_a == st.d_b == D_RESET)
    print(f"  EQ flat, bypass on: {'ok' if ok else 'FAIL'}" + (f" ({st.line()})" if st else ""))
    return ok


def _eq_db(eq: EqBoard, ch, f: float, bypass: bool = False) -> float:
    """The EQ's gain at f, dB: the quantized stages times the gain word; with bypass the dry
    gain word alone."""
    g = (ch.dry if bypass and ch.dry is not None else ch.gain) / eq.m.UNITY_GAIN
    for w in [] if bypass else ch.stages:
        bq = eq.m.words_biquad(w)
        g *= abs(signal.freqz(bq.b, bq.a, worN=[f], fs=FS_OUT)[1][0])
    return 20 * np.log10(g)


def eq_checks(link: Link, rec: juli.JuliRec | None, args, check) -> bool:
    """The EQ commands, on the dual sine: status after each upload, and each tone's level
    against the model's response: the records' peaks, and the audio (see the module doc)."""
    ok0 = True

    def chk(cond: bool, what: str) -> None:
        nonlocal ok0
        check(cond, what)
        ok0 &= bool(cond)

    st0 = eq_wait(link) or link.status
    try:
        eq = EqBoard(st0)
    except ValueError as e:
        chk(False, f"EQ: {e}")
        return ok0
    m = eq.m
    print(f"  EQ: the Cmod A7's, {1 << eq.sl} biquads per channel, {eq.nw} words per upload")
    f_a, f_b = (FS_OUT * st0.tone_cycles_per_output(k) for k in (st0.k_a, st0.k_b))
    eq_a = m.ChannelEq([m.stage_words(m.peak(f_a, 2.0, -6.0))], m.gain_word_db(-2.0),
                       m.gain_word_db(-5.0))
    eq_b = m.ChannelEq([m.stage_words(m.low_shelf(300.0, 0.7, 4.0)),
                        m.stage_words(m.peak(f_b, 1.0, 3.0))], m.gain_word_db(-4.0),
                       m.gain_word_db(-3.0))

    def levels(what: str, a, b, bypass: bool) -> None:
        """Capture 1 s and check both tones against the EQ (a, b)."""
        exp_a, exp_b = _eq_db(eq, a, f_a, bypass), _eq_db(eq, b, f_b, bypass)
        link.pump(CMD_SETTLE)
        cap = capture(link, rec, 1.0)
        link_ok(chk, cap, rec)
        st = cap.st
        zr = juli.max_zero_run(cap.a, cap.b)
        chk(st.rx_locked and st.track_locked and not st.muted and cap.muted_records() == 0
            and zr <= MAX_ZERO_RUN, f"{what}: locked, never muted"
            + (f", longest zero run {zr}" if rec else ""))
        peaks_ok(chk, cap, what, args.level_tol, (exp_a, exp_b))
        if rec is None:
            return
        for ch, x, f_exp, exp in (("A", cap.a, f_a, exp_a), ("B", cap.b, f_b, exp_b)):
            x = x.astype(float)
            if len(x) < 4096:
                chk(False, f"{what}: {ch}: only {len(x)} recorded samples")
                continue
            f, amp, _, _, _ = an.sine_fit(x, FS_OUT, f0=f_exp)
            lvl = 20 * np.log10(amp / pr.SINE_AMP)
            thdn = an.thdn_fit_db(x, FS_OUT, f0=f_exp)
            chk(abs(lvl - exp) <= args.level_tol and abs(f / f_exp - 1) * 1e6 <= args.freq_tol
                and thdn <= args.thdn_limit,
                f"{what}: {ch} {f_exp:.2f} Hz: level {lvl:+.4f} dB re -1 dBFS (expected "
                f"{exp:+.4f}), THD+N {thdn:.1f} dB")

    # 1) an incomplete upload: rejected, nothing changes
    link.send_raw(pr.command("A", 1) + b"".join(pr.command("D", i) for i in range(3))
                  + pr.command("X", pr.eq_crc([0, 1, 2])))
    link.pump(0.02)
    st = link.request()
    chk(st is not None and st.cmd_bad - st0.cmd_bad == 1 and st.eq_crc == st0.eq_crc
        and st.eq_bank == st0.eq_bank and st.eq_commits == st0.eq_commits and not st.eq_open,
        "EQ: an incomplete upload (3 words) rejected, nothing changed"
        + (f" (rejected commands +{st.cmd_bad - st0.cmd_bad})" if st else ""))

    # 2) the EQ, live with clear, bypass off
    eq_bypass(link, False)
    crc, st = eq_upload(link, eq, eq_a, eq_b, clear=True)
    chk(st is not None and st.eq_crc == crc and st.eq_bank != st0.eq_bank
        and st.eq_commits == st0.eq_commits + 1 and not st.eq_bypass
        and not st.eq_open and st.cmd_bad - st0.cmd_bad == 1,
        f"EQ: upload committed: CRC {crc:08x}, bank {st0.eq_bank} -> "
        f"{st.eq_bank if st else '?'}, bypass off" if st else "EQ: no status after the upload")
    levels("EQ on", eq_a, eq_b, False)
    # 3) bypass: the dry gain words only
    eq_bypass(link, True)
    levels("EQ bypass", eq_a, eq_b, True)
    # 4) a small edit (A's peak 1 dB less deep) without clear (handoff)
    eq_bypass(link, False)
    edit_a = m.ChannelEq([m.stage_words(m.peak(f_a, 2.0, -5.0))], eq_a.gain)
    crc, st = eq_upload(link, eq, edit_a, eq_b, clear=False)
    chk(st is not None and st.eq_crc == crc and not st.eq_bypass and not st.eq_change,
        "EQ: small edit committed without clear")
    levels("EQ edited", edit_a, eq_b, False)
    # 5) flat again, bypass on
    chk(eq_reset(link, eq), "EQ: flat again, bypass on")
    return ok0


def exact_match(a: np.ndarray, b: np.ndarray, want: np.ndarray) -> tuple[int, int, int]:
    """The recording (a, b) against the samples `want` (n x 2), which follow exact zeros in
    it: (samples compared, how many of them differ, index of the first in the recording).
    (0, 0, -1) if the recording holds nothing but zeros."""
    nz = np.nonzero((a != 0) | (b != 0))[0]
    nw = np.nonzero(want.any(axis=1))[0]
    if not len(nz) or not len(nw) or nz[0] < nw[0]:
        return 0, 0, -1
    i = int(nz[0] - nw[0])
    n = min(len(a) - i, len(want))
    bad = (a[i:i + n] != want[:n, 0]) | (b[i:i + n] != want[:n, 1])
    return n, int(np.count_nonzero(bad)), i


def _exact_eq(m, sl: int):
    """An EQ that uses every biquad of both channels, all of them different."""
    n = 1 << sl
    f = 30.0 * (16000 / 30.0) ** (np.arange(n) / (n - 1))
    ea = m.ChannelEq([m.stage_words(m.peak(float(x), 1.0 + 0.2 * i, 5.0 if i % 2 else -6.0))
                      for i, x in enumerate(f)], m.gain_word_db(-9.0))
    eb = m.ChannelEq([m.stage_words(m.low_shelf(120.0, 0.7, 4.0)),
                      m.stage_words(m.high_pass(18.0, 0.7))]
                     + [m.stage_words(m.peak(float(x), 4.0, -7.0 if i % 3 else 6.0))
                        for i, x in enumerate(f[2:])], m.gain_word_db(-7.5))
    return ea, eb


def short_sequence() -> tuple[tuple, float]:
    """Settings for a measurement sequence of 4 sweeps of 0.5 s (15 Hz to 22 kHz) and 5 gaps of
    0.1 s, and a time in seconds that holds it."""
    lo, hi = pr.sweep_q11(15.0, FS_OUT), pr.sweep_q11(22000.0, FS_OUT)
    return (("L", 6), ("P", pr.gap_units(0.1, FS_OUT)), ("O", pr.SEQ_DEFAULT),
            ("E", pr.edges(lo, hi)), ("S", pr.sweep_step(lo, hi, 0.5, FS_OUT))), 2.6


def exact_checks(link: Link, rec: juli.JuliRec, args) -> bool:
    """With the resampler bypassed ('I' 0x13) every recorded sample must equal the models:
    the generator's (model/testgen_model.py) with the EQ bypassed, and the same through an EQ
    that uses all its biquads (model/eq_iir.py). Each run starts from silence and, for the
    EQ, with cleared filters, so the models start in the hardware's state."""
    print("== resampler bypass: the recording against the models, bit for bit")
    ok = True

    def check(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {what}")
        ok &= bool(cond)

    st0 = eq_wait(link) or link.status
    eq = EqBoard(st0)
    ok &= eq_reset(link, eq)
    for c, v in (("W", pr.WAVE_DUAL), ("L", 0), ("K", 3), ("I", pr.INPUT_GEN_BYPASS)):
        link.send(c, v)
    st = link.wait_status(lambda s: s.asrc_byp and s.rx_locked and s.track_locked
                          and not s.muted, args.lock_timeout)
    check(st is not None, "input 3 with the resampler bypassed: locked and unmuted")
    if st is None:
        print("  " + link.status.line())
        link.send("I", pr.INPUT_GEN)
        return False
    check(st.rx_rate == 3 and abs(st.period / 65536 - st.out_div) < 1e-3,
          f"the source runs at the output's rate: {pr.RATE_NAME[st.rx_rate]}, "
          f"{st.period / 65536:.4f} clocks per sample (output {st.out_div})")
    check(st.wave == pr.WAVE_SILENCE, "selecting it silenced the generator")
    link.send("C")

    def run(wave: int, what: str, e=None, setup=(), seconds: float = args.exact_seconds) -> None:
        n = int(seconds * FS_OUT)
        g = tm.TestGen(3)
        g.sw_lo, g.sw_hi, g.sw_step = st.sw_lo, st.sw_hi, st.sw_step
        for c, v in (*setup, ("W", wave)):
            assert g.command(c, v), (c, v)
        want = np.array([g.frame()[:2] for _ in range(n)], dtype=np.int64)
        if e is not None:
            want = np.stack([eq.m.run_mono(c.stages, want[:, i], c.gain)
                             for i, c in enumerate(e)], axis=1)
        link.send("W", pr.WAVE_SILENCE)
        if e is not None:                       # its filters start cleared, in the silence:
            link.pump(CMD_SETTLE)               # the path still held 22 ms of the run before
            crc, _ = eq_upload(link, eq, *e, clear=True)
            s = eq_bypass(link, False)
            check(s is not None and s.eq_crc == crc and not s.eq_bypass, f"{what}: EQ uploaded")
        for c, v in setup:
            link.send(c, v)
        link.pump(CMD_SETTLE)
        f0 = rec.frames()
        link.send("W", wave)
        link.pump(seconds + CMD_SETTLE)
        a, b = rec.get(f0, rec.frames())
        k, bad, i = exact_match(a, b, want)
        peak = int(np.abs(want).max())
        check(k == n and bad == 0, f"{what}: {k - bad} of {n} samples equal on both channels"
              + (f", {bad} differ" if bad else "")
              + f" (peak {20 * np.log10(peak / 2 ** 23):.1f} dBFS)")

    for wave in (pr.WAVE_WHITE, pr.WAVE_PINK, pr.WAVE_SWEEP):
        run(wave, f"{pr.WAVE_NAME[wave]}, EQ bypassed")
    run(pr.WAVE_IMPULSES, "impulses every 640 samples", setup=(("P", 10),))
    s0 = link.request() or link.status
    setup, seconds = short_sequence()
    run(pr.WAVE_SEQUENCE, "measurement sequence: A, B, both, A", setup=setup, seconds=seconds)
    s = link.request() or link.status
    check(s.wave == pr.WAVE_SILENCE and not s.seq_run and s.seq_seg == 3
          and (s.seq_count - s0.seq_count) % 256 == 1 and (s.sw_count - s0.sw_count) % 256 == 4,
          "  then silence; one sequence and 4 sweeps counted")
    for c, v in (("L", 0), ("P", pr.GAP_DEFAULT), ("E", pr.edges(st.sw_lo, st.sw_hi)),
                 ("S", st.sw_step)):
        link.send(c, v)
    run(pr.WAVE_WHITE, f"white through the EQ, {1 << eq.sl} biquads per channel",
        _exact_eq(eq.m, eq.sl))
    s = link.request() or link.status
    check(s.asrc_byp and s.parity_err == s.frame_err == s.rx_unlocks == s.track_unlocks == 0
          and not s.late and not rec.problems(), f"no errors: parity {s.parity_err}, coding {s.frame_err}, "
          f"unlocks rx {s.rx_unlocks} tracker {s.track_unlocks}")
    # back to the normal test source
    link.send("I", pr.INPUT_GEN)
    link.send("W", pr.WAVE_DUAL)
    s = link.wait_status(lambda x: not x.asrc_byp and x.rx_locked and x.track_locked
                         and not x.muted, args.lock_timeout)
    check(s is not None, "resampler back: locked and unmuted")
    ok &= eq_reset(link, eq)
    return ok


def _band_db(f: np.ndarray, p: np.ndarray, centres) -> np.ndarray:
    """Mean density (dB) per octave band (centre / sqrt 2 .. centre * sqrt 2)."""
    out = []
    for fc in centres:
        m = (f >= fc / np.sqrt(2)) & (f < fc * np.sqrt(2))
        out.append(10 * np.log10(np.mean(p[m])))
    return np.array(out)


def _zc_freq(x: np.ndarray, fs: float) -> float:
    """Frequency from the interpolated zero crossings of x (half periods between the
    first and the last crossing)."""
    s = np.signbit(x)
    i = np.nonzero(s[1:] != s[:-1])[0]
    if len(i) < 2:
        return float("nan")
    t = i + x[i] / (x[i] - x[i + 1])          # linear interpolation
    return (len(t) - 1) / (2 * (t[-1] - t[0])) * fs


def gen_checks(link: Link, rec: juli.JuliRec, args, check) -> bool:
    """Generator waveforms through the internal source, the receiver and the ASRC, on the
    recording. Limits are our estimates; adjust them with a reason if hardware
    disagrees."""
    ok0 = True

    def chk(cond: bool, what: str) -> None:
        nonlocal ok0
        check(cond, what)
        ok0 &= bool(cond)

    st0 = link.request() or link.status
    f0, s0, e0 = st0.f_inc, st0.sw_step, pr.edges(st0.sw_lo, st0.sw_hi)
    fs = st0.frame_rate()                    # exact source frame rate (nominal clock)
    code = st0.src_rate

    def run(cmds, seconds) -> Capture:
        for c, v in cmds:
            link.send(c, v)
        link.pump(CMD_SETTLE)
        return capture(link, rec, seconds)

    def locked_ok(cap: Capture, what: str, tone: bool = True) -> None:
        link_ok(check, cap, rec)
        st = cap.st
        zr = juli.max_zero_run(cap.a, cap.b) if tone else 0
        chk(st.rx_locked and st.track_locked and not st.muted and cap.muted_records() == 0
            and st.rx_unlocks == 0 and zr <= MAX_ZERO_RUN,
            f"{what}: locked, never muted ({cap.muted_records()} records muted/unlocked, "
            f"{st.rx_unlocks} rx unlocks" + (f", longest zero run {zr}" if tone else "") + ")")

    # 1) sine at a commanded frequency and level
    inc = pr.sine_inc(1000.0, fs)
    cap = run([("W", pr.WAVE_SINE), ("F", inc), ("L", 20)], 1.0)
    locked_ok(cap, "sine")
    a = cap.a.astype(float)
    st = cap.st
    if len(a) >= 4096:
        f_exp = FS_OUT * st.inc_cycles_per_output(inc)
        f, amp, _, _, _ = an.sine_fit(a, FS_OUT, f0=f_exp)
        lvl = 20 * np.log10(amp / pr.SINE_AMP)
        thdn = an.thdn_fit_db(a, FS_OUT, f0=f_exp)
        ferr = (f / f_exp - 1) * 1e6
        chk(abs(lvl + 20) <= 0.1 and abs(ferr) <= 2 and thdn <= -80,
            f"sine F {inc}, L 20: {f:.4f} Hz in 48k units ({ferr:+.3f} ppm), level "
            f"{lvl - 1:+.3f} dB re full scale (expected -21.00), THD+N {thdn:.1f} dB")
        lvl_ref = lvl
    else:
        chk(False, f"sine: only {len(a)} recorded samples")
        lvl_ref = -20.0

    # 2) routing
    for k, zero, live in ((1, "B", "A"), (2, "A", "B")):
        cap = run([("K", k)], 0.3)
        z, x = (cap.b, cap.a) if zero == "B" else (cap.a, cap.b)
        x = x.astype(float)
        lv = 20 * np.log10(an.sine_fit(x, FS_OUT)[1] / pr.SINE_AMP) if len(x) >= 1024 else -999
        chk(len(z) >= 1024 and not np.any(z) and abs(lv - lvl_ref) <= 0.1,
            f"K {k}: every {zero} sample 0 ({len(z)} samples), {live} level {lv:+.3f} dB re "
            f"-1 dBFS")
    link.send("K", 3)

    # 3) silence
    cap = run([("W", pr.WAVE_SILENCE)], 0.3)
    locked_ok(cap, "silence", tone=False)
    nz = int(np.count_nonzero(cap.a) + np.count_nonzero(cap.b))
    chk(len(cap.a) > 0 and nz == 0, f"W 5: all A and B samples 0 ({nz} non-zero of "
        f"{2 * len(cap.a)})")

    # 4) white noise
    link.send("L", 0)
    cap = run([("W", pr.WAVE_WHITE)], 2.0)
    locked_ok(cap, "white")
    a, b = cap.a.astype(float), cap.b.astype(float)
    if len(a) >= 32768:
        rms = [20 * np.log10(np.sqrt(np.mean(x ** 2)) / 2 ** 23) for x in (a, b)]
        corr = float(np.corrcoef(a, b)[0, 1])
        centres = [125, 250, 500, 1000, 2000, 4000, 8000]
        dev = []
        for x in (a, b):
            f, p = signal.welch(x, FS_OUT, nperseg=8192)
            d = _band_db(f, p, centres)
            dev.append(float(np.max(np.abs(d - d.mean()))))
        chk(all(-16 <= r <= -10 for r in rms) and max(dev) <= 1.0 and abs(corr) < 0.05,
            f"white: RMS {rms[0]:.2f} / {rms[1]:.2f} dBFS, octave densities 125 Hz-8 kHz "
            f"within +-{max(dev):.2f} dB, corr(A, B) {corr:+.4f}")
    else:
        chk(False, f"white: only {len(a)} recorded samples")

    # 5) pink noise (rejected if the bitstream was built without it)
    cap = run([("W", pr.WAVE_PINK)], 4.0)
    if cap.st.wave != pr.WAVE_PINK:
        chk(False, "pink: 'W' 4 not accepted (bitstream built with G_PINK = false?)")
    else:
        locked_ok(cap, "pink")
        a, b = cap.a.astype(float), cap.b.astype(float)
        if len(a) >= 65536:
            centres = [63, 125, 250, 500, 1000, 2000, 4000, 8000]
            dev = []
            for x in (a, b):
                f, p = signal.welch(x, FS_OUT, nperseg=16384)
                d = _band_db(f, p * f, centres)      # density * f: flat for -3 dB/octave
                dev.append(float(np.max(np.abs(d - d.mean()))))
            chk(max(dev) <= 1.0, f"pink: octave-band powers 63 Hz-8 kHz within "
                f"+-{max(dev):.2f} dB")
        else:
            chk(False, f"pink: only {len(a)} recorded samples")

    # 6) log sweep, 1 s, 20 Hz -> 20 kHz (15 kHz at 32 kHz)
    f_hi = 15000.0 if code == 1 else 20000.0
    lo, hi = pr.sweep_q11(20.0, fs), pr.sweep_q11(f_hi, fs)
    step = pr.sweep_step(lo, hi, 1.0, fs)
    cap = run([("E", pr.edges(lo, hi)), ("S", step), ("W", pr.WAVE_SWEEP)], 2.6)
    locked_ok(cap, "sweep")
    st = cap.st
    n_frames = -(-((hi - lo) << 24) // step)                 # ceil
    # output samples per sweep: n_frames frames of 2^39 / ui_inc clocks, out_div clocks
    # per output (1888 in clock plan D)
    spacing = n_frames * 2.0 ** 39 / (st.ui_inc * st.out_div)
    x = cap.a.astype(float)
    starts = juli.sweep_starts(x)
    gaps = np.diff(starts)
    chk(len(starts) >= 2 and np.all(np.abs(gaps - spacing) <= 32),
        f"sweep: {len(starts)} sweep starts in the recording, spacing {[int(g) for g in gaps]} samples "
        f"(expected {spacing:.1f} +- 32)")
    # the status records' sweep counter advances once per sweep: between the first and
    # the last record of the capture, (output count difference) / spacing, +-1
    recs = cap.stats + [st]
    if len(recs) >= 2:
        s_a, s_b = recs[0], recs[-1]
        d_count = (s_b.sw_count - s_a.sw_count) & 0xFF
        n_exp = ((s_b.out_count - s_a.out_count) & 0xFFFFFFFF) / spacing
        chk(d_count >= 1 and abs(d_count - n_exp) <= 1,
            f"sweep: status counter advanced {d_count} in {s_b.out_count - s_a.out_count} "
            f"outputs ({n_exp:.2f} sweeps)")
    if len(starts) >= 2:
        i0, i1 = starts[0], starts[1]
        errs = []
        for t in (0.25, 0.5, 0.75):
            c = int(i0 + t * (i1 - i0))
            f_m = _zc_freq(x[c - 480:c + 480], FS_OUT)
            f_e = 20.0 * (f_hi / 20.0) ** t
            errs.append((t, f_m, f_e))
        chk(all(abs(fm / fe - 1) <= 0.05 for _, fm, fe in errs),
            "sweep frequency " + ", ".join(f"{int(t * 100)} %: {fm:.1f} Hz (expected {fe:.1f})"
                                          for t, fm, fe in errs))

    # restore the known state (not 'R': it would also undo a --ppm NCO setting)
    for c, v in (("W", pr.WAVE_DUAL), ("L", 0), ("K", 3), ("F", f0), ("S", s0), ("E", e0)):
        link.send(c, v)
    link.pump(CMD_SETTLE)
    return ok0


def run_external(link: Link, rec: juli.JuliRec | None, n: int, args) -> bool:
    """An external S/PDIF source on input n (1 JA-1, 2 DIP 21): lock, errors, tone
    figures (information)."""
    print(f"== input {n} ({pr.INPUT_NAME[n]})")
    link.send("I", n)
    t0 = time.monotonic()
    st = link.wait_status(lambda s: s.input_sel == n and s.rx_locked and s.track_locked
                          and not s.muted, args.lock_timeout)
    if st is None:
        print(f"  FAIL: no lock within {args.lock_timeout} s")
        if link.status:
            print("  " + link.status.line())
        return False
    print(f"  locked after <= {time.monotonic() - t0:.2f} s; settling {args.settle} s")
    link.pump(args.settle)
    cap = capture(link, rec, args.seconds)
    st = cap.st

    ok = True

    def check(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {what}")
        ok &= bool(cond)

    print("  " + st.line())
    link_ok(check, cap, rec)
    lock_ok(check, cap, None, n, tone=False)       # the source may send silence
    check(st.parity_err == 0 and st.frame_err == 0,
          f"receiver errors: parity {st.parity_err}, coding {st.frame_err}")
    per = st.period / 65536.0
    div = 2 if st.rx_rate >= 4 else 1
    print(f"  info: rate {pr.RATE_NAME.get(st.rx_rate, '?')}, channel status {st.cs:010x} "
          f"(fs code {st.cs_fs_code:04b}), tracker period {per:.4f} clocks = "
          f"{st.clk_hz / per * div:.2f} Hz input rate at the nominal clock")
    a, b = cap.a, cap.b
    if len(a) >= 4096:
        for ch, x in (("A", a), ("B", b)):
            x = x[:args.max_samples].astype(float)
            if not np.any(x):
                print(f"  info: {ch}: digital silence")
                continue
            r = an.analyze_tone(x, FS_OUT)
            lvl = 20 * np.log10(r.amp / 2 ** 23) if r.amp > 0 else float("-inf")
            print(f"  info: {ch}: {r.freq:.3f} Hz, {lvl:+.2f} dBFS peak, THD+N {r.thdn_db:.1f} dB "
                  f"(windowed, {len(x)} samples)")
        print(f"  info: longest run of A = B = 0: {juli.max_zero_run(a, b)} samples")
    elif rec is not None:
        print(f"  info: only {len(a)} recorded samples, no tone analysis")
    if args.save and rec is not None:
        out = Path(args.save)
        out.mkdir(parents=True, exist_ok=True)
        np.savez(out / f"capture_input{n}.npz", a=a, b=b, fs=FS_OUT, clk_hz=st.clk_hz)
    return ok


def set_source(link: Link, name: str, ppm: float | None) -> bool:
    """Internal source rate (and ppm offset): 'R', then 'U' if ppm is given."""
    code = RATE_CODE[name]
    link.send("R", code)
    if code > 0 and ppm is not None:
        st0 = link.wait_status(lambda s: s.src_rate == code, 2.0)
        if st0 is None:
            print("  FAIL: no status after the rate command")
            return False
        link.send("U", ui_increment(pr.RATE_HZ[code], ppm, st0.clk_hz))
    return True


def select_only(link: Link, args) -> int:
    """--select N: select input N (and optionally set the generator / source), no checks."""
    n = args.select
    if args.asrc_bypass and n != 3:
        print("--asrc-bypass works with --select 3 only")
        return 2
    rates = [r.strip() for r in args.rates.split(",") if r.strip() and r.strip() != "keep"]
    if len(rates) > 1 or any(r not in RATE_CODE for r in rates):
        print(f"--select takes at most one known rate with --rates, not {args.rates!r}")
        return 2
    if rates and not set_source(link, rates[0], args.ppm):
        return 1
    link.send("I", pr.INPUT_GEN_BYPASS if args.asrc_bypass else n)      # (3: silences it)
    for c, v in (("L", args.level), ("K", args.route), ("W", args.wave)):
        if v is not None:
            link.send(c, v)
    link.pump(0.05)
    st = link.request()
    if st is None or st.input_sel != n or st.asrc_byp != args.asrc_bypass:
        print(f"FAIL: input {n} not selected (no requested status record with input {n})")
        return 1
    ok = all(v is None or v == got for v, got in ((args.wave, st.wave), (args.level, st.atten),
                                                  (args.route, st.route_a | st.route_b << 1)))
    print(f"input {n} ({pr.INPUT_NAME[n]}) selected; generator {pr.WAVE_NAME.get(st.wave, '?')}, "
          f"L {st.atten} dB, channels {'A' if st.route_a else '-'}{'B' if st.route_b else '-'}"
          + ("" if ok else "  FAIL: a generator setting was rejected"))
    print("  " + st.line())
    if args.monitor is not None:
        link.verbose = True
        link.pump(args.monitor)
    return 0 if ok else 1


# Board sensors (in every status record): limits from AMD DS181 Table 2 (recommended operating
# conditions, speed grade -1) and the board's 3.3 V rail (VCCO of the HR banks, 3.465 V
# at most; the regulator's tolerance is not known, so +/-5 %).
SENS_LIMITS = {"vccint": (0.95, 1.05), "vccaux": (1.71, 1.89), "vccbram": (0.95, 1.05),
               "dip15": (3.135, 3.465), "temperature": (0.0, 85.0)}
SENS_NAMES = {"vccint": "VCCINT", "vccaux": "VCCAUX", "vccbram": "VCCBRAM",
              "dip15": "3.3 V rail (DIP 15)"}
MON_LIMITS = (32.5e6, 97.5e6)           # CFGMCLK: 65 MHz +/-50 % (DS181)


def sensors_check(link: Link, args) -> int:
    """Check the board's sensors in the status record (XADC supplies and temperature, the
    3.3 V rail on DIP pin 15, the board's 12 MHz against the oscillator X501, the watchdog's
    clock, the PLL's losses)."""
    # the clock counts need one gate (0.74 s) after a reset
    st = link.wait_status(lambda s: s.sensors is None
                          or (s.sensors.readings and s.sensors.count_ok), 4.0)
    clk_hz, sn = link.status.clk_hz, (st or link.status).sensors
    if sn is None:
        print("FAIL: the status records carry no board sensors")
        return 1
    print("  " + sn.line(clk_hz))
    print(f"       FPGA build: {sn.build or 'unknown (no identifier in the bitstream)'}")
    print(f"       FPGA uptime: {sn.uptime_s} s since configuration, {sn.since_reset_s} s "
          "since the last reset (lock loss)")
    ok = True

    def chk(name, good, text):
        nonlocal ok
        ok &= bool(good)
        print(f"  {'ok  ' if good else 'FAIL'} {name}: {text}")

    if not sn.xadc_ok:
        chk("XADC", False, "no results read")
    else:
        lo, hi = SENS_LIMITS["temperature"]
        chk("temperature", lo <= sn.temp_c <= hi, f"{sn.temp_c:.1f} C (limits {lo}..{hi} C)")
        for key, name in SENS_NAMES.items():
            v = sn.rail(key)
            lo, hi = SENS_LIMITS[key]
            if v is None:
                chk(name, False, "no reading in this record")
                continue
            chk(name, lo <= v.lo and v.hi <= hi,
                f"{v.avg:.4f} V, lowest {v.lo:.4f}, highest {v.hi:.4f} over {sn.readings} readings "
                f"(limits {lo}..{hi} V)" + (", at the end of the range" if v.full_scale else ""))
        print(f"       DIP 16: {sn.dip16_v:.3f} V (information only)")
    ref, ppm, mon = sn.ref_hz(clk_hz), sn.ref_ppm(clk_hz), sn.mon_hz(clk_hz)
    if not sn.count_ok:
        chk("clocks", False, "not counted within 4 s")
    else:
        if ppm is None:         # the design does not use it: no failure
            print("       12 MHz of the USB chip: not running")
        else:
            chk("12 MHz of the USB chip", abs(ppm) <= args.ref_tol,
                f"{ref / 1e6:.6f} MHz, {ppm:+.1f} ppm, measured against the oscillator X501 "
                f"(limit +/-{args.ref_tol:g} ppm: both crystals' errors add)")
        chk("watchdog clock", MON_LIMITS[0] <= mon <= MON_LIMITS[1],
            f"{mon / 1e6:.2f} MHz (65 MHz +/-50 %)")

    def ms(cycles):
        s = sn.outage_s(cycles, clk_hz)
        return f"{cycles} cycles" if s is None else f"{s * 1e3:.4g} ms"
    # The core runs only while the PLL is locked: a record at all means it is.
    print(f"       PLL: {sn.pll_losses} lock losses, {sn.wd_resets} watchdog resets and "
          f"{sn.lock_tests} lock tests since configuration"
          + (f"; last loss {sn.since_reset_s} s ago, longest {ms(sn.max_out)}"
             if sn.pll_losses else ""))
    for x in link.losses() if sn.pll_losses else []:
        print(f"         loss {x.id}: {sn.uptime_s - x.uptime_s} s ago, unlocked for {ms(x.cycles)}, "
              f"{x.wd_resets} watchdog resets" + (", a lock test" if x.test else ""))
    if sn.pll_losses > sn.lock_tests:
        print("       note: the PLL lost its lock by itself: the oscillator stopped, glitched or "
              "started late, or a supply dipped")
    print(f"== summary: sensors {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


WD_PERIOD = 2 ** 20 + 32                # clk_mon cycles between watchdog resets (lock_monitor)
RELOCK_MAX_S = 1e-3                     # by itself the PLL locks again within this


def lock_test(link: Link, args) -> int:
    """--lock-test: hold the PLL in reset for each given time and check what the design makes
    of it: one loss each, stored with its length and the watchdog's resets, the settings back at their
    defaults, the output muted by the reset, the uptime going on. The XIAO, if there is one, then
    restores its settings; the input is selected again, and the mute set as it was."""
    first = link.request() or link.status
    wifi = isinstance(link, WifiLink)
    # over Wi-Fi the records come too late to see the FPGA before that
    with NoRestoring(link.host) if wifi else contextlib.nullcontext():
        code = _lock_test(link, args)
    # An 'M' now would sound before the settings are back
    if _restored(link):
        link.send("I", first.input_sel)
        mute_as(link, first)
        link.pump(0.1)
    elif wifi:
        print("  FAIL the XIAO has not restored its settings: the output stays muted")
        code = 1
    else:                               # no XIAO
        link.send("I", first.input_sel)
        mute_as(link, first)
        link.pump(0.1)
    return code


def _restored(link: Link, timeout: float = 12.0) -> bool:
    """Wait until the reset's mute is gone: the XIAO ends it last (an EQ's warm-up takes up to 5 s)."""
    return link.wait_status(lambda s: not s.mute_reset, timeout) is not None


def _lock_test(link: Link, args) -> int:
    st = link.wait_status(lambda s: s.sensors is not None and s.sensors.count_ok, 4.0)
    if st is None:
        print("FAIL: no record with the watchdog clock's count")
        return 1
    mon, original = st.sensors.mon_hz(st.clk_hz), st.input_sel
    xiao = not isinstance(link, WifiLink)       # over Wi-Fi it is told to wait
    print(f"watchdog clock {mon / 1e6:.3f} MHz")
    good = True
    for us in args.lock_test:
        cycles = max(1, round(us * 1e-6 * mon))
        if cycles >= 2 ** 24:
            print(f"  FAIL {us:g} us: too long ({2 ** 24 / mon * 1e3:.0f} ms at most)")
            good = False
            continue
        link.send("I", 3 if original != 3 else 2)       # something to lose
        link.send("M", pr.mute_data(False))
        link.pump(0.2)
        a = link.request()
        t0 = time.monotonic()
        link.send("B", cycles)
        b = link.wait_status(lambda s: s.sensors is not None
                             and s.sensors.pll_losses != a.sensors.pll_losses, 3.0)
        if b is None:
            print(f"  FAIL {us:g} us: no lock loss reported within 3 s")
            good = False
            continue
        gap = time.monotonic() - t0
        x, y = a.sensors, b.sensors
        n_wd = y.wd_resets - x.wd_resets
        loss = link.loss(y.pll_losses)
        if loss is None:
            print(f"  FAIL {us:g} us: loss {y.pll_losses} was not among the stored ones")
            good = False
            continue
        extra = (loss.cycles - cycles) / mon
        checks = {
            "one loss": y.pll_losses == x.pll_losses + 1,
            "one test": y.lock_tests == (x.lock_tests + 1) % 65536,
            f"unlocked {loss.cycles / mon * 1e3:.4f} ms = the reset + {extra * 1e6:.1f} us":
                -0.1e-6 <= extra <= RELOCK_MAX_S or n_wd > 0 and 0 <= extra <= 2 * WD_PERIOD / mon,
            f"{n_wd} watchdog resets": abs(n_wd - loss.cycles // WD_PERIOD) <= (cycles > WD_PERIOD),
            "stored as a test, with its watchdog resets": loss.test and loss.wd_resets == n_wd,
            "stored with its time": 0 <= loss.uptime_s - x.uptime_s <= 2,
            "in the first record after it": isinstance(link, WifiLink) or y.loss == loss,
            "the longest is at least this one": y.max_out >= loss.cycles,
            "uptime goes on": 0 <= y.uptime_s - x.uptime_s <= 3 and y.since_reset_s <= 1,
            "settings at their defaults": b.input_sel == 1 and b.eq_bypass and b.eq_crc == 0
                and b.src == pr.SRC_DLY and b.d_a == b.d_b == D_RESET
                and b.fir_valid == (False, False) and b.fir_crc == (0, 0)
                and (b.fir_taps, b.latency) == (N_TAPS, LATENCY),
            "muted by the reset": b.mute and b.mute_reset and not b.mute_fade,
        }
        ok = all(checks.values())
        good &= ok
        print(f"  {'ok  ' if ok else 'FAIL'} {us:g} us ({cycles} cycles): "
              + ", ".join(k if v else f"NOT {k}" for k, v in checks.items())
              + f"; next record {gap * 1e3:.0f} ms after the command")
        xiao = xiao and _restored(link)                 # none there: wait for it only once
        link.pump(2.0)                                  # the clock count needs 0.74 s
    print(f"== summary: lock test {'PASS' if good else 'FAIL'}")
    return 0 if good else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default=None,
                    help="serial port (default: found by the board's FTDI serial number)")
    ap.add_argument("--baud", type=int, default=pr.BAUD)
    ap.add_argument("--wifi", nargs="?", const="eq.local", default=None, metavar="HOST",
                    help="no USB: commands and status records through the XIAO (default eq.local)")
    sel = ap.add_mutually_exclusive_group()
    sel.add_argument("--input", type=int, choices=(1, 2, 3), default=3,
                     help="test this input: 1 = JA-1 (optical board), 2 = DIP 21 (coax "
                          "input), 3 = internal generator (default)")
    sel.add_argument("--select", type=int, choices=(1, 2, 3), default=None,
                     help="only select this input and leave it selected (no checks)")
    ap.add_argument("--wave", type=int, choices=range(8), default=None,
                    help="with --select: generator waveform (0 dual sine, 1 sine, 2 sweep, "
                         "3 white, 4 pink, 5 silence, 6 impulses, 7 measurement sequence: "
                         "needs --level 6 or more). It stops after 2^24 samples: 5.8 minutes "
                         "at 48 kHz, 2.9 at 96 kHz")
    ap.add_argument("--level", type=int, choices=range(128), default=None, metavar="0..127",
                    help="with --select: generator attenuation, dB")
    ap.add_argument("--route", type=int, choices=range(4), default=None,
                    help="with --select: generator channels (1 A, 2 B, 3 both)")
    ap.add_argument("--asrc-bypass", action="store_true",
                    help="with --select 3: bypass the resampler")
    ap.add_argument("--rates", default="keep",
                    help="comma list of off,32k,44.1k,48k,88.2k,96k or keep (default; input 3)")
    ap.add_argument("--ppm", type=float, default=None,
                    help="source offset in ppm (default: the bitstream's G_PPM via the rate table)")
    ap.add_argument("--seconds", type=float, default=2.0, help="capture length per rate")
    ap.add_argument("--settle", type=float, default=1.0, help="wait after lock before capturing")
    ap.add_argument("--lock-timeout", type=float, default=5.0)
    ap.add_argument("--max-samples", type=int, default=1 << 17, help="samples analysed per channel")
    ap.add_argument("--thdn-limit", type=float, default=-90.0)
    ap.add_argument("--robust", action=argparse.BooleanOptionalAction, default=True,
                    help="after each capture: glitch and non-audio checks (default on; input 3)")
    ap.add_argument("--gen", action=argparse.BooleanOptionalAction, default=True,
                    help="after each rate: generator waveform checks (default on; input 3; "
                         "needs the audio)")
    ap.add_argument("--eq", action=argparse.BooleanOptionalAction, default=True,
                    help="after each rate: EQ command checks (default on; input 3)")
    ap.add_argument("--mute", action=argparse.BooleanOptionalAction, default=True,
                    help="after each rate: mute checks (default on; input 3)")
    ap.add_argument("--exact", action=argparse.BooleanOptionalAction, default=True,
                    help="at the end: resampler bypassed, the recording equal to the models bit "
                         "for bit (default on; input 3; needs the audio)")
    ap.add_argument("--exact-seconds", type=float, default=2.0, help="length of each such run")
    ap.add_argument("--fir", action="store_true",
                    help="at the end: the FIR's bench too (host/fir_bench.py, about a minute; "
                         "input 3, needs the audio and USB)")
    ap.add_argument("--audio", action=argparse.BooleanOptionalAction, default=True,
                    help="record the output on the test bed's Juli@ (default on; --no-audio: "
                         "status checks only)")
    ap.add_argument("--juli-host", default=juli.HOST, help="test bed address")
    ap.add_argument("--juli-user", default=juli.USER, help="test bed login")
    ap.add_argument("--glitches", type=int, default=10, help="glitches injected per rate")
    ap.add_argument("--freq-tol", type=float, default=2.0, help="ppm")
    ap.add_argument("--period-tol", type=float, default=20.0, help="ppm")
    ap.add_argument("--level-tol", type=float, default=0.1, help="dB")
    ap.add_argument("--monitor", type=float, default=None,
                    help="only print status for N seconds (after --select, if given)")
    ap.add_argument("--sensors", action="store_true",
                    help="only read and check the board sensors (supplies, "
                         "temperature, the 3.3 V rail on DIP pin 15, the clocks, the PLL's "
                         "lock losses)")
    ap.add_argument("--ref-tol", type=float, default=100.0,
                    help="with --sensors: tolerance of the USB chip's 12 MHz against the "
                         "oscillator X501, ppm")
    ap.add_argument("--lock-test", type=lambda s: [float(x) for x in s.split(",")],
                    nargs="?", const=[1.0, 1000.0, 100000.0], default=None, metavar="US,US",
                    help="hold the PLL in reset for each of these times in microseconds "
                         "(default 1,1000,100000) and check the loss counters; the audio stops "
                         "and all settings are lost")
    ap.add_argument("--save", default=None, help="directory for .npz captures")
    ap.add_argument("-q", "--quiet", action="store_true", help="fewer status lines")
    args = ap.parse_args()
    if args.fir and (not args.audio or args.input != 3 or args.wifi):
        ap.error("--fir needs the audio, input 3 and USB")

    if args.wifi:
        print(f"through the XIAO at {args.wifi}")
        link = WifiLink(args.wifi, verbose=not args.quiet)
    else:
        port = args.port or find_port()
        print(f"port {port} at {args.baud} baud")
        link = Link(port, args.baud, verbose=not args.quiet)
    if link.wait_status(lambda s: True, 2.0) is None:
        if link.parser.wrong_format:
            print(f"FAIL: {link.parser.wrong_format} status records of another format than "
                  f"{pr.ST_VERSION}: the FPGA and this host don't match (load {BITSTREAM})")
            return 2
        print(f"FAIL: no status record within 2 s ({link.parser.n_bytes} bytes received, "
              f"{link.parser.skipped} skipped, {link.parser.crc_errors} CRC errors)")
        return 2
    print("  " + link.status.line())
    if args.select is not None:
        return select_only(link, args)
    if any(v is not None for v in (args.wave, args.level, args.route)) or args.asrc_bypass:
        print("--wave, --level, --route and --asrc-bypass need --select")
        return 2
    if args.sensors:
        return sensors_check(link, args)
    if args.lock_test is not None:
        return lock_test(link, args)
    if args.monitor is not None:
        link.verbose = True
        link.pump(args.monitor)
        return 0

    rec = None
    if args.audio:
        print(f"recording the output on the Juli@ at {args.juli_user}@{args.juli_host} ...")
        try:
            rec = juli.JuliRec(args.juli_host, args.juli_user)
        except juli.JuliError as e:
            print(f"FAIL: {e} (--no-audio runs the status checks only)")
            return 2
    try:
        link.send("M", pr.mute_data(False))
        if args.input != 3:
            given = [o for o, v in (("--rates", args.rates != "keep"), ("--ppm", args.ppm is not None))
                     if v]
            if given:
                print(f"note: {', '.join(given)} apply to input 3 only; ignored")
            print("note: --robust, --mute, --gen and --eq apply to input 3 only")
            ok = run_external(link, rec, args.input, args)
            print(f"== summary: input {args.input} {'PASS' if ok else 'FAIL'}")
            return 0 if ok else 1

        # test mode: the internal generator, in a known state
        for c, v in (("I", 3), ("W", pr.WAVE_DUAL), ("L", 0), ("K", 3)):
            link.send(c, v)
        link.pump(0.05)
        st = link.request()
        if st is None or st.input_sel != pr.INPUT_GEN:
            print("FAIL: input 3 not selected (no requested status record with input 3)")
            return 1
        try:
            eq = EqBoard(eq_wait(link) or st)
        except ValueError as e:
            print(f"FAIL: {e}")
            return 1
        if not eq_reset(link, eq):
            return 1

        results = {}
        for name in [r.strip() for r in args.rates.split(",") if r.strip()]:
            if name not in RATE_CODE and name != "keep":
                print(f"unknown rate {name!r}")
                return 2
            results[name] = run_rate(link, rec, name, args)
        if args.exact and rec is not None:
            results["exact"] = exact_checks(link, rec, args)
        if args.fir:
            import fir_bench  # noqa: PLC0415
            results["FIR"] = fir_bench.bench(link, rec)
        print("== summary: " + ", ".join(f"{k} {'PASS' if v else 'FAIL'}" for k, v in results.items()))
        return 0 if all(results.values()) else 1
    finally:
        if rec is not None:
            rec.close()


if __name__ == "__main__":
    sys.exit(main())
