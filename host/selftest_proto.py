"""Protocol of the board core's UART ports (rtl/system/eq_board_core.vhd) on the Cmod A7.
Spec: docs/uart-link.md (sections "Link", "Commands" and "Record format").

Two command ports with equal rights: the USB UART (FT2232H, the PC) and the control port
(DIP pins 4 `ctl_txd` and 5 `ctl_rxd`, to the XIAO ESP32C6). Both run 8N1 at one baud
rate (1 Mbaud) and both receive the same bytes: one transmitter drives both TX pins.

FPGA -> hosts packets:

    A5 5A type seq len payload[len] crc_hi crc_lo

CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, MSB first) over type..payload.

    'T' (0x54) status, len 63, format version 5 (see Status.parse); sent every 4096
               outputs (85 ms) and after each 'T' command (then flagged `requested`).
               Version 1 (len 42), 2 and 3 (len 57) and 4 (len 62) records are parsed
               too, so the host can report the version mismatch.

    'V' (0x56) board sensors, len 28 (see Sensors), only in answer to a 'V' command;
               its own sequence counter. Format versions 1 and 2 (len 24) are parsed too.

Format versions 1 and 2 also sent the 48 kHz output as audio packets ('S', 'A', 'B');
version 3 has none: the audio is checked on a recording of the S/PDIF output
(juli.py). Their bytes are skipped like any other unknown data.

Hosts -> FPGA commands (either port): 5A cmd d0 d1 d2 d3 chk, chk = ~(cmd + d0 + d1 + d2 +
d3) & 0xFF; d = d0 | d1 << 8 | d2 << 16 | d3 << 24. Rejected commands and checksum
errors count in cmd_bad; frames with a good checksum count per port (frames_p1/_p2).
    'I' d = input: 1 Pmod JA-1 (the optical board), 2 DIP pin 21 (the coax input), 3 the
        internal generator (test mode); every switch holds the receiver's line low for
        2^12 clocks (45.2 us at 90.625 MHz), so it re-acquires
    'R' d0 = internal source rate code (0 off, 1..5 = 32 / 44.1 / 48 / 88.2 / 96 kHz);
        also loads that rate's generator defaults (k_a, k_b, F, sweep)
    'U' d = internal source NCO increment (UI rate = inc / 2^32 * clk)
    'T' send a status record now (flagged `requested`; to both ports)
    'V' send a board sensor packet now (to both ports)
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
  EQ (eq_upload() builds the frames): the Cmod A7's IIR EQ (rtl/eq/,
  docs/eq-iir-design.md, model.eq_iir). The status record names it (eq_kind 1 =
  EQ_KIND_A7, eq_stage_log2); eq_model() and eq_bank_words() follow it, and for any
  other kind (0 was the retired MAX1000's EQ) eq_bank_words() is 0 and no upload is made.
    'A' start an upload into the bank not in use; d0 bit 0 = restart the filters (clear)
        when it goes live, d bits 7..4 = crossfade code (2^code samples), bits 31..16 =
        warm-up (x 16 samples) (model.eq_iir.start_data); 'A' is rejected while a change
        runs (eq_change)
    'D' d = the next coefficient word; a whole bank is eq_bank_words() words in address
        order (model.eq_iir.bank_image()); rejected (and the upload closed) without an
        open upload or beyond the bank
    'X' d = CRC-32 (zlib) of the words: the upload goes live if it is complete, the CRC
        matches and no change runs, otherwise it is rejected and nothing changes
    'Y' d0 bit 0 = EQ bypass (the output is the input times the gain word; on after
        reset), d bits 7..4 = crossfade code; rejected while a change runs
"""

from __future__ import annotations

import math
import struct
import zlib
from dataclasses import dataclass, field

