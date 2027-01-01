"""Protocol of the board core's UART ports (rtl/system/eq_board_core.vhd) on the Cmod A7.
Spec: docs/uart-link.md (sections "Link", "Commands" and "Record format").

Two command ports with equal rights: the USB UART (FT2232H, the PC) and the control port
(DIP pins 4 `ctl_txd` and 5 `ctl_rxd`, to the XIAO ESP32C6). Both run 8N1 at one baud
rate (1 Mbaud) and both receive the same bytes: one transmitter drives both TX pins.

FPGA -> hosts packets:

    A5 5A type seq len payload[len] crc_hi crc_lo

CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, MSB first) over type..payload.

The only type is the status record 'T' (0x54), format 12, len 232 (Status, Sensors; the
layout is RECORD below), sent every 1024 outputs (21.3 ms) and after each 'T' command (then
flagged `requested`). All its fields are from the same instant. A 'T' that arrives while
a record is being sent is answered by the next one, right behind it; several such 'T's
share one answer, so count records, not answers.

Each record also carries one of the last 32 losses of the PLL's lock (LockLoss): the latest
in the first record after a reset, the one before it in the next, and so on, round and round.
LossLog puts them together again, so a host has them all after 32 records at most (0.7 s).

Payload byte 0 is the format version. A record of another length or version is not
decoded: the parser counts it (`wrong_format`), so a host can say that the FPGA and the
host don't match. `seq` counts the records sent: a gap means records lost on the way.

Hosts -> FPGA commands (either port): 5A cmd d0 d1 d2 d3 chk, chk = ~(cmd + d0 + d1 + d2 +
d3) & 0xFF; d = d0 | d1 << 8 | d2 << 16 | d3 << 24. Rejected commands and checksum
errors count in cmd_bad; frames with a good checksum count per port (frames_p1/_p2).
    'I' d = input: 1 the optical input, 2 DIP pin 21 (the coax input), 3 the
        internal generator (test mode); every switch holds the receiver's line low for
        2^12 clocks (45.2 us at 90.625 MHz), so it re-acquires.
        0x13 (INPUT_GEN_BYPASS): input 3 with the resampler bypassed. The source then runs at
        exactly 48 kHz, whatever 'R' and 'U' say, and the EQ gets the generator's samples bit
        for bit. Any other 'I', the button and a reset end it.
        Selecting input 3 (3 or 0x13, also when it is selected already) silences the
        generator: send 'L' and 'W' after it
    'R' d0 = internal source rate code (0 off, 1..5 = 32 / 44.1 / 48 / 88.2 / 96 kHz);
        also loads that rate's generator defaults (k_a, k_b, F, sweep); ends a sequence
    'U' d = internal source NCO increment (UI rate = inc / 2^32 * clk)
    'T' send a status record now (flagged `requested`; to both ports)
    'B' 1 <= d < 2^24: lock test, hold the board's PLL in reset for d cycles of CFGMCLK
        (about 15 ns each, Sensors.mon_hz()); the design then starts from its defaults, so
        nothing answers this command. More than 2^20 cycles sets off the watchdog too
    'C' clear the error and saturation counters and `late`
    'N' d0 bit 0 = the internal source sends channel-status bit 1 (non-audio)
    'G' one glitch (line inverted for 2 clocks = one coding violation) on the internal
        source line
    'i' auto idle: d = 1, the optical output goes dark after a minute without lock on the
        selected input (Status.opt_off) and comes back with the lock; d = 0 (after a reset): it
        always runs, like the coax output
    'M' mute: d bit 0 = on, bits 7..4 = fade code (the output fades in 2^code samples;
        mute_data(): MUTE_FADE); taken at any time. On after a reset (configuration, a lock
        loss, 'B'), with Status.mute_reset, until the first 'M'
  generator (rtl/testgen; settings apply from the next frame). Every waveform goes to silence
  after 2^24 frames (5.8 min at 48 kHz) without an accepted one of these commands:
    'W' d = waveform 0 dual sine, 1 sine, 2 log sweep, 3 white noise, 4 pink noise,
        5 silence, 6 impulses (one sample of 2^22, then every 64 * 'P' samples); restarts the
        waveform (also when unchanged). 7: the measurement sequence, once: a gap, then the
        segments of 'O', each a sweep ('E', 'S') faded in over 8192 samples and out over 256,
        with a gap after it, then silence. It needs 'L' >= 6 or the loud bit of 'O'; while it
        runs 'E', 'S', 'K', 'P', 'O' and an 'L' below 6 (unless loud) are rejected
    'P' 1 <= d <= 65535: gap and impulse period, in units of 64 samples (gap_units())
    'O' d = the sequence: 2 bits per segment, the first in b1..0, 1 = A, 2 = B, 3 = both, 0 =
        the end; b16 = loud (seq_options())
    'F' d < 2^31: sine phase increment (f = d / 2^32 * fs; sine_inc())
    'L' d <= 127: attenuation in dB (0 = native level)
    'S' 1 <= d < 2^24: sweep step (2^-35 octave of phase increment per frame; sweep_step())
    'E' d = lo | hi << 16 (edges()): sweep edges, Q5.11 log2 of the phase increment,
        28672 <= lo < hi <= 63487 (sweep_q11())
    'K' d <= 3: channels on (bit 0 A, bit 1 B; an off channel sends 0)
  EQ (eq_upload() builds the frames): the Cmod A7's IIR EQ (rtl/eq/,
  docs/eq-iir-design.md, model.eq_iir) behind the FIR (docs/eq-fir-design.md,
  model.eq_fir). The status record names it (eq_kind 1 =
  EQ_KIND_A7, eq_stage_log2); eq_model() and eq_bank_words() follow it, and for any
  other kind (0 was the retired MAX1000's EQ) eq_bank_words() is 0 and no upload is made.
  After configuration and after every reset the tap is dry and no bank is committed: the
  first 'X' needs an 'A' with clear, and 'Y' takes only the dry tap before it.
    'A' start an upload into the spare slot (the bank not in use), which it empties; d0 bit 0 =
        restart the filters (clear) when it goes live, bit 1 = load only: the 'X' doesn't switch
        to it; d bits 7..4 = crossfade code (2^code samples), bits 31..16 =
        warm-up (x 16 samples) (model.eq_iir.start_data); 'A' is rejected while a change
        runs (eq_change)
    'D' d = the next coefficient word; a whole bank is eq_bank_words() words in address
        order (model.eq_iir.bank_image(): the filters, the gain word, the dry gain word and
        the path: source and delays, source 0 = keep both); rejected (and the upload closed)
        without an open upload or beyond the bank
    'X' d = CRC-32 (zlib) of the words: the upload goes live if it is complete, the CRC
        matches and no change runs, otherwise it is rejected and nothing changes. Rejected
        too: a source that is an invalid FIR bank, a delay of N taps or more, and without
        clear another source or delay, or a current bank that is not committed
    'V' d bit 0 = the slot to play, bits 7..4 = crossfade code (switch_data()): at once, or as soon
        as a slot that was only loaded has run for its warm-up; rejected while a change runs,
        for the active slot and for an empty one
    'Y' d bits 1..0 = tap: TAP_CHAIN (FIR and IIR), TAP_DRY (the bypass: the input D samples
        later, times the dry gain word; after reset), TAP_FIR (the IIR bypassed); d bits
        7..4 = crossfade code; rejected while a change runs, for tap 3, and for any tap but
        TAP_DRY while the current bank is not committed
  FIR (fir_upload() builds the frames), one upload at a time for both ports:
    'H' d = bank, 0 F0 or 1 F1: open an upload into it and mark it invalid; closes an open
        EQ upload and empties the spare slot if that uses the bank; rejected while the bank is in use
    'J' d = the next word of the taps (model.fir_coef.fir_image(): 18 bits each, channel A's,
        then B's; 9216 words for 8192 taps); rejected (and the upload closed) without an
        open upload or beyond the bank
    'Z' d = CRC-32 of the 'H' word and the 'J' words: the bank becomes valid if it is
        complete, the CRC matches and each channel's sum |tap| is below 2^21. It changes
        nothing in the sound: the EQ image that names the bank as its source does
"""

