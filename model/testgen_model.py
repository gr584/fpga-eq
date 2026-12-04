"""Bit-exact model of the test-signal generator.

The integer arithmetic here is the BIT-EXACT CONTRACT for rtl/testgen/testgen.vhd
(rtl-spec-v2 section 5.5). Tables and per-rate defaults come from model/testgen_tables.py,
which also writes the VHDL package rtl/testgen/testgen_tables_pkg.vhd, so model and
hardware always use the same numbers.

    uv run python -m model.testgen_model vectors <dir>   # write every scenario's vector file

Integer conventions: Python ints (unbounded); `>>` on a negative number is an arithmetic
shift (floor division by a power of two), exactly like numeric_std shift_right() on
`signed`. The asserts check the value ranges the hardware's register widths rely on.

Waveforms (`W` command): 0 dual sine (997/1503 Hz at 44.1 kHz, -1 dBFS, exactly the old
max1000 self-test source), 1 sine at increment `F`, 2 exponential sweep between `E`
edges with step `S`, 3 white noise, 4 pink noise, 5 silence. `L` attenuates in 1 dB
steps, `K` switches channels A/B on and off, `R` loads a rate code's defaults.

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

DUAL, SINE, SWEEP, WHITE, PINK, SILENCE = range(6)
WAVE_NAMES = ("dual sine", "sine", "log sweep", "white noise", "pink noise", "silence")
LFSR_MASK = 0x80200003          # x^32 + x^22 + x^2 + x + 1, Galois form
LFSR_SEED = 0x9E3779B9
SW_LO_MIN = 28672               # 14.0 in Q5.11
SW_HI_MAX = 63487               # 31.0 - 2^-11
SAT = (1 << 23) - 1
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
    assert inc < 1 << 31
    return inc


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
# Host helpers (max1000/host/selftest_proto.py uses the same formulas)


def sine_inc(f_hz: float, fs: float) -> int:
    """`F` value for a sine of f_hz at frame rate fs."""
    return round(f_hz / fs * 2 ** 32)


def sweep_q11(f_hz: float, fs: float) -> int:
    """Sweep edge (Q5.11 log2 of the phase increment) for f_hz at frame rate fs."""
    return round(math.log2(f_hz * 2 ** 32 / fs) * 2048)


def sweep_step(lo: int, hi: int, seconds: float, fs: float) -> int:
    """`S` value for a sweep from edge lo to edge hi lasting `seconds`."""
    return max(1, round((hi - lo) * 2 ** 24 / (seconds * fs)))


# --------------------------------------------------------------------------------------
# Generator


class TestGen:
    """The generator's settings and state; one `frame()` per req."""

    __test__ = False    # not a pytest class

    def __init__(self, fs_code: int = 2, pink: bool = True):
        self.has_pink = pink
        self.reset(fs_code)

    def reset(self, fs_code: int) -> None:
        self.wave, self.route, self.atten = DUAL, 3, 0
        self._load_defaults(fs_code)
        self.count = 0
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

    def command(self, letter: str, v: int) -> bool:
        """letter: command, v: 32-bit data (d3 d2 d1 d0). Returns True if accepted."""
        assert 0 <= v < 1 << 32
        if letter == "W" and v <= 5 and (v != PINK or self.has_pink):
            self.wave = v
            self.restart()
        elif letter == "F" and v < 1 << 31:
            self.f_inc = v
        elif letter == "L" and v <= 127:
            self.atten = v
        elif letter == "S" and 1 <= v < 1 << 24:
            self.sw_step = v
        elif letter == "E" and SW_LO_MIN <= (v & 0xFFFF) < (v >> 16) <= SW_HI_MAX:
            self.sw_lo, self.sw_hi = v & 0xFFFF, v >> 16
        elif letter == "K" and v <= 3:
            self.route = v
        elif letter == "R" and v <= 7:
            self._load_defaults(v)
        else:
            return False
        return True

    def status(self) -> tuple:
        return (self.wave, self.route, self.atten, self.k_a, self.k_b, self.f_inc,
                self.sw_step, self.sw_lo, self.sw_hi, self.count)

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

    def frame(self) -> tuple[int, int, bool]:
        """Compute one frame: (sample A, sample B, sync = this sample starts a sweep)."""
        sync = False
        w = self.wave
        if w == DUAL:
            self.p_a = (self.p_a + (self.k_a << 20)) & M32
            self.p_b = (self.p_b + (self.k_b << 20)) & M32
            xa, xb = sine(self.p_a), sine(self.p_b)
        elif w == SINE:
            self.p_a = (self.p_a + self.f_inc) & M32
            xa = xb = sine(self.p_a)
        elif w == SWEEP:
            if self.fresh:
                sync, self.fresh = True, False
                self.count = (self.count + 1) & 0xFF
            self.p_a = (self.p_a + exp2_inc(self.lam)) & M32
            xa = xb = sine(self.p_a)
            self.lam += self.sw_step
            assert self.lam < 1 << 40
            if self.lam >> 24 >= self.sw_hi:
                self.lam, self.fresh = self.sw_lo << 24, True
        elif w in (WHITE, PINK):
            wa, wb = self.white(), self.white()
            xa, xb = (wa, wb) if w == WHITE else (self.pink(0, wa), self.pink(1, wb))
        else:
            xa = xb = 0
        a = level(xa, self.atten) if self.route & 1 else 0
        b = level(xb, self.atten) if self.route & 2 else 0
        assert -(1 << 23) <= a < 1 << 23 and -(1 << 23) <= b < 1 << 23
        return a, b, sync