SYNC = b"\xA5\x5A"
T_STATUS = 0x54
LEN_STATUS = 63
LEN_STATUS_V4 = 62      # format version 4 (no EQ kind byte)
LEN_STATUS_V3 = 57      # format versions 2 and 3
LEN_STATUS_V1 = 42      # status record of format version 1 (old self-test bitstream)
T_SENS = 0x56
LEN_SENS = 28           # sensor packet, format 3
LEN_SENS_V2 = 24        # formats 1 and 2 (no build identifier)
LEN_OK = {T_STATUS: (LEN_STATUS, LEN_STATUS_V4, LEN_STATUS_V3, LEN_STATUS_V1),
          T_SENS: (LEN_SENS, LEN_SENS_V2)}
ST_VERSION = 5
EQ_KIND_A7 = 1          # status eq_kind: the Cmod A7's EQ (0 was the retired MAX1000's)
BAUD = 1_000_000
RATE_HZ = {0: 0, 1: 32000, 2: 44100, 3: 48000, 4: 88200, 5: 96000}
RATE_NAME = {0: "off", 1: "32k", 2: "44.1k", 3: "48k", 4: "88.2k", 5: "96k"}
# IEC 60958-3 consumer fs code (channel-status bits 24..27, bit 24 = LSB here)
CS_FS = {32000: 0b0011, 44100: 0b0000, 48000: 0b0010, 88200: 0b1000, 96000: 0b1010}
SINE_AMP = 7476354          # rtl/testgen/testgen_tables_pkg.vhd TG_SINE_AMP (-1 dBFS)
PHASE_POINTS = 4096
INPUT_JA1, INPUT_DIP21, INPUT_GEN = 1, 2, 3     # optical board, coax input, generator
INPUT_NAME = {1: "JA-1", 2: "DIP 21", 3: "gen"}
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


def eq_crc(words) -> int:
    """The 'X' value for an upload: zlib's CRC-32 over the words as little-endian bytes."""
    return zlib.crc32(b"".join((w & 0xFFFFFFFF).to_bytes(4, "little") for w in words))


def eq_model(kind: int):
    """The model module of an EQ kind (status eq_kind): model.eq_iir for EQ_KIND_A7;
    ValueError for any other kind."""
    if kind == EQ_KIND_A7:
        from model import eq_iir  # noqa: PLC0415
        return eq_iir
    raise ValueError(f"unknown EQ kind {kind}")


def eq_bank_words(kind: int, stage_log2: int) -> int:
    """Words in one upload: 2 x 8 per stage and channel (two words per 48-bit
    coefficient), 2^(stage_log2 + 5); 0 for any kind but EQ_KIND_A7 (no upload)."""
    return 1 << (stage_log2 + 5) if kind == EQ_KIND_A7 else 0


def eq_upload(words, start: int = 0, n_words: int | None = None) -> bytes:
    """The frames that load a whole EQ bank and commit it: 'A' with data `start` (bit 0
    = clear; model.eq_iir.start_data), one 'D' per word, 'X'. n_words: the bank size
    the board expects (eq_bank_words), checked if given; 0 (an EQ this host does not
    know) is refused."""
    if n_words == 0:
        raise ValueError("the board's EQ kind is unknown (0 words per upload): no upload")
    if n_words is not None and len(words) != n_words:
        raise ValueError(f"an upload is {n_words} words, got {len(words)}")
    return (command("A", int(start)) + b"".join(command("D", w) for w in words)
            + command("X", eq_crc(words)))


