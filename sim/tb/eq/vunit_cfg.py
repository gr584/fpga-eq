"""VUnit configurations for the Cmod A7's EQ (called from sim/run.py): the IIR engine's
testbench tb_eq_iir, the command layer's tb_eq_block and the FIR engine's tb_eq_fir.

Each configuration's vector file comes from the bit-exact model (model/eq_iir.py,
model/eq_fir.py), written into the test's output_path by a pre_config hook.

tb_eq_iir replays it through rtl/eq/eq_iir.vhd and checks every output sample, the
latency, busy, the change status (cur_bank, cur_tap, sw_busy) and the saturation strobes. Requests come in the
idle gap, during a sample's computation and on an in_valid clock.

    init       no coefficient writes: the start contents (identity stages, unity gain)
               pass every input unchanged, with bypass fades and bank switches (clear
               and handoff, with warm-up) in between: a crossfade of two equal sides
               is exact; full-scale and random inputs; requests while busy (ignored)
    filters    realistic EQs: bank 1 written while bank 0 runs (writes during the
               computation); bypass off with a fade; a switch to bank 1 with clear,
               warm-up and fade; a small edit into bank 0 with handoff and a fade;
               a switch with fade 0 (at once); bypass on and off at once; a reset in the
               middle of a fade, a request right after it; requests while busy and on
               in_valid clocks. Nothing may saturate (checked in the pre_config)
    saturate   boosts in a row and a full-scale square wave: node saturation (48 bits,
               +24 dB) and output saturation (24 bits), both polarities, also during a
               fade
    random     random coefficient words (any 48-bit value, mostly unstable filters),
               random requests and resets; own random nodes and dry samples for each
               bank, all taps, banks committed and not: every product, accumulator and
               saturation bit
    small      G_STAGE_LOG2 = 1: the address fields at another generic value, random words
               and requests

tb_eq_block replays commands and samples through rtl/eq/eq_block.vhd (eq_ctl, eq_fir, eq_iir),
each at its exact clock: FIR and IIR uploads, seals, commits, tap changes, refused commands,
status, resets, and every output sample and saturation strobe against model.eq_fir.Chain.

    small      2 biquads, 2 x 32 taps: every rule of the commands, accepted and refused; X,
               Y and H at every critical clock around T_IN and T_IIR, beside changes that
               begin and end there; resets in uploads; random commands
    odd        4 biquads, 3 x 16 taps, the same
    full       the board's sizes: a FIR upload, a commit onto it, every tap

tb_eq_fir replays samples, tap writes and resets through rtl/eq/eq_fir.vhd and checks every
result, delay tap and output clock (S x 2^n: S segments of 2^n taps per channel):

    small      2 x 32: random taps, samples and delays; taps written between samples, just
               before, during and after the MAC run (only the results of the bank written
               during it don't count); resets between samples and at every clock of a
               sample, the first sample at every critical clock of the history's clear
    tiny       2 x 2, the same
    odd        3 x 16, the same: a segment count that is not a power of two
    ten        10 x 16, the same: the longest lane sum
    limits     2 x 32: the largest result the sum rule allows, both signs, the largest
               product, and sums that wrap
    impulse    2 x 32: an impulse of 2^22 gives every tap back as m * 2^22
    full       8 x 1024, as on the board: 8,192 + 300 samples, so every tap meets a sample;
               nearly every result of F1's channel B wraps, in one lane alone, too
"""

from __future__ import annotations

import math
import random
from pathlib import Path

from model import eq_fir as fir
from model import eq_iir as eq
from model import fir_coef as fc
from model.eq_iir import Request as Rq

G_FILE = "eq_vectors.txt"
FS_MAX = (1 << 23) - 1
W_MAX = (1 << 47) - 1


def _sig(n: int, rng: random.Random, amp: float = 0.5) -> list[int]:
    out = []
    for i in range(n):
        v = amp * FS_MAX * (0.6 * math.sin(2 * math.pi * 997 * i / 48000)
                            + 0.3 * math.sin(2 * math.pi * 61 * i / 48000)) \
            + rng.gauss(0, 0.02 * FS_MAX)
        out.append(max(-FS_MAX - 1, min(FS_MAX, int(round(v)))))
    return out


def _load(bank: int, a: eq.ChannelEq, b: eq.ChannelEq, sl: int, op: str = "w") -> list[tuple]:
    return [(op, ad, w) for ad, w in eq.bank_writes(bank, a, b, sl)] + [("c", bank, 1)] * (op == "w")


def _interleave_writes(writes: list[tuple], samples: list[tuple]) -> list[tuple]:
    """Each 'wb' write goes before one sample (at most one per sample)."""
    ops = []
    for i, s in enumerate(samples):
        if i < len(writes):
            ops.append(writes[i])
        ops.append(s)
    ops += [("w", w[1], w[2]) for w in writes[len(samples):]]
    return ops


def _rnd_word(rng: random.Random) -> int:
    if rng.random() < 0.8:
        return rng.randint(-W_MAX - 1, W_MAX)
    return rng.choice([-W_MAX - 1, W_MAX, 0, eq.ONE, -eq.ONE, 1, -1])


def _rnd_req(rng: random.Random, big: bool = False, keep: bool = False) -> Rq:
    """keep: the other bank's history may be kept (it has run since its last restart)."""
    if keep and rng.random() < 0.4:
        return Rq(True, keep=True, clear=rng.random() < 0.5, warm=rng.choice([0, 0, 1]),
                  fade=rng.choice([0, 1, 2, 3, 4]))
    if rng.random() < 0.3:
        return Rq(True, stay=True, clear=rng.random() < 0.5, warm=rng.choice([0, 1]), fade=rng.choice([0, 2]))
    if rng.random() < 0.6:
        return Rq(True, clear=rng.random() < 0.5, warm=rng.choice([0, 0, 1, 2]),
                  fade=rng.choice([0, 1, 2, 3, 4] + ([6, 15] if big else [])))
    return Rq(False, bypass=rng.choice([fir.CHAIN, fir.DRY, fir.FIR_ONLY]), fade=rng.choice([0, 1, 2, 3]),
              warm=rng.choice([0, 0, 0, 3]), clear=rng.random() < 0.5)