# --------------------------------------------------------------------------------------
# Test-vector scenarios (sim/tb/testgen/vunit_cfg.py)
#
# An op list is a sequence of ("cmd", letter, value), ("frames", n), ("reset",) and
# ("status",). write_vectors() runs it through the model and writes one line per
# operation (sim/tb/testgen/tb_testgen.vhd reads it):
#   0 <code> <data_hi16> <data_lo16> <ok>   command, expect cmd_ok (1) or cmd_bad (0)
#   1 <a> <b> <sync>                         frame: expected samples and sync pulses
#   2                                        reset
#   3 <wave> <route> <atten> <k_a> <k_b> <finc_hi16> <finc_lo16> <step> <lo> <hi> <count>
#   4 <v> <pink_clamp(v)>                    ("clamp", v): checks the VHDL function
#                                            tg_pink_clamp directly (v: 28-bit signed)

SCENARIOS = ("dual_44k1", "reset_96k", "sine_level_route", "sweep_edges", "sweep_full",
             "noise", "no_pink", "mixed", "jitter")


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
    elif name == "mixed":
        ops += _mixed_ops(random.Random(2026), 3000, pink)
    elif name == "jitter":      # short frame runs: many commands next to frames
        ops += _mixed_ops(random.Random(1203), 2000, pink, max_run=4)
    else:
        raise ValueError(f"unknown scenario {name}")
    return ops


def _mixed_ops(rng: random.Random, n_frames: int, pink: bool,
               max_run: int = 59) -> list[tuple]:
    bad = [("W", 6), ("W", 255), ("L", 128), ("L", 1 << 31), ("F", 1 << 31), ("F", M32),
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
            kind = rng.choice("WWWFLSEKR")
            if kind == "W":
                v = rng.randrange(6)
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
        elif r < 0.55:
            ops.append(("status",))
        else:
            n = rng.randrange(1, max_run + 1)
            ops.append(("frames", n))
            frames += n
    ops.append(("status",))
    return ops


def write_vectors(path, scenario: str, fs_code: int = 2, pink: bool = True) -> int:
    """Write the vector file for `scenario`; returns the number of frames."""
    g = TestGen(fs_code, pink)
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
            print(f"{p}: {write_vectors(p, name, fs_code, pink)} frames")


if __name__ == "__main__":
    main()