from __future__ import annotations

import math
import struct
import zlib
from dataclasses import dataclass, field

SYNC = b"\xA5\x5A"
T_STATUS = 0x54
ST_VERSION = 12
# The payload of a status record (little-endian; layout with its meaning: docs/uart-link.md
# "Record format", rtl/system/eq_board_core.vhd p_star; from `sensors` on:
# cmoda7/rtl/cmoda7_sensors.vhd). 5s, 3s: 40- and 24-bit integers.
RECORD = struct.Struct("<"
                       "4B"     # 0  version, flags, rates, input
                       "3I"     # 4  clk_hz, out_count, period
                       "4I"     # 16 parity_err, frame_err, rx_unlocks, track_unlocks
                       "4I"     # 32 frames_p1, frames_p2, cmd_ok, cmd_bad
                       "5s"     # 48 channel status bits 0..39
                       "3B"     # 53 generator: wave and routing, attenuation, sweep count
                       "2I"     # 56 ui_inc, f_inc
                       "4H"     # 64 k_a, k_b, sweep lo, hi
                       "3s"     # 72 sweep step
                       "B"      # 75 EQ size and kind
                       "3I"     # 76 CRC-32 of slot 0 and 1, EQ commits
                       "2B"     # 88 path, FIR banks and latency
                       "3H"     # 90 taps per channel, D_A, D_B
                       "3I"     # 96 CRC-32 of F0 and F1, FIR seals
                       "4I"     # 108 peaks: input A, B, output A, B
                       "2I"     # 124 samples with a saturated output, node
                       "H2BH"   # 132 generator: gap, sequence, sequences started, pattern
                       "2B"     # 138 sensors: flags, gate (log2)
                       "4H"     # 140 temperature, DIP 16, lock tests, readings
                       "8H"     # 148 lowest, highest: DIP 15, VCCINT, VCCAUX, VCCBRAM
                       "4I"     # 164 sums, in the same order
                       "2I"     # 180 cycles of the 12 MHz, of CFGMCLK
                       "3I"     # 188 build, uptime, since reset
                       "3I"     # 200 losses, watchdog, longest time unlocked
                       "4I2H")  # 212 a lock loss: number, uptime, ticks, time; watchdog, flags
