"""VUnit configurations for the IIR EQ engine testbench tb_eq_iir (called from sim/run.py).

Each configuration's vector file comes from the bit-exact model (model/eq_iir.py),
written into the test's output_path by a pre_config hook. tb_eq_iir replays it through
rtl/eq/eq_iir.vhd and checks every output sample, the latency and the busy flag.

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
"""

from __future__ import annotations

import math
import random
from pathlib import Path

from model import eq_iir as eq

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


def configure(vu, lib, root):
    tb = lib.test_bench("tb_eq_iir")
    for name, (scen, sl, gap, seed) in CONFIGS.items():
        tb.add_config(name=name,
                      generics=dict(G_FILE=G_FILE, G_STAGE_LOG2=sl, G_GAP=gap, G_SEED=seed),
                      pre_config=_pre(scen, sl, seed))
