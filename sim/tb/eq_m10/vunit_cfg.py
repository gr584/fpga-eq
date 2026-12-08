"""VUnit configurations for the MAX1000's IIR EQ testbenches tb_eq_iir_m10 and
tb_eq_ctl_m10 (called from sim/run.py).

Each configuration's vector file comes from the bit-exact model (model/eq_iir_m10.py),
written into the test's output_path by a pre_config hook. tb_eq_iir_m10 replays it
through max1000/rtl/eq/eq_iir_m10.vhd and checks every output sample, the latency and
the busy flag.

    init       no coefficient writes: the RAM's start contents (identity stages, unity
               gain) pass every input unchanged, in both banks, with and without bypass
               and clear; full-scale and random inputs
    filters    a realistic EQ per channel in bank 0 (peaks, shelves, a high pass, the
               gain at -6 dB), a different one in bank 1 written while bank 0 runs
               (writes during the computation); a switch to it with clear; bypass on
               and off; a small edit (one band 0.5 dB) switched in without clear; back
               to bank 0 with clear; a reset; a two-tone signal plus noise. Nothing may
               saturate (checked in the pre_config).
    saturate   +12 dB boosts in a row and a full-scale square wave: node saturation
               (35 bits) and output saturation (24 bits), both polarities
    random     random coefficient words (any 32-bit value, mostly unstable filters) and
               random gains: every product, accumulator and saturation bit, with random
               inputs; writes during computation, bank, bypass and clear changes, resets
    small      G_STAGE_LOG2 = 1 (2 stages per channel): the address fields at another
               generic value, random words

tb_eq_ctl_m10 (the command layer max1000/rtl/eq/eq_ctl_m10.vhd) replays a command
script from ctl_scenario(): uploads with and without clear (a real EQ's bank image with
G_STAGE_LOG2 = 4), rejected commits (wrong CRC, one word short or too many, another
order, no start), a restarted upload, commits at every phase of an engine sample and
while the engine is stopped. Verdicts and status come from model.eq_iir_m10.EqCtl.

    small      G_STAGE_LOG2 = 1 (32 words per bank), many random uploads
    full       G_STAGE_LOG2 = 4 (256 words, as on the board)
"""

from __future__ import annotations

import math
import random
from pathlib import Path

from model import eq_iir_m10 as eq

G_FILE = "eq_vectors.txt"
FS_MAX = (1 << 23) - 1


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