LEN_STATUS = RECORD.size
assert LEN_STATUS == 232
LEN_MAX = 255           # what the length byte can say: other formats are counted, not skipped
EQ_KIND_A7 = 1          # status eq_kind: the Cmod A7's EQ (0 was the retired MAX1000's)
BAUD = 1_000_000
RATE_HZ = {0: 0, 1: 32000, 2: 44100, 3: 48000, 4: 88200, 5: 96000}
RATE_NAME = {0: "off", 1: "32k", 2: "44.1k", 3: "48k", 4: "88.2k", 5: "96k"}
# IEC 60958-3 consumer fs code (channel-status bits 24..27, bit 24 = LSB here)
CS_FS = {32000: 0b0011, 44100: 0b0000, 48000: 0b0010, 88200: 0b1000, 96000: 0b1010}
SINE_AMP = 7476354          # rtl/testgen/testgen_tables_pkg.vhd TG_SINE_AMP (-1 dBFS)
PHASE_POINTS = 4096
INPUT_OPTICAL, INPUT_COAX, INPUT_GEN = 1, 2, 3
INPUT_GEN_BYPASS = 0x13     # 'I': the generator, resampler bypassed (input_sel 3, asrc_byp)
INPUT_NAME = {1: "optical", 2: "coax", 3: "gen"}
(WAVE_DUAL, WAVE_SINE, WAVE_SWEEP, WAVE_WHITE, WAVE_PINK, WAVE_SILENCE, WAVE_IMPULSES,
 WAVE_SEQUENCE) = range(8)
WAVE_NAME = {0: "dual", 1: "sine", 2: "sweep", 3: "white", 4: "pink", 5: "silence",
             6: "impulses", 7: "sequence"}
GAP_UNIT = 64                           # samples per step of 'P'
GAP_DEFAULT = 1500                      # 'P' and 'O' after a reset: 2 s at 48 kHz;
SEQ_DEFAULT = 0x79                      # A, B, both, A
SEQ_MIN_ATTEN = 6                       # least 'L' of a sequence that is not loud, dB
GEN_LIMIT = 1 << 24                     # frames without a generator command until silence
TAP_CHAIN, TAP_DRY, TAP_FIR = 0, 1, 2    # 'Y': FIR and IIR; the bypass; the FIR alone
TAP_NAME = {0: "chain", 1: "dry", 2: "FIR only"}
SRC_F0, SRC_F1, SRC_DLY = 1, 2, 3        # what feeds the IIR: a FIR bank, or the delayed input
SRC_NAME = {1: "F0", 2: "F1", 3: "DLY"}
SW_LO_MIN, SW_HI_MAX = 28672, 63487     # sweep edges, Q5.11 (14.0 .. 31.0 - 2^-11)
WHITE_RMS_DBFS = -10.79                 # white noise at 0 dB attenuation (our estimate)


