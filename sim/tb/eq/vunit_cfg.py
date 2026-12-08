"""VUnit configurations for the Cmod A7's IIR EQ (called from sim/run.py): the engine
testbench tb_eq_iir and the command-layer testbench tb_eq_block.

Each configuration's vector file comes from the bit-exact model (model/eq_iir.py),
written into the test's output_path by a pre_config hook.

tb_eq_iir replays it through rtl/eq/eq_iir.vhd and checks every output sample, the
latency, busy and the change status (cur_bank, cur_byp, sw_busy). Requests come in the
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
               random requests and resets: every product, accumulator and saturation bit
    small      G_STAGE_LOG2 = 1, G_BYPASS_RST = '0': the address fields at another
               generic value, random words and requests

tb_eq_block replays a command script through rtl/eq/eq_block.vhd (eq_ctl + eq_iir):
uploads (two words per coefficient), commits, bypass changes, rejected commands (busy,
wrong CRC, word counts, no start), status, and the audio outputs between commands.
Verdicts, status and samples come from model.eq_iir.EqCtl on top of EqIir.

    small      G_STAGE_LOG2 = 1 (64 words per bank), many random uploads
    full       G_STAGE_LOG2 = 5 (1024 words, as on the board), real EQs
"""

from __future__ import annotations

import math
import random
from pathlib import Path

from model import eq_iir as eq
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
    return [(op, ad, w) for ad, w in eq.bank_writes(bank, a, b, sl)]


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


def _rnd_req(rng: random.Random, big: bool = False) -> Rq:
    if rng.random() < 0.6:
        return Rq(True, clear=rng.random() < 0.5, warm=rng.choice([0, 0, 1, 2]),
                  fade=rng.choice([0, 1, 2, 3, 4] + ([6, 15] if big else [])))
    return Rq(False, bypass=rng.random() < 0.5, fade=rng.choice([0, 1, 2, 3]),
              warm=rng.choice([0, 0, 0, 3]), clear=rng.random() < 0.5)


