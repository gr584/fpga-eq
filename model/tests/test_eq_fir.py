"""Tests of model/eq_fir.py (FIR engine, chain, commands) and model/fir_coef.py (quantization,
upload words, responses, golden vectors). The quality figures are printed with
`uv run pytest -s model/tests/test_eq_fir.py` and recorded in docs/eq-fir-design.md.
"""

from __future__ import annotations

import json
import random

import numpy as np
import pytest

from model import eq_iir as iir
from model import fir_coef as fc
from model.eq_fir import (CHAIN, DLY, DRY, F0, F1, FIR_ONLY, KEEP, SUM_LIMIT, Chain, EqFir, chain_mono,
                          fir_exact, wrap, write_vectors)

FS = 48000
FULL = 1 << 23
ONE_TAP = 1 << 16                   # a tap of 0.5, for a gain word of 2


def _noise(n: int, seed: int = 1, amp: int = FULL) -> np.ndarray:
    return np.random.default_rng(seed).integers(-amp, amp, (2, n))


def _load_fir(c: Chain, bank: int, ma, mb) -> bool:
    w = fc.fir_image(ma, mb, c.fir.n)
    return (c.command("H", bank) and all(c.command("J", x) for x in w)
            and c.command("Z", fc.fir_crc(bank, w)))


def _commit(c: Chain, a: iir.ChannelEq, b: iir.ChannelEq, path=(KEEP, 0, 0), clear=True, fade=0,
            warm=0, load=False) -> bool:
    img = iir.bank_image(a, b, c.iir.sl, path)
    return (c.command("A", iir.start_data(clear, fade, warm, load)) and all(c.command("D", x) for x in img)
            and c.command("X", iir.bank_crc(img)))


def _settle(c: Chain) -> None:
    """Silence until no change runs."""
    while c.ctl.change:
        c.sample(0, 0)


def _delta(n: int, d: int, m: int = ONE_TAP) -> list[int]:
    t = [0] * n
    t[d] = m
    return t


def _delayed(x: np.ndarray, d: int) -> np.ndarray:
    return np.concatenate([np.zeros(d, dtype=np.int64), x])[:len(x)]


# --- engine -------------------------------------------------------------------------------

