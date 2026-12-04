"""Stream protocol of the MAX1000 UART link (max1000/rtl/max1000_core.vhd).

FPGA -> PC packets (UART 8N1):

    A5 5A type seq len payload[len] crc_hi crc_lo

CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, MSB first) over type..payload.

    'S' (0x53) stereo audio, len 97: 16 x (A, B) 24-bit little-endian signed, flags
    'A' / 'B'  mono audio,  len 49: 16 x 24-bit little-endian signed, flags
               flags: b0 a sample in the packet was muted, b1 rx locked, b2 tracker
               locked, b3 internal source on (b1..b3 at the last sample), b4 sweep
               start (the generator started a sweep since the previous flags byte;
               it leads the matching output sample by the ASRC delay, ~40 input
               samples, plus up to one packet), b6..5 selected input
    'T' (0x54) status, len 57, format version 2 (see Status.parse); a version 1 record
               (len 42, the old self-test bitstream) is parsed too, so the host can
               report the version mismatch

Audio packets carry consecutive output samples; seq (8 bit) advances by one per audio
packet, also for one the FPGA had to drop (FIFO full), so a gap in seq = lost samples.

PC -> FPGA commands: 5A cmd d0 d1 d2 d3 chk, chk = ~(cmd + d0 + d1 + d2 + d3) & 0xFF;
d = d0 | d1 << 8 | d2 << 16 | d3 << 24. Rejected commands count in cmd_bad.
    'I' d = input: 1 J6-1 (row 1), 2 J6-7 (row 2), 3 the internal generator (test mode);
        every switch holds the receiver's line low for 41.7 us, so it re-acquires
    'R' d0 = internal source rate code (0 off, 1..5 = 32 / 44.1 / 48 / 88.2 / 96 kHz);
        also loads that rate's generator defaults (k_a, k_b, F, sweep)
    'U' d = internal source NCO increment (UI rate = inc / 2^32 * clk)
    'M' d0 = stream mode (0 stereo, 1 A only, 2 B only, 3 status only)
    'C' clear the error counters
    'N' d0 bit 0 = the internal source sends channel-status bit 1 (non-audio)
    'G' one glitch (line inverted for 2 clocks = one coding violation) on the internal
        source line
  generator (rtl/testgen; settings apply from the next frame):
    'W' d = waveform 0 dual sine, 1 sine, 2 log sweep, 3 white noise, 4 pink noise,
        5 silence; restarts the waveform (also when unchanged)
    'F' d < 2^31: sine phase increment (f = d / 2^32 * fs; sine_inc())
    'L' d <= 127: attenuation in dB (0 = native level)
    'S' 1 <= d < 2^24: sweep step (2^-35 octave of phase increment per frame; sweep_step())
    'E' d = lo | hi << 16 (edges()): sweep edges, Q5.11 log2 of the phase increment,
        28672 <= lo < hi <= 63487 (sweep_q11())
    'K' d <= 3: channels on (bit 0 A, bit 1 B; an off channel sends 0)
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

import numpy as np

SYNC = b"\xA5\x5A"
T_STEREO, T_MONO_A, T_MONO_B, T_STATUS = 0x53, 0x41, 0x42, 0x54
LEN = {T_STEREO: 97, T_MONO_A: 49, T_MONO_B: 49, T_STATUS: 57}
LEN_STATUS_V1 = 42      # status record of format version 1 (old self-test bitstream)
LEN_OK = {**{k: (v,) for k, v in LEN.items()}, T_STATUS: (LEN[T_STATUS], LEN_STATUS_V1)}
ST_VERSION = 2
FRAMES = 16
RATE_HZ = {0: 0, 1: 32000, 2: 44100, 3: 48000, 4: 88200, 5: 96000}
RATE_NAME = {0: "off", 1: "32k", 2: "44.1k", 3: "48k", 4: "88.2k", 5: "96k"}
# IEC 60958-3 consumer fs code (channel-status bits 24..27, bit 24 = LSB here)
CS_FS = {32000: 0b0011, 44100: 0b0000, 48000: 0b0010, 88200: 0b1000, 96000: 0b1010}
SINE_AMP = 7476354          # rtl/testgen/testgen_tables_pkg.vhd TG_SINE_AMP (-1 dBFS)
PHASE_POINTS = 4096
INPUT_J6_1, INPUT_J6_7, INPUT_GEN = 1, 2, 3
INPUT_NAME = {1: "J6-1", 2: "J6-7", 3: "gen"}
WAVE_DUAL, WAVE_SINE, WAVE_SWEEP, WAVE_WHITE, WAVE_PINK, WAVE_SILENCE = range(6)
WAVE_NAME = {0: "dual", 1: "sine", 2: "sweep", 3: "white", 4: "pink", 5: "silence"}
SW_LO_MIN, SW_HI_MAX = 28672, 63487     # sweep edges, Q5.11 (14.0 .. 31.0 - 2^-11)
WHITE_RMS_DBFS = -10.79                 # white noise at 0 dB attenuation (our estimate)


def sine_inc(f: float, fs: float) -> int:
    """'F' value for a sine of f Hz at frame rate fs."""
    return int(round(f / fs * 2 ** 32))


def sweep_q11(f: float, fs: float) -> int:
    """Sweep edge for f Hz at frame rate fs: log2 of the phase increment, Q5.11."""
    return int(round(math.log2(f * 2 ** 32 / fs) * 2048))


def sweep_step(lo: int, hi: int, seconds: float, fs: float) -> int:
    """'S' value for a sweep from edge lo to hi lasting `seconds` at frame rate fs."""
    return max(1, int(round((hi - lo) * 2 ** 24 / (seconds * fs))))


def edges(lo: int, hi: int) -> int:
    """'E' value."""
    return lo | hi << 16


def crc16(data: bytes, crc: int = 0xFFFF) -> int:
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def command(cmd: str, value: int = 0) -> bytes:
    d = struct.pack("<I", value & 0xFFFFFFFF)
    body = bytes([ord(cmd)]) + d
    return b"\x5A" + body + bytes([(~sum(body)) & 0xFF])


@dataclass
class Status:
    seq: int
    rx_locked: bool
    track_locked: bool
    muted: bool
    src_on: bool
    mode: int
    rx_rate: int
    src_rate: int
    period: int            # tracker input period, clocks * 2^16
    parity_err: int
    frame_err: int
    rx_unlocks: int
    track_unlocks: int
    audio_drops: int
    cs: int                # received channel status bits 0..39
    ui_inc: int
    k_a: int
    k_b: int
    out_count: int
    cmd_ok: int
    cmd_bad: int
    status_drops: int
    fifo_ovf: int
    version: int
    clk_hz: int
    input_sel: int         # 1 = J6-1, 2 = J6-7, 3 = generator
    act1: bool             # an edge on J6-1 in the last 0.67 ms
    act2: bool             # an edge on J6-7
    wave: int              # generator waveform (WAVE_*)
    route_a: bool          # generator channel A on
    route_b: bool
    atten: int             # generator attenuation, dB
    f_inc: int             # generator sine phase increment
    sw_step: int           # sweep step
    sw_lo: int             # sweep edges, Q5.11
    sw_hi: int
    sw_count: int          # sweeps started, mod 256

    @classmethod
    def parse(cls, seq: int, p: bytes) -> "Status":
        """Parse a status payload. A version 1 record (42 bytes: bytes 0..41 as in
        version 2) is accepted too; its version 2 fields (input selection, generator
        state) are then 0, and `version` tells the caller."""
        f, r = p[0], p[1]
        if len(p) < LEN[T_STATUS]:
            p = bytes(p) + bytes(LEN[T_STATUS] - len(p))
        return cls(
            seq=seq,
            rx_locked=bool(f & 1), track_locked=bool(f & 2), muted=bool(f & 4),
            src_on=bool(f & 8), mode=(f >> 4) & 3,
            rx_rate=r & 7, src_rate=(r >> 4) & 7,
            period=struct.unpack_from("<I", p, 2)[0],
            parity_err=struct.unpack_from("<H", p, 6)[0],
            frame_err=struct.unpack_from("<H", p, 8)[0],
            rx_unlocks=struct.unpack_from("<H", p, 10)[0],
            track_unlocks=struct.unpack_from("<H", p, 12)[0],
            audio_drops=struct.unpack_from("<H", p, 14)[0],
            cs=int.from_bytes(p[16:21], "little"),
            ui_inc=struct.unpack_from("<I", p, 21)[0],
            k_a=struct.unpack_from("<H", p, 25)[0],
            k_b=struct.unpack_from("<H", p, 27)[0],
            out_count=struct.unpack_from("<I", p, 29)[0],
            cmd_ok=p[33], cmd_bad=p[34], status_drops=p[35], fifo_ovf=p[36], version=p[37],
            clk_hz=struct.unpack_from("<I", p, 38)[0],
            input_sel=p[42] & 3, act1=bool(p[42] & 0x10), act2=bool(p[42] & 0x20),
            wave=p[43] & 7, route_a=bool(p[43] & 0x10), route_b=bool(p[43] & 0x20),
            atten=p[44],
            f_inc=struct.unpack_from("<I", p, 45)[0],
            sw_step=int.from_bytes(p[49:52], "little"),
            sw_lo=struct.unpack_from("<H", p, 52)[0],
            sw_hi=struct.unpack_from("<H", p, 54)[0],
            sw_count=p[56],
        )

    @property
    def cs_fs_code(self) -> int:
        return (self.cs >> 24) & 0xF

    def expected_period(self) -> float:
        """Exact period in clocks of the tracker's input samples, from the source NCO
        increment (88.2 / 96 kHz pass the 2:1 half-band decimator first)."""
        if not self.ui_inc:
            return float("nan")
        return 128.0 * 2.0 ** 32 / self.ui_inc * (2 if self.src_rate >= 4 else 1)

    def frame_rate(self) -> float:
        """Exact internal source frame rate in Hz of the nominal clock (clk_hz)."""
        return self.ui_inc / 2.0 ** 32 * self.clk_hz / 128

    def inc_cycles_per_output(self, inc: int) -> float:
        """Exact output tone of the internal source for a phase increment inc (cycles per
        frame * 2^32): cycles per 48 kHz output sample (source and output share the
        clock: inc / 2^32 per frame, ui_inc / 2^32 * clk / 128 frames per clock,
        clk / 2048 outputs per clock)."""
        return inc * self.ui_inc / 2.0 ** 60

    def tone_cycles_per_output(self, k: int) -> float:
        """The same for the dual sine's step k (inc = k << 20): k * ui_inc / 2^40."""
        return self.inc_cycles_per_output(k << 20)

    def line(self) -> str:
        per = self.period / 65536.0
        exp = self.expected_period()
        ppm = (per / exp - 1) * 1e6 if self.period and self.ui_inc else float("nan")
        act = ("1" if self.act1 else "-") + ("2" if self.act2 else "-")
        return (f"#{self.seq:3d} in {self.input_sel} ({INPUT_NAME.get(self.input_sel, '?')}, "
                f"activity {act}) gen {WAVE_NAME.get(self.wave, '?')} "
                f"src {RATE_NAME.get(self.src_rate, '?'):>5} "
                f"rx {'L' if self.rx_locked else '-'} {RATE_NAME.get(self.rx_rate, '?'):>5} "
                f"trk {'L' if self.track_locked else '-'} {'MUTED' if self.muted else 'live '} "
                f"period {per:9.3f} clk ({ppm:+7.2f} ppm vs NCO) "
                f"cs {self.cs:010x} par {self.parity_err} frm {self.frame_err} "
                f"unl rx {self.rx_unlocks} trk {self.track_unlocks} "
                f"drop {self.audio_drops}/{self.status_drops} ovf {self.fifo_ovf} "
                f"cmd {self.cmd_ok}/{self.cmd_bad} out {self.out_count}")