def scenario(name: str, sl: int = eq.STAGE_LOG2, seed: int = 1) -> list[tuple]:
    rng = random.Random(seed)
    n_st = 1 << sl
    ops: list[tuple] = []
    if name == "init":
        edge = [FS_MAX, -FS_MAX - 1, 0, 1, -1, FS_MAX - 1, -FS_MAX]
        for i in range(40):
            a = edge[i % len(edge)] if i < 14 else rng.randint(-FS_MAX - 1, FS_MAX)
            b = edge[(i + 3) % len(edge)] if i < 14 else rng.randint(-FS_MAX - 1, FS_MAX)
            ops.append(("s", a, b, (i >> 1) & 1, i % 3 == 0, i % 5 == 0))
        return ops

    if name == "filters":
        bands_a = [eq.peak(31, 6, -9), eq.peak(63, 4, -5), eq.low_shelf(120, 0.7, 3),
                   eq.peak(250, 2, -4), eq.peak(1800, 1.5, 2.5), eq.high_shelf(9000, 0.7, -3),
                   eq.high_pass(18, 0.707), eq.notch(50, 20)]
        bands_b = [eq.peak(42, 8, -12), eq.all_pass(500, 0.7), eq.low_pass(15000, 0.707),
                   eq.peak(90, 3, 6)]
        set0 = (eq.ChannelEq([eq.stage_words(x) for x in bands_a[:n_st]], eq.gain_word_db(-6)),
                eq.ChannelEq([eq.stage_words(x) for x in bands_b[:n_st]], eq.gain_word_db(-6)))
        set1 = (eq.ChannelEq([eq.stage_words(x) for x in bands_b[:n_st]], eq.gain_word_db(-3)),
                eq.ChannelEq([eq.stage_words(x) for x in bands_a[:n_st]], eq.UNITY_GAIN))
        # a small edit of set1: channel A's first band 0.5 dB deeper
        edit = (eq.ChannelEq([eq.stage_words(eq.peak(42, 8, -12.5))] + set1[0].stages[1:],
                             set1[0].gain), set1[1])
        ops += _load(0, *set0, sl)
        xa, xb = _sig(1000, rng), _sig(1000, rng, 0.7)
        smp = [("s", xa[i], xb[i], 0, False) for i in range(300)]
        ops += _interleave_writes(_load(1, *set1, sl, "wb"), smp)      # bank 1 while 0 runs
        ops += [("s", xa[i], xb[i], 1, False, i == 300) for i in range(300, 500)]
        smp = [("s", xa[i], xb[i], 1, i % 50 < 10) for i in range(500, 600)]
        ops += _interleave_writes(_load(0, *edit, sl, "wb"), smp)      # the edit into bank 0
        ops += [("s", xa[i], xb[i], 0, False) for i in range(600, 700)]  # no clear
        ops += _load(1, *set0, sl)
        ops += [("s", xa[i], xb[i], 1, False, i == 700) for i in range(700, 800)]
        ops.append(("r",))
        ops += [("s", xa[i], xb[i], 1, False) for i in range(800, 1000)]
        return ops

    if name == "saturate":
        boost = eq.stage_words(eq.peak(1000, 0.5, 11.9))
        shelf = eq.stage_words(eq.low_shelf(2000, 0.7, 11.9))
        a = eq.ChannelEq([boost] * min(3, n_st), eq.gain_word(3.9))
        b = eq.ChannelEq([shelf] * min(4, n_st), eq.gain_word(-3.9))
        ops += _load(0, a, b, sl)
        for i in range(400):
            sq = FS_MAX if (i // 24) % 2 else -FS_MAX - 1
            ops.append(("s", sq, -sq - 1 if i % 7 else sq, 0, False))
        return ops

    if name in ("random", "small"):
        def rnd_set() -> list[tuple[int, int]]:
            return [(ad, rng.randint(-(1 << 31), (1 << 31) - 1) if rng.random() < 0.8
                     else rng.choice([-(1 << 31), (1 << 31) - 1, 0, eq.ONE, -eq.ONE]))
                    for ad, _ in eq.bank_writes(0, eq.ChannelEq(), eq.ChannelEq(), sl)]
        for ad, w in rnd_set():
            ops.append(("w", ad, w))
        bank = 0
        for blk in range(6):
            other = [(ad | (1 << (sl + 4)) if bank == 0 else ad & ~(1 << (sl + 4)), w)
                     for ad, w in rnd_set()]
            rng.shuffle(other)
            smp = []
            for i in range(60):
                r = rng.random()
                a = rng.randint(-FS_MAX - 1, FS_MAX) if r < 0.7 else rng.choice([FS_MAX, -FS_MAX - 1, 0])
                b = rng.randint(-FS_MAX - 1, FS_MAX)
                smp.append(("s", a, b, bank, rng.random() < 0.1, rng.random() < 0.1))
            ops += _interleave_writes([("wb", ad, w) for ad, w in other], smp)
            bank ^= 1
            if blk == 3:
                ops.append(("r",))
        return ops

    raise ValueError(name)


# name: (scenario, G_STAGE_LOG2, G_GAP, seed)
CONFIGS = {
    "init": ("init", 4, 20, 1),
    "filters": ("filters", 4, 20, 2),
    "saturate": ("saturate", 4, 3, 3),
    "random": ("random", 4, 20, 4),
    "small": ("small", 1, 5, 5),
}


def _pre(scen: str, sl: int, seed: int):
    def pre(output_path: str) -> bool:
        n, sat = eq.write_vectors(Path(output_path) / G_FILE, scenario(scen, sl, seed), sl)
        print(f"{scen}: {n} samples, saturated results: {sat[eq.STATE_W]} nodes, "
              f"{sat[eq.SAMPLE_W]} outputs")
        if scen == "filters" and any(sat.values()):
            print("filters: a realistic EQ must not saturate")
            return False
        if scen == "saturate" and not all(sat.values()):
            print("saturate: both kinds of saturation must occur")
            return False
        return True
    return pre


# --- tb_eq_ctl_m10: the command layer ----------------------------------------------------

CTL_FILE = "ctl_vectors.txt"


def _s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


class _CtlScript:
    """Builds tb_eq_ctl_m10's vector file, with the verdicts and status from the model."""

    def __init__(self, sl: int, seed: int):
        self.m = eq.EqCtl(sl)
        self.nw = self.m.nw
        self.rng = random.Random(seed)
        self.lines: list[str] = []
        self.n_ok_commits = 0
        self.n_bad_commits = 0

    def start(self, clear: bool = False):
        self.m.start(clear)
        self.lines.append(f"1 {int(clear)}")

    def word(self, w: int):
        ok, _ = self.m.word(w)
        self.lines.append(f"2 {_s32(w)} {int(ok)}")

    def commit(self, crc: int, phase: int | None = None, resume: bool = False):
        if resume:
            self.lines.append("6 2")              # the engine runs again from now
        if phase is not None:
            self.lines.append(f"7 {phase}")
        ok = self.m.commit(crc)
        self.n_ok_commits += ok
        self.n_bad_commits += not ok
        self.lines.append(f"3 {_s32(crc)} {int(ok)}")
        return ok

    def bypass(self, on: bool):
        self.m.set_bypass(on)
        self.lines.append(f"4 {int(on)}")

    def status(self):
        m = self.m
        self.lines.append(f"5 {m.bank} {int(m.bypass)} {int(m.open)} {_s32(m.crc)} {m.commits}")

    def pause(self, on: bool):
        self.lines.append(f"6 {int(on)}")

    def rnd_words(self, n: int) -> list[int]:
        r = self.rng
        return [r.getrandbits(32) if r.random() < 0.8 else r.choice([0, 0xFFFFFFFF, 1, 1 << 31])
                for _ in range(n)]

    def upload(self, words: list[int], clear: bool = False, crc: int | None = None,
               phase: int | None = None, resume: bool = False) -> bool:
        self.start(clear)
        for w in words:
            self.word(w)
        ok = self.commit(eq.bank_crc(words) if crc is None else crc, phase, resume)
        self.status()
        return ok


def ctl_scenario(sl: int, seed: int) -> list[str]:
    s = _CtlScript(sl, seed)
    nw, rng = s.nw, s.rng
    s.status()                                        # after reset: bank 0, bypass on
    s.bypass(False)
    s.status()
    s.word(123)                                       # no upload open: rejected
    s.commit(eq.bank_crc([]))                         # rejected
    s.status()
    if sl == eq.STAGE_LOG2:                           # real EQ settings
        a = eq.ChannelEq([eq.stage_words(eq.peak(63, 4, -5)),
                          eq.stage_words(eq.low_shelf(120, 0.7, 3))], eq.gain_word_db(-6))
        b = eq.ChannelEq([eq.stage_words(eq.notch(50, 20))], eq.UNITY_GAIN)
        assert s.upload(eq.bank_image(a, b, sl), clear=True, phase=5)
        assert s.upload(eq.bank_image(b, a, sl), clear=False, phase=0)
    w = s.rnd_words(nw)
    assert s.upload(w, clear=False, phase=40)
    assert s.upload(s.rnd_words(nw), clear=True, phase=96)
    # rejected: a wrong CRC, one word short, one word too many, the CRC of another order
    w = s.rnd_words(nw)
    assert not s.upload(w, crc=eq.bank_crc(w) ^ 1)
    assert not s.upload(w[:-1])
    s.start(True)
    for x in w + [5]:
        s.word(x)                                     # the extra word is rejected, closes
    s.status()
    assert not s.commit(eq.bank_crc(w))
    assert not s.upload(w, crc=eq.bank_crc(w[::-1]))
    s.status()
    # a restarted upload: only the words after the second start count
    s.start(False)
    for x in s.rnd_words(nw // 2):
        s.word(x)
    s.status()
    assert s.upload(s.rnd_words(nw), clear=True, phase=1)
    # engine paused across a commit with clear: the clear waits for the next sample;
    # then across two commits (the last one's flag counts, the bank is back)
    s.pause(True)
    assert s.upload(s.rnd_words(nw), clear=True)
    s.pause(False)
    s.pause(True)
    assert s.upload(s.rnd_words(nw), clear=True)
    assert s.upload(s.rnd_words(nw), clear=False)
    s.pause(False)
    # a commit with clear on the clock of the first sample after a pause, while the
    # previous commit's clear is still pending (that sample takes the old one, the next
    # sample must still clear)
    for ph in (95, 96, 0, 1, 2):
        s.pause(True)
        assert s.upload(s.rnd_words(nw), clear=True)
        assert s.upload(s.rnd_words(nw), clear=True, phase=ph, resume=True)
        s.pause(False)
    s.bypass(True)
    # commits at the phases around the engine's in_valid and while it is busy
    phases = [95, 96, 0, 1, 2, 3, 15, 29, 30, 31, 60]
    n_rnd = 24 if sl < eq.STAGE_LOG2 else 4
    for i in range(n_rnd):
        ph = phases[i] if i < len(phases) else rng.randrange(97)
        words = s.rnd_words(nw)
        bad = rng.random() < 0.2
        s.upload(words, clear=rng.random() < 0.5, phase=ph,
                 crc=eq.bank_crc(words) ^ (1 << rng.randrange(32)) if bad else None)
        if rng.random() < 0.3:
            s.bypass(rng.random() < 0.5)
            s.status()
    assert s.n_ok_commits >= 6 and s.n_bad_commits >= 4
    return s.lines


def _ctl_pre(sl: int, seed: int):
    def pre(output_path: str) -> bool:
        lines = ctl_scenario(sl, seed)
        (Path(output_path) / CTL_FILE).write_text("\n".join(lines) + "\n")
        print(f"tb_eq_ctl_m10: {len(lines)} vector lines, G_STAGE_LOG2 = {sl}")
        return True
    return pre


def configure(vu, lib, root):
    tb = lib.test_bench("tb_eq_iir_m10")
    for name, (scen, sl, gap, seed) in CONFIGS.items():
        tb.add_config(name=name,
                      generics=dict(G_FILE=G_FILE, G_STAGE_LOG2=sl, G_GAP=gap, G_SEED=seed),
                      pre_config=_pre(scen, sl, seed))
    tb = lib.test_bench("tb_eq_ctl_m10")
    for name, sl, seed in (("small", 1, 11), ("full", 4, 12)):
        tb.add_config(name=name, generics=dict(G_FILE=CTL_FILE, G_STAGE_LOG2=sl, G_SEED=seed),
                      pre_config=_ctl_pre(sl, seed))