MUTE_FADE = 10          # 1024 samples, 21.3 ms: what the XIAO sends (MUTE_FADE in main/web.c)


def mute_data(on: bool, fade: int = MUTE_FADE) -> int:
    """'M' value: mute on or off, faded over 2^fade samples."""
    return int(on) | fade << 4


def switch_data(slot: int, fade: int = 10) -> int:
    """'V' value: play this slot, crossfaded over 2^fade samples."""
    return slot | fade << 4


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


def gap_units(seconds: float, fs: float) -> int:
    """'P' value for a gap or an impulse period at frame rate fs."""
    return min(65535, max(1, int(round(seconds * fs / GAP_UNIT))))


def seq_options(segments, loud: bool = False) -> int:
    """'O' value: up to 8 segments, each 1 = A, 2 = B, 3 = both channels; loud: allow 'L' < 6."""
    if not 1 <= len(segments) <= 8 or any(x not in (1, 2, 3) for x in segments):
        raise ValueError(f"1 to 8 segments of 1, 2 or 3, not {segments}")
    return sum(x << 2 * i for i, x in enumerate(segments)) | loud << 16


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


def fir_upload(bank: int, words) -> bytes:
    """The frames that load a FIR bank (0 F0, 1 F1) and seal it: 'H', one 'J' per word
    (model.fir_coef.fir_image()), 'Z' with the CRC over the 'H' word too."""
    if bank not in (0, 1):
        raise ValueError("FIR bank 0 or 1")
    return (command("H", bank) + b"".join(command("J", w) for w in words)
            + command("Z", eq_crc([bank, *words])))


