"""MAX1000 test host: reads the UART stream, selects the input, drives the test generator, checks quality.

    uv run python max1000/host/selftest.py                     # input 3 (generator), current rate, 2 s
    uv run python max1000/host/selftest.py --rates 44.1k,96k   # switch the internal source, test each
    uv run python max1000/host/selftest.py --rates 48k --ppm -300 --seconds 5
    uv run python max1000/host/selftest.py --rates off,44.1k   # line dead (expect unlock), relock
    uv run python max1000/host/selftest.py --no-gen            # skip the generator waveform checks
    uv run python max1000/host/selftest.py --input 1           # external source on J6-1 (row 1)
    uv run python max1000/host/selftest.py --input 2 --seconds 5   # external source on J6-7 (row 2)
    uv run python max1000/host/selftest.py --monitor 10        # only print status lines
    uv run python max1000/host/selftest.py --select 2          # select input 2 and exit
    uv run python max1000/host/selftest.py --select 3 --wave 2 --monitor 30   # sweep, watch

The board must run the one bitstream, max1000/quartus/output_files/eq_max1000.sof (build:
max1000/build.sh, load: max1000/program.sh). Stream format and commands:
selftest_proto.py and max1000/README.md ("Test generator and UART link").

--input 3 (default, test mode): selects the internal generator ('I' 3) and sets it to a
known state (dual sine 'W' 0, 0 dB 'L' 0, both channels 'K' 3). Per rate: wait for
receiver + tracker lock (and --settle seconds for the tracker's narrow gears), clear the
FPGA's error counters, capture --seconds of the 48 kHz stereo output, then check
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
    when it is cleared again;
  * the generator (--gen, default): commanded sine (level, exact frequency, THD+N),
    channel routing, silence, white noise, pink noise and the log sweep (see gen_checks);
    afterwards the generator is set back to the dual sine and its F/S/E values.

--input 1 / 2 (an external S/PDIF source on that J6 row): selects it, waits for lock,
captures --seconds and checks the link, lock (never muted, no unlocks) and receiver errors;
prints rate, channel status, tracker period and per-channel tone figures (information
only). --rates, --ppm, --robust and --gen do not apply.

--select N: only select input N ('I' N) and leave it selected, with no checks and no lock
needed (for recordings and for the bring-up checklist). With --wave / --level / --route the
generator is set too, with --rates RATE (one rate) and --ppm the internal source; then it
exits, or prints status lines for --monitor seconds first. The generator and the source run
whatever input is selected; they reach the output only with input 3.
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
from scipy import signal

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
        self.status_sink = None      # callable(Status) while capturing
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
                    if self.status_sink is not None:
                        self.status_sink(pk)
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


def capture(link: Link, seconds: float):
    """Clear the counters, capture `seconds` of audio. Returns (AudioTrack, packets in
    order, status records seen during the capture as (number of audio packets received
    before it, Status), final status, CRC errors)."""
    link.send("C")
    link.pump(0.2)
    track = pr.AudioTrack()
    packets: list = []
    stats: list = []
    crc0 = link.parser.crc_errors

    def sink(p):
        track.add(p)
        packets.append(p)

    link.audio_sink = sink
    link.status_sink = lambda s: stats.append((len(packets), s))
    link.pump(seconds)
    link.audio_sink = None
    link.status_sink = None
    link.pump(0.2)                       # one more status after the capture
    return track, packets, stats, link.status, link.parser.crc_errors - crc0


def link_ok(check, track, st, crc) -> None:
    check(crc == 0 and track.lost_packets == 0 and st.audio_drops == 0 and st.status_drops == 0
          and st.fifo_ovf == 0,
          f"link: {track.packets} audio packets, CRC errors {crc}, lost {track.lost_packets}, "
          f"FPGA drops {st.audio_drops}/{st.status_drops}, FIFO overflows {st.fifo_ovf}")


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
        st = link.wait_status(lambda s: s.input_sel == pr.INPUT_GEN and s.src_rate == 0
                              and not s.rx_locked and s.muted, args.lock_timeout)
        ok = st is not None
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

    track, _, _, st, crc = capture(link, args.seconds)

    ok = True

    def check(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {what}")
        ok &= bool(cond)

    fs = pr.RATE_HZ[code]
    print("  " + st.line())
    link_ok(check, track, st, crc)
    check(st.input_sel == pr.INPUT_GEN and st.rx_locked and st.track_locked and not st.muted
          and st.rx_rate == code and track.muted_packets == 0 and st.rx_unlocks == 0
          and st.track_unlocks == 0,
          f"lock: input {st.input_sel}, rx {pr.RATE_NAME[st.rx_rate]} (source "
          f"{pr.RATE_NAME[code]}), muted packets "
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
    for ch, x, k in (("A", a, st.k_a), ("B", b, st.k_b)):
        cyc = st.tone_cycles_per_output(k)
        f_exp = FS_OUT * cyc
        r = an.analyze_tone(x, FS_OUT)
        thdn = an.thdn_fit_db(x, FS_OUT, f0=f_exp)
        f, amp, _, dc, _ = an.sine_fit(x, FS_OUT, f0=f_exp)
        ferr = (f / f_exp - 1) * 1e6
        lvl = 20 * np.log10(amp / pr.SINE_AMP)
        hz = cyc * st.clk_hz / 2048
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
    if args.gen:
        ok &= gen_checks(link, args, check)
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


def gen_checks(link: Link, args, check) -> bool:
    """Generator waveforms through the internal source, the receiver and the ASRC. Limits
    are our estimates; adjust them with a reason if hardware disagrees."""
    ok0 = True

    def chk(cond: bool, what: str) -> None:
        nonlocal ok0
        check(cond, what)
        ok0 &= bool(cond)

    st0 = link.status
    f0, s0, e0 = st0.f_inc, st0.sw_step, pr.edges(st0.sw_lo, st0.sw_hi)
    fs = st0.frame_rate()                    # exact source frame rate (nominal clock)
    code = st0.src_rate

    def run(cmds, seconds):
        for c, v in cmds:
            link.send(c, v)
        link.pump(0.1)
        return capture(link, seconds)

    def locked_ok(track, st, crc, what):
        link_ok(check, track, st, crc)
        chk(st.rx_locked and st.track_locked and not st.muted and track.muted_packets == 0
            and st.rx_unlocks == 0, f"{what}: locked, never muted ({track.muted_packets} muted "
            f"packets, {st.rx_unlocks} rx unlocks)")

    # 1) sine at a commanded frequency and level
    inc = pr.sine_inc(1000.0, fs)
    track, _, _, st, crc = run([("W", pr.WAVE_SINE), ("F", inc), ("L", 20)], 1.0)
    locked_ok(track, st, crc, "sine")
    a, b = track.longest(pr.T_STEREO)
    a = a.astype(float)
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
        chk(False, f"sine: only {len(a)} gap-free samples")
        lvl_ref = -20.0

    # 2) routing
    for k, zero, live in ((1, "B", "A"), (2, "A", "B")):
        track, _, _, st, crc = run([("K", k)], 0.3)
        a, b = track.longest(pr.T_STEREO)
        z, x = (b, a) if zero == "B" else (a, b)
        x = x.astype(float)
        lv = 20 * np.log10(an.sine_fit(x, FS_OUT)[1] / pr.SINE_AMP) if len(x) >= 1024 else -999
        chk(len(z) >= 1024 and not np.any(z) and abs(lv - lvl_ref) <= 0.1,
            f"K {k}: every {zero} sample 0 ({len(z)} samples), {live} level {lv:+.3f} dB re "
            f"-1 dBFS")
    link.send("K", 3)

    # 3) silence
    track, packets, _, st, crc = run([("W", pr.WAVE_SILENCE)], 0.3)
    locked_ok(track, st, crc, "silence")
    nz = sum(int(np.count_nonzero(p.a) + np.count_nonzero(p.b)) for p in packets)
    chk(len(packets) > 0 and nz == 0, f"W 5: all A and B samples 0 ({nz} non-zero)")

    # 4) white noise
    link.send("L", 0)
    track, _, _, st, crc = run([("W", pr.WAVE_WHITE)], 2.0)
    locked_ok(track, st, crc, "white")
    a, b = (x.astype(float) for x in track.longest(pr.T_STEREO))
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
        chk(False, f"white: only {len(a)} gap-free samples")

    # 5) pink noise (rejected if the bitstream was built without it)
    track, _, _, st, crc = run([("W", pr.WAVE_PINK)], 4.0)
    if st.wave != pr.WAVE_PINK:
        chk(False, "pink: 'W' 4 not accepted (bitstream built with G_PINK = false?)")
    else:
        locked_ok(track, st, crc, "pink")
        a, b = (x.astype(float) for x in track.longest(pr.T_STEREO))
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
            chk(False, f"pink: only {len(a)} gap-free samples")

    # 6) log sweep, 1 s, 20 Hz -> 20 kHz (15 kHz at 32 kHz)
    f_hi = 15000.0 if code == 1 else 20000.0
    lo, hi = pr.sweep_q11(20.0, fs), pr.sweep_q11(f_hi, fs)
    step = pr.sweep_step(lo, hi, 1.0, fs)
    track, packets, stats, st, crc = run([("E", pr.edges(lo, hi)), ("S", step),
                                         ("W", pr.WAVE_SWEEP)], 2.6)
    locked_ok(track, st, crc, "sweep")
    n_frames = -(-((hi - lo) << 24) // step)                 # ceil
    spacing = n_frames * 2.0 ** 28 / st.ui_inc               # output samples per sweep
    starts = [16 * i for i, p in enumerate(packets) if p.sweep_start]
    gaps = np.diff(starts)
    chk(len(starts) >= 2 and np.all(np.abs(gaps - spacing) <= 32),
        f"sweep: {len(starts)} sweep starts, spacing {list(gaps)} samples (expected "
        f"{spacing:.1f} +- 32)")
    # the status records' sweep counter advances with the flags between the first and the
    # last record of the capture (+-1: a flag can fall on either side of a record)
    if len(stats) >= 2:
        (j0, s_a), (j1, s_b) = stats[0], stats[-1]
        d_count = (s_b.sw_count - s_a.sw_count) & 0xFF
        n_flag = sum(1 for p in packets[j0:j1] if p.sweep_start)
        chk(n_flag >= 1 and abs(d_count - n_flag) <= 1,
            f"sweep: status counter advanced {d_count}, {n_flag} sweep-start flags in between")
    x = np.concatenate([p.a for p in packets]).astype(float) if packets else np.zeros(0)
    if len(starts) >= 2 and track.lost_packets == 0 and track.muted_packets == 0:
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
    link.pump(0.2)
    return ok0


def run_external(link: Link, n: int, args) -> bool:
    """An external S/PDIF source on J6 row n: lock, errors, tone figures (information)."""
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
    track, _, _, st, crc = capture(link, args.seconds)

    ok = True

    def check(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {what}")
        ok &= bool(cond)

    print("  " + st.line())
    link_ok(check, track, st, crc)
    check(st.input_sel == n and st.rx_locked and st.track_locked and not st.muted
          and track.muted_packets == 0 and st.rx_unlocks == 0 and st.track_unlocks == 0,
          f"lock: rx {pr.RATE_NAME.get(st.rx_rate, '?')}, muted packets {track.muted_packets}, "
          f"unlocks rx {st.rx_unlocks} tracker {st.track_unlocks}")
    check(st.parity_err == 0 and st.frame_err == 0,
          f"receiver errors: parity {st.parity_err}, coding {st.frame_err}")
    per = st.period / 65536.0
    div = 2 if st.rx_rate >= 4 else 1
    print(f"  info: rate {pr.RATE_NAME.get(st.rx_rate, '?')}, channel status {st.cs:010x} "
          f"(fs code {st.cs_fs_code:04b}), tracker period {per:.4f} clocks = "
          f"{st.clk_hz / per * div:.2f} Hz input rate at the nominal clock")
    a, b = track.longest(pr.T_STEREO, input_sel=n)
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
    else:
        print(f"  info: only {len(a)} gap-free samples, no tone analysis")
    if args.save:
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
    rates = [r.strip() for r in args.rates.split(",") if r.strip() and r.strip() != "keep"]
    if len(rates) > 1 or any(r not in RATE_CODE for r in rates):
        print(f"--select takes at most one known rate with --rates, not {args.rates!r}")
        return 2
    if rates and not set_source(link, rates[0], args.ppm):
        return 1
    for c, v in (("W", args.wave), ("L", args.level), ("K", args.route)):
        if v is not None:
            link.send(c, v)
    link.send("I", n)
    st = link.wait_status(lambda s: s.input_sel == n, 2.0)
    if st is None:
        print(f"FAIL: input {n} not selected (no status record with input {n} within 2 s)")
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default=None, help=f"serial port (default: serial {SERIAL_NO}, else COM3)")
    ap.add_argument("--baud", type=int, default=6_000_000)
    sel = ap.add_mutually_exclusive_group()
    sel.add_argument("--input", type=int, choices=(1, 2, 3), default=3,
                     help="test this input: 1 = J6-1 (row 1), 2 = J6-7 (row 2), 3 = internal "
                          "generator (default)")
    sel.add_argument("--select", type=int, choices=(1, 2, 3), default=None,
                     help="only select this input and leave it selected (no checks)")
    ap.add_argument("--wave", type=int, choices=range(6), default=None,
                    help="with --select: generator waveform (0 dual sine, 1 sine, 2 sweep, "
                         "3 white, 4 pink, 5 silence)")
    ap.add_argument("--level", type=int, choices=range(128), default=None, metavar="0..127",
                    help="with --select: generator attenuation, dB")
    ap.add_argument("--route", type=int, choices=range(4), default=None,
                    help="with --select: generator channels (1 A, 2 B, 3 both)")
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
                    help="after each rate: generator waveform checks (default on; input 3)")
    ap.add_argument("--glitches", type=int, default=10, help="glitches injected per rate")
    ap.add_argument("--freq-tol", type=float, default=2.0, help="ppm")
    ap.add_argument("--period-tol", type=float, default=20.0, help="ppm")
    ap.add_argument("--level-tol", type=float, default=0.1, help="dB")
    ap.add_argument("--monitor", type=float, default=None,
                    help="only print status for N seconds (after --select, if given)")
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
    if link.status.version != pr.ST_VERSION:
        print(f"FAIL: status format version {link.status.version}, expected {pr.ST_VERSION} "
              f"(an old bitstream? load max1000/quartus/output_files/eq_max1000.sof)")
        return 2
    if args.select is not None:
        return select_only(link, args)
    if any(v is not None for v in (args.wave, args.level, args.route)):
        print("--wave, --level and --route need --select")
        return 2
    if args.monitor is not None:
        link.verbose = True
        link.pump(args.monitor)
        return 0

    if args.input != 3:
        given = [o for o, v in (("--rates", args.rates != "keep"), ("--ppm", args.ppm is not None))
                 if v]
        if given:
            print(f"note: {', '.join(given)} apply to input 3 only; ignored")
        print("note: --robust and --gen apply to input 3 only")
        ok = run_external(link, args.input, args)
        print(f"== summary: input {args.input} {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1

    # test mode: the internal generator, in a known state
    for c, v in (("I", 3), ("W", pr.WAVE_DUAL), ("L", 0), ("K", 3)):
        link.send(c, v)
    if link.wait_status(lambda s: s.input_sel == pr.INPUT_GEN, 2.0) is None:
        print("FAIL: input 3 not selected (no status record with input 3 within 2 s)")
        return 1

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