@dataclass
class Status:
    seq: int
    rx_locked: bool
    track_locked: bool
    muted: bool
    src_on: bool
    requested: bool        # this record answers a 'T' command
    rx_rate: int
    src_rate: int
    period: int            # tracker input period, clocks * 2^16
    parity_err: int
    frame_err: int
    rx_unlocks: int
    track_unlocks: int
    frames_p1: int         # command frames taken from port 1 (USB), mod 256
    frames_p2: int         # from port 2 (control port, XIAO), mod 256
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
    input_sel: int         # 1 = JA-1 (optical), 2 = DIP 21 (coax), 3 = generator
    act1: bool             # an edge on JA-1 in the last 2^16 clocks (0.72 ms)
    act2: bool             # an edge on DIP 21
    wave: int              # generator waveform (WAVE_*)
    route_a: bool          # generator channel A on
    route_b: bool
    atten: int             # generator attenuation, dB
    f_inc: int             # generator sine phase increment
    sw_step: int           # sweep step
    sw_lo: int             # sweep edges, Q5.11
    sw_hi: int
    sw_count: int          # sweeps started, mod 256
    eq_bypass: bool        # EQ bypass (format 4)
    eq_bank: int           # EQ active coefficient bank
    eq_open: bool          # an EQ upload is open
    eq_crc: int            # CRC-32 of the active bank's upload (0: none since reset)
    eq_commits: int        # EQ commits accepted, mod 256
    eq_stage_log2: int     # log2 of the EQ's biquads per channel (format 5; 4 before)
    eq_kind: int           # EQ_KIND_A7 (0 before format 5, and from the retired MAX1000)
    eq_change: bool        # a crossfaded change is pending or running

    @classmethod
    def parse(cls, seq: int, p: bytes) -> "Status":
        """Parse a status payload. Older records are parsed with the version 5 layout
        (missing bytes read as 0): version 1 (42 bytes: bytes 0..41 as in version 5),
        version 2 (byte 0 b5..4 the stream mode, bytes 14..15 audio drops), version 3
        (57 bytes, no EQ fields) and version 4 (62 bytes, no byte 62: read as
        stage_log2 4 and kind 0, the retired MAX1000's EQ); `version` tells the caller."""
        f, r = p[0], p[1]
        e = p[62] if len(p) > 62 else 4            # before version 5: kind 0, 16 biquads
        if len(p) < LEN_STATUS:
            p = bytes(p) + bytes(LEN_STATUS - len(p))
        return cls(
            seq=seq,
            rx_locked=bool(f & 1), track_locked=bool(f & 2), muted=bool(f & 4),
            src_on=bool(f & 8), requested=bool(f & 0x10),
            rx_rate=r & 7, src_rate=(r >> 4) & 7,
            period=struct.unpack_from("<I", p, 2)[0],
            parity_err=struct.unpack_from("<H", p, 6)[0],
            frame_err=struct.unpack_from("<H", p, 8)[0],
            rx_unlocks=struct.unpack_from("<H", p, 10)[0],
            track_unlocks=struct.unpack_from("<H", p, 12)[0],
            frames_p1=p[14], frames_p2=p[15],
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
            eq_bypass=bool(f & 0x20), eq_bank=(f >> 6) & 1, eq_open=bool(f & 0x80),
            eq_crc=struct.unpack_from("<I", p, 57)[0],
            eq_commits=p[61],
            eq_stage_log2=e & 7, eq_kind=(e >> 3) & 1, eq_change=bool(e & 0x10),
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

    @property
    def out_div(self) -> int:
        """System clocks per output sample: the clock is a multiple of 48 kHz by design
        (1888 at 90.625 MHz in clock plan D; 2048 at 98.3 MHz in the Cmod A7's 12 MHz
        bring-up build), so the nominal clock in the record gives it."""
        return round(self.clk_hz / 48000)

    def inc_cycles_per_output(self, inc: int) -> float:
        """Exact output tone of the internal source for a phase increment inc (cycles per
        frame * 2^32): cycles per 48 kHz output sample (source and output share the
        clock: inc / 2^32 per frame, ui_inc / 2^32 / 128 frames per clock, out_div
        clocks per output: inc * ui_inc * out_div / 2^71)."""
        return inc * self.ui_inc * self.out_div / 2.0 ** 71

    def tone_cycles_per_output(self, k: int) -> float:
        """The same for the dual sine's step k (inc = k << 20): k * ui_inc * out_div /
        2^51."""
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
                f"drop {self.status_drops} ovf {self.fifo_ovf} "
                f"cmd {self.cmd_ok}/{self.cmd_bad} frames {self.frames_p1}/{self.frames_p2} "
                f"out {self.out_count} eq {'A7' if self.eq_kind == EQ_KIND_A7 else '?'}/"
                f"{1 << self.eq_stage_log2} {'BYPASS' if self.eq_bypass else 'on'} "
                f"bank {self.eq_bank} crc {self.eq_crc:08x} commits {self.eq_commits}"
                + (" open" if self.eq_open else "") + (" CHANGE" if self.eq_change else "")
                + (" (requested)" if self.requested else ""))