def dbfs(peak: int) -> float:
    """A peak of the status record (0 .. 2^23) in dB re full scale."""
    return 20 * math.log10(peak / 2 ** 23) if peak else float("-inf")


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
    mute: bool             # the user's mute ('M'); `muted` is the automatic one
    mute_fade: bool        # its fade runs
    mute_reset: bool       # it is the reset's: muted since then, no 'M' yet
    rx_rate: int
    src_rate: int
    period: int            # tracker input period, clocks * 2^16
    parity_err: int
    frame_err: int         # coding errors
    rx_unlocks: int
    track_unlocks: int
    frames_p1: int         # command frames taken from port 1 (USB)
    frames_p2: int         # from port 2 (control port, XIAO)
    cs: int                # received channel status bits 0..39
    ui_inc: int
    k_a: int
    k_b: int
    out_count: int
    cmd_ok: int            # commands accepted
    cmd_bad: int           # rejected, and frames with a bad checksum
    version: int
    clk_hz: int
    input_sel: int         # 1 = optical, 2 = coax, 3 = generator
    asrc_byp: bool         # the resampler is bypassed (input 3 only)
    act1: bool             # an edge on the optical input in the last 2^16 clocks (0.72 ms)
    act2: bool             # an edge on DIP 21
    opt_off: bool          # the optical output is idle (dark): auto idle, and no lock for a minute
    auto_idle: bool        # auto idle is on ('i')
    wave: int              # generator waveform (WAVE_*)
    route_a: bool          # generator channel A on
    route_b: bool
    atten: int             # generator attenuation, dB
    f_inc: int             # generator sine phase increment
    sw_step: int           # sweep step
    sw_lo: int             # sweep edges, Q5.11
    sw_hi: int
    sw_count: int          # sweeps started, mod 256
    slot_crc: tuple        # CRC-32 of slot 0's, slot 1's upload (0: empty)
    eq_commits: int        # EQ commits accepted
    eq_stage_log2: int     # log2 of the EQ's biquads per channel
    eq_kind: int           # EQ_KIND_A7, the only one
    late: bool             # a late sample of the resampler was seen ('C' clears it)
    tap: int               # TAP_*
    eq_bank: int           # the active slot
    eq_change: bool        # a crossfaded change is pending or running
    src: int               # SRC_*
    eq_open: bool          # an EQ upload is open
    fir_open: bool         # a FIR upload is open
    fir_valid: tuple       # F0, F1 hold a sealed filter
    fir_bank: int          # the bank of the open or last FIR upload
    latency: int           # output periods from a sample's tick to its output, without D
    fir_taps: int          # N, taps per channel; 0: no FIR
    d_a: int               # the path's delays, samples
    d_b: int
    fir_crc: tuple         # CRC-32 that sealed F0, F1 (0: invalid)
    fir_seals: int         # FIR seals accepted
    in_peak: tuple         # peak |sample| of A, B since the last record, 0 .. 2^23: before
    out_peak: tuple        # the FIR; after the EQ, before the mute
    out_sat: int           # samples with a saturated output
    node_sat: int          # samples with a saturated node in a bank in use
    gen_gap: int           # generator: gap ('P'), the sequence's segment, running, loud,
    seq_seg: int           # sequences started, pattern ('O')
    seq_run: bool
    seq_loud: bool
    seq_count: int
    seq_pattern: int

    sensors: "Sensors | None"   # None: the board has none

    @classmethod
    def parse(cls, seq: int, p: bytes) -> "Status":
        """Parse the payload of a format 12 record."""
        (version, flags, rates, inp, clk_hz, out_count, period, par, frm, rxu, tru, fr1, fr2,
         ok, bad, cs, gen, atten, sw_count, ui_inc, f_inc, k_a, k_b, sw_lo, sw_hi, step,
         eq_size, slot0, slot1, commits, path, fir, taps, d_a, d_b, crc0, crc1, seals,
         in_a, in_b, out_a, out_b, out_sat, node_sat, gap, seq_state, seq_count, pattern,
         sflags, gate_log2, *sens) = RECORD.unpack(p)
        sensors = None
        if sflags & 0x80:
            temp, dip16, tests, n = sens[:4]
            win, sums = sens[4:12], sens[12:16]
            refc, monc, build, up, since, losses, wd, longest, *loss = sens[16:]
            sensors = Sensors(
                xadc_ok=bool(sflags & 1), count_ok=bool(sflags & 2), gate_log2=gate_log2,
                temp_raw=temp, dip16_raw=dip16, lock_tests=tests, readings=n,
                win=tuple((win[2 * i], win[2 * i + 1], sums[i]) for i in range(4)),
                ref_count=refc, mon_count=monc, build_id=build, uptime_s=up,
                since_reset_s=since, pll_losses=losses, wd_resets=wd, max_out=longest,
                loss=LockLoss(*loss[:5], test=bool(loss[5] & 1)) if loss[0] else None)
        return cls(
            seq=seq, version=version,
            rx_locked=bool(flags & 1), track_locked=bool(flags & 2), muted=bool(flags & 4),
            src_on=bool(flags & 8), requested=bool(flags & 0x10),
            mute=bool(flags & 0x20), mute_fade=bool(flags & 0x40), mute_reset=bool(inp & 8),
            rx_rate=rates & 7, src_rate=(rates >> 4) & 7,
            input_sel=inp & 3, asrc_byp=bool(inp & 4), act1=bool(inp & 0x10), act2=bool(inp & 0x20),
            opt_off=bool(inp & 0x40), auto_idle=bool(inp & 0x80),
            clk_hz=clk_hz, out_count=out_count, period=period,
            parity_err=par, frame_err=frm, rx_unlocks=rxu, track_unlocks=tru,
            frames_p1=fr1, frames_p2=fr2, cmd_ok=ok, cmd_bad=bad,
            cs=int.from_bytes(cs, "little"),
            wave=gen & 15, route_a=bool(gen & 0x10), route_b=bool(gen & 0x20),
            atten=atten, sw_count=sw_count, ui_inc=ui_inc, f_inc=f_inc, k_a=k_a, k_b=k_b,
            sw_lo=sw_lo, sw_hi=sw_hi, sw_step=int.from_bytes(step, "little"),
            eq_stage_log2=eq_size & 7, eq_kind=(eq_size >> 3) & 1,
            slot_crc=(slot0, slot1), eq_commits=commits,
            late=bool(flags & 0x80),
            tap=path & 3, eq_bank=(path >> 2) & 1, eq_change=bool(path & 8),
            src=(path >> 4) & 3, eq_open=bool(path & 0x40), fir_open=bool(path & 0x80),
            fir_valid=(bool(fir & 1), bool(fir & 2)), fir_bank=(fir >> 2) & 1, latency=fir >> 4,
            fir_taps=taps, d_a=d_a, d_b=d_b, fir_crc=(crc0, crc1), fir_seals=seals,
            in_peak=(in_a, in_b), out_peak=(out_a, out_b), out_sat=out_sat, node_sat=node_sat,
            gen_gap=gap, seq_seg=seq_state & 7, seq_run=bool(seq_state & 8),
            seq_loud=bool(seq_state & 0x10), seq_count=seq_count, seq_pattern=pattern,
            sensors=sensors,
        )

    @property
    def eq_crc(self) -> int:
        """CRC-32 of the active slot's upload (0: none since reset)."""
        return self.slot_crc[self.eq_bank]

    @property
    def eq_bypass(self) -> bool:
        return self.tap == TAP_DRY

    @property
    def cs_fs_code(self) -> int:
        return (self.cs >> 24) & 0xF

    def expected_period(self) -> float:
        """Exact period in clocks of the tracker's input samples, from the source NCO
        increment (88.2 / 96 kHz pass the 2:1 half-band decimator first)."""
        if self.asrc_byp:                   # in step with the output
            return float(self.out_div)
        if not self.ui_inc:
            return float("nan")
        return 128.0 * 2.0 ** 32 / self.ui_inc * (2 if self.src_rate >= 4 else 1)

    def frame_rate(self) -> float:
        """Exact internal source frame rate in Hz of the nominal clock (clk_hz)."""
        if self.asrc_byp:
            return self.clk_hz / self.out_div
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
        if self.asrc_byp:
            return inc / 2.0 ** 32
        return inc * self.ui_inc * self.out_div / 2.0 ** 71

    def tone_cycles_per_output(self, k: int) -> float:
        """The same for the dual sine's step k (inc = k << 20): k * ui_inc * out_div /
        2^51."""
        return self.inc_cycles_per_output(k << 20)

    def line(self) -> str:
        per = self.period / 65536.0
        exp = self.expected_period()
        ppm = (per / exp - 1) * 1e6 if self.period and self.ui_inc else float("nan")
        peaks = ["/".join(f"{dbfs(x):.1f}" for x in p) for p in (self.in_peak, self.out_peak)]
        act = ("1" if self.act1 else "-") + ("2" if self.act2 else "-")
        return (f"#{self.seq:3d} in {self.input_sel} ({INPUT_NAME.get(self.input_sel, '?')}, "
                f"activity {act}{', resampler bypassed' if self.asrc_byp else ''}{', auto idle' if self.auto_idle else ''}{', optical out IDLE' if self.opt_off else ''}) gen {WAVE_NAME.get(self.wave, '?')} "
                f"{f'segment {self.seq_seg} ' if self.seq_run else ''}"
                f"src {RATE_NAME.get(self.src_rate, '?'):>5} "
                f"rx {'L' if self.rx_locked else '-'} {RATE_NAME.get(self.rx_rate, '?'):>5} "
                f"trk {'L' if self.track_locked else '-'} {'MUTED' if self.muted else 'live '} "
                f"{('MUTE ON (reset) ' if self.mute_reset else 'MUTE ON ') if self.mute else ''}{'(fading) ' if self.mute_fade else ''}"
                f"period {per:9.3f} clk ({ppm:+7.2f} ppm vs NCO) "
                f"cs {self.cs:010x} par {self.parity_err} frm {self.frame_err} "
                f"unl rx {self.rx_unlocks} trk {self.track_unlocks} "
                f"cmd {self.cmd_ok}/{self.cmd_bad} frames {self.frames_p1}/{self.frames_p2} "
                f"out {self.out_count} eq {'A7' if self.eq_kind == EQ_KIND_A7 else '?'}/"
                f"{1 << self.eq_stage_log2} tap {TAP_NAME.get(self.tap, '?')} "
                f"source {SRC_NAME.get(self.src, '?')} D {self.d_a}/{self.d_b} "
                f"slot {self.eq_bank} crc {self.slot_crc[0]:08x}/{self.slot_crc[1]:08x} commits {self.eq_commits} "
                f"peak in {peaks[0]} out {peaks[1]} dBFS"
                + (f" SATURATED out {self.out_sat} node {self.node_sat}"
                   if self.out_sat or self.node_sat else "")
                + (" LATE SAMPLE" if self.late else "") + (" FIR open" if self.fir_open else "")
                + (" open" if self.eq_open else "") + (" CHANGE" if self.eq_change else "")
                + (" (requested)" if self.requested else ""))