def test_engine_is_the_convolution():
    """Both banks, both channels, all delays, over several wraps of the model's buffer."""
    n = 64
    rng = np.random.default_rng(3)
    f = EqFir(n)
    f.room = 100
    f.reset()
    m = rng.integers(-(1 << 17), 1 << 17, (2, 2, n)) >> 3
    for k in (0, 1):
        for t in range(2 * n):
            f.write(k, t, int(m[k, t // n, t % n]))
    x = _noise(500)
    assert f.sample(5, 7, [[0, 0], [0, 0]]) == ([[0, 0], [0, 0]], [[0, 0], [0, 0]])  # not stored
    y, d = [], []
    for i in range(500):
        a, b = f.sample(int(x[0, i]), int(x[1, i]), [[0, n - 1], [i % n, 17]])
        y.append(a)
        d.append(b)
    y, d = np.array(y), np.array(d)
    for k in (0, 1):
        for ch in (0, 1):
            assert np.array_equal(y[:, k, ch], fir_exact(m[k, ch], x[ch]))
    z = np.concatenate([np.zeros((2, n), dtype=np.int64), x], axis=1)
    i = np.arange(500)
    assert np.array_equal(d[:, 0, 0], x[0]) and np.array_equal(d[:, 0, 1], z[1, n + i - (n - 1)])
    assert np.array_equal(d[:, 1, 0], z[0, n + i - i % n]) and np.array_equal(d[:, 1, 1], z[1, n + i - 17])


def test_sum_limit_keeps_45_bits():
    """The worst input against taps at the limit does not wrap; one more tap value does."""
    n = 64
    m = [(1 << 17) - 1] * 16
    m.append(SUM_LIMIT - 1 - sum(m))
    m = [v if i % 2 else -v for i, v in enumerate(m)] + [0] * (n - 17)
    assert sum(map(abs, m)) == SUM_LIMIT - 1
    fc.check_taps(m)
    x = [(-FULL if v < 0 else FULL - 1) for v in reversed(m)]
    exact = sum(a * b for a, b in zip(m, reversed(x)))
    assert fir_exact(m, x)[-1] == exact and (1 << 43) < exact < 1 << 44
    x = [(FULL - 1 if v < 0 else -FULL) for v in reversed(m)]
    exact = sum(a * b for a, b in zip(m, reversed(x)))
    assert fir_exact(m, x)[-1] == exact > -(1 << 44)
    # node 0 = y * 8 is a 48-bit value
    assert -(1 << 47) <= exact * 8 < 1 << 47
    big = [(1 << 17) - 1] * n                            # sum 64: refused, and wraps
    y = fir_exact(big, [FULL - 1] * n)[-1]
    assert y == wrap(sum(big) * (FULL - 1), 45) != sum(big) * (FULL - 1)
    f = EqFir(n)                                        # the engine wraps the same way
    for t in range(2 * n):
        f.write(0, t, big[0])
    f.sample(0, 0, [[0, 0], [0, 0]])
    got = [f.sample(FULL - 1, -FULL, [[0, 0], [0, 0]])[0][0] for _ in range(n)]
    assert [v[0] for v in got] == fir_exact(big, [FULL - 1] * n).tolist()
    assert [v[1] for v in got] == fir_exact(big, [-FULL] * n).tolist()


# --- the chain --------------------------------------------------------------------------------

def test_dry_is_the_delayed_input():
    """After configuration, after commits with other gains and a reset, with half-loaded banks."""
    c = Chain(1, 64, 20)
    x = _noise(200)
    assert c.sample(1, 2) == (0, 0)                     # the first sample after a reset
    ya, yb = c.run(*x)
    assert np.array_equal(ya, _delayed(x[0], 20)) and np.array_equal(yb, _delayed(x[1], 20))
    q = iir.ChannelEq([iir.stage_words(iir.peak(900, 1, 6))], iir.gain_word(0.5), iir.gain_word(0.25))
    for _ in range(2):
        assert _commit(c, q, q, (DLY, 5, 9))
        _settle(c)
    assert c.ctl.path == (0, DLY, 5, 9, DRY)
    _settle(c)
    c.run(np.zeros(70, int), np.zeros(70, int))
    ya, yb = c.run(*x)                                  # its own gain word, 1/4
    assert np.array_equal(ya, (_delayed(x[0], 5) + 2) >> 2)
    assert np.array_equal(yb, (_delayed(x[1], 9) + 2) >> 2)
    # a reset in the middle of an upload into bank 0 (bank 1 active): unity all the same
    assert _commit(c, q, q)
    _settle(c)
    c.command("A", 1)
    for w in iir.bank_image(q, q, 1)[:30]:
        assert c.command("D", w)
    c.reset()
    c.sample(3, 3)
    ya, yb = c.run(*x)
    assert np.array_equal(ya, _delayed(x[0], 20)) and np.array_equal(yb, _delayed(x[1], 20))


def test_one_tap_equals_dry():
    c = Chain(1, 64, 20)
    c.sample(0, 0)
    assert _load_fir(c, 0, _delta(64, 11), _delta(64, 40))
    e = iir.ChannelEq([], iir.gain_word(2.0), iir.UNITY_GAIN)
    assert _commit(c, e, e, (F0, 11, 40))
    _settle(c)
    x = _noise(300)
    out = {}
    for tap in (CHAIN, FIR_ONLY, DRY):
        c.command("Y", fc.tap_data(tap))
        c.run(np.zeros(64, int), np.zeros(64, int))
        assert c.ctl.path == (1, F0, 11, 40, tap)
        out[tap] = c.run(*x)
        assert np.array_equal(out[tap][0], _delayed(x[0], 11))
        assert np.array_equal(out[tap][1], _delayed(x[1], 40))


def test_impulses_read_the_taps():
    """2^22 through the FIR only tap at unity gain gives 32 m exactly."""
    n = 64
    t = fc.lcg_taps(2 * n, 5, 2)
    c = Chain(1, n, 0)
    c.sample(0, 0)
    assert _load_fir(c, 1, t[:n], t[n:])
    assert _commit(c, iir.ChannelEq(), iir.ChannelEq(), (F1, 0, 0))
    _settle(c)
    assert c.command("Y", FIR_ONLY)
    _settle(c)
    x = np.zeros(n, dtype=np.int64)
    x[0] = 1 << 22
    ya, yb = c.run(x, x)
    assert ya.tolist() == [32 * v for v in t[:n]] and yb.tolist() == [32 * v for v in t[n:]]


def test_chain_matches_chain_mono_and_float():
    m = fc.quantize(fc.example_filter(), fc.scale(fc.example_filter()))
    st = [iir.stage_words(iir.peak(60, 4, -8)), iir.stage_words(iir.high_shelf(5000, 0.7, 4))]
    g = iir.gain_word_db(-3)
    c = Chain(1, 512, 64)
    c.sample(0, 0)
    assert _load_fir(c, 0, m, m[::-1])
    assert _commit(c, iir.ChannelEq(st, g), iir.ChannelEq(st[::-1], g), (F0, 64, 447))
    _settle(c)
    assert c.command("Y", CHAIN)
    _settle(c)
    x = _noise(3000, amp=FULL // 4)
    ya, yb = c.run(*x)
    assert np.array_equal(ya, chain_mono(m, st, x[0], g))
    assert np.array_equal(yb, chain_mono(m[::-1], st[::-1], x[1], g))
    ref = iir.float_cascade(st, np.convolve(x[0], m / 2 ** 17)[:3000], g)
    err = np.abs(ya - ref).max()
    print(f"chain against double precision: off by at most {err:.3f} LSB")
    assert err < 0.51
    assert c.iir.n_node_sat == c.iir.n_out_sat == 0


def test_saturation_counters_ignore_the_idle_bank():
    c = Chain(1, 64, 0)
    c.sample(0, 0)
    loud = iir.ChannelEq([(7 << 44, 0, 0, 0, 0)] * 2, iir.gain_word(0.01))
    x = np.full(50, FULL // 2)
    # the idle bank with half an upload of huge coefficients
    c.command("A", 1)
    for w in iir.bank_image(loud, loud, 1)[:62]:
        assert c.command("D", w)
    c.run(x, x)
    assert c.iir.sat[48] > 0 and c.iir.n_node_sat == 0
    assert _commit(c, loud, loud, warm=1)               # in use from the start of the change
    c.run(x[:10], x[:10])
    assert c.iir.n_node_sat == 10 and c.iir.n_out_sat == 0
    c.reset()
    assert c.iir.n_node_sat == 0
    # a reset during an upload into bank 0 leaves half-written filters in the active bank: only
    # the dry tap is heard, and they don't count
    c.sample(0, 0)
    assert _commit(c, iir.ChannelEq(), iir.ChannelEq())
    _settle(c)
    assert c.iir.cur_bank == 1 and c.command("A", 1)
    for w in iir.bank_image(loud, loud, 1)[:62]:
        assert c.command("D", w)
    c.reset()
    c.sample(0, 0)
    before = c.iir.sat[48]
    c.run(x, x)
    assert c.iir.sat[48] > before and c.iir.n_node_sat == 0


# --- commands ----------------------------------------------------------------------------------

def test_fir_upload_rules():
    n = 64
    c = Chain(1, n, 20)
    ta, tb = fc.lcg_taps(n, 1, 3), fc.lcg_taps(n, 2, 3)
    w = fc.fir_image(ta, tb, n)
    crc = fc.fir_crc(0, w)
    assert len(w) == c.ctl.nw_fir == 72
    assert not c.command("J", 1) and not c.command("Z", crc) and not c.command("H", 2)
    # aborted after 1..8 words, then a good one: the taps are right
    for k in range(1, 9):
        assert c.command("H", 0) and all(c.command("J", x) for x in w[:k])
        assert _load_fir(c, 0, ta, tb)
        assert c.fir.coef[0][0].tolist() == ta and c.fir.coef[0][1].tolist() == tb
    assert c.ctl.fvalid == [True, False] and c.ctl.fcrc == [crc, 0] and c.ctl.seals == 8
    bad = ((w[:-1], crc), (w, crc ^ 1), (w, fc.fir_crc(1, w)), (w[1:] + w[:1], crc))
    for words, z in bad:                                # too few, wrong CRC, other bank's, order
        assert c.command("H", 0) and not c.ctl.fvalid[0] and c.ctl.fcrc[0] == 0
        assert all(c.command("J", x) for x in words) and not c.command("Z", z)
        assert not c.ctl.fvalid[0] and c.ctl.fopen is None
        assert not c.command("Z", crc)
    # one word too many closes the upload
    assert c.command("H", 0) and all(c.command("J", x) for x in w)
    assert not c.command("J", 0) and not c.command("Z", crc)
    # the sum of either channel at the limit
    q = [(1 << 17) - 1] * 16 + [16]
    assert sum(q) == SUM_LIMIT
    for a, b, ok in ((q, [], False), ([], q, False), (q[:-1] + [15], q[:-1] + [-15], True)):
        assert _load_fir(c, 1, a, b) == ok
    # the absolute sum, not the sum; and an upload that is too short, with its own checksum
    alt = [v if i % 2 else -v for i, v in enumerate(q)]
    assert abs(sum(alt)) < 1000 and not _load_fir(c, 0, alt, []) and not _load_fir(c, 0, [], alt)
    short = w[:-1]
    assert c.command("H", 0) and all(c.command("J", x) for x in short)
    assert not c.command("Z", fc.fir_crc(0, short)) and not c.ctl.fvalid[0]
    # a bank in use is refused, also by a pending and a running change; it closes the upload
    e = iir.ChannelEq()
    assert _commit(c, e, e, (F1, 3, 3), fade=3)
    assert not c.command("H", 1) and c.command("H", 0)
    c.sample(0, 0)
    assert not c.command("H", 1) and c.ctl.fopen is None
    _settle(c)
    assert not c.command("H", 1) and c.ctl.fvalid == [False, True]
    assert _load_fir(c, 0, ta, tb)
    assert _commit(c, e, e, (F0, 3, 3), fade=3)         # away from F1: still in use while fading
    for _ in range(4):
        assert not c.command("H", 1)
        c.sample(0, 0)
    _settle(c)
    assert c.command("H", 1)


def test_commit_and_tap_rules():
    n = 64
    c = Chain(1, n, 20)
    e = iir.ChannelEq()
    f = iir.ChannelEq([iir.stage_words(iir.peak(500, 1, 3))])
    for tap in (CHAIN, FIR_ONLY, 3):
        assert not c.command("Y", tap)                  # nothing committed: dry only
    assert c.command("Y", DRY) and c.ctl.change and not c.command("Y", DRY)
    _settle(c)
    assert not _commit(c, e, e, clear=False)            # no handoff from leftovers
    assert not _commit(c, e, e, (F0, 1, 1))             # F0 is not valid
    assert not _commit(c, e, e, (DLY, 64, 1)) and not _commit(c, e, e, (DLY, 1, 64))
    assert c.ctl.commits == 0 and c.ctl.crc == 0
    assert _commit(c, e, e) and c.ctl.path == (0, DLY, 20, 20, DRY)     # pending
    assert c.iir.committed == [False, False]
    c.sample(0, 0)
    assert c.iir.committed == [False, True]
    _settle(c)
    assert c.ctl.path == (1, DLY, 20, 20, DRY)
    assert _load_fir(c, 0, _delta(n, 7), _delta(n, 7))
    for path in ((F0, 20, 20), (DLY, 20, 21), (DLY, 21, 20)):
        assert not _commit(c, f, f, path, clear=False)  # a handoff to another input
    assert _commit(c, f, f, (DLY, 20, 20), clear=False)
    _settle(c)
    assert _commit(c, f, f, (F0, 7, 8), fade=2)
    assert not c.command("Y", CHAIN) and not c.command("A", 1)
    _settle(c)
    assert c.ctl.path == (1, F0, 7, 8, DRY)
    assert _commit(c, e, f, clear=False)                # keep: source and delays stay
    _settle(c)
    assert c.ctl.path == (0, F0, 7, 8, DRY)
    # H for the free bank closes an open IIR upload; one opened afterwards runs beside it
    img = iir.bank_image(e, e, 1)
    assert c.command("A", 1) and c.command("H", 1) and not c.command("D", 0)
    assert c.command("H", 1) and c.command("J", 5) and _commit(c, e, e) and c.command("J", 6)
    _settle(c)
    assert not c.command("H", 0)                        # rejected: closes the FIR upload only
    assert c.command("A", 1) and not c.command("J", 7) and c.command("D", img[0])
    # reset: back to the start, both FIR banks invalid
    c.reset()
    assert c.ctl.path == (0, DLY, 20, 20, DRY) and c.ctl.fvalid == [False, False]
    assert not c.ctl.open and c.iir.committed == [False, False] and c.ctl.commits == c.ctl.seals == 0


def test_ignored_bits_and_a_commit_behind_a_waiting_change():
    c = Chain(1, 64, 20)
    e = iir.ChannelEq()
    img = iir.bank_image(e, e, 1, (DLY, 7, 9))
    ia, ib = (2 * iir.coef_addr(0, ch, 0, iir.K_PATH, 1) for ch in (0, 1))
    img[ia] |= 0xFFFC0000                               # the ignored bits of the path words
    img[ia + 1] = img[ib + 1] = 0xFFFFFFFF
    img[ib] |= 0xFFFF0000
    c.sample(0, 0)
    assert c.command("A", 0xFF0F | 0 << 16) and all(c.command("D", w) for w in img)
    assert c.command("Y", DRY | 0xFFFFFF0C)             # ignored bits set; waits for T_IN
    assert c.ctl.req is not None and not c.iir.busy
    assert not c.command("X", iir.bank_crc(img))        # so the commit is refused
    _settle(c)
    assert c.command("A", 0x0000FF0D) and all(c.command("D", w) for w in img)
    assert c.command("X", iir.bank_crc(img))
    _settle(c)
    assert c.ctl.path == (1, DLY, 7, 9, DRY)


def test_commands_between_t_in_and_t_iir():
    """A change begins and ends at T_IIR. In between, a FIR bank that is about to play is in use,
    and one whose change this sample ends is still in use."""
    n = 64
    c = Chain(1, n, 20)
    c.sample(0, 0)
    e = iir.ChannelEq()
    for k in (0, 1):
        assert _load_fir(c, k, _delta(n, 5), _delta(n, 5))
    assert _commit(c, e, e, (F0, 5, 5))
    _settle(c)
    assert _commit(c, e, e, (F1, 5, 5), fade=0)
    assert not c.command("H", 1)                        # waiting for T_IN
    c.t_in(1000, 1000)
    assert c.ctl.req is None and not c.iir.trans and c.ctl.change
    assert not c.command("H", 1) and not c.command("H", 0)      # handed on, not started
    assert not c.command("Y", DRY) and not c.command("A", 1)
    c.t_iir()
    assert c.iir.trans and not c.command("H", 1) and not c.command("H", 0)
    c.t_in(1000, 1000)                                  # the sample in which the change ends
    assert c.ctl.change and not c.command("H", 0) and not c.command("Y", DRY)
    c.t_iir()
    assert not c.ctl.change and c.ctl.path[:2] == (0, F1)
    # an upload that opens after T_IN spoils this sample's results of its bank, which nobody hears
    c.t_in(5, 5)
    assert c.command("H", 0) and c.fir.touched == {0}
    c.t_iir()
    assert c.iir.valid == [True, False]


def test_a_fir_bank_in_use_must_not_be_written():
    """The model's own guard, also in the first sample of a change."""
    c = Chain(1, 64, 20)
    c.sample(0, 0)
    assert _load_fir(c, 1, _delta(64, 5), _delta(64, 5))
    assert _commit(c, iir.ChannelEq(), iir.ChannelEq(), (F1, 5, 5))
    c.t_in(0, 0)
    c.fir.touched.add(1)
    with pytest.raises(AssertionError, match="in use was written"):
        c.t_iir()


def test_random_commands_never_play_garbage():
    """Random commands and samples. The engine asserts that no output comes from a bank that is
    being written or was never restarted; here also: a FIR bank in use is always valid."""
    n = 64
    taps = [(fc.lcg_taps(n, s, 4), fc.lcg_taps(n, s + 9, 4)) for s in range(3)]
    eqs = [iir.ChannelEq([iir.stage_words(iir.peak(100 * 4 ** k, 2, 5 - 4 * k))], iir.gain_word(0.4))
           for k in range(3)]
    seen: set = set()
    for seed in range(6):
        rng = random.Random(seed)
        c = Chain(1, n, 20)
        fir: list = []
        eq: list = []
        half = False                                    # between T_IN and T_IIR
        for _ in range(5000):
            r = rng.random()
            if r < 0.40:
                if half:
                    c.t_iir()
                else:
                    c.t_in(rng.randrange(-FULL, FULL), rng.randrange(-FULL, FULL))
                half = not half
            elif r < 0.67:                              # the next FIR frame, often a whole run
                if not fir:
                    k, (a, b) = rng.randrange(2), rng.choice(taps)
                    w = fc.fir_image(a, b, n)
                    fir = [("H", k), *(("J", x) for x in w), ("Z", fc.fir_crc(k, w))]
                for _ in range(rng.choice((1, 5, 80))):
                    if fir:
                        x = fir.pop(0)
                        seen.add((x[0], c.command(*x)))
            elif r < 0.95:
                if not eq:
                    p = (rng.randrange(4), rng.choice((20, 5)), rng.choice((20, 5)))
                    img = iir.bank_image(rng.choice(eqs), rng.choice(eqs), 1, p)
                    eq = [("A", iir.start_data(rng.random() < 0.6, rng.randrange(4), rng.randrange(2),
                                               rng.random() < 0.4)),
                          *(("D", x) for x in img), ("X", iir.bank_crc(img))]
                for _ in range(rng.choice((1, 5, 80))):
                    if eq:
                        x = eq.pop(0)
                        seen.add((x[0], c.command(*x)))
            elif r < 0.97:
                seen.add(("V", c.command("V", rng.randrange(2) | rng.randrange(4) << 4)))
            elif r < 0.995:
                seen.add(("Y", c.command("Y", fc.tap_data(rng.randrange(3), rng.randrange(4)))))
            else:
                c.reset()
                half = False
            cur = c.iir.cur_bank
            for b in {cur, c.iir.nxt_bank} if c.iir.trans else {cur}:
                assert c.ctl.src[b] == DLY or c.ctl.fvalid[c.ctl.src[b] - F0]
            # a loaded spare slot is whole: its FIR too, and its filters have run since a restart
            if c.iir.committed[1 - cur]:
                assert c.ctl.src[1 - cur] == DLY or c.ctl.fvalid[c.ctl.src[1 - cur] - F0]
                assert c.iir.valid[1 - cur] or c.iir.busy or c.iir.clr_pd
            if c.ctl.req is None:                       # a checksum says that a slot is loaded
                assert [x != 0 for x in c.ctl.crcs] == c.iir.committed
    assert seen >= {(x, ok) for x in "HJZADXYV" for ok in (True, False)}


# --- two slots ---------------------------------------------------------------------------------

def _two_sets(n: int = 64) -> tuple:
    """(taps, biquads, gain, path) of two sets, F0 and F1."""
    return (([v >> 1 for v in fc.lcg_taps(n, 1, 4)], [iir.stage_words(iir.peak(900, 2, -6))], iir.gain_word(0.7), (F0, 0, 0)),
            ([v >> 1 for v in fc.lcg_taps(n, 2, 4)], [iir.stage_words(iir.peak(3000, 1, 4))], iir.gain_word(0.4), (F1, 0, 0)))


def _with_two_sets(c: Chain, warm: int = 0) -> list:
    """The first set plays, the second is loaded beside it."""
    eqs = []
    for k, (m, st, g, path) in enumerate(_two_sets(c.fir.n)):
        assert _load_fir(c, k, m, m)
        eqs.append(iir.ChannelEq(st, g, iir.UNITY_GAIN))
        assert _commit(c, eqs[k], eqs[k], path, warm=warm, load=k == 1)
        if k == 0:
            _settle(c)
            assert c.command("Y", CHAIN)
            _settle(c)
    return eqs


def test_load_only_is_not_heard():
    n = 64
    x = _noise(900, 5, FULL // 2)
    a, b = Chain(1, n, 0), Chain(1, n, 0)
    for c in (a, b):
        m, st, g, path = _two_sets(n)[0]
        assert _load_fir(c, 0, m, m) and _commit(c, iir.ChannelEq(st, g), iir.ChannelEq(st, g), path)
        _settle(c)
        assert c.command("Y", CHAIN)
        _settle(c)
    ya = [a.sample(*v) for v in x.T.tolist()]
    yb = [b.sample(*v) for v in x.T.tolist()[:300]]
    m, st, g, path = _two_sets(n)[1]
    assert _load_fir(b, 1, m, m) and _commit(b, iir.ChannelEq(st, g), iir.ChannelEq(st, g), path, load=True, warm=3)
    assert b.ctl.change and b.ctl.crcs[0] and not b.iir.committed[0]
    slot = b.ctl.path
    yb += [b.sample(*v) for v in x.T.tolist()[300:301]]
    assert not b.ctl.change and b.iir.committed == [True, True] and b.ctl.path == slot
    assert yb + [b.sample(*v) for v in x.T.tolist()[301:]] == ya


def test_switching_between_loaded_slots_is_the_mix_of_two_undisturbed_chains():
    """To and fro: each slot sounds as if it had played alone all the time."""
    n, fade = 64, 5
    c = Chain(1, n, 0)
    eqs = _with_two_sets(c)
    x = _noise(2000, 6, FULL // 3)
    c.sample(0, 0)
    while c.ctl.settle:
        c.sample(0, 0)
    for _ in range(3 * n):                              # (the loads left nothing in the histories)
        c.sample(0, 0)
    refs = []
    for (m, st, g, _) in _two_sets(n):
        refs.append([chain_mono(m, st, v, g) for v in x])
    f = lambda t: float(t) / (1 << fade)                # noqa: E731
    want = np.zeros((2, x.shape[1]))
    g, to, plan = 0.0, 0, {100: 0, 400: 1, 401 + 32: 0, 900: 1}
    got = []
    for t in range(x.shape[1]):
        if t in plan:
            assert c.ctl.path[0] == 1 - plan[t] and not c.command("V", 1 - plan[t])      # active already
            assert c.command("V", plan[t] | fade << 4) and not c.command("V", plan[t] | fade << 4)
            to, start = plan[t], t
        got.append(c.sample(int(x[0, t]), int(x[1, t])))
        g = f(min(t - start + 1, 1 << fade)) if t >= 100 else 1.0
        old, new = (refs[1 - s] for s in (1 - to, to)) if t >= 100 else (refs[0], refs[0])
        for ch in (0, 1):
            want[ch, t] = (1 - g) * old[ch][t] + g * new[ch][t]
    assert np.abs(np.array(got).T - want).max() <= 1.5
    steady = [t for t in range(x.shape[1]) if t < 100 or 140 <= t < 400 or 480 <= t < 900 or t >= 940]
    assert np.array_equal(np.array(got).T[:, steady], want[:, steady])      # bit for bit outside the fades
    assert eqs


def test_switch_waits_until_the_new_slot_has_settled():
    """However early the 'V' comes, the fade begins `warm` samples after the load, or up to 15 later."""
    warm = 4
    for early in (0, 1, 2, 15, 16, 17, 33, 62, 63, 64, 65, 66, 200):
        c = Chain(1, 64, 0)
        _with_two_sets(c, warm)
        c.sample(0, 0)                                  # takes the load: the restart
        for _ in range(early):
            c.sample(0, 0)
        assert c.command("V", 0)
        n = early + 1                                   # samples since the restart, itself included
        while True:
            c.sample(0, 0)
            if c.iir.g:
                break
            n += 1
        assert max(64, early + 1) <= n < max(64, early + 1) + 16, early
        _settle(c)
        assert c.ctl.settle == 0 and c.ctl.path[0] == 0
        assert c.command("V", 1)                        # and back at once
        c.sample(0, 0)
        assert c.iir.g


def test_what_empties_the_spare_slot():
    n = 64
    c = Chain(1, n, 0)
    assert not c.command("V", 0) and not c.command("V", 1)          # after a reset: nothing loaded
    _with_two_sets(c, warm=2)
    assert not c.command("V", 0)                        # the load has not been taken yet
    c.sample(0, 0)
    assert c.ctl.path[0] == 1 and all(c.ctl.crcs)
    assert not c.command("V", 1)                        # it plays already
    # an 'H' for the FIR of the playing slot is refused and empties nothing
    assert not c.command("H", 0) and c.iir.committed[0]
    # its own FIR bank is written: empty
    assert c.command("H", 1) and not c.iir.committed[0] and c.ctl.crcs[0] == 0 and c.ctl.settle == 0
    assert not c.command("V", 0) and c.ctl.crcs[1]
    # both slots on one FIR: an 'H' for the other bank leaves the spare one alone, an 'A' empties it
    e = iir.ChannelEq()
    assert _commit(c, e, e, (F0, 0, 0), load=True)
    c.sample(0, 0)
    assert c.command("H", 1) and c.iir.committed[0]
    assert c.command("A", 0) and not c.iir.committed[0] and not c.command("V", 0)
    # a commit waits for T_IN: an 'H' for the FIR bank that the slot used before is no matter
    m = _delta(n, 3)
    assert _load_fir(c, 1, m, m) and _commit(c, e, e, (F1, 0, 0), load=True)
    c.sample(0, 0)
    assert c.ctl.src[0] == F1 and _commit(c, e, e, (F0, 0, 0), load=True) and c.command("H", 1)
    c.sample(0, 0)
    assert c.iir.committed[0] and c.ctl.crcs[0]
    # a load that is given up does not delay a later switch
    assert _commit(c, e, e, (F0, 0, 0), warm=100, load=True)
    c.sample(0, 0)
    assert c.ctl.settle
    assert _commit(c, e, e, (F0, 0, 0))
    _settle(c)
    assert c.ctl.path[0] == 0 and c.command("V", 1)
    c.sample(0, 0)
    assert c.iir.g == 1 << 16                           # fade 0: at once
    _settle(c)
    # a change in the way, and a reset
    assert c.command("Y", DRY | 3 << 4) and not c.command("V", 0)
    _settle(c)
    c.reset()
    assert c.iir.committed == [False, False] and c.ctl.crcs == [0, 0] and not c.command("V", 1)


def test_the_default_set_changes_nothing():
    """docs/filter-sets.md: one tap of one half at 1,024, gain 2, D = 0 and a dry gain of 1: the input
    1,024 samples later; its bypass the input itself."""
    c = Chain()
    e = iir.ChannelEq(gain=2 * iir.UNITY_GAIN, dry=iir.UNITY_GAIN)
    m = _delta(8192, 1024)
    assert _load_fir(c, 0, m, m) and _commit(c, e, e, (F0, 0, 0))
    edge = [FULL - 1, -FULL, 1, -1, 0]
    x = np.concatenate([_noise(300, 7), np.array([edge, edge[::-1]])], axis=1)
    c.sample(0, 0)
    _settle(c)
    assert np.array_equal(c.run(*x), x)
    assert c.command("Y", CHAIN)
    c.run(np.zeros(8), np.zeros(8))
    y = np.array(c.run(*np.concatenate([x, np.zeros((2, 1024), int)], axis=1)))
    assert np.array_equal(y[:, 1024:], x)


# --- changes ------------------------------------------------------------------------------------

def _big_filter(gain_db: float, f0: float, n: int = 8192, d: int = 1024) -> np.ndarray:
    """A realistic correction: a broad peak or dip of gain_db at f0, a gentle tilt, delay d."""
    f = np.fft.rfftfreq(fc.N_FFT, 1 / FS)
    x = np.log2(np.maximum(f, 1.0))
    db = gain_db * np.exp(-((x - np.log2(f0)) / 0.7) ** 2) - 1.5 * np.clip((x - 10) / 4, 0, 1)
    h = np.fft.irfft(10 ** (db / 20) * np.exp(-2j * np.pi * f * d / FS), fc.N_FFT)[:n]
    k = n // 8
    h[-k:] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(k) / k)
    k = d // 4
    h[:k] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(k) / k)
    return h


def _chain_change(warm_db: float) -> float:
    """Worst deviation (dBFS) of a chain commit (another FIR, IIR and gain) from the crossfade of
    the two chains in steady state, on the worst signal: a full-scale tone at the slowest pole
    pair (40 Hz). The preamps follow the rule in fir_coef.levels()."""
    old = _big_filter(-6.0, 120.0)
    new = _big_filter(6.0, 60.0)
    so, sn = fc.scale(old), fc.scale(new)
    mo, mn = fc.quantize(old, so), fc.quantize(new, sn)
    st_o = [iir.stage_words(iir.peak(50, 3, -6))]
    st_n = [iir.stage_words(iir.peak(40, 4, 6)), iir.stage_words(iir.peak(70, 4, -8))]
    f = fc.log_points()
    go, gn = (fc.gain_words(10 ** (fc.levels(np.abs(fc.fir_response(m, f)), st, s, f)["preamp_db"] / 20), s)[0]
              for m, st, s in ((mo, st_o, so), (mn, st_n, sn)))       # the preamp rule
    warm = iir.warm_code(st_n, db=warm_db)
    pre, tail = 16000, 300
    n = pre + warm * 16 + 1024 + tail
    t = np.arange(n)
    x = np.round((FULL - 1) * np.sin(2 * np.pi * 40 * t / FS)).astype(np.int64)
    c = Chain(1)
    c.sample(0, 0)
    assert _load_fir(c, 0, mo, mo) and _load_fir(c, 1, mn, mn)
    assert _commit(c, iir.ChannelEq(st_o, go), iir.ChannelEq(st_o, go), (F0, 1024, 1024))
    _settle(c)
    assert c.command("Y", CHAIN)
    _settle(c)
    y0 = c.run(x[:pre], x[:pre])[0]
    assert _commit(c, iir.ChannelEq(st_n, gn), iir.ChannelEq(st_n, gn), (F1, 1024, 1024), fade=10,
                   warm=warm)
    y = np.concatenate([y0, c.run(x[pre:], x[pre:])[0]])
    assert not c.ctl.change and c.ctl.path == (0, F1, 1024, 1024, CHAIN)
    g = np.clip((t - pre - warm * 16 + 1) / 1024, 0, 1)
    ref = (1 - g) * chain_mono(mo, st_o, x, go) + g * chain_mono(mn, st_n, x, gn)
    return 20 * np.log10(np.abs(y - ref)[pre:].max() / FULL)


def test_chain_commit_transient():
    d = {db: _chain_change(db) for db in (90, 80, 60)}
    print("chain commit, FIR + IIR + gain, full-scale 40 Hz tone: worst deviation "
          + ", ".join(f"{v:.1f} dBFS with a {db} dB warm-up" for db, v in d.items()))
    assert d[90] <= -100 and d[80] <= -89 and d[60] <= -69


def test_fir_after_the_iir_would_bulge():
    """The rejected order: fading IIR and FIR at the same time after one another gives the
    cross term 1/4 (F_old - F_new)(I_old - I_new). IIR x1 -> x2 with FIR x1 -> x1/2: +1.0 dB."""
    mid = (1 + 2) / 2 * (1 + 0.5) / 2
    assert 20 * np.log10(mid / 1.0) == pytest.approx(1.02, abs=0.01)
    # the chain here: each path is whole, so the middle of the fade stays at x1
    c = Chain(1, 64, 0)
    c.sample(0, 0)
    assert _load_fir(c, 0, [ONE_TAP], [ONE_TAP]) and _load_fir(c, 1, [ONE_TAP // 2], [ONE_TAP // 2])
    one, two = (iir.ChannelEq([(int(v * iir.ONE), 0, 0, 0, 0)], iir.gain_word(2)) for v in (1, 2))
    assert _commit(c, one, one, (F0, 0, 0))
    _settle(c)
    assert c.command("Y", CHAIN)
    _settle(c)
    x = np.full(40, 1_000_000)
    assert _commit(c, two, two, (F1, 0, 0), fade=4)
    assert set(c.run(x, x)[0].tolist()) == {1_000_000}


# --- taps to words, golden vectors --------------------------------------------------------------

def test_quantization_error():
    """Response error of the rounding, relative to the filter's peak gain."""
    rng = np.random.default_rng(1)
    rms, worst = [], []
    for _ in range(20):
        h = np.zeros(8192)
        h[1024:] = 0.03 * rng.standard_normal(7168) * np.exp(-np.arange(7168) / 1500)
        h[1024] = 1.0
        s = fc.scale(h)
        e = np.abs(np.fft.rfft(fc.quantize(h, s) / 2 ** 17 - h * s, fc.N_FFT))
        rms.append(np.mean(e ** 2))
        worst.append(e.max())
    r, w = 10 * np.log10(np.mean(rms)), 20 * np.log10(max(worst))
    print(f"18-bit taps: response error {r:.1f} dB rms, {w:.1f} dB at worst")
    assert r <= -73.5 and w <= -60


def test_dense_filters_break_the_sum_rule():
    """8,192 taps of noise, scaled to a peak gain of 1, have too large an absolute sum: such a
    filter (a reverberation, not a correction) is refused."""
    h = np.random.default_rng(1).standard_normal(8192)
    with pytest.raises(ValueError, match="sum"):
        fc.quantize(h, fc.scale(h))


def test_tap_limits():
    m = (1 << 17) - 1
    fc.check_taps([m, -m])
    fc.check_taps([m, -m] * 8 + [15])                   # 2^21 - 1
    for bad in ([-m - 1], [m + 1], [m, -m] * 8 + [16]):
        with pytest.raises(ValueError):
            fc.check_taps(bad)
    with pytest.raises(ValueError, match="range"):
        fc.quantize([-1.0], 1.0)


def test_pack_round_trip_and_layout():
    t = fc.lcg_taps(48, 9, 0)
    assert min(t) < 0 < max(t) and fc.unpack(fc.pack(t)) == t
    w = fc.pack([1] + [0] * 14 + [-(1 << 17)])
    assert w[0] == 1 and w[8] == 1 << 31 and len(w) == 9 and not any(w[1:8])
    assert fc.pack([0, 1, *[0] * 14])[0] == 1 << 18
    assert len(fc.fir_image([], [])) == 9216
    with pytest.raises(ValueError):
        fc.pack([1 << 17] + [0] * 15)
    with pytest.raises(ValueError):
        fc.pack([0] * 8)
    with pytest.raises(ValueError):
        fc.fir_image([0] * 65, [], 64)


def test_path_words_in_the_image():
    a = iir.ChannelEq(gain=iir.gain_word(0.5), dry=iir.gain_word(0.25))
    b = iir.ChannelEq(gain=iir.gain_word(0.7))
    img = iir.bank_image(a, b, 1, (F1, 1000, 8191))
    v = [iir.image_value(img[i], img[i + 1]) for i in range(0, 64, 2)]
    assert v[5:8] == [iir.gain_word(0.5), 2 << 16 | 1000, iir.gain_word(0.25)]
    assert v[21:24] == [iir.gain_word(0.7), 8191, iir.gain_word(0.7)]
    for bad in ((4, 0, 0), (1, 65536, 0), (1, 0, -1)):
        with pytest.raises(ValueError):
            iir.bank_image(a, b, 1, bad)


def test_gain_words():
    assert fc.gain_words(1.0, 1.0) == (iir.UNITY_GAIN, iir.UNITY_GAIN)
    assert fc.gain_words(0.5, 0.25) == (2 * iir.UNITY_GAIN, iir.UNITY_GAIN // 2)
    assert fc.gain_words(2.0, 1.0) == (2 * iir.UNITY_GAIN, iir.UNITY_GAIN)     # dry never above 1
    with pytest.raises(ValueError):
        fc.gain_words(1.0, 0.1)                                                # above the range


def test_responses_and_levels():
    h = fc.example_filter()
    s = fc.scale(h)
    m = fc.quantize(h, s)
    st = [iir.stage_words(iir.peak(300, 1, 6)), iir.stage_words(iir.peak(300, 1, -6))]
    f = fc.log_points()
    assert len(f) == 480 and f[0] == 10 and f[-1] == pytest.approx(24000)
    hf = fc.fir_response(m, f)
    # against the impulse response of the bit-exact chain
    x = np.zeros(4096, dtype=np.int64)
    x[0] = 1 << 22
    y = chain_mono(m, st, x, iir.gain_word(0.5)) / (1 << 22)
    ref = np.array([np.dot(y, np.exp(-2j * np.pi * v / FS * np.arange(4096))) for v in f])
    assert np.abs(fc.chain_response(hf, st, iir.gain_word(0.5), f) - ref).max() < 2e-5
    lv = fc.levels(np.abs(hf), st, s, f)
    peak = 20 * np.log10(np.abs(np.fft.rfft(h, fc.N_FFT)).max())
    assert lv["peak_db"] == pytest.approx(peak, abs=0.02)
    assert lv["node_db"] == pytest.approx(6.0, abs=0.3) and lv["preamp_db"] == -lv["peak_db"] - 1


def test_levels_see_narrow_boosts_and_inner_nodes():
    hf = np.full(480, fc.PEAK)
    for f0, q, g in ((51.19, 30, 15), (51.19, 16, 10), (9000.7, 20, 6)):
        w = [iir.stage_words(iir.peak(f0, q, g))]
        p = fc.level_points([f0])
        assert fc.levels(fc.grid_magnitude(hf, p), w, 1.0, p)["peak_db"] == pytest.approx(g, abs=0.01)
    w = [iir.stage_words(iir.peak(150, 1, g)) for g in (12, -12)]
    p = fc.level_points([150])
    lv = fc.levels(fc.grid_magnitude(hf, p), w, 1.0, p)
    assert lv["node_db"] == pytest.approx(12, abs=0.01) and lv["peak_db"] == pytest.approx(0, abs=0.01)
    # the filter's own output peaks at 0 dB by its scaling, also between the points
    assert fc.levels(0.5 * hf, [], 1.0, fc.log_points())["node_db"] == pytest.approx(0, abs=1e-3)
    # |H_FIR| between two grid points: the larger neighbour
    g, h = fc.log_points(), np.arange(480.0)
    assert fc.grid_magnitude(h, [g[7], (g[7] + g[8]) / 2, 5.0, 24000.0]).tolist() == [7, 8, 0, 479]


def test_golden_file_is_current():
    """If this fails after a model change, regenerate: uv run python -m model.fir_coef"""
    ref = json.loads(fc.GOLDEN.read_text(encoding="utf-8"))
    assert fc.compare(ref, fc.golden()) == []
    bad = json.loads(json.dumps(ref))
    bad["images"][0]["crc_f0"] = "00000000"
    bad["quantize"][0]["m"][0] += 1
    assert len(fc.compare(ref, bad)) == 2
    q = {e["name"]: e for e in ref["quantize"]}
    assert q["ties to even"]["m"] == [-4, -3, -2, -2, -2, -1, 0, 0, 0, 1, 2, 2, 2, 3, 4]
    assert {k: e["error"] for k, e in q.items() if "error" in e} == {
        "too large": "range", "rounds up to too large": "range", "-1 is too large": "range",
        "sum 2^21": "sum"}
    assert sum(map(abs, q["sum 2^21 - 1"]["m"])) == SUM_LIMIT - 1
    lev = {e["name"]: e for e in ref["levels"]["cases"]}
    assert [e["allowed"] for e in lev.values()] == [True] * 4 + [False]
    # damaged inputs are noticed too
    for path in (("quantize", 6, "h"), ("quantize", 6, "scale"), ("response", 0, "freq"),
                 ("response", 0, "scale"), ("levels", "fir_magnitude"), ("levels", "scale")):
        bad = json.loads(json.dumps(ref))
        d = bad
        for k in path[:-1]:
            d = d[k]
        if isinstance(d[path[-1]], list):
            d[path[-1]][3] = (0.123).hex()
        else:
            d[path[-1]] = (0.123).hex()
        assert len(fc.compare(ref, bad)) == 1, path
    for e in ref["images"]:
        if "taps" in e:
            raw = bytes.fromhex(e["image"])
            w = [int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw), 4)]
            assert fc.unpack(w) == e["taps"] and f"{fc.fir_crc(0, w):08x}" == e["crc_f0"]


# --- tb_eq_iir's vector file --------------------------------------------------------------------

def test_replay_and_vector_file(tmp_path):
    k = iir.coef_addr(1, 0, 0, iir.K_DRY, 1)
    b0 = iir.coef_addr(1, 0, 0, 0, 1)
    ops = [("w", k, iir.gain_word(0.5)),
           ("c", 1, 1),
           ("q", iir.Request(True, clear=True)),
           ("s", 1000, -1000),
           ("q", iir.Request(False, bypass=CHAIN), "during"),       # busy: ignored
           ("s", 3, 4),
           ("q", iir.Request(False, bypass=CHAIN, fade=1), "late"),
           ("r",),                                                  # the late one counts after this
           ("n", [[-(1 << 47), 0], [0, 0]], [[5, 6], [7, 8]]),
           ("wb", b0, -(1 << 40))]
    r = write_vectors(tmp_path / "v.txt", ops, 1)
    assert r.n == 3 and r.e.n_changes == 1 and r.e.sat == {iir.NODE_W: 0, iir.SAMPLE_W: 0}
    a, b = 1000 << 20, 3 << 20
    assert (tmp_path / "v.txt").read_text().splitlines() == [
        f"0 {k} {(1 << 43) >> 32} 0",
        "6 1 1",
        "4 1 0 1 0 0 0 0 0 1",
        f"2 0 {a} -1 {-a} 0 {a} -1 {-a} 1000 -1000 1000 -1000 500 -1000 0 1 1 0 0",   # bank 1 at once
        "5 0 0 0 0 0 0 0 0",
        f"2 0 {b} 0 {4 << 20} 0 {b} 0 {4 << 20} 3 4 3 4 2 4 1 1 0 0 0",               # 1.5 rounds up
        "3",
        "4 0 0 0 0 0 0 1 1 1",
        "2 -32768 0 0 0 0 0 0 0 5 6 7 8 5 6 0 1 1 0 0",             # after the reset: bank 0, dry
        f"1 {b0} {-(1 << 40) >> 32} 0"]