# The Cmod A7's divider in front of the XADC on DIP pins 15 and 16 (schematic R6/R12,
# R7/R13: 2.32 kohm over 1 kohm, 1 %): pin voltage = XADC input * 3.32.
DIP_AIN_DIVIDER = 3.32


# Clock plan D on the Cmod A7: the system clock is the 50 MHz oscillator X501 through a
# PLL; the sensor packet (format 2 on) counts the board's 12 MHz against it.
OSC_NOMINAL_HZ = 50_000_000
REF_NOMINAL_HZ = 12_000_000


def build_name(build_id: int) -> str | None:
    """The git commit in a build identifier (cmoda7/build.sh writes it into the
    bitstream): bits 27..0 = the hash's first 7 hex digits, bits 31..28 = 0xC clean, 0xD
    built with uncommitted changes. As git describe writes it ("0ec0e0e",
    "0ec0e0e-dirty"); None if there is none."""
    kind = build_id >> 28
    if kind not in (0xC, 0xD):
        return None
    return f"{build_id & 0xFFFFFFF:07x}" + ("-dirty" if kind == 0xD else "")


@dataclass
class Sensors:
    """A board sensor packet ('V'; cmoda7/rtl/cmoda7_sensors.vhd). Little-endian:

        0      b0 XADC results valid, b1 count valid, b2 the PLL is locked
        1      format version (3; 2 = without bytes 24..27; 1 = the Cmod A7's 12 MHz
               build, below)
        2..13  XADC result registers (12-bit result in bits 15..4): temperature,
               VCCINT, VCCAUX, VCCBRAM, VAUX4 (DIP pin 15), VAUX12 (DIP pin 16)
        14..17 the board's 12 MHz cycles in the last gate (version 1: the oscillator X501's)
        18..21 the gate, in system clock cycles
        22     PLL lock losses since configuration (mod 256; version 1: the trial PLL's,
               since reset)
        23     watchdog resets of the PLL since configuration (mod 256; version 1: 0)
        24..27 build identifier (build_name(); 0 before version 3)

    Versions 2 and 3 run on X501 (clock plan D), so the count compares the 12 MHz with X501:
    X501 = 12 MHz * gate / count * 50 MHz / clk_hz, with the 12 MHz as the reference.
    Version 1 ran on the 12 MHz and counted X501: X501 = count * clk_hz / gate.

    Conversions (AMD UG480, the 7-series XADC): temperature = code * 503.975 / 4096 -
    273.15 degC; supplies = code / 4096 * 3 V; auxiliary inputs = code / 4096 * 1 V
    (unipolar), times DIP_AIN_DIVIDER at the DIP pin. A pin voltage of 3.32 V or more
    reads as full scale (code 4095)."""
    seq: int
    xadc_ok: bool
    osc_ok: bool                # the count is valid (a gate completed)
    version: int
    raw: tuple                  # the six result registers, as read
    osc_count: int              # the count field (version 2 on: 12 MHz cycles)
    gate: int
    pll_locked: bool
    pll_losses: int
    payload: bytes              # the packet's payload as received
    wd_resets: int = 0
    build_id: int = 0

    @classmethod
    def parse(cls, seq: int, p: bytes) -> "Sensors":
        return cls(seq=seq, xadc_ok=bool(p[0] & 1), osc_ok=bool(p[0] & 2), version=p[1],
                   raw=struct.unpack_from("<6H", p, 2),
                   osc_count=struct.unpack_from("<I", p, 14)[0],
                   gate=struct.unpack_from("<I", p, 18)[0],
                   pll_locked=bool(p[0] & 4), pll_losses=p[22], wd_resets=p[23],
                   build_id=struct.unpack_from("<I", p, 24)[0] if len(p) >= LEN_SENS else 0,
                   payload=bytes(p))

    @property
    def build(self) -> str | None:
        return build_name(self.build_id)

    @property
    def counts_ref(self) -> bool:
        """The count is the 12 MHz's (version 2 on), not X501's (version 1)."""
        return self.version >= 2

    def code(self, i: int) -> int:
        return self.raw[i] >> 4

    @property
    def temp_c(self) -> float:
        return self.code(0) * 503.975 / 4096 - 273.15

    @property
    def vccint(self) -> float:
        return self.code(1) / 4096 * 3.0

    @property
    def vccaux(self) -> float:
        return self.code(2) / 4096 * 3.0

    @property
    def vccbram(self) -> float:
        return self.code(3) / 4096 * 3.0

    def dip_v(self, pin: int) -> float:
        """Voltage on DIP pin 15 or 16, through the board's divider."""
        return self.code(4 if pin == 15 else 5) / 4096 * DIP_AIN_DIVIDER

    def dip_full_scale(self, pin: int) -> bool:
        return self.code(4 if pin == 15 else 5) >= 4095

    def osc_hz(self, clk_hz: float) -> float:
        """X501's frequency: version 1 counted it against the system clock (clk_hz,
        from the 12 MHz); version 2 counts the 12 MHz against the system clock (from
        X501), with the 12 MHz as the reference."""
        if not self.gate or not self.osc_count:
            return float("nan") if self.counts_ref or not self.gate else 0.0
        if self.counts_ref:
            return REF_NOMINAL_HZ * self.gate / self.osc_count * OSC_NOMINAL_HZ / clk_hz
        return self.osc_count * clk_hz / self.gate

    def ref_hz(self, clk_hz: float) -> float:
        """Version 2: the 12 MHz measured against the nominal system clock."""
        return self.osc_count * clk_hz / self.gate if self.gate else float("nan")

    def line(self, clk_hz: float) -> str:
        def pin(n):
            return (f">= {DIP_AIN_DIVIDER:.2f} V (full scale)" if self.dip_full_scale(n)
                    else f"{self.dip_v(n):.3f} V")
        x = (f"temp {self.temp_c:.1f} C, VCCINT {self.vccint:.3f} V, VCCAUX "
             f"{self.vccaux:.3f} V, VCCBRAM {self.vccbram:.3f} V, DIP 15 {pin(15)}, "
             f"DIP 16 {pin(16)}") if self.xadc_ok else "XADC not read yet"
        if not self.osc_ok:
            o = "not counted yet"
        elif self.counts_ref:
            o = (f"12 MHz {self.ref_hz(clk_hz) / 1e6:.6f} MHz by the X501 clock "
                 f"({self.osc_count} cycles in {self.gate} clocks) -> oscillator "
                 f"{self.osc_hz(clk_hz) / 1e6:.6f} MHz")
        else:
            o = (f"oscillator {self.osc_hz(clk_hz) / 1e6:.6f} MHz ({self.osc_count} cycles "
                 f"in {self.gate} clocks)")
        if self.counts_ref:
            pll = (f"PLL {'locked' if self.pll_locked else 'NOT locked'}, "
                   f"{self.pll_losses} lock losses, {self.wd_resets} watchdog resets")
        else:
            pll = (f"PLL on it {'locked' if self.pll_locked else 'NOT locked'}, "
                   f"{self.pll_losses} lock losses")
        return f"#{self.seq:3d} sensors: {x}; {o}; {pll}; build {self.build or 'unknown'}"


@dataclass
class Parser:
    """Incremental packet parser with resynchronisation. feed() returns the status
    records; sensor packets ('V') go to `sensors` instead (oldest first)."""
    buf: bytearray = field(default_factory=bytearray)
    sensors: list = field(default_factory=list)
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
            if kind == T_SENS:
                self.sensors.append(Sensors.parse(seq, body[3:]))
                del self.sensors[:-64]
            else:
                out.append(Status.parse(seq, body[3:]))
            self.synced = True
            self.n_packets += 1
            i = end
        del b[:i]
        return out
