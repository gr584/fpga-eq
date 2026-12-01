"""Stream protocol of the MAX1000 self-test (max1000/rtl/selftest_core.vhd).

FPGA -> PC packets (UART 8N1):

    A5 5A type seq len payload[len] crc_hi crc_lo

CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, MSB first) over type..payload.

    'S' (0x53) stereo audio, len 97: 16 x (A, B) 24-bit little-endian signed, flags
    'A' / 'B'  mono audio,  len 49: 16 x 24-bit little-endian signed, flags
               flags: b0 a sample in the packet was muted, b1 rx locked, b2 tracker
               locked, b3 source on (b1..b3 at the last sample)
    'T' (0x54) status, len 42 (see Status.parse)

Audio packets carry consecutive output samples; seq (8 bit) advances by one per audio
packet, also for one the FPGA had to drop (FIFO full), so a gap in seq = lost samples.

PC -> FPGA commands: 5A cmd d0 d1 d2 d3 chk, chk = ~(cmd + d0 + d1 + d2 + d3) & 0xFF.
    'R' d0 = source rate code (0 off, 1..5 = 32 / 44.1 / 48 / 88.2 / 96 kHz)
    'U' d0..d3 = source NCO increment (little-endian; UI rate = inc / 2^32 * clk)
    'M' d0 = stream mode (0 stereo, 1 A only, 2 B only, 3 status only)
    'C' clear the error counters
    'N' d0 bit 0 = the source sends channel-status bit 1 (non-audio): output must mute
    'G' one glitch (line inverted for 2 clocks = one coding violation) on the source line
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

SYNC = b"\xA5\x5A"
T_STEREO, T_MONO_A, T_MONO_B, T_STATUS = 0x53, 0x41, 0x42, 0x54
LEN = {T_STEREO: 97, T_MONO_A: 49, T_MONO_B: 49, T_STATUS: 42}
FRAMES = 16
RATE_HZ = {0: 0, 1: 32000, 2: 44100, 3: 48000, 4: 88200, 5: 96000}
RATE_NAME = {0: "off", 1: "32k", 2: "44.1k", 3: "48k", 4: "88.2k", 5: "96k"}
# IEC 60958-3 consumer fs code (channel-status bits 24..27, bit 24 = LSB here)
CS_FS = {32000: 0b0011, 44100: 0b0000, 48000: 0b0010, 88200: 0b1000, 96000: 0b1010}
SINE_AMP = 7476354          # max1000/rtl/selftest_sine_pkg.vhd (-1 dBFS)
PHASE_POINTS = 4096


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

    @classmethod
    def parse(cls, seq: int, p: bytes) -> "Status":
        f, r = p[0], p[1]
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

    def tone_cycles_per_output(self, k: int) -> float:
        """Exact output tone: cycles per 48 kHz output sample (source and output share
        the clock: k / 4096 per frame, ui_inc / 2^32 * clk / 128 frames per clock,
        clk / 2048 outputs per clock)."""
        return k * self.ui_inc / 2.0 ** 40

    def line(self) -> str:
        per = self.period / 65536.0
        exp = self.expected_period()
        ppm = (per / exp - 1) * 1e6 if self.period and self.ui_inc else float("nan")
        return (f"#{self.seq:3d} src {RATE_NAME.get(self.src_rate, '?'):>5} "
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
        return cls(seq, kind, a, b, bool(fl & 1), bool(fl & 2), bool(fl & 4), bool(fl & 8))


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
            if LEN.get(kind) != ln:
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
    """Joins audio packets into runs of consecutive, unmuted samples."""
    last_seq: int | None = None
    lost_packets: int = 0
    muted_packets: int = 0
    packets: int = 0
    runs: list = field(default_factory=list)     # list of [a_list, b_list, kind]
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
        if self._cur is None or self._cur[2] != p.kind:
            self._cur = [[], [], p.kind]
            self.runs.append(self._cur)
        self._cur[0].append(p.a)
        self._cur[1].append(p.b)

    def longest(self, kind: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        """(a, b) of the longest run (of packets of `kind`, if given)."""
        runs = [r for r in self.runs if kind is None or r[2] == kind]
        if not runs:
            return np.zeros(0), np.zeros(0)
        r = max(runs, key=lambda r: len(r[0]))
        return np.concatenate(r[0]), np.concatenate(r[1])
