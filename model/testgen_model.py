"""Bit-exact model of the test-signal generator.

The integer arithmetic here is the BIT-EXACT CONTRACT for rtl/testgen/testgen.vhd
(rtl-spec-v2 section 5.5). Tables and per-rate defaults come from model/testgen_tables.py,
which also writes the VHDL package rtl/testgen/testgen_tables_pkg.vhd, so model and
hardware always use the same numbers.

    uv run python -m model.testgen_model vectors <dir>   # write every scenario's vector file

Integer conventions: Python ints (unbounded); `>>` on a negative number is an arithmetic
shift (floor division by a power of two), exactly like numeric_std shift_right() on
`signed`. The asserts check the value ranges the hardware's register widths rely on.

Waveforms (`W` command): 0 dual sine (997/1503 Hz at 44.1 kHz, -1 dBFS, exactly the
first self-test source), 1 sine at increment `F`, 2 exponential sweep between `E`
edges with step `S`, 3 white noise, 4 pink noise, 5 silence, 6 impulses every 64 * `P`
samples, 7 the measurement sequence: gaps of 64 * `P` samples and single sweeps on the
channels that `O` lists, faded in and out, then silence. `L` attenuates in 1 dB steps, `K`
switches channels A/B on and off, `R` loads a rate code's defaults. After 2^limit_log2 frames
without an accepted command every waveform goes to silence. (docs/eq-fir-design.md section 8)

Frames: the hardware computes one stereo sample per `req`; `TestGen.frame()` returns that
sample pair and the sweep-start flag (`sync`).
"""

from __future__ import annotations

import argparse
import math
import random
from pathlib import Path

from model import testgen_tables as tt

SINE_Q = tt.sine_q()
EXP2 = tt.exp2()
LEVEL_M = tt.level_m()
LEVEL_E = tt.level_e()
PINK_A, PINK_B, PINK_C6, PINK_C7 = tt.PINK_A, tt.PINK_B, tt.PINK_C6, tt.PINK_C7

DUAL, SINE, SWEEP, WHITE, PINK, SILENCE, IMPULSES, SEQUENCE = range(8)
WAVE_NAMES = ("dual sine", "sine", "log sweep", "white noise", "pink noise", "silence",
              "impulses", "measurement sequence")
LFSR_MASK = 0x80200003          # x^32 + x^22 + x^2 + x + 1, Galois form
LFSR_SEED = 0x9E3779B9
SW_LO_MIN = 28672               # 14.0 in Q5.11
SW_HI_MAX = 63487               # 31.0 - 2^-11
SAT = (1 << 23) - 1
IMPULSE = 1 << 22               # half of full scale
GAP_UNIT = 64                   # samples per step of `P`
GAP_DEFAULT = 1500              # 2 s at 48 kHz
PATTERN_DEFAULT = 0x79          # A, B, both, A
SEQ_MIN_ATTEN = 6               # dB, for a sequence without `O` b16
FADE_ONE = 1 << 13              # the sweep envelope's gain 1: its fade-in, one step a sample
FADE_OUT_STEP = 32              # its fade-out: 256 samples
LIMIT_LOG2 = 24                 # frames until silence: 5.8 min at 48 kHz
M32 = 0xFFFFFFFF


# --------------------------------------------------------------------------------------
# Arithmetic of section 5.5


def s_full(i: int) -> int:
    """Full-wave table value at index i (mod 4096)."""
    i &= 4095
    j = i & 1023
    if (i >> 10) & 1:
        j = 1023 - j
    return -SINE_Q[j] if (i >> 11) & 1 else SINE_Q[j]


def sine(p: int) -> int:
    """Interpolated sine at u32 phase p: 12-bit index, 17-bit fraction."""
    i, dl = p >> 20, (p >> 3) & 0x1FFFF
    s0 = s_full(i)
    d = s_full(i + 1) - s0
    assert abs(d) <= 11469
    return s0 + ((d * dl + (1 << 16)) >> 17)


def exp2_inc(lam: int) -> int:
    """Phase increment 2^(lam / 2^35), lam in Q5.35."""
    n, k, u = lam >> 35, (lam >> 26) & 511, (lam >> 9) & 0x1FFFF
    assert 14 <= n <= 30
    e0 = EXP2[k]
    e1 = 1 << 18 if k == 511 else EXP2[k + 1]
    m = e0 + (((e1 - e0) * u + (1 << 16)) >> 17)
    assert (1 << 17) <= m <= (1 << 18)
    inc = (m << n) >> 17
    assert inc <= 1 << 31       # 2^31 only in a sequence's fade-out at the highest edge
    return inc


