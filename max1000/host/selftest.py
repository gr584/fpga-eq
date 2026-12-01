"""MAX1000 self-test host: reads the self-test stream, switches the source, checks quality.

    uv run python max1000/host/selftest.py                     # current source rate, 2 s
    uv run python max1000/host/selftest.py --rates 44.1k,96k   # switch the source, test each
    uv run python max1000/host/selftest.py --rates 48k --ppm -300 --seconds 5
    uv run python max1000/host/selftest.py --rates off,44.1k   # line dead (expect unlock), relock
    uv run python max1000/host/selftest.py --monitor 10        # only print status lines

The board must run max1000/quartus_selftest/output_files/eq_selftest.sof (build:
max1000/build_selftest.sh, load: max1000/program.sh <sof>). Stream format and commands:
selftest_proto.py and max1000/README.md ("Self-test").

Per rate: wait for receiver + tracker lock (and --settle seconds for the tracker's narrow
gears), clear the FPGA's error counters, capture --seconds of the 48 kHz stereo output,
then check
  * the link: no CRC errors, no lost or dropped packets, no FIFO overflow;
  * the receiver: locked at the source's rate, channel status = the source's fs code, no
    parity / coding errors, no unlock of the receiver or the tracker, never muted;
  * the tracker: input period within --period-tol ppm of the NCO's exact period;
  * the audio, per channel: THD+N <= --thdn-limit, measured as the band-limited residual
    of a sine fit (model.analysis.thdn_fit_db, which also counts close-in phase noise and
    spurs; the windowed analyze_tone figure is printed too), frequency within
    --freq-tol ppm of the exact expected value (source and output share the clock:
    cycles per output sample = k * ui_inc / 2^40), level within --level-tol dB of
    -1 dBFS;
  * robustness (--robust, default): --glitches single glitches on the source line are
    concealed (coding errors counted, no unlock, no muted packet); with channel-status
    bit 1 set (non-audio) the output mutes while rx and tracker stay locked, and unmutes
    when it is cleared again.
Exit status 0 only if every check passes.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import serial
import serial.tools.list_ports

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import selftest_proto as pr  # noqa: E402
from model import analysis as an  # noqa: E402

SERIAL_NO = "AR1PA6Y0B"
FS_OUT = 48000.0
RATE_CODE = {"off": 0, "32k": 1, "44.1k": 2, "48k": 3, "88.2k": 4, "96k": 5}


def find_port() -> str:
    for p in serial.tools.list_ports.comports():
        if p.serial_number and p.serial_number.upper() == SERIAL_NO:
            return p.device
    return "COM3"


class Link:
    def __init__(self, port: str, baud: int, verbose: bool):
        self.ser = serial.Serial(port, baud, timeout=0.02)
        try:
            self.ser.set_buffer_size(rx_size=1 << 20, tx_size=4096)
        except (AttributeError, serial.SerialException):
            pass
        self.ser.reset_input_buffer()
        self.parser = pr.Parser()
        self.status: pr.Status | None = None
        self.n_status = 0
        self.verbose = verbose
        self.audio_sink = None       # callable(Audio) while capturing
        self._last_print = 0.0

    def send(self, cmd: str, value: int = 0) -> None:
        self.ser.write(pr.command(cmd, value))
        self.ser.flush()

    def pump(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            n = self.ser.in_waiting
            data = self.ser.read(min(n, 1 << 16) if n else 1)
            if not data:
                continue
            for pk in self.parser.feed(data):
                if isinstance(pk, pr.Status):
                    self.status = pk
                    self.n_status += 1
                    now = time.monotonic()
                    if self.verbose and now - self._last_print >= 0.5:
                        print("  " + pk.line())
                        self._last_print = now
                elif self.audio_sink is not None:
                    self.audio_sink(pk)

    def wait_status(self, pred, timeout: float) -> pr.Status | None:
        end = time.monotonic() + timeout
        seen = self.n_status
        while time.monotonic() < end:
            self.pump(0.05)
            if self.status is not None and self.n_status > seen and pred(self.status):
                return self.status
        return None


def ui_increment(fs: int, ppm: float, clk_hz: int) -> int:
    return int(round(128 * fs * (1 + ppm * 1e-6) / clk_hz * 2 ** 32))


def run_rate(link: Link, name: str, args) -> bool:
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
        st = link.wait_status(lambda s: s.src_rate == 0 and not s.rx_locked and s.muted, args.lock_timeout)
        ok = st is not None
        print(f"  source off: receiver {'unlocked and output muted' if ok else 'did NOT unlock/mute'}")
        if st:
            print("  " + st.line())
        return ok

    t0 = time.monotonic()
    st = link.wait_status(lambda s: (name == "keep" or s.src_rate == code) and s.rx_locked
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

    # capture
    link.send("C")
    link.pump(0.2)
    track = pr.AudioTrack()
    crc0 = link.parser.crc_errors
    link.audio_sink = track.add
    link.pump(args.seconds)
    link.audio_sink = None
    link.pump(0.2)                       # one more status after the capture
    st = link.status
    crc = link.parser.crc_errors - crc0

    ok = True

    def check(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {what}")
        ok &= bool(cond)

    fs = pr.RATE_HZ[code]
    print("  " + st.line())
    check(crc == 0 and track.lost_packets == 0 and st.audio_drops == 0 and st.status_drops == 0
          and st.fifo_ovf == 0,
          f"link: {track.packets} audio packets, CRC errors {crc}, lost {track.lost_packets}, "
          f"FPGA drops {st.audio_drops}/{st.status_drops}, FIFO overflows {st.fifo_ovf}")
    check(st.rx_locked and st.track_locked and not st.muted and st.rx_rate == code
          and track.muted_packets == 0 and st.rx_unlocks == 0 and st.track_unlocks == 0,
          f"lock: rx {pr.RATE_NAME[st.rx_rate]} (source {pr.RATE_NAME[code]}), muted packets "
          f"{track.muted_packets}, unlocks rx {st.rx_unlocks} tracker {st.track_unlocks}")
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

    a, b = track.longest(pr.T_STEREO)
    n = min(len(a), args.max_samples)
    check(n >= 4096, f"longest gap-free stereo run: {len(a)} samples ({len(a) / FS_OUT:.2f} s)")
    if n < 4096:
        return False
    a, b = a[:n].astype(float), b[:n].astype(float)
    res = {}
    for ch, x, k in (("A", a, st.k_a), ("B", b, st.k_b)):
        cyc = st.tone_cycles_per_output(k)
        f_exp = FS_OUT * cyc
        r = an.analyze_tone(x, FS_OUT)
        thdn = an.thdn_fit_db(x, FS_OUT, f0=f_exp)
        f, amp, _, dc, _ = an.sine_fit(x, FS_OUT, f0=f_exp)
        ferr = (f / f_exp - 1) * 1e6
        lvl = 20 * np.log10(amp / pr.SINE_AMP)
        hz = cyc * st.clk_hz / 2048
        res[ch] = dict(thdn=thdn, thdn_win=r.thdn_db, snr=r.snr_db, thd=r.thd_db, f=f, f_exp=f_exp, ferr=ferr,
                       level=lvl, dc=dc)
        check(thdn <= args.thdn_limit,
              f"{ch}: THD+N {thdn:.1f} dB (windowed {r.thdn_db:.1f} dB, SNR {r.snr_db:.1f} dB, "
              f"THD {r.thd_db:.1f} dB) over {n} samples")
        check(abs(ferr) <= args.freq_tol,
              f"{ch}: tone {f:.5f} Hz in 48k units (expected {f_exp:.5f}, {ferr:+.3f} ppm; "
              f"{hz:.3f} Hz real with a 12.000 MHz crystal), k = {k}")
        check(abs(lvl) <= args.level_tol, f"{ch}: level {lvl:+.4f} dB re -1 dBFS, dc {dc:.1f} LSB")
    if args.save:
        out = Path(args.save)
        out.mkdir(parents=True, exist_ok=True)
        np.savez(out / f"capture_{name}.npz", a=a, b=b, fs=FS_OUT, ui_inc=st.ui_inc,
                 k_a=st.k_a, k_b=st.k_b, clk_hz=st.clk_hz)
    if args.robust:
        ok &= robustness(link, args, check)
    return ok


def robustness(link: Link, args, check) -> bool:
    """Glitches on the source line are concealed; a non-audio source mutes the output."""
    ok0 = True

    def chk(cond: bool, what: str) -> None:
        nonlocal ok0
        check(cond, what)
        ok0 &= bool(cond)

    # 1) single glitches (one coding violation each), ~40 ms apart
    link.send("C")
    link.pump(0.2)
    track = pr.AudioTrack()
    link.audio_sink = track.add
    for _ in range(args.glitches):
        link.send("G")
        link.pump(0.04)
    link.pump(0.2)
    link.audio_sink = None
    st = link.status
    chk(st.rx_locked and st.track_locked and track.muted_packets == 0 and st.rx_unlocks == 0
        and st.track_unlocks == 0 and args.glitches <= st.frame_err <= 3 * args.glitches,
        f"{args.glitches} glitches: coding errors {st.frame_err}, parity errors {st.parity_err}, "
        f"unlocks rx {st.rx_unlocks} tracker {st.track_unlocks}, muted packets "
        f"{track.muted_packets} of {track.packets}")

    # 2) non-audio channel status: muted within a few blocks, tracker stays locked
    t0 = time.monotonic()
    link.send("N", 1)
    st = link.wait_status(lambda s: s.muted and (s.cs >> 1) & 1, 2.0)
    chk(st is not None and st.rx_locked and st.track_locked,
        "non-audio source (CS bit 1): output " +
        (f"muted after <= {time.monotonic() - t0:.2f} s, rx and tracker still locked"
         if st else "NOT muted"))
    link.pump(0.3)
    st = link.status
    chk(st is not None and st.muted, "non-audio source: still muted 0.3 s later")
    t0 = time.monotonic()
    link.send("N", 0)
    st = link.wait_status(lambda s: not s.muted and not (s.cs >> 1) & 1, 2.0)
    chk(st is not None, "PCM again: output " +
        (f"unmuted after <= {time.monotonic() - t0:.2f} s" if st else "NOT unmuted"))
    link.pump(0.3)
    return ok0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default=None, help=f"serial port (default: serial {SERIAL_NO}, else COM3)")
    ap.add_argument("--baud", type=int, default=6_000_000)
    ap.add_argument("--rates", default="keep",
                    help="comma list of off,32k,44.1k,48k,88.2k,96k or keep (default)")
    ap.add_argument("--ppm", type=float, default=None,
                    help="source offset in ppm (default: the bitstream's G_PPM via the rate table)")
    ap.add_argument("--seconds", type=float, default=2.0, help="capture length per rate")
    ap.add_argument("--settle", type=float, default=1.0, help="wait after lock before capturing")
    ap.add_argument("--lock-timeout", type=float, default=5.0)
    ap.add_argument("--max-samples", type=int, default=1 << 17, help="samples analysed per channel")
    ap.add_argument("--thdn-limit", type=float, default=-90.0)
    ap.add_argument("--robust", action=argparse.BooleanOptionalAction, default=True,
                    help="after each capture: glitch and non-audio checks (default on)")
    ap.add_argument("--glitches", type=int, default=10, help="glitches injected per rate")
    ap.add_argument("--freq-tol", type=float, default=2.0, help="ppm")
    ap.add_argument("--period-tol", type=float, default=20.0, help="ppm")
    ap.add_argument("--level-tol", type=float, default=0.1, help="dB")
    ap.add_argument("--monitor", type=float, default=None, help="only print status for N seconds")
    ap.add_argument("--save", default=None, help="directory for .npz captures")
    ap.add_argument("-q", "--quiet", action="store_true", help="fewer status lines")
    args = ap.parse_args()

    port = args.port or find_port()
    print(f"port {port} at {args.baud} baud")
    link = Link(port, args.baud, verbose=not args.quiet)
    link.send("M", 0)                    # stereo stream
    if link.wait_status(lambda s: True, 2.0) is None:
        print(f"FAIL: no status record within 2 s ({link.parser.n_bytes} bytes received, "
              f"{link.parser.skipped} skipped, {link.parser.crc_errors} CRC errors)")
        return 2
    print("  " + link.status.line())
    if args.monitor is not None:
        link.verbose = True
        link.pump(args.monitor)
        return 0

    results = {}
    for name in [r.strip() for r in args.rates.split(",") if r.strip()]:
        if name not in RATE_CODE and name != "keep":
            print(f"unknown rate {name!r}")
            return 2
        results[name] = run_rate(link, name, args)
    print("== summary: " + ", ".join(f"{k} {'PASS' if v else 'FAIL'}" for k, v in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
