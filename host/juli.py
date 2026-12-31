"""The FPGA's S/PDIF output as the test bed's Juli@ records it, streamed live over SSH.

Since status format 3 the UART carries no audio; selftest.py checks the audio on this
recording instead. A 48 min soak on 2026-12-04 (on the retired MAX1000, the same core;
in git history up to commit 59794ce) showed the Juli@ recording equal to the FPGA's
output bit for bit, so it can stand in for the old UART audio stream.

Wiring (docs/test-rig.md): the coax output (DIP pin 43, panel RCA J304) to the
Juli@'s coax input; the optical output carries the same stream. Test bed:
`ssh -l user 192.168.137.248` (key login), the Juli@ is ALSA card 2, its S/PDIF capture
device 1.

    rec = JuliRec()                 # starts the remote recording, waits for audio
    f0 = rec.frames()               # frames received so far
    ...                             # do things; the recording runs on in a thread
    a, b = rec.get(f0, rec.frames())
    rec.close()                     # stops arecord; the test bed restores its clock

The remote side sets `Multi Track Internal Clock` to `IEC958 In` (on its internal clock
the Juli@ cannot record S/PDIF: the AK4114 measures the input rate against the card's
own clock and the ak4114 driver stops the capture) and back to 48000 when arecord ends,
which it does when this end closes the connection (SIGPIPE) or after max_seconds.
A long recording frees what it has checked with rec.drop(f) (host/soak.py).

    src = VtPlay(samples)           # plays on the test bed's VT1708S optical out -> input 1
    ...
    src.close()                     # or it ends by itself; src.problem() says why it stopped early
    src = VtPlay(one_second, loop=True)     # the same samples over and over, without a seam

The VT1708S has a crystal of its own, so input 1 is truly asynchronous to the output. Its `IEC958`
switch must be on (it is, since 2026-12-30).

Timing: samples arrive here about one ALSA period (10 ms) plus the network delay after
they were recorded, so frames() at time t covers the output up to roughly t - 20 ms.
Callers wait a few hundred milliseconds after a command before they mark a capture.
"""

from __future__ import annotations

import subprocess
import threading
import time

import numpy as np

HOST = "192.168.137.248"
USER = "user"
CARD = 2
DEVICE = 1
FS = 48000
MAX_SECONDS = 3600          # arecord stops by itself after this (default)
WARMUP = 0.5                # seconds of audio dropped after the start (AK4114 lock)

REMOTE = """\
set -u
restore() {{ amixer -c {card} -q cset name="Multi Track Internal Clock" 48000; }}
trap restore EXIT
amixer -c {card} -q cset name="Multi Track Internal Clock" "IEC958 In"
sleep 1
arecord -q -D hw:{card},{device} -f S32_LE -r {fs} -c 2 -t raw --period-size=480 \\
  --buffer-size=48000 -d {max_s}
echo "arecord exit $?" >&2
"""


class JuliError(RuntimeError):
    pass