@dataclass
class Audio:
    seq: int
    kind: int
    a: np.ndarray          # channel A samples (empty for mono B)
    b: np.ndarray
    muted: bool
    rx_locked: bool
    track_locked: bool
    src_on: bool
    sweep_start: bool      # the generator started a sweep since the previous audio packet
    input_sel: int         # selected input at the last sample

    @classmethod
    def parse(cls, kind: int, seq: int, p: bytes) -> "Audio":
        fl = p[-1]
        raw = np.frombuffer(p[:-1], dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = raw[:, 0] | (raw[:, 1] << 8) | (raw[:, 2] << 16)
        v = np.where(v & 0x800000, v - (1 << 24), v)
        empty = np.zeros(0, dtype=np.int32)
        if kind == T_STEREO:
            a, b = v[0::2], v[1::2]
        elif kind == T_MONO_A:
            a, b = v, empty
        else:
            a, b = empty, v
        return cls(seq, kind, a, b, bool(fl & 1), bool(fl & 2), bool(fl & 4), bool(fl & 8),
                   bool(fl & 0x10), (fl >> 5) & 3)


@dataclass
class Parser:
    """Incremental packet parser with resynchronisation."""
    buf: bytearray = field(default_factory=bytearray)
    n_bytes: int = 0
    n_packets: int = 0
    crc_errors: int = 0
    skipped: int = 0            # bytes discarded while searching for a valid packet
    synced: bool = False        # a valid packet has been seen

    def feed(self, data: bytes) -> list:
        self.buf += data
        self.n_bytes += len(data)
        out = []
        b = self.buf
        i = 0
        while True:
            j = b.find(SYNC, i)
            if j < 0:
                # keep a trailing A5 that may start the next sync
                keep = 1 if len(b) and b[-1] == 0xA5 else 0
                self.skipped += len(b) - i - keep
                i = len(b) - keep
                break
            self.skipped += j - i
            i = j
            if len(b) - i < 5:
                break
            kind, seq, ln = b[i + 2], b[i + 3], b[i + 4]
            if ln not in LEN_OK.get(kind, ()):
                i += 1
                self.skipped += 1
                continue
            end = i + 5 + ln + 2
            if len(b) < end:
                break
            body = bytes(b[i + 2:i + 5 + ln])
            crc = (b[end - 2] << 8) | b[end - 1]
            if crc16(body) != crc:
                if self.synced:
                    self.crc_errors += 1
                i += 1
                self.skipped += 1
                continue
            payload = body[3:]
            out.append(Status.parse(seq, payload) if kind == T_STATUS
                       else Audio.parse(kind, seq, payload))
            self.synced = True
            self.n_packets += 1
            i = end
        del b[:i]
        return out


@dataclass
class AudioTrack:
    """Joins audio packets into runs of consecutive, unmuted samples (of one packet kind
    and one selected input)."""
    last_seq: int | None = None
    lost_packets: int = 0
    muted_packets: int = 0
    packets: int = 0
    runs: list = field(default_factory=list)     # list of [a_list, b_list, kind, input]
    _cur: list | None = None

    def add(self, p: Audio) -> None:
        self.packets += 1
        if self.last_seq is not None:
            gap = (p.seq - self.last_seq - 1) & 0xFF
            if gap:
                self.lost_packets += gap
                self._cur = None
        self.last_seq = p.seq
        if p.muted or not (p.rx_locked and p.track_locked):
            self.muted_packets += 1
            self._cur = None
            return
        if self._cur is None or self._cur[2] != p.kind or self._cur[3] != p.input_sel:
            self._cur = [[], [], p.kind, p.input_sel]
            self.runs.append(self._cur)
        self._cur[0].append(p.a)
        self._cur[1].append(p.b)

    def longest(self, kind: int | None = None,
                input_sel: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        """(a, b) of the longest run (of packets of `kind` and with `input_sel`, if given)."""
        runs = [r for r in self.runs if (kind is None or r[2] == kind)
                and (input_sel is None or r[3] == input_sel)]
        if not runs:
            return np.zeros(0), np.zeros(0)
        r = max(runs, key=lambda r: len(r[0]))
        return np.concatenate(r[0]), np.concatenate(r[1])