def envelope(x: int, g: int) -> int:
    """x times the sweep envelope g / 2^13."""
    assert 0 <= g <= FADE_ONE
    return (x * g + (1 << 12)) >> 13


def level(x: int, a: int) -> int:
    """x attenuated by a dB (a = 0 is the identity)."""
    e = LEVEL_E[a]
    return (x * LEVEL_M[a] + (1 << (15 + e))) >> (16 + e)


def pink_clamp(v: int) -> int:
    """Pink noise output clamp: the filter sum limited to +-(2^23 - 1)."""
    return max(-SAT, min(SAT, v))


def lfsr_step(s: int) -> int:
    lsb = s & 1
    s >>= 1
    return s ^ LFSR_MASK if lsb else s


# --------------------------------------------------------------------------------------
# Host helpers (host/selftest_proto.py uses the same formulas)


def sine_inc(f_hz: float, fs: float) -> int:
    """`F` value for a sine of f_hz at frame rate fs."""
    return round(f_hz / fs * 2 ** 32)


def sweep_q11(f_hz: float, fs: float) -> int:
    """Sweep edge (Q5.11 log2 of the phase increment) for f_hz at frame rate fs."""
    return round(math.log2(f_hz * 2 ** 32 / fs) * 2048)


def sweep_step(lo: int, hi: int, seconds: float, fs: float) -> int:
    """`S` value for a sweep from edge lo to edge hi lasting `seconds`."""
    return max(1, round((hi - lo) * 2 ** 24 / (seconds * fs)))


def seq_options(segments, loud: bool = False) -> int:
    """`O` value: up to 8 segments, each 1 = A, 2 = B, 3 = both; loud allows `L` < 6."""
    if not 1 <= len(segments) <= 8 or any(x not in (1, 2, 3) for x in segments):
        raise ValueError(f"1 to 8 segments of 1, 2 or 3, not {segments}")
    return sum(x << 2 * i for i, x in enumerate(segments)) | loud << 16


# --------------------------------------------------------------------------------------
# Generator