# The Cmod A7's divider in front of the XADC on DIP pins 15 and 16 (schematic R6/R12,
# R7/R13: 2.32 kohm over 1 kohm, 1 %): pin voltage = XADC input * 3.32.
DIP_AIN_DIVIDER = 3.32


# The rails with a window of readings, in record order: name -> volts at full scale (AMD
# UG480: supplies 3 V, auxiliary inputs 1 V, here behind the divider).
RAILS = {"dip15": DIP_AIN_DIVIDER, "vccint": 3.0, "vccaux": 3.0, "vccbram": 3.0}
FULL_SCALE = 0xFFF0         # a reading of 4095: the pin is at 3.32 V or above


# The system clock is the 50 MHz oscillator X501 through a PLL (clock plan D). It is the
# reference here: the board's 12 MHz (the USB chip's) is measured against it.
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


@dataclass(frozen=True)
class Reading:
    """A rail over a window, in volts."""
    lo: float
    avg: float
    hi: float
    full_scale: bool            # it reached the end of the range: hi and avg may be too low


@dataclass(frozen=True)
class LockLoss:
    """One loss of the PLL's lock, as the FPGA stored it (rtl/common/lock_monitor.vhd)."""
    id: int                     # counted from 1 since configuration
    uptime_s: int               # Sensors.uptime_s when the lock went
    tick: int                   # CFGMCLK cycles since configuration, mod 2^32 (it wraps after
                                # about a minute): the exact time between losses close together
    cycles: int                 # how long the PLL was unlocked, in CFGMCLK cycles, 1 to 3 too long
    wd_resets: int              # watchdog resets during it
    test: bool                  # made by a 'B' command