def _rnd_nodes(rng: random.Random) -> tuple:
    """A sample with a value of its own for each bank, channel and the dry tap."""
    return ("n", [[_rnd_word(rng) for _ in range(2)] for _ in range(2)],
            [[rng.randint(-FS_MAX - 1, FS_MAX) if rng.random() < 0.8 else rng.choice([FS_MAX, -FS_MAX - 1])
              for _ in range(2)] for _ in range(2)])


def scenario(name: str, sl: int = eq.STAGE_LOG2, seed: int = 1) -> list[tuple]:
    rng = random.Random(seed)
    n_st = 1 << sl
    ops: list[tuple] = []
    whens = ["gap", "during", "late"]

    if name == "init":
        edge = [FS_MAX, -FS_MAX - 1, 0, 1, -1, FS_MAX - 1, -FS_MAX]
        reqs = [Rq(False, bypass=False, fade=2), Rq(True, clear=True, warm=1, fade=3),
                Rq(True, clear=False, fade=1), Rq(False, bypass=fir.FIR_ONLY, fade=0),
                Rq(True, clear=False, warm=1, fade=4), Rq(False, bypass=False, fade=5)]
        for i in range(150):
            a = edge[i % len(edge)] if i < 14 else rng.randint(-FS_MAX - 1, FS_MAX)
            b = edge[(i + 3) % len(edge)] if i < 14 else rng.randint(-FS_MAX - 1, FS_MAX)
            ops.append(("s", a, b))
            if i % 13 == 0:
                ops.append(("c", rng.randrange(2), rng.randrange(2)))       # unity either way
            if i % 21 == 3:
                ops.append(("q", reqs[(i // 21) % len(reqs)], whens[i % 3]))
            elif i % 21 == 5:
                ops.append(("q", Rq(False, bypass=True), "during"))     # mostly busy
        return ops

    if name == "filters":
        bands_a = [eq.peak(31, 6, -9), eq.peak(63, 4, -5), eq.low_shelf(120, 0.7, 3),
                   eq.peak(250, 2, -4), eq.peak(1800, 1.5, 2.5), eq.high_shelf(9000, 0.7, -3),
                   eq.high_pass(18, 0.707), eq.notch(50, 20), eq.peak(12, 16, -10),
                   eq.notch(15, 30)]
        bands_b = [eq.peak(42, 8, -12), eq.all_pass(500, 0.7), eq.low_pass(15000, 0.707),
                   eq.peak(90, 3, 6), eq.low_shelf(20, 0.7, 6)]
        set0 = (eq.ChannelEq([eq.stage_words(x) for x in bands_a[:n_st]], eq.gain_word_db(-6)),
                eq.ChannelEq([eq.stage_words(x) for x in bands_b[:n_st]], eq.gain_word_db(-6)))
        set1 = (eq.ChannelEq([eq.stage_words(x) for x in bands_b[:n_st]], eq.gain_word_db(-3)),
                eq.ChannelEq([eq.stage_words(x) for x in bands_a[:n_st]], eq.UNITY_GAIN))
        edit = (eq.ChannelEq([eq.stage_words(eq.peak(42, 8, -12.5))] + set1[0].stages[1:],
                             set1[0].gain), set1[1])
        xa, xb = _sig(1200, rng), _sig(1200, rng, 0.7)
        i = 0

        def run(n: int, req: Rq | None = None, when: str = "gap") -> None:
            nonlocal i
            for j in range(n):
                ops.append(("s", xa[i], xb[i]))
                i += 1
                if req is not None and j == 0:
                    ops.append(("q", req, when))

        # bank 0 has set0 before anything runs; bypass is on after configuration
        ops.extend(_load(1, *set0, sl))
        ops.append(("q", Rq(True, clear=True)))                     # -> bank 1, at once
        run(3)
        ops.extend(_load(0, *set0, sl))                             # bank 0 = set0 too
        ops.append(("q", Rq(True, clear=False, fade=0)))            # -> bank 0, handoff
        run(3)
        run(60, Rq(False, bypass=False, fade=4), "during")          # bypass off, 16 samples
        smp = []
        for _ in range(120):
            smp.append(("s", xa[i], xb[i]))
            i += 1
        ops.extend(_interleave_writes(_load(1, *set1, sl, "wb"), smp))   # bank 1 while 0 runs
        ops.append(("c", 1, 1))
        ops.append(("q", Rq(True, clear=True, warm=2, fade=5)))      # 32 warm, 32 fade
        ops.append(("q", Rq(False, bypass=True)))                    # busy: ignored
        run(90, Rq(False, bypass=True), "during")                    # busy: ignored
        ops.extend(_load(0, *edit, sl))                              # the edit into bank 0
        run(2, Rq(True, clear=False, fade=3), "late")                # handoff, 8 samples
        run(40)
        run(30, Rq(False, bypass=True, fade=0), "during")            # bypass at once
        run(30, Rq(False, bypass=False, fade=1))
        ops.extend(_load(1, *set0, sl))
        run(10, Rq(True, clear=True, fade=6))                        # 64-sample fade
        ops.append(("r",))                                           # reset in the fade
        ops.append(("q", Rq(False, bypass=False, fade=2)))           # right after it
        run(60)
        ops.extend(_load(1, *set1, sl))
        run(1, Rq(True, clear=False, fade=2), "late")
        run(200)
        return ops

    if name == "saturate":
        boost = eq.stage_words(eq.peak(1000, 0.5, 17.9))
        shelf = eq.stage_words(eq.low_shelf(2000, 0.7, 17.9))
        big = (eq.q_coef(7.9), 0, 0, 0, 0)
        a = eq.ChannelEq([boost] * min(3, n_st), eq.gain_word(7.9))
        b = eq.ChannelEq(([shelf, big] * 2)[:n_st], eq.gain_word(-7.9))
        ops.extend(_load(1, a, b, sl))
        ops.append(("q", Rq(True, clear=True)))
        for i in range(400):
            sq = FS_MAX if (i // 24) % 2 else -FS_MAX - 1
            ops.append(("s", sq, -sq - 1 if i % 7 else sq))
            if i == 5:
                ops.append(("q", Rq(False, bypass=False)))
            if i == 150:
                ops.extend(_load(0, b, a, sl))
                ops.append(("q", Rq(True, clear=False, fade=6)))
        return ops

    if name in ("random", "small"):
        # the model follows along (as write_vectors will replay it) to know the shadow
        # bank: write only the bank that nothing uses, between changes, in the gap or
        # while a sample runs (the model refuses a write into a bank in use)
        m = fir.Replay(sl)

        def add(op: tuple) -> None:
            ops.append(op)
            m(op)

        for blk in range(10 if name == "random" else 40):
            while m.busy:                             # let the change finish
                add(_rnd_nodes(rng))
            shadow = 1 - m.e.cur_bank
            writes = [("wb" if rng.random() < 0.5 else "w",
                       eq.coef_addr(shadow, 0, 0, 0, sl) + i, _rnd_word(rng))
                      for i in range(1 << (sl + 4))]
            rng.shuffle(writes)
            smp = []
            for _ in range(len(writes) // 4):
                r = rng.random()
                a = rng.randint(-FS_MAX - 1, FS_MAX) if r < 0.7 else rng.choice([FS_MAX, -FS_MAX - 1, 0])
                smp.append(("s", a, rng.randint(-FS_MAX - 1, FS_MAX)) if r < 0.3 else _rnd_nodes(rng))
            wb = [w for w in writes if w[0] == "wb"]
            for op in [w for w in writes if w[0] == "w"] + _interleave_writes(wb, smp):
                add(op)
            add(("c", shadow, int(rng.random() < 0.8)))
            add(("q", _rnd_req(rng), rng.choice(whens)))
            for _ in range(rng.randint(5, 40)):
                add(_rnd_nodes(rng))
                if rng.random() < 0.1:                               # maybe ignored
                    add(("q", _rnd_req(rng, keep=all(m.e.valid) and not m.busy), rng.choice(whens)))
                if rng.random() < 0.02:
                    add(("r",))
        return ops

    raise ValueError(name)


# name: (scenario, G_STAGE_LOG2, G_GAP, seed)
CONFIGS = {
    "init": ("init", 5, 20, 1),
    "filters": ("filters", 5, 10, 2),
    "saturate": ("saturate", 5, 3, 3),
    "random": ("random", 2, 10, 4),
    "small": ("small", 1, 5, 5),
}


def _pre(scen: str, sl: int, seed: int):
    def pre(output_path: str) -> bool:
        r = fir.write_vectors(Path(output_path) / G_FILE, scenario(scen, sl, seed), sl)
        sat = r.e.sat
        print(f"{scen}: {r.n} samples, {r.e.n_changes} changes, saturated results: "
              f"{sat[eq.NODE_W]} nodes, {sat[eq.SAMPLE_W]} outputs; samples with a saturated node "
              f"in a bank in use: {r.e.n_node_sat}, output: {r.e.n_out_sat}")
        if scen == "filters" and any(sat.values()):
            print("filters: a realistic EQ must not saturate")
            return False
        if scen == "saturate" and not all(sat.values()):
            print("saturate: both kinds of saturation must occur")
            return False
        return True
    return pre


# --- tb_eq_block: commands, status and audio ----------------------------------------------

BLOCK_FILE = "block_vectors.txt"
OPS = {"A": 1, "D": 2, "X": 3, "Y": 4, "H": 5, "J": 6, "Z": 7, "V": 8}


def _s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


class _BlockScript:
    """Builds tb_eq_block's vector file on a timeline: samples run on by themselves, `gap`
    clocks apart and a random bit more; commands go in as soon as the block is not busy, or at
    a given clock. The model takes each at its place: a sample at T_IN (the clock of in_valid)
    first, then a command on the same clock, and T_IIR, `lat_fir` clocks later, before every
    command that comes after it."""

    def __init__(self, sl: int, seg_log2: int, segs: int, d: int, seed: int, gap: int = 0):
        self.c = fir.Chain(sl, segs << seg_log2, d)
        self.sl, self.n = sl, segs << seg_log2
        self.lat_fir = (1 << seg_log2) + 66
        self.gap = max(self.lat_fir + 8, 20 * (1 << sl) + 27, gap)
        self.rng = random.Random(seed)
        self.lines: list[str] = []
        self.t = 0                      # the clock that the model has reached
        self.line_t = 0                 # clock of the last line
        self.free = 0                   # a command may come from here on
        self.next_in = 3
        self.iir_at: int | None = None  # T_IIR of the sample in the FIR
        self.seen: set = set()
        self.phases: set = set()        # (letter, verdict, clocks since T_IN)
        self.last_in = 0
        self.n_sat = [0, 0]             # samples with a saturated node in use, output
        self.amp = FS_MAX

    def _emit(self, clock: int, text: str) -> None:
        assert clock >= self.t
        self.lines.append(f"{clock - self.line_t} {text}")
        self.t = self.line_t = clock

    def advance(self, clock: int) -> None:
        """Everything that happens before a command at `clock`."""
        while True:
            if self.iir_at is not None and self.iir_at < clock:
                i = self.c.iir
                sat = i.n_node_sat, i.n_out_sat
                ya, yb = self.c.t_iir()
                sat = i.n_node_sat - sat[0], i.n_out_sat - sat[1]
                self.lines[self.smp_line] += f" {ya} {yb} {sat[0]} {sat[1]}"
                self.n_sat = [x + y for x, y in zip(self.n_sat, sat)]
                self.t = self.iir_at + 1
                self.iir_at = None
            elif self.next_in <= clock:
                r = self.rng
                a, b = (r.randint(-self.amp - 1, self.amp) if r.random() < 0.9 else
                        r.choice([self.amp, -self.amp - 1, 0]) for _ in range(2))
                self.last_in = self.next_in
                self._emit(self.next_in, f"0 {a} {b}")
                self.smp_line = len(self.lines) - 1
                self.c.t_in(a, b)
                self.iir_at = self.next_in + self.lat_fir
                self.next_in += self.gap + r.choice([0, 0, 1, r.randrange(20)])
            else:
                return

    def cmd(self, letter: str, data: int = 0, at: int | None = None) -> bool:
        if at is None:
            at = max(self.free, self.t) + self.rng.choice([0, 0, 1, 2])
        assert at >= max(self.free, self.t)
        self.advance(at)
        ok = self.c.command(letter, data & 0xFFFFFFFF)
        self._emit(at, f"{OPS[letter]} {_s32(data)} {int(ok)}")
        self.free = at + (34 if ok and letter == "J" else 33 if ok and letter in "DH" else 1)
        self.seen.add((letter, ok))
        self.phases.add((letter, ok, at - self.last_in))
        return ok

    def phase(self, rel: int) -> int:
        """The clock `rel` from the next T_IN at which a command can come."""
        while self.next_in + rel < max(self.free, self.t):
            self.advance(self.next_in)
        return self.next_in + rel

    def samples(self, n: int) -> None:
        for _ in range(n):
            self.advance(self.next_in)

    def status(self) -> None:
        at = self.t + 1
        self.advance(at)
        c = self.c.ctl
        bank, src, da, db, tap = c.path
        self._emit(at, " ".join(map(str, [
            10, bank, tap, src, da, db, int(c.change), int(c.open), _s32(c.crcs[0]), _s32(c.crcs[1]), c.commits,
            int(c.fopen is not None), c.fopen or 0, c.fvalid[0] | c.fvalid[1] << 1,
            _s32(c.fcrc[0]), _s32(c.fcrc[1]), c.seals])))

    def settle(self) -> None:
        """Samples until no change is pending or running."""
        while self.c.ctl.change:
            self.samples(1)
            if self.iir_at is not None:
                self.advance(self.iir_at + 1)
        self.status()

    def reset(self, at: int | None = None) -> None:
        at = max(self.free, self.t) + 1 if at is None else at
        self.advance(at)
        if self.iir_at is not None:                 # never comes out
            self.lines[self.smp_line] += " 0 0 0 0"
            self.iir_at = None
        self.c.reset()
        self._emit(at, "9")
        self.free = at + 1
        self.next_in = at + 1 + self.rng.randrange(self.gap)

    def load_fir(self, bank: int, words: list[int], crc: int | None = None) -> bool:
        ok = self.cmd("H", bank)
        for w in words:
            self.cmd("J", w)
        return self.cmd("Z", fc.fir_crc(bank, words) if crc is None else crc) and ok

    def image(self, words: list[int], data: int) -> int:
        """'A' and the 'D's; the data of the 'X' that belongs to them."""
        self.cmd("A", data)
        for w in words:
            self.cmd("D", w)
        return eq.bank_crc(words)

    def commit(self, words: list[int], data: int, at: int | None = None) -> bool:
        crc = self.image(words, data)
        ok = self.cmd("X", crc, self.phase(at) if at is not None else None)
        self.status()
        return ok

    # contents
    def taps(self, shift: int = 4) -> list[int]:
        return [v >> shift for v in fc.lcg_taps(self.n, self.rng.randrange(1 << 30), 0)]

    def fir_words(self, shift: int = 4) -> list[int]:
        return fc.fir_image(self.taps(shift), self.taps(shift), self.n)

    def eq_words(self, path=(fir.KEEP, 0, 0), wild: bool = False) -> list[int]:
        """A tame EQ, or random words (mostly unstable filters: saturation)."""
        r = self.rng
        chs = []
        for _ in (0, 1):
            st = ([tuple(_rnd_word(r) for _ in range(5)) for _ in range(1 << self.sl)] if wild else
                  [eq.stage_words(eq.peak(r.uniform(60, 9000), r.uniform(0.5, 4), r.uniform(-9, 6)))
                   for _ in range(r.randint(0, 1 << self.sl))])
            chs.append(eq.ChannelEq(st, eq.gain_word(r.uniform(0.1, 0.9)), eq.gain_word(r.uniform(0.1, 1))))
        return eq.bank_image(*chs, self.sl, path)

    def path(self) -> tuple[int, int, int]:
        r = self.rng
        return r.randrange(4), *(r.choice([0, 1, self.n - 1, self.n, self.c.ctl.d_reset,
                                           r.randrange(self.n)]) for _ in (0, 1))


def _block_rules(s: _BlockScript) -> None:
    """Every rule once, accepted and refused."""
    c, sd = s.c, eq.start_data
    s.status()
    s.samples(s.c.ctl.d_reset + 5)                  # after the reset: dry, unity gain
    for x in (("D", 1), ("X", 0), ("J", 1), ("Z", 0), ("H", 2), ("Y", fir.CHAIN), ("Y", fir.FIR_ONLY),
              ("Y", 3)):
        assert not s.cmd(*x)
        s.status()
    assert not s.commit(s.eq_words(), sd())         # a handoff before the first commit
    assert not s.commit(s.eq_words((fir.F0, 1, 1)), sd(clear=True))         # F0 is not valid
    for path in ((fir.DLY, s.n, 0), (fir.DLY, 0, s.n)):
        assert not s.commit(s.eq_words(path), sd(clear=True))
    img = s.eq_words()
    for words in (img[:-1], img + [5]):             # one word short, one too many (refused)
        assert not s.commit(words, sd(clear=True))
    assert s.commit(s.eq_words(), sd(clear=True, fade=2, warm=1))
    assert not s.cmd("A", 0) and not s.cmd("Y", fir.CHAIN)
    s.settle()
    assert s.cmd("A", 0) and s.cmd("D", 1) and s.cmd("Y", fir.DRY)
    assert not s.cmd("A", 0) and not s.cmd("D", 2)  # a refused 'A' closes the upload, too
    s.settle()
    assert s.cmd("Y", fc.tap_data(fir.CHAIN, 2))
    s.settle()
    s.samples(5)
    # FIR uploads: too short, too long, wrong checksums, an upload aborted within a tap, sums
    w = s.fir_words()
    for words, crc in ((w[:-1], None), (w, 1), (w, fc.fir_crc(1, w)), (w + [5], fc.fir_crc(0, w))):
        assert not s.load_fir(0, words, crc)
        s.status()
    for k in range(1, 9):
        s.cmd("H", 0)
        for x in w[:k]:
            s.cmd("J", x)
    assert s.load_fir(0, w)
    s.status()
    for bad in (4, 1 << 31):                        # a refused 'H' ends the upload, too
        assert s.cmd("H", 1) and s.cmd("J", 1) and not s.cmd("H", bad) and not s.cmd("J", 2)
    s.status()
    lim = [M_MAX if i % 3 else -M_MAX for i in range(16)]       # sum |m| = 2^21 - 16
    far = [M_MAX] * 33                              # beyond 2^22, with bit 21 of the sum 0
    end = [0] * (s.n - 17) + [M_MAX] * 17
    for a, b, ok in ((lim + [16], [1], False), ([1], lim + [-16], False), (far, [], False),
                     ([], far, False), (end, [], False), ([], end, False), (lim + [15], lim + [-15], True)):
        assert s.load_fir(1, fc.fir_image(a, b, s.n)) == ok
        s.status()
    assert s.commit(s.eq_words((fir.F0, 7, 9)), sd(clear=True, fade=3))
    s.settle()
    s.samples(s.n)
    for path in ((fir.F0, 7, 8), (fir.F0, 6, 9), (fir.F1, 7, 9)):           # no handoff
        assert not s.commit(s.eq_words(path), sd(fade=1))
    for path in ((fir.F0, 7, 9), (fir.KEEP, 3, s.n)):
        assert s.commit(s.eq_words(path), sd(fade=1))
        s.settle()
    s.samples(9)
    assert s.cmd("Y", fc.tap_data(fir.FIR_ONLY, 3))
    s.settle()
    # 'H' closes an open IIR upload; an IIR upload opened later runs beside the FIR's
    s.cmd("A", 1)
    assert s.cmd("H", 1) and not s.cmd("D", 0)
    s.status()
    img, w = s.eq_words((fir.DLY, 1, 0)), s.fir_words()
    s.cmd("H", 1)
    s.cmd("A", 1)
    for i in range(max(len(img), len(w))):
        for letter, words in (("D", img), ("J", w)):
            if i < len(words):
                s.cmd(letter, words[i])
    s.status()
    assert s.cmd("X", eq.bank_crc(img)) and s.cmd("Z", fc.fir_crc(1, w))
    s.settle()
    # ignored bits: of 'A', of 'Y', of the path words and of the high words
    img = s.eq_words((fir.F1, 5, 4))
    img = [w ^ 0xFFFF0000 if i % 2 else w for i, w in enumerate(img)]
    for ch in (0, 1):
        i = 2 * eq.coef_addr(0, ch, 0, eq.K_PATH, s.sl)
        img[i] |= 0xFFFC0000 if ch == 0 else 0xFFFF0000
        img[i + 1] = 0xFFFFFFFF
    assert s.commit(img, 0xFF0D)
    s.settle()
    assert s.cmd("Y", 0xFFFFFF0C) and c.ctl.change
    s.settle()
    s.samples(20)
    # two slots: load without switching, switch to and fro, what is refused, what empties one
    for k in (0, 1):
        if not c.ctl.fvalid[k]:
            assert s.load_fir(k, s.fir_words())
    play = lambda: c.ctl.path[0]                    # noqa: E731
    used = c.ctl.path[1] - fir.F0                   # the playing slot's FIR bank
    assert used in (0, 1)
    assert not s.cmd("V", play())                   # it plays already
    other = (fir.F0 + 1 - used, 3, 4)
    assert s.commit(s.eq_words(other), sd(clear=True, fade=3, warm=2, load=True))
    assert not s.cmd("V", 1 - play())               # not taken yet
    s.settle()
    s.samples(3)
    assert s.cmd("V", 0xFFFFFF0E | 1 - play() | 2 << 4) and not s.cmd("V", play())    # before it has settled
    s.status()
    s.settle()
    for _ in range(3):
        s.samples(4)
        assert s.cmd("V", 1 - play() | 1 << 4)      # at once
        s.settle()
    for j in range(19):                             # a switch at every sample of a settling time
        assert s.commit(s.eq_words((fir.KEEP, 0, 0)), sd(clear=True, warm=1, load=True))
        s.settle()
        s.samples(j)
        assert s.cmd("V", 1 - play())
        s.settle()
    assert s.commit(s.eq_words((fir.KEEP, 0, 0)), sd(load=True))     # a handoff into the spare slot
    s.settle()
    s.samples(5)
    assert s.cmd("V", 1 - play() | 1 << 4)
    s.settle()
    used = c.ctl.path[1] - fir.F0
    assert s.cmd("H", 1 - used) and s.cmd("V", 1 - play())           # both use the same one: no harm
    s.settle()
    assert s.load_fir(1 - used, s.fir_words())
    assert s.commit(s.eq_words((fir.F0 + 1 - used, 0, 0)), sd(clear=True, warm=1, load=True))
    s.settle()
    assert s.cmd("H", 1 - used) and not s.cmd("V", 1 - play())       # its FIR is written: empty
    s.status()
    assert s.commit(s.eq_words(), sd(clear=True, warm=1, load=True))
    s.settle()
    assert s.cmd("A", 0) and not s.cmd("V", 1 - play())
    s.status()


def _block_phases(s: _BlockScript) -> None:
    """'X', 'Y', 'H' and resets at every critical clock around T_IN and T_IIR, beside changes that
    wait, begin, run and end there."""
    lf = s.lat_fir
    rels = [-2, -1, 0, 1, 2, 3, 5, 8, lf // 2, lf - 2, lf - 1, lf, lf + 1, lf + 2, lf + 4, lf + 7]
    sd = eq.start_data

    def fill() -> None:
        for bank in (0, 1):
            if not s.c.ctl.fvalid[bank]:
                assert s.load_fir(bank, s.fir_words())

    def begin() -> None:
        fill()
        assert s.commit(s.eq_words((fir.F0, 3, 5)), sd(clear=True))
        s.settle()

    s.reset()
    begin()
    for i, rel in enumerate(rels):
        cur = s.c.ctl.path[1]                       # F0 or F1: the other one next
        new = fir.F0 + fir.F1 - cur
        d = [s.rng.randrange(s.n) for _ in (0, 1)]
        assert s.commit(s.eq_words((new, *d)), sd(clear=True, fade=i % 2, warm=i % 3 == 0), at=rel)
        # the bank it leaves, and the one it goes to: refused until the change is over
        while s.c.ctl.change:
            s.cmd("H", s.rng.randrange(2), s.phase(s.rng.choice(rels)))
            s.status()
        s.settle()
        fill()
        # the clock on which a change ends: fade 0 begins at one T_IIR and ends at the next
        cur = s.c.ctl.path[1]
        assert s.commit(s.eq_words((fir.F0 + fir.F1 - cur, *d)), sd(clear=True), at=-5)
        s.samples(1)
        ok = s.cmd("H", cur - fir.F0, s.phase(rel) if rel < 0 else s.phase(0) + rel)
        assert ok == (rel > lf)
        s.status()
        s.settle()
        fill()
        # a tap change, 5 clocks before T_IN: a commit is refused until it is over; the bank that
        # the idle IIR bank names is free, the current source is not
        for what in ("X", "H"):
            crc = s.image(s.eq_words(), 0)
            assert s.cmd("Y", fc.tap_data(i % 3, 1), s.phase(-5))
            at = s.next_in + rel
            if what == "X":
                assert not s.cmd("X", crc, at)
            else:
                old = s.c.ctl.src[1 - s.c.iir.cur_bank] - fir.F0
                assert s.cmd("H", old, at) and not s.cmd("H", 1 - old)
            s.status()
            s.settle()
        fill()
        # a load only and a switch at this clock, while the slot still settles or later; an 'H' for a
        # FIR bank of the one that leaves, right behind them
        assert s.commit(s.eq_words((fir.KEEP, 0, 0)), sd(clear=True, warm=i % 2, load=True), at=rel)
        s.cmd("H", s.rng.randrange(2), s.phase(s.rng.choice(rels)))
        s.status()
        s.settle()
        fill()
        if not s.c.iir.committed[1 - s.c.iir.cur_bank]:
            assert s.commit(s.eq_words((fir.KEEP, 0, 0)), sd(clear=True, warm=i % 2, load=True))
            s.settle()
        s.samples(i % 5)
        for n in (0, 1):
            assert s.cmd("V", 1 - s.c.iir.cur_bank | (i + n) % 2 << 4, s.phase(rel))
            while s.c.ctl.change:
                s.cmd(s.rng.choice("HV"), s.rng.randrange(2), s.phase(s.rng.choice(rels)))
                s.status()
            fill()
            if not s.c.iir.committed[1 - s.c.iir.cur_bank]:
                break
        for letter, data in (("Y", fc.tap_data(i % 3)), ("Y", fc.tap_data(fir.CHAIN, 1)), ("A", 1)):
            s.cmd(letter, data, s.phase(rel))       # maybe while the one before still runs
            s.status()
        s.settle()
        # a reset at this clock, in the middle of an upload into bank 0 or 1
        if i % 4 == 3:
            s.image(s.eq_words(wild=True)[: 20 + i], 1)
            s.reset(s.phase(max(rel, 0)))
            s.status()
            s.samples(6)
            assert not s.cmd("Y", fir.CHAIN)
            begin()
        # a reset at this clock, with a commit or a tap change accepted 5 clocks before T_IN
        if i % 2:
            assert s.cmd("Y", fc.tap_data(i % 3, 1), s.phase(-5))
        elif i % 4:
            assert s.commit(s.eq_words(), sd(clear=True, load=True))
            s.settle()
            assert s.cmd("V", 1 - s.c.iir.cur_bank | 1 << 4, s.phase(-5))
        else:
            assert s.commit(s.eq_words(), sd(clear=True, fade=1), at=-5)
        s.reset(s.next_in + rel)
        s.status()
        s.samples(3)
        s.status()
        begin()
    # a reset while a word is in work, and a command right behind it
    for k in range(1, 34):
        s.cmd("H" if k % 3 == 0 else "A", 0)
        s.cmd("J" if k % 3 == 0 else "D", s.rng.getrandbits(32))
        s.reset(s.t + k)
        assert s.cmd("Y", fir.DRY, s.t + 1)
        s.settle()


def _block_random(s: _BlockScript, n: int) -> None:
    """Random uploads, whole and broken, side by side, taps and resets."""
    r = s.rng
    q: dict[str, list] = {"f": [], "e": []}
    for _ in range(n):
        x = r.random()
        if x < 0.40:
            if not q["f"]:
                bank, w = r.randrange(2), s.fir_words(r.choice([4, 6, 9]))
                crc = fc.fir_crc(bank, w)
                if r.random() < 0.15:
                    w.pop(r.randrange(len(w)))
                q["f"] = [("H", bank), *(("J", v) for v in w), ("Z", crc)]
            run = q["f"]
        elif x < 0.85:
            if not q["e"]:
                w = s.eq_words(s.path(), wild=r.random() < 0.4)
                if r.random() < 0.15:
                    w = r.choice([w[:-1], w + [0]])
                crc = eq.bank_crc(w) ^ (r.random() < 0.1)
                q["e"] = [("A", eq.start_data(r.random() < 0.7, r.choice([0, 1, 2, 3]), r.choice([0, 0, 1]),
                                              r.random() < 0.4)),
                          *(("D", v) for v in w), ("X", crc)]
            run = q["e"]
        elif x < 0.93:
            run = [("V", r.randrange(2) | r.randrange(3) << 4)]
        elif x < 0.995:
            run = [("Y", r.choice([0, 0, 0, 1, 2, 3]) | r.randrange(3) << 4)]
        else:
            s.reset(max(s.free, s.t) + r.randrange(3 * s.gap))
            continue
        for _ in range(r.choice([1, 5, 200])):
            if run:
                s.cmd(*run.pop(0))
        if r.random() < 0.5:
            s.status()
        if r.random() < 0.3:
            s.samples(r.randrange(6))


def _block_small(s: _BlockScript) -> None:
    _block_rules(s)
    _block_phases(s)
    _block_random(s, 700)
    assert s.seen >= {(x, ok) for x in "ADXYHJZV" for ok in (True, False)}
    assert min(s.n_sat) > 20, "too little saturated"


def _block_full(s: _BlockScript) -> None:
    """The board's sizes: a FIR and an IIR upload, a chain commit, the other taps."""
    s.samples(1100)                                 # dry: 1,024 samples later
    assert s.load_fir(1, s.fir_words(9))
    s.status()
    s.amp = FS_MAX // 8
    assert s.commit(s.eq_words((fir.F1, 1000, 8191)), eq.start_data(clear=True, fade=4, warm=2))
    s.settle()
    s.status()
    s.samples(20)
    for tap in (fir.CHAIN, fir.FIR_ONLY):
        assert s.cmd("Y", fc.tap_data(tap, 3))
        s.settle()
        s.samples(20)
    # the "Default" set (docs/filter-sets.md) beside it, its FIR in F0, and to and fro
    flat = eq.ChannelEq(gain=2 * eq.UNITY_GAIN, dry=eq.UNITY_GAIN)
    tap = [0] * 1024 + [1 << 16]
    assert s.load_fir(0, fc.fir_image(tap, tap, s.n))
    assert s.commit(eq.bank_image(flat, flat, s.sl, (fir.F0, 0, 0)), eq.start_data(clear=True, load=True))
    s.settle()
    s.samples(20)
    for slot in (1 - s.c.iir.cur_bank, s.c.iir.cur_bank):
        assert s.cmd("V", slot | 3 << 4)
        s.settle()
        s.samples(20)


# name: (scenario, G_STAGE_LOG2, G_FIR_SEG_LOG2, G_FIR_SEGS, G_FIR_D, least clocks per sample, seed)
BLOCK_CONFIGS = {
    "small": (_block_small, 1, 5, 2, 20, 0, 11),
    "odd": (_block_small, 2, 4, 3, 47, 0, 12),
    "full": (_block_full, 5, 10, 8, 0, 0, 13),
}


def _block_pre(scen, *args):
    def pre(output_path: str) -> bool:
        s = _BlockScript(*args)
        scen(s)
        s.samples(2)
        if s.iir_at is not None:
            s.advance(s.iir_at + 1)
        (Path(output_path) / BLOCK_FILE).write_text("\n".join(s.lines) + "\n")
        ph = {x: len({p for a, _, p in s.phases if a == x}) for x in "XYHV"}
        print(f"tb_eq_block: {len(s.lines)} lines, {s.t} clocks; {s.c.ctl.commits} commits and "
              f"{s.c.ctl.seals} seals since the last reset; samples with a saturated node, output: {s.n_sat}; different "
              f"clocks of a sample met by X, Y, H, V: {ph}")
        return True
    return pre


# --- tb_eq_fir: the FIR engine --------------------------------------------------------------

FIR_FILE = "fir_vectors.txt"
M_MIN, M_MAX = -(1 << 17), (1 << 17) - 1


class _FirScript:
    """Builds tb_eq_fir's vector file; the results come from the model."""

    def __init__(self, seg_log2: int, segs: int, seed: int):
        self.seg = 1 << seg_log2
        self.n = segs << seg_log2
        self.m = fir.EqFir(self.n)
        self.rng = random.Random(seed)
        self.lines: list[str] = []
        self.ys: list[list] = []            # y[bank][ch] of every sample
        self.after: list[tuple] = []        # writes during the next sample

    def write(self, bank: int, tap: int, m: int, when: str = "idle") -> None:
        """when: idle; early (just before the next sample's MAC run); run (at a random clock
        of the next sample from its MAC run on); reset."""
        self.lines.append(f"{dict(idle=0, run=1, early=2, reset=6)[when]} {bank} {tap} {m}")
        if when == "run":
            self.after.append((bank, tap, m))
        else:
            self.m.write(bank, tap, m)
        if when == "reset":
            self.m.reset()

    def load(self, bank: int, ma, mb) -> None:
        for i, m in enumerate([*ma, *mb]):
            self.write(bank, i, int(m))

    def sample(self, a: int, b: int, d=(0, 0, 0, 0)) -> None:
        y, dly = self.m.sample(a, b, (d[:2], d[2:]))
        for w in self.after:
            self.m.write(*w)
        self.after = []
        flat = [v for k in (0, 1) for v in y[k]]
        self.lines.append(" ".join(map(str, [3, a, b, *d,
                                             *(x for v in flat for x in (v >> 32, _s32(v))),
                                             *(v for k in (0, 1) for v in dly[k])])))
        self.ys.append(y)

    def reset(self, n: int = 1) -> None:
        self.m.reset()
        self.lines.append(f"4 {n}")

    def reset_during(self, a: int, b: int, d, t: int, n: int = 1) -> None:
        self.m.reset()
        self.lines.append(" ".join(map(str, [5, a, b, *d, t, n])))

    def idle(self, n: int) -> None:
        self.lines.append(f"7 {n}")

    # random values
    def tap(self) -> int:
        r = self.rng
        return r.randint(M_MIN, M_MAX) if r.random() < 0.9 else r.choice([M_MIN, M_MAX, 0, 1, -1])

    def x(self) -> int:
        r = self.rng
        return r.randint(-FS_MAX - 1, FS_MAX) if r.random() < 0.9 else r.choice([-FS_MAX - 1, FS_MAX, 0])

    def d(self) -> list[int]:
        r = self.rng
        edge = [0, 1, self.seg - 1, self.seg, self.n - self.seg, self.n - 1]
        return [r.randrange(self.n) if r.random() < 0.7 else r.choice(edge) for _ in range(4)]


def _fir_random(s: _FirScript) -> None:
    rng = s.rng
    lat = s.seg + 66
    for _ in range(s.n + 2):                            # start contents: every tap 0
        s.sample(s.x(), s.x(), s.d())
    s.reset(3)
    for bank in (0, 1):
        s.load(bank, [s.tap() for _ in range(s.n)], [s.tap() for _ in range(s.n)])
    for blk in range(12):
        for i in range(s.n + rng.randint(10, 60)):      # the history fills up in every block
            r = rng.random()
            if r < 0.15:
                bank = rng.randrange(2)
                for _ in range(rng.randint(1, 8)):
                    s.write(bank, rng.randrange(2 * s.n), s.tap(), "run")
            elif r < 0.25:
                for _ in range(rng.randint(1, 5)):
                    # low rows are read first: the tightest case for a write before the run
                    row = rng.choice([0, 0, 1, rng.randrange(s.seg)])
                    s.write(rng.randrange(2), rng.randrange(2 * s.n // s.seg) * s.seg + row,
                            s.tap(), "early")
            elif r < 0.35:
                s.write(rng.randrange(2), rng.randrange(2 * s.n), s.tap())
            s.sample(s.x(), s.x(), s.d())
        if blk % 4 == 0:
            s.reset(rng.randint(1, 3))
        elif blk % 4 == 1:
            s.write(rng.randrange(2), rng.randrange(2 * s.n), s.tap(), "reset")
        elif blk % 4 == 2:
            for t in range(1 + blk // 4, lat, 3):       # three blocks: every clock of a sample
                s.reset_during(s.x(), s.x(), s.d(), t, rng.randint(1, 2))
                for _ in range(rng.randint(0, 3)):
                    s.sample(s.x(), s.x(), s.d())


    # the clear ends at clock t of the first sample, on the very row that a delay tap reads
    for t in range(1, min(9, s.seg)):
        for _ in range(s.n + 2):
            s.sample(s.x(), s.x(), s.d())
        s.reset()
        s.idle(s.seg - 1 - t)
        s.sample(s.x(), s.x(), [s.seg * rng.randrange(1, s.n // s.seg + 1) - 1 for _ in range(4)])
    for _ in range(s.n + 2):
        s.sample(s.x(), s.x(), s.d())


def _fir_limits(s: _FirScript) -> None:
    rng = s.rng
    lim = fir.SUM_LIMIT - 1
    big = [M_MAX if i % 3 else -M_MAX for i in range(lim // M_MAX)]
    m0 = big + [lim % M_MAX] + [0] * (s.n - len(big) - 1)
    m0 = [rng.sample(m0, s.n), rng.sample(m0, s.n)]
    m1 = [[M_MIN + (rng.randrange(1 << 12) if k % 4 else 0) for k in range(s.n)] for _ in range(2)]
    s.load(0, *m0)
    s.load(1, *m1)
    s.sample(0, 0)                                      # the first one is not stored
    for sign in (1, -1, 1):
        for i in range(s.n):                            # oldest first: x[n - k] has m[k]'s sign
            k = s.n - 1 - i
            x = [-FS_MAX - 1 if m0[ch][k] * sign < 0 else FS_MAX for ch in (0, 1)]
            s.sample(*x, s.d())
    for _ in range(2 * s.n):
        s.sample(-FS_MAX - 1, -FS_MAX - 1, s.d())
    top = max(abs(v) for y in s.ys for v in y[0])
    assert top > (lim << 23) - (1 << 22), "the sum rule's largest result was not reached"
    assert sum(m1[0]) * (-FS_MAX - 1) >= 1 << (fir.SUM_W - 1), "nothing wrapped"


def _fir_impulse(s: _FirScript) -> None:
    taps = [[[s.tap() for _ in range(s.n)] for _ in range(2)] for _ in range(2)]
    for bank in (0, 1):
        s.load(bank, *taps[bank])
    s.sample(0, 0)
    for _ in range(2):
        for i in range(s.n + 5):
            s.sample(*[1 << 22 if i == 0 else 0] * 2, [i % s.n] * 4)
        got = s.ys[-(s.n + 5):]
        assert all(got[i][k][c] == taps[k][c][i] << 22
                   for i in range(s.n) for k in (0, 1) for c in (0, 1))


def _fir_full(s: _FirScript) -> None:
    """Channel B of F1 has only negative taps and B's samples are all negative: a lane's own sum
    then reaches 2^49, more than the 48 bits of a DSP's accumulator."""
    rng = s.rng
    r18 = lambda: rng.randint(M_MIN, M_MAX)             # noqa: E731
    s.load(0, [r18() for _ in range(s.n)], [r18() for _ in range(s.n)])
    s.load(1, [r18() >> 3 for _ in range(s.n)], [rng.randint(M_MIN, M_MIN // 2) for _ in range(s.n)])
    for i in range(s.n + 300):
        if i >= s.n + 200 and i % 10 == 0:              # an upload into F1 while F0 plays
            for _ in range(20):
                s.write(1, rng.randrange(2 * s.n), r18(), "run")
        s.sample(rng.randint(-FS_MAX - 1, FS_MAX), rng.randint(-FS_MAX - 1, -FS_MAX // 2), s.d())


# name: (scenario, G_SEG_LOG2, G_SEGS, G_GAP, seed)
FIR_CONFIGS = {
    "small": (_fir_random, 5, 2, 10, 21),
    "tiny": (_fir_random, 1, 2, 2, 22),
    "odd": (_fir_random, 4, 3, 5, 23),
    "ten": (_fir_random, 4, 10, 3, 24),
    "limits": (_fir_limits, 5, 2, 2, 25),
    "impulse": (_fir_impulse, 5, 2, 2, 26),
    "full": (_fir_full, 10, 8, 1, 27),
}


def _fir_pre(scen, seg_log2: int, segs: int, seed: int):
    def pre(output_path: str) -> bool:
        s = _FirScript(seg_log2, segs, seed)
        scen(s)
        (Path(output_path) / FIR_FILE).write_text("\n".join(s.lines) + "\n")
        print(f"tb_eq_fir: {len(s.ys)} samples, {segs} x {s.seg} taps per channel")
        return True
    return pre


def configure(vu, lib, root):
    tb = lib.test_bench("tb_eq_iir")
    for name, (scen, sl, gap, seed) in CONFIGS.items():
        tb.add_config(name=name,
                      generics=dict(G_FILE=G_FILE, G_STAGE_LOG2=sl, G_GAP=gap, G_SEED=seed),
                      pre_config=_pre(scen, sl, seed))
    tb = lib.test_bench("tb_eq_block")
    for name, (scen, sl, seg_log2, segs, d, gap, seed) in BLOCK_CONFIGS.items():
        tb.add_config(name=name,
                      generics=dict(G_FILE=BLOCK_FILE, G_STAGE_LOG2=sl, G_FIR_SEG_LOG2=seg_log2,
                                    G_FIR_SEGS=segs, G_FIR_D=d),
                      pre_config=_block_pre(scen, sl, seg_log2, segs, d, seed, gap))
    tb = lib.test_bench("tb_eq_fir")
    for name, (scen, seg_log2, segs, gap, seed) in FIR_CONFIGS.items():
        tb.add_config(name=name,
                      generics=dict(G_FILE=FIR_FILE, G_SEG_LOG2=seg_log2, G_SEGS=segs, G_GAP=gap,
                                    G_SEED=seed),
                      pre_config=_fir_pre(scen, seg_log2, segs, seed))