class TestGen:
    """The generator's settings and state; one `frame()` per req."""

    __test__ = False    # not a pytest class

    def __init__(self, fs_code: int = 2, pink: bool = True, limit_log2: int = LIMIT_LOG2):
        self.has_pink = pink
        self.limit = 1 << limit_log2
        self.reset(fs_code)

    def reset(self, fs_code: int) -> None:
        self.wave, self.route, self.atten = DUAL, 3, 0
        self._load_defaults(fs_code)
        self.count = 0
        self.gap, self.pattern, self.loud = GAP_DEFAULT, PATTERN_DEFAULT, False
        self.seg, self.seq_count = 0, 0
        self.idle = 0                            # frames since the last accepted command
        self.restart()

    def _load_defaults(self, code: int) -> None:
        d = tt.defaults(code)
        self.k_a, self.k_b, self.f_inc = d["k_a"], d["k_b"], d["f_inc"]
        self.sw_lo, self.sw_hi, self.sw_step = d["sw_lo"], d["sw_hi"], d["sw_step"]

    def restart(self) -> None:
        self.p_a, self.p_b = 0, 1 << 30          # B starts 90 degrees later
        self.lam = self.sw_lo << 24
        self.lfsr = LFSR_SEED
        self.ps = [[0] * 6, [0] * 6]
        self.pq = [0, 0]
        self.fresh = True
        self.gcnt = 0                            # frames left in the gap, or to the next impulse
        self.sweeping = self.release = self.last = False
        self.g = 0

    def silence(self) -> None:
        """What selecting input 3 does (the `sil` port): as `W` 5, but no command."""
        self.wave = SILENCE
        self.restart()

    @property
    def running(self) -> bool:
        """A sequence runs, to the end of its last gap."""
        return self.wave == SEQUENCE

    def segment(self, i: int) -> int:
        return self.pattern >> 2 * i & 3 if i < 8 else 0

    def command(self, letter: str, v: int) -> bool:
        """letter: command, v: 32-bit data (d3 d2 d1 d0). Returns True if accepted."""
        assert 0 <= v < 1 << 32
        quiet = self.loud or self.atten >= SEQ_MIN_ATTEN
        if letter == "W" and v <= SEQUENCE and (v != PINK or self.has_pink) \
                and (v != SEQUENCE or quiet):
            self.wave = v
            self.restart()
            if v == SEQUENCE:
                self.gcnt = self.gap * GAP_UNIT - 1
                self.seg = 0
                self.seq_count = (self.seq_count + 1) & 0xFF
        elif letter == "F" and v < 1 << 31:
            self.f_inc = v
        elif letter == "L" and v <= 127 and (not self.running or self.loud or v >= SEQ_MIN_ATTEN):
            self.atten = v
        elif letter == "R" and v <= 7:
            self._load_defaults(v)
            if self.running:
                self.silence()
        elif self.running:                       # E, S, K, P and O would change the sequence
            return False
        elif letter == "S" and 1 <= v < 1 << 24:
            self.sw_step = v
        elif letter == "E" and SW_LO_MIN <= (v & 0xFFFF) < (v >> 16) <= SW_HI_MAX:
            self.sw_lo, self.sw_hi = v & 0xFFFF, v >> 16
        elif letter == "K" and v <= 3:
            self.route = v
        elif letter == "P" and 1 <= v < 1 << 16:
            self.gap = v
        elif letter == "O" and v < 1 << 17 and v & 3:
            self.pattern, self.loud = v & 0xFFFF, bool(v >> 16)
        else:
            return False
        self.idle = 0
        return True

    def status(self) -> tuple:
        return (self.wave, self.route, self.atten, self.k_a, self.k_b, self.f_inc,
                self.sw_step, self.sw_lo, self.sw_hi, self.count, self.gap,
                self.pattern | self.loud << 16, self.seg, self.seq_count)

    def white(self) -> int:
        s = self.lfsr
        for _ in range(32):
            s = lfsr_step(s)
        self.lfsr = s
        v = s & 0x7FFFFF
        return v - (1 << 23) if v & (1 << 22) else v

    def pink(self, ch: int, w: int) -> int:
        x = w >> 3
        s = self.ps[ch]
        acc = 0
        for k in range(6):
            s[k] = (PINK_A[k] * s[k] + PINK_B[k] * x + (1 << 16)) >> 17
            assert abs(s[k]) < 1 << 25
            acc += s[k]
        acc += self.pq[ch] + ((PINK_C7 * x + (1 << 16)) >> 17)
        self.pq[ch] = (PINK_C6 * x + (1 << 16)) >> 17
        assert abs(acc) < 1 << 27
        return pink_clamp(acc)

    def _sweep_sample(self) -> tuple[int, bool]:
        """One sample at the sweep position, and whether it starts a sweep."""
        sync, self.fresh = self.fresh, False
        self.count = (self.count + sync) & 0xFF
        self.p_a = (self.p_a + exp2_inc(self.lam)) & M32
        return sine(self.p_a), sync

    def _sequence(self) -> tuple[int, bool]:
        """One sample of the measurement sequence: silence in a gap, else the sweep times its
        envelope."""
        if not self.sweeping:
            if self.gcnt:
                self.gcnt -= 1
            elif self.last:
                self.silence()
            else:
                self.sweeping, self.release, self.fresh = True, False, True
                self.p_a, self.lam, self.g = 0, self.sw_lo << 24, 0
            return 0, False
        x, sync = self._sweep_sample()
        x = envelope(x, self.g)
        if self.release and self.g == 0:         # the segment is over
            self.sweeping, self.gcnt = False, self.gap * GAP_UNIT - 1
            if self.segment(self.seg + 1):
                self.seg += 1
            else:
                self.last = True
            return x, sync
        if not self.release:
            self.lam += self.sw_step
            assert self.lam < 1 << 40
            self.release = self.lam >> 24 >= self.sw_hi
        self.g = max(self.g - FADE_OUT_STEP, 0) if self.release else min(self.g + 1, FADE_ONE)
        return x, sync

    def frame(self) -> tuple[int, int, bool]:
        """Compute one frame: (sample A, sample B, sync = this sample starts a sweep)."""
        sync = False
        w, on = self.wave, self.route
        if w == DUAL:
            self.p_a = (self.p_a + (self.k_a << 20)) & M32
            self.p_b = (self.p_b + (self.k_b << 20)) & M32
            xa, xb = sine(self.p_a), sine(self.p_b)
        elif w == SINE:
            self.p_a = (self.p_a + self.f_inc) & M32
            xa = xb = sine(self.p_a)
        elif w == SWEEP:
            xa, sync = self._sweep_sample()
            xb = xa
            self.lam += self.sw_step
            assert self.lam < 1 << 40
            if self.lam >> 24 >= self.sw_hi:
                self.lam, self.fresh = self.sw_lo << 24, True
        elif w in (WHITE, PINK):
            wa, wb = self.white(), self.white()
            xa, xb = (wa, wb) if w == WHITE else (self.pink(0, wa), self.pink(1, wb))
        elif w == IMPULSES:
            xa = xb = 0 if self.gcnt else IMPULSE
            self.gcnt = self.gcnt - 1 if self.gcnt else self.gap * GAP_UNIT - 1
        elif w == SEQUENCE:
            on &= self.segment(self.seg)
            xa, sync = self._sequence()
            xb = xa
        else:
            xa = xb = 0
        a = level(xa, self.atten) if on & 1 else 0
        b = level(xb, self.atten) if on & 2 else 0
        assert -(1 << 23) <= a < 1 << 23 and -(1 << 23) <= b < 1 << 23
        self.idle += 1
        if self.idle >= self.limit:
            self.silence()
        return a, b, sync