class JuliRec:
    def __init__(self, host: str = HOST, user: str = USER, timeout: float = 10.0,
                 max_seconds: int = MAX_SECONDS):
        script = REMOTE.format(card=CARD, device=DEVICE, fs=FS, max_s=max_seconds)
        self.p = subprocess.Popen(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-l", user, host,
             "bash", "-s"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.p.stdin.write(script.encode())
        self.p.stdin.close()
        self.buf = bytearray()
        self.cut = 0                # raw frames dropped from the buffer's start
        self.lock = threading.Lock()
        self.err = bytearray()
        self.eof = False
        self.t_rd = threading.Thread(target=self._read, daemon=True)
        self.t_er = threading.Thread(target=self._read_err, daemon=True)
        self.t_rd.start()
        self.t_er.start()
        # wait for audio, then drop the first WARMUP seconds
        end = time.monotonic() + timeout
        while self.frames(raw=True) < WARMUP * FS:
            if self.eof or time.monotonic() > end:
                self.close()
                raise JuliError("no audio from the Juli@ within "
                                f"{timeout:.0f} s: {self.stderr() or 'no message'}")
            time.sleep(0.02)
        self.base = self.frames(raw=True)

    def _read(self) -> None:
        while True:
            d = self.p.stdout.read1(1 << 16)
            if not d:
                self.eof = True
                return
            with self.lock:
                self.buf += d

    def _read_err(self) -> None:
        for line in self.p.stderr:
            self.err += line

    def frames(self, raw: bool = False) -> int:
        """Stereo frames received so far (after the warm-up unless raw)."""
        with self.lock:
            n = self.cut + len(self.buf) // 8
        return n if raw else n - self.base

    def wait(self, n: int, timeout: float = 2.0) -> bool:
        """Wait until at least n frames have arrived."""
        end = time.monotonic() + timeout
        while self.frames() < n:
            if self.eof or time.monotonic() > end:
                return False
            time.sleep(0.01)
        return True

    def get(self, f0: int, f1: int) -> tuple[np.ndarray, np.ndarray]:
        """Channels A and B of frames f0 .. f1 - 1 (24-bit values as int32)."""
        f0, f1 = f0 + self.base, f1 + self.base
        with self.lock:
            if f0 < self.cut:
                raise ValueError("frames already dropped")
            f0, f1 = f0 - self.cut, f1 - self.cut
            raw = bytes(self.buf[8 * f0:8 * f1])
        x = np.frombuffer(raw, dtype="<i4").reshape(-1, 2) >> 8
        return x[:, 0].copy(), x[:, 1].copy()

    def drop(self, f: int) -> None:
        """Free the frames before f; frame numbers stay as they were."""
        with self.lock:
            n = min(f + self.base - self.cut, len(self.buf) // 8)
            if n > 0:
                del self.buf[:8 * n]
                self.cut += n

    def stderr(self) -> str:
        return self.err.decode(errors="replace").strip()

    def problems(self) -> list[str]:
        """arecord's complaints so far (overruns, errors); empty while all is well."""
        return [ln for ln in self.stderr().splitlines() if ln.strip()]

    def close(self) -> None:
        if self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(5)
            except subprocess.TimeoutExpired:
                self.p.kill()


VT_CARD, VT_DEVICE = 0, 3

PLAY_FILE = """\
exec timeout {seconds} aplay -q -D hw:{card},{device} -f S32_LE -r {fs} -c 2 -t raw --buffer-size=16384 -
"""
# the samples come once and are repeated on the test bed, so a loop needs no network
PLAY_LOOP = """\
exec python3 -c '
import os, select, subprocess, sys, threading
d = b""
while len(d) < {size}:
    x = os.read(0, {size} - len(d))
    if not x:
        sys.exit(1)
    d += x
p = subprocess.Popen("aplay -q -D hw:{card},{device} -f S32_LE -r {fs} -c 2 -t raw --buffer-size=16384 -"
                     .split(), stdin=subprocess.PIPE)
sys.stdout.write("ready\\n"); sys.stdout.flush()
def watch():                    # a byte comes every few seconds; the connection closed or lost: stop
    while select.select([0], [], [], 40)[0] and os.read(0, 100):
        pass
    p.kill(); os._exit(0)
threading.Thread(target=watch, daemon=True).start()
try:
    while p.poll() is None:
        p.stdin.write(d)
except BrokenPipeError:
    pass
sys.exit(p.wait())
'
"""


class VtPlay:
    """Plays 24-bit samples (int32 array [frames, 2]) on the test bed's VT1708S optical output."""

    def __init__(self, x: np.ndarray, fs: int = FS, loop: bool = False, host: str = HOST,
                 user: str = USER):
        x = np.asarray(x)
        if x.ndim != 2 or x.shape[1] != 2 or np.abs(x).max(initial=0) >= 1 << 23:
            raise ValueError("two channels of 24-bit samples")
        data = (x.astype("<i4") << 8).tobytes()
        cmd = (PLAY_LOOP if loop else PLAY_FILE).format(card=VT_CARD, device=VT_DEVICE, fs=fs,
                                                        size=len(data), seconds=len(x) // fs + 30)
        self.p = subprocess.Popen(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=15",
             "-l", user, host, cmd],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.loop, self.err = loop, bytearray()
        threading.Thread(target=self._feed, args=(data,), daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _feed(self, data: bytes) -> None:
        try:
            self.p.stdin.write(data)
            self.p.stdin.flush()
            if not self.loop:
                self.p.stdin.close()
            while self.loop and self.p.poll() is None:      # so that the other end knows we are there
                time.sleep(5.0)
                self.p.stdin.write(b".")
                self.p.stdin.flush()
        except (OSError, ValueError):       # it stopped early: problem() tells
            pass

    def _read_err(self) -> None:
        for line in self.p.stderr:
            self.err += line

    def problem(self) -> str:
        """Why it does not play as it should; empty: it does (or has ended by itself)."""
        code = self.p.poll()
        text = self.err.decode(errors="replace").strip()
        if text:
            return text
        if code is None or (code == 0 and not self.loop):
            return ""
        return f"the player ended with code {code}"

    def close(self) -> None:
        if self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(5)
            except subprocess.TimeoutExpired:
                self.p.kill()


# --- analysis helpers (pure functions, tested in test_juli.py) -----------------------

def max_zero_run(a: np.ndarray, b: np.ndarray) -> int:
    """Longest run of outputs where A and B are both exactly 0 (a mute, or a gap)."""
    z = (a == 0) & (b == 0)
    if not z.any():
        return 0
    e = np.diff(np.concatenate([[0], z.astype(np.int8), [0]]))
    return int(np.max(np.nonzero(e == -1)[0] - np.nonzero(e == 1)[0]))


def sweep_starts(x: np.ndarray, short: int = 8, long: int = 20) -> list[int]:
    """Output indices where a log sweep restarts, from the zero crossings of x.

    At the end of a sweep (15..20 kHz) the crossings are 1..2 samples apart; right after
    the restart (20 Hz) the next ones are up to 1200 apart, but the first one can come
    early, depending on the phase at the restart (73 samples seen). A start is the
    crossing that begins an interval longer than `long` (below 1.2 kHz) when all 5
    intervals before it are shorter than `short` (above 3 kHz): within a sweep the
    frequency changes slowly, so that only happens at a restart, within a few samples of
    it (also when the restart itself makes a crossing). Requiring all 5, not just one:
    the slow intervals right after a restart still have the restart's short ones among
    their 5 predecessors."""
    s = np.signbit(x)
    c = np.nonzero(s[1:] != s[:-1])[0] + 1
    if len(c) < 7:
        return []
    iv = np.diff(c)
    out = []
    for i in np.nonzero(iv > long)[0]:
        if i >= 5 and np.all(iv[i - 5:i] < short):
            out.append(int(c[i]))
    return out