def scenario(name: str, sl: int = eq.STAGE_LOG2, seed: int = 1,
             byp_rst: bool = True) -> list[tuple]:
    rng = random.Random(seed)
    n_st = 1 << sl
    ops: list[tuple] = []
    whens = ["gap", "during", "late"]

    if name == "init":
        edge = [FS_MAX, -FS_MAX - 1, 0, 1, -1, FS_MAX - 1, -FS_MAX]
        reqs = [Rq(False, bypass=False, fade=2), Rq(True, clear=True, warm=1, fade=3),
                Rq(True, clear=False, fade=1), Rq(False, bypass=True, fade=0),
                Rq(True, clear=False, warm=1, fade=4), Rq(False, bypass=False, fade=5)]
        for i in range(150):
            a = edge[i % len(edge)] if i < 14 else rng.randint(-FS_MAX - 1, FS_MAX)
            b = edge[(i + 3) % len(edge)] if i < 14 else rng.randint(-FS_MAX - 1, FS_MAX)
            ops.append(("s", a, b))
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
        m = eq.Replay(sl, byp_rst)

        def add(op: tuple) -> None:
            ops.append(op)
            m(op)

        for blk in range(10 if name == "random" else 40):
            while m.busy:                             # let the change finish
                a = rng.randint(-FS_MAX - 1, FS_MAX)
                add(("s", a, -a))
            shadow = 1 - m.e.cur_bank
            writes = [("wb" if rng.random() < 0.5 else "w",
                       eq.coef_addr(shadow, 0, 0, 0, sl) + i, _rnd_word(rng))
                      for i in range(1 << (sl + 4))]
            rng.shuffle(writes)
            smp = []
            for _ in range(len(writes) // 4):
                r = rng.random()
                a = rng.randint(-FS_MAX - 1, FS_MAX) if r < 0.7 else rng.choice([FS_MAX, -FS_MAX - 1, 0])
                smp.append(("s", a, rng.randint(-FS_MAX - 1, FS_MAX)))
            wb = [w for w in writes if w[0] == "wb"]
            for op in [w for w in writes if w[0] == "w"] + _interleave_writes(wb, smp):
                add(op)
            add(("q", _rnd_req(rng), rng.choice(whens)))
            for _ in range(rng.randint(5, 40)):
                a = rng.randint(-FS_MAX - 1, FS_MAX)
                add(("s", a, rng.randint(-FS_MAX - 1, FS_MAX)))
                if rng.random() < 0.1:
                    add(("q", _rnd_req(rng), rng.choice(whens)))     # maybe ignored
                if rng.random() < 0.02:
                    add(("r",))
        return ops

    raise ValueError(name)


# name: (scenario, G_STAGE_LOG2, G_BYPASS_RST, G_GAP, seed)
CONFIGS = {
    "init": ("init", 5, 1, 20, 1),
    "filters": ("filters", 5, 1, 10, 2),
    "saturate": ("saturate", 5, 1, 3, 3),
    "random": ("random", 2, 1, 10, 4),
    "small": ("small", 1, 0, 5, 5),
}


def _pre(scen: str, sl: int, byp: int, seed: int):
    def pre(output_path: str) -> bool:
        n, sat, nch = eq.write_vectors(Path(output_path) / G_FILE, scenario(scen, sl, seed, bool(byp)), sl,
                                       bool(byp))
        print(f"{scen}: {n} samples, {nch} changes, saturated results: {sat[eq.NODE_W]} nodes, "
              f"{sat[eq.SAMPLE_W]} outputs")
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


def _s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


class _BlockScript:
    """Builds tb_eq_block's vector file; verdicts, status and samples from the model."""

    def __init__(self, sl: int, seed: int):
        self.e = eq.EqIir(sl)
        self.m = eq.EqCtl(self.e)
        self.nw = self.m.nw
        self.sl = sl
        self.rng = random.Random(seed)
        self.lines: list[str] = []
        self.n_ok_commits = self.n_bad = self.n_changes = 0

    def start(self, data: int) -> bool:
        ok = self.m.start(data)
        self.lines.append(f"1 {_s32(data)} {int(ok)}")
        self.n_bad += not ok
        return ok

    def word(self, w: int) -> bool:
        ok, _ = self.m.word(w)
        self.lines.append(f"2 {_s32(w)} {int(ok)}")
        self.n_bad += not ok
        return ok

    def commit(self, crc: int) -> bool:
        ok = self.m.commit(crc)
        self.lines.append(f"3 {_s32(crc)} {int(ok)}")
        self.n_ok_commits += ok
        self.n_bad += not ok
        return ok

    def bypass(self, data: int) -> bool:
        ok = self.m.set_bypass(data)
        self.lines.append(f"4 {_s32(data)} {int(ok)}")
        self.n_bad += not ok
        return ok

    def status(self) -> None:
        e, m = self.e, self.m
        self.lines.append(f"5 {e.cur_bank} {int(e.cur_bypass)} {int(m.open)} {int(m.change)} "
                          f"{_s32(m.crc)} {m.commits}")

    def samples(self, n: int, amp: float = 0.4) -> None:
        r = self.rng
        for i in range(n):
            a = int(amp * FS_MAX * math.sin(2 * math.pi * 997 * len(self.lines) / 48000)) \
                + r.randint(-1000, 1000)
            b = r.randint(-int(amp * FS_MAX), int(amp * FS_MAX))
            ya, yb = self.e.sample(a, b)
            self.lines.append(f"6 {a} {b} {ya} {yb}")

    def settle(self) -> None:
        """Samples until no change is pending or running."""
        while self.m.change:
            self.samples(1)

    def reset(self) -> None:
        self.e.reset()
        self.m.reset()
        self.lines.append("7")

    def upload(self, words: list[int], data: int = 0, crc: int | None = None) -> bool:
        self.start(data)
        for w in words:
            self.word(w)
        ok = self.commit(eq.bank_crc(words) if crc is None else crc)
        self.status()
        return ok

    def rnd_words(self) -> list[int]:
        r = self.rng
        return [r.getrandbits(32) if r.random() < 0.8 else r.choice([0, 0xFFFFFFFF, 1, 1 << 31])
                for _ in range(self.nw)]


def block_scenario(sl: int, seed: int) -> list[str]:
    s = _BlockScript(sl, seed)
    rng = s.rng
    n = 1 << sl
    s.status()                                          # after reset: bank 0, bypass on
    s.samples(3)
    s.word(123)                                         # no upload open: rejected
    s.commit(eq.bank_crc([]))                           # rejected
    s.status()
    a = eq.ChannelEq([eq.stage_words(x) for x in
                      [eq.peak(63, 4, -5), eq.low_shelf(120, 0.7, 3), eq.peak(12, 16, -10)][:n]],
                     eq.gain_word_db(-6))
    b = eq.ChannelEq([eq.stage_words(eq.notch(50, 20))], eq.UNITY_GAIN)
    img1 = eq.bank_image(a, b, sl)
    assert s.upload(img1, eq.start_data(clear=True, fade=3, warm=1))
    assert not s.start(0)                               # a change runs: rejected
    assert not s.bypass(eq.bypass_data(False))          # rejected
    s.status()
    s.samples(10)
    s.status()
    s.settle()
    s.status()
    assert s.bypass(eq.bypass_data(False, fade=2))      # filters audible, fading in
    s.samples(2)
    s.status()
    s.settle()
    # an upload during a bypass change: the commit is rejected while it runs
    assert s.start(eq.start_data())
    s.samples(1)
    s.settle()
    for w in s.rnd_words()[:4]:
        s.word(w)
    assert s.bypass(eq.bypass_data(True, fade=4))
    s.samples(2)
    rest = s.rnd_words()[4:]
    for w in rest:
        s.word(w)
    assert not s.commit(0)                              # (the CRC does not matter)
    s.status()
    s.settle()
    assert s.bypass(eq.bypass_data(False))              # at once
    s.settle()
    # a small edit with handoff and a fade
    edit = eq.ChannelEq(list(a.stages), eq.gain_word_db(-6.5))
    assert s.upload(eq.bank_image(edit, b, sl), eq.start_data(fade=2))
    s.samples(1)
    s.status()
    s.settle()
    s.samples(5)
    # rejected uploads: a wrong CRC, one word short, one too many, another order
    w = s.rnd_words()
    assert not s.upload(w, crc=eq.bank_crc(w) ^ 1)
    assert not s.upload(w[:-1])
    s.start(eq.start_data(clear=True))
    for x in w + [5]:
        s.word(x)                                       # the extra word is rejected, closes
    s.status()
    assert not s.commit(eq.bank_crc(w))
    assert not s.upload(w, crc=eq.bank_crc(w[::-1]))
    # a restarted upload: only the words after the second start count
    s.start(eq.start_data())
    for x in s.rnd_words()[: s.nw // 2]:
        s.word(x)
    s.status()
    assert s.upload(img1, eq.start_data(clear=True, fade=1))
    s.settle()
    s.samples(3)
    # a reset in the middle of a change
    assert s.upload(eq.bank_image(b, a, sl), eq.start_data(clear=True, fade=5))
    s.samples(4)
    s.status()
    s.reset()
    s.status()
    s.samples(3)
    # random uploads (mostly unstable filters: saturation), commits, bypass changes
    for i in range(24 if sl < eq.STAGE_LOG2 else 3):
        s.settle()
        words = s.rnd_words()
        bad = rng.random() < 0.2
        s.upload(words, eq.start_data(clear=rng.random() < 0.5, fade=rng.choice([0, 1, 2, 3]),
                                      warm=rng.choice([0, 0, 1])),
                 crc=eq.bank_crc(words) ^ (1 << rng.randrange(32)) if bad else None)
        s.samples(rng.randint(1, 30))
        if rng.random() < 0.4:
            s.bypass(eq.bypass_data(rng.random() < 0.5, rng.choice([0, 2])))
            s.status()
        s.samples(rng.randint(1, 10))
    s.settle()
    s.status()
    assert s.n_ok_commits >= 5 and s.n_bad >= 10
    return s.lines


def _block_pre(sl: int, seed: int):
    def pre(output_path: str) -> bool:
        lines = block_scenario(sl, seed)
        (Path(output_path) / BLOCK_FILE).write_text("\n".join(lines) + "\n")
        print(f"tb_eq_block: {len(lines)} vector lines, G_STAGE_LOG2 = {sl}")
        return True
    return pre


def configure(vu, lib, root):
    tb = lib.test_bench("tb_eq_iir")
    for name, (scen, sl, byp, gap, seed) in CONFIGS.items():
        tb.add_config(name=name,
                      generics=dict(G_FILE=G_FILE, G_STAGE_LOG2=sl, G_BYP_RST=bool(byp),
                                    G_GAP=gap, G_SEED=seed),
                      pre_config=_pre(scen, sl, byp, seed))
    tb = lib.test_bench("tb_eq_block")
    for name, sl, seed in (("small", 1, 11), ("full", 5, 12)):
        tb.add_config(name=name, generics=dict(G_FILE=BLOCK_FILE, G_STAGE_LOG2=sl, G_SEED=seed),
                      pre_config=_block_pre(sl, seed))