# --------------------------------------------------------------------------------------
# Test-vector scenarios (sim/tb/testgen/vunit_cfg.py)
#
# An op list is a sequence of ("cmd", letter, value), ("frames", n), ("reset",), ("sil",) and
# ("status",). write_vectors() runs it through the model and writes one line per
# operation (sim/tb/testgen/tb_testgen.vhd reads it):
#   0 <code> <data_hi16> <data_lo16> <ok>   command, expect cmd_ok (1) or cmd_bad (0)
#   1 <a> <b> <sync>                         frame: expected samples and sync pulses
#   2                                        reset
#   3 <wave> <route> <atten> <k_a> <k_b> <finc_hi16> <finc_lo16> <step> <lo> <hi> <count>
#     <gap> <pattern + loud * 2^16> <segment> <sequences>
#   4 <v> <pink_clamp(v)>                    ("clamp", v): checks the VHDL function
#                                            tg_pink_clamp directly (v: 28-bit signed)
#   5                                        a strobe on `sil`

SCENARIOS = ("dual_44k1", "reset_96k", "sine_level_route", "sweep_edges", "sweep_full",
             "noise", "no_pink", "impulses", "sequence", "sequence_long", "limit", "mixed",
             "jitter", "sequence_jitter")
LIMIT_SCENARIO_LOG2 = 9         # the limit in "limit"
LIMIT_RESTARTS = (("F", 1 << 24), ("L", 6), ("S", 5), ("E", 40000 | 50000 << 16), ("K", 3), ("P", 2),
                  ("O", 1), ("R", 3), ("W", SINE))      # every letter, none changes the waveform


def _edges(lo: int, hi: int) -> int:
    return lo | hi << 16