class LossLog:
    """The FPGA's last 32 lock losses, put together from the records. (On the XIAO: its twin
    fpga_loss_log_t in esp32/components/fpga_proto.)"""
    SLOTS = 32

    def __init__(self):
        self.clear()

    def clear(self) -> None:
        """For an FPGA that was configured again: its numbers start at 1 again."""
        self.slot: list[LockLoss | None] = [None] * self.SLOTS

    def add(self, s: "Sensors") -> LockLoss | None:
        """Take the loss in a record; returns it if it is new. ValueError if it contradicts what
        is known: the FPGA was configured again, so clear() and add it again."""
        x = s.loss
        if x is None or not 0 <= s.pll_losses - x.id < self.SLOTS:
            return None
        old = self.slot[x.id % self.SLOTS]
        if old == x:
            return None
        if old is not None and old.id >= x.id:
            raise ValueError(f"lock loss {x.id} does not follow {old}")
        self.slot[x.id % self.SLOTS] = x
        return x

    def newest_first(self) -> list[LockLoss]:
        return sorted((x for x in self.slot if x), key=lambda x: -x.id)

    def complete(self, s: "Sensors") -> bool:
        """Every loss the FPGA still holds is here."""
        return all((x := self.slot[i % self.SLOTS]) is not None and x.id == i
                   for i in range(max(1, s.pll_losses - self.SLOTS + 1), s.pll_losses + 1))