def scenario_ops(name: str, fs_code: int = 2, pink: bool = True) -> list[tuple]:
    C = lambda letter, v: ("cmd", letter, v)                 # noqa: E731
    F = lambda n: ("frames", n)                              # noqa: E731
    ST = ("status",)
    ops: list[tuple] = [("reset",), ST]
    if name == "dual_44k1":
        ops += [F(600), ST, C("R", 5), ST, F(300), C("R", 1), ST, F(200), ST]
    elif name == "reset_96k":
        ops += [F(300), ST]
    elif name == "sine_level_route":
        rng = random.Random(11)
        ops += [C("W", SINE), ST]
        for f in (0, 1, (1 << 31) - 1, 93 << 20, *(rng.randrange(1 << 31) for _ in range(3))):
            ops += [C("F", f), F(40)]
        ops += [C("F", sine_inc(1000, 44100) + 12345), ST]
        for a in (0, 1, 5, 6, 7, 20, 60, 126, 127):
            ops += [C("L", a), F(40)]
        ops += [C("L", 3), C("F", rng.randrange(1 << 31))]
        for k in (0, 1, 2, 3):
            ops += [C("K", k), F(40), ST]
        ops += [C("W", DUAL), C("L", 20), F(40), C("K", 2), F(40), ST]
    elif name == "sweep_edges":
        # n = 19 -> 20 and k = 511 -> 0 at lam >> 24 = 40960
        ops += [C("E", _edges(40860, 41060)), C("S", (1 << 24) - 1), C("W", SWEEP), ST,
                F(700), ST]
        # lowest edge (n = 14) and a mid-sweep restart
        ops += [C("E", _edges(SW_LO_MIN, SW_LO_MIN + 150)), C("W", SWEEP), F(220),
                C("W", SWEEP), F(250), ST]
        # top edge (n = 30, k = 511), then a short step
        ops += [C("E", _edges(SW_HI_MAX - 200, SW_HI_MAX)), C("W", SWEEP), F(480), ST,
                C("S", 1 << 23), F(120), ST]
        # hi lowered below the current position: wraps on the next frame
        ops += [C("E", _edges(SW_HI_MAX - 400, SW_HI_MAX - 300)), F(30), ST,
                C("S", 1552939), C("E", _edges(42790, 63200)), C("W", SWEEP), F(60), ST]
    elif name == "sweep_full":
        ops += [C("W", SWEEP), C("S", (1 << 24) - 1), ST]
        d = tt.defaults(fs_code)
        n = -(-(d["sw_hi"] - d["sw_lo"]) * (1 << 24) // ((1 << 24) - 1))
        ops += [F(n + 100), ST]
    elif name == "noise":
        ops += [C("W", WHITE), F(800), ST, C("W", PINK), F(1500), ST, C("L", 127), F(50),
                C("L", 3), F(100), C("K", 1), F(100), C("K", 2), F(100), ST, C("K", 3),
                C("L", 0), C("W", PINK), F(300), ST]
        # the pink clamp never triggers in these frames: check the function directly
        rng = random.Random(4)
        vals = {0, 1, -1, -(1 << 27), (1 << 27) - 1}
        for b in (SAT, -SAT):
            vals |= {b + d for d in range(-2, 3)}
        for e in range(23, 27):
            vals |= {1 << e, -(1 << e), (1 << e) + (1 << 22), -(1 << e) - 1}
        vals |= {rng.randrange(-(1 << 27), 1 << 27) for _ in range(40)}
        vals |= {rng.randrange(-(1 << 24), 1 << 24) for _ in range(40)}
        ops += [("clamp", v) for v in sorted(vals)]
    elif name == "no_pink":
        ops += [C("W", PINK), ST, F(50), C("W", WHITE), F(200), ST, C("W", PINK), F(50), ST]
    elif name == "impulses":
        ops += [C("P", 1), C("L", 0), C("W", IMPULSES), ST, F(200), C("L", 6), F(64), C("K", 1),
                F(64), C("K", 2), F(64), C("K", 3), C("L", 0),
                # a new P: from the next impulse on; W starts again at once
                C("W", IMPULSES), F(10), C("P", 3), F(60), ST, F(400), C("P", 1), F(300),
                C("W", IMPULSES), F(5), C("W", IMPULSES), F(70), ("sil",), ST, F(70),
                C("P", 0), C("P", 1 << 16), C("P", 65535), C("W", IMPULSES), F(70), ST]
    elif name == "sequence":
        E, step = _edges(50000, 50120), (1 << 24) - 1       # sweeps of 121 samples
        ops += [ST, C("W", SEQUENCE), ST, C("L", 5), C("W", SEQUENCE), C("L", 6),   # too loud
                C("P", 1), C("E", E), C("S", step), C("W", SEQUENCE), ST, F(64), ST, F(30),
                *(C(c, v) for c, v in (("E", E), ("S", 5), ("K", 3), ("P", 2), ("O", 1),
                                       ("L", 5), ("W", 8), ("W", 9))), ST,
                C("F", 12345), C("L", 7), F(60), C("L", 6), F(900), ST, F(20)]
        # patterns: one segment, all eight, one with a hole; K on top of them; bad ones
        for o in (2, 0xB6D9, 0x79 & ~0x30, 3 | 0xFFC0, 0, 4, 1 << 17 | 1, 1 << 31 | 1):
            ops += [C("O", o), C("W", SEQUENCE), F(150), ST, F(1600), ST]
        ops += [C("O", 3), C("K", 2), C("W", SEQUENCE), F(300), C("K", 0), C("W", SEQUENCE), F(300),
                C("K", 3), C("O", seq_options([1, 3], True)), C("L", 0), C("W", SEQUENCE), F(70),
                C("L", 3), F(400), ST, C("O", 1), ST, C("W", SEQUENCE), ST]
        # what ends one: W, a W 7 too, R, sil; a refused W does not
        ops += [C("L", 20), C("O", PATTERN_DEFAULT)]
        for end in ((C("W", SINE),), (C("W", SEQUENCE),), (C("R", 3), C("E", E), C("S", step)),
                    (("sil",),), (C("W", 8),), (C("W", SILENCE),)):
            for n in (3, 100, 64 + 125, 64 + 121 + 64 + 40):
                ops += [C("W", SEQUENCE), F(n), *end, ST, F(80), ST]
        # one-sample and very short sweeps; the highest edge, where the fade-out's increment
        # reaches 2^31
        ops += [C("L", 6), C("E", _edges(50000, 50001)), C("S", step), C("W", SEQUENCE), F(500),
                C("S", 1 << 23), C("W", SEQUENCE), F(500), ST,
                C("E", _edges(SW_HI_MAX - 1, SW_HI_MAX)), C("S", step), C("W", SEQUENCE), F(500),
                C("E", _edges(SW_HI_MAX - 40, SW_HI_MAX)), C("W", SEQUENCE), F(500), ST]
    elif name == "sequence_long":       # past the fade-in: 8,300 samples, faded out over 256
        ops += [C("L", 6), C("O", seq_options([3, 1])), C("P", 2), C("E", _edges(42000, 50300)),
                C("S", 1 << 24), C("S", (1 << 24) - 1), C("W", SEQUENCE), F(17500), ST]
        # exactly 8,192 samples: the fade-in's last step is never reached
        ops += [C("E", _edges(42000, 50191)), C("O", 2), C("W", SEQUENCE), F(8800), ST]
    elif name == "limit":               # to silence, `n` frames after the last command
        n = 1 << LIMIT_SCENARIO_LOG2
        ops += [F(n - 1), ST, F(1), ST, F(20)]
        for w in (DUAL, SINE, SWEEP, WHITE, PINK, SILENCE, IMPULSES, SEQUENCE):
            ops += [C("L", 6), C("P", 2), C("W", w), F(n - 10), C("L", 200), F(9), ST, F(1), ST, F(30)]
        # every accepted command starts it again; a refused one does not (above)
        ops += [C("W", SINE), F(n - 1)]
        for c, v in LIMIT_RESTARTS:
            ops += [C(c, v), F(n - 1), ST]
        ops += [F(1), ST]
    elif name == "mixed":
        ops += _mixed_ops(random.Random(2026), 3000, pink)
    elif name == "jitter":      # short frame runs: many commands next to frames
        ops += _mixed_ops(random.Random(1203), 2000, pink, max_run=4, sil=0.1)
    elif name == "sequence_jitter":
        # an 'L' right before an impulse: its shift and its factor must both be the new ones
        ops += [C("P", 1)]
        for a in (40, 0, 127, 7, 0, 20):
            ops += [C("W", IMPULSES), C("L", a), F(1), F(2)]
        rng = random.Random(7)
        for _ in range(150):            # short sequences with commands and `sil` at any point
            lo = rng.randrange(40000, 60000)
            ops += [C("K", 3), C("L", rng.choice((6, 6, 7, 30))), C("O", rng.randrange(1 << 16) | 1),
                    C("E", _edges(lo, lo + rng.randrange(1, 60))), C("S", (1 << 24) - 1), C("W", SEQUENCE)]
            left = rng.choice((70, 150, 250, 400))
            while left > 0:
                n = rng.randrange(1, 5)
                left -= n
                ops += [F(n)]
                if rng.random() < 0.25:
                    ops += [C(*rng.choice((("L", 6), ("L", 25), ("L", 3), ("F", 99), ("E", 5), ("K", 1),
                                           ("P", 9), ("O", 2), ("S", 1))))]
            ops += [rng.choice((("sil",), ("sil",), ("sil",), C("W", SEQUENCE), C("R", 3), ST)), F(3), ST,
                    ("sil",), F(1), C("P", 1)]
    else:
        raise ValueError(f"unknown scenario {name}")
    return ops


def _mixed_ops(rng: random.Random, n_frames: int, pink: bool,
               max_run: int = 59, sil: float = 0.02) -> list[tuple]:
    bad = [("W", 8), ("W", 255), ("P", 0), ("P", 1 << 16), ("O", 0), ("O", 0x7C), ("O", 1 << 17 | 1), ("L", 128), ("L", 1 << 31), ("F", 1 << 31), ("F", M32),
           ("S", 0), ("S", 1 << 24), ("E", _edges(40000, 40000)), ("E", _edges(41000, 40000)),
           ("E", _edges(SW_LO_MIN - 1, 40000)), ("E", _edges(40000, SW_HI_MAX + 1)),
           ("K", 4), ("R", 8), ("R", 1 << 24), ("Q", 0), ("A", 1), ("I", 3), ("Z", 5),
           ("\x00", 0), ("w", 1)]
    ops: list[tuple] = []
    frames = 0
    while frames < n_frames:
        r = rng.random()
        if r < 0.10:
            ops.append(("cmd", *rng.choice(bad)))
        elif r < 0.45:
            kind = rng.choice("WWWWFLSEKRPO")
            if kind == "W":
                v = rng.choice((*range(8), SEQUENCE))
            elif kind == "P":
                v = rng.choice((1, 1, 1, 2, rng.randrange(1, 1 << 16)))
            elif kind == "O":
                v = rng.randrange(1 << 17)
            elif kind == "F":
                v = rng.choice((rng.randrange(1 << 31), rng.randrange(1 << 28), 0))
            elif kind == "L":
                v = rng.choice((0, 0, rng.randrange(128)))
            elif kind == "S":
                v = rng.choice(((1 << 24) - 1, rng.randrange(1, 1 << 24), 1 << 22))
            elif kind == "E":
                lo = rng.randrange(SW_LO_MIN, SW_HI_MAX)
                hi = rng.randrange(lo + 1, min(lo + 400, SW_HI_MAX) + 1)
                v = _edges(lo, hi)
            elif kind == "K":
                v = rng.randrange(4)
            else:
                v = rng.randrange(8)
            ops.append(("cmd", kind, v))
        elif r < 0.47:
            ops += [("reset",)]
        elif r < 0.47 + sil:
            ops += [("sil",)]
        elif r < 0.53 + sil:
            ops.append(("status",))
        else:
            n = rng.randrange(1, max_run + 1)
            ops.append(("frames", n))
            frames += n
    ops.append(("status",))
    return ops


def write_vectors(path, scenario: str, fs_code: int = 2, pink: bool = True,
                  limit_log2: int = LIMIT_LOG2) -> int:
    """Write the vector file for `scenario`; returns the number of frames."""
    g = TestGen(fs_code, pink, limit_log2)
    lines, frames = [], 0
    for op in scenario_ops(scenario, fs_code, pink):
        if op[0] == "cmd":
            letter, v = op[1], op[2]
            ok = g.command(letter, v)
            lines.append(f"0 {ord(letter)} {v >> 16} {v & 0xFFFF} {int(ok)}")
        elif op[0] == "frames":
            for _ in range(op[1]):
                a, b, s = g.frame()
                lines.append(f"1 {a} {b} {int(s)}")
            frames += op[1]
        elif op[0] == "reset":
            g.reset(fs_code)
            lines.append("2")
        elif op[0] == "sil":
            g.silence()
            lines.append("5")
        elif op[0] == "clamp":
            assert -(1 << 27) <= op[1] < 1 << 27
            lines.append(f"4 {op[1]} {pink_clamp(op[1])}")
        else:
            st = g.status()
            f = st[5]
            lines.append("3 " + " ".join(str(v) for v in (*st[:5], f >> 16, f & 0xFFFF, *st[6:])))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return frames


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Test-signal generator model utilities")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("vectors", help="write every scenario's vector file into a directory")
    v.add_argument("out_dir", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "vectors":
        for name in SCENARIOS:
            fs_code = 5 if name == "reset_96k" else 3 if name == "sweep_full" else 2
            pink = name != "no_pink"
            p = args.out_dir / f"testgen_{name}.txt"
            limit = LIMIT_SCENARIO_LOG2 if name == "limit" else LIMIT_LOG2
            print(f"{p}: {write_vectors(p, name, fs_code, pink, limit)} frames")


if __name__ == "__main__":
    main()