@dataclass
class Sensors:
    """The board sensors in a status record (bytes 134..227; cmoda7/rtl/cmoda7_sensors.vhd).

    Readings are XADC result registers, 65536 = full scale (AMD UG480: temperature = raw /
    65536 * 503.975 - 273.15 degC; volts: RAILS). For the four rails a record carries the
    lowest and highest reading and the sum of all since the record before."""
    xadc_ok: bool               # XADC results have been read since the last reset
    count_ok: bool              # the two clock counts are valid (a gate completed)
    gate_log2: int              # the gate: 2^n system clock cycles
    temp_raw: int               # temperature, DIP pin 16: the latest reading
    dip16_raw: int
    lock_tests: int             # 'B' commands since configuration, mod 65536
    readings: int               # in the window
    win: tuple                  # per rail (RAILS' order): lowest, highest, sum
    ref_count: int              # cycles in the gate: the board's 12 MHz
    mon_count: int              # CFGMCLK, the clock of the watchdog and the lock monitor
    build_id: int               # build_name()
    uptime_s: int               # since configuration
    since_reset_s: int          # since the design's last reset: the last lock loss, or
                                # configuration if there was none
    pll_losses: int             # PLL lock losses since configuration
    wd_resets: int              # watchdog resets of the PLL since configuration
    max_out: int                # how long the PLL was unlocked at the longest loss, in CFGMCLK
                                # cycles (outage_s())
    loss: LockLoss | None       # one of the last 32 losses (LossLog); None: an empty slot

    @property
    def build(self) -> str | None:
        return build_name(self.build_id)

    @property
    def temp_c(self) -> float:
        return self.temp_raw / 65536 * 503.975 - 273.15

    @property
    def dip16_v(self) -> float:
        return self.dip16_raw / 65536 * DIP_AIN_DIVIDER

    def rail(self, name: str) -> Reading | None:
        """A rail (RAILS) over the window; None if it holds no reading."""
        if not self.readings:
            return None
        lo, hi, total = self.win[list(RAILS).index(name)]
        k = RAILS[name] / 65536
        return Reading(lo * k, total / self.readings * k, hi * k, hi >= FULL_SCALE)

    def _hz(self, count: int, clk_hz: float) -> float | None:
        return count * clk_hz / 2 ** self.gate_log2 if self.count_ok else None

    def ref_hz(self, clk_hz: float) -> float | None:
        """The board's 12 MHz, measured against X501 (the nominal system clock); 0 if it does
        not run, None if not measured yet."""
        return self._hz(self.ref_count, clk_hz)

    def ref_ppm(self, clk_hz: float) -> float | None:
        """Its deviation from 12 MHz; None if it was not measured or does not run."""
        f = self.ref_hz(clk_hz)
        return (f / REF_NOMINAL_HZ - 1) * 1e6 if f else None

    def mon_hz(self, clk_hz: float) -> float | None:
        """CFGMCLK (65 MHz nominal, +/-50 %)."""
        return self._hz(self.mon_count, clk_hz)

    def outage_s(self, cycles: int, clk_hz: float) -> float | None:
        """max_out or LockLoss.cycles in seconds; None before CFGMCLK was measured (0.74 s after a
        reset)."""
        f = self.mon_hz(clk_hz)
        return cycles / f if f else None

    def line(self, clk_hz: float) -> str:
        def rail(n):
            r = self.rail(n)
            return "no reading" if r is None else (f"{r.avg:.3f} V ({r.lo:.3f}..{r.hi:.3f}"
                                                   + (", FULL SCALE)" if r.full_scale else ")"))
        x = (f"temp {self.temp_c:.1f} C, 3.3 V rail {rail('dip15')}, VCCINT {rail('vccint')}, "
             f"VCCAUX {rail('vccaux')}, VCCBRAM {rail('vccbram')}, DIP 16 {self.dip16_v:.3f} V, "
             f"{self.readings} readings" if self.xadc_ok else "XADC not read yet")
        if not self.count_ok:
            o = "clocks not counted yet"
        else:
            o = (f"12 MHz {self.ref_hz(clk_hz) / 1e6:.6f} MHz against X501, watchdog clock "
                 f"{self.mon_hz(clk_hz) / 1e6:.2f} MHz")
        return (f"sensors: {x}; {o}; {self.pll_losses} lock losses (longest {self.max_out} "
                f"watchdog clock cycles), {self.wd_resets} watchdog resets, "
                f"{self.lock_tests} lock tests; build {self.build or 'unknown'}; uptime "
                f"{self.uptime_s} s, {self.since_reset_s} s since the last reset")


@dataclass
class Parser:
    """Incremental packet parser with resynchronisation. feed() returns the status
    records."""
    buf: bytearray = field(default_factory=bytearray)
    n_bytes: int = 0
    n_packets: int = 0
    crc_errors: int = 0
    skipped: int = 0            # bytes discarded while searching for a valid packet
    wrong_format: int = 0       # records with a good CRC, but another length or version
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
            if kind != T_STATUS or not 1 <= ln <= LEN_MAX:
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
            if ln == LEN_STATUS and body[3] == ST_VERSION:
                out.append(Status.parse(seq, body[3:]))
            else:
                self.wrong_format += 1
            self.synced = True
            self.n_packets += 1
            i = end
        del b[:i]
        return out
