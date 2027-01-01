"""model/eq_fast.py against the reference model (model/eq_fir.py), bit for bit."""

import copy
import random

import numpy as np
import pytest

from model import eq_iir as iir
from model import fir_coef as fc
from model import testgen_model as tm
from model.eq_fast import FastChain, White, convolve
from model.eq_fir import CHAIN, DLY, DRY, F0, F1, FIR_ONLY, KEEP, Chain, fir_exact

FULL = 1 << 23


def _noise(n: int, seed: int, amp: int = FULL) -> np.ndarray:
    return np.random.default_rng(seed).integers(-amp, amp, (2, n))


def _state(c: Chain) -> tuple:
    """All that a later output can depend on."""
    e = c.iir
    used = {e.cur_bank, e.nxt_bank} | {b for b in (0, 1) if e.committed[b]}
    f = c.fir
    return (e.cur_bank, e.cur_bypass, e.nxt_bank, e.nxt_bypass, e.trans, e.warm if e.trans else 0,
            e.g, e.pend, c.ctl.settle, e.committed, c.ctl.crcs, e.n_node_sat, e.n_out_sat, e.coef, f.buf[:, f.pos:f.pos + f.n].tolist(),
            [(e.bank[b].p1, e.bank[b].p2, e.bank[b].e1) for b in sorted(used)])


@pytest.mark.parametrize("n_taps, n", [(64, 300), (8192, 9000), (8192, 60000)])
def test_convolution_is_exact(n_taps, n):
    """Also with the largest sums there are: every tap and every sample at the end of its range."""
    m = np.random.default_rng(1).integers(-(1 << 17), 1 << 17, n_taps)
    x = _noise(n, 2)[0]
    for mm, xx in ((m, x), (np.full(n_taps, -(1 << 17)), np.full(n, -FULL))):
        y = convolve(mm, np.concatenate([np.zeros(n_taps - 1, dtype=np.int64), xx]))
        assert np.array_equal((y << 19) >> 19, fir_exact(mm, xx))


def test_white_is_the_generator():
    g = tm.TestGen(3)
    g.command("W", tm.WHITE)
    w = White()
    got = np.concatenate([w(n) for n in (1, 700, 300)], axis=1)
    assert got.T.tolist() == [list(g.frame()[:2]) for _ in range(1001)]


def _eqs() -> list:
    m = iir
    big = (m.q_coef(7.9), 0, 0, 0, 0)
    return [m.ChannelEq(),
            m.ChannelEq([m.stage_words(m.peak(60, 4, 8)), m.stage_words(m.low_shelf(200, 0.7, -5))],
                        m.gain_word_db(-9), m.gain_word_db(-2)),
            m.ChannelEq([iir.IDENTITY, m.stage_words(m.high_pass(30, 0.7)), iir.IDENTITY,
                         m.stage_words(m.notch(5000, 2))], -m.gain_word_db(-1)),
            m.ChannelEq([big, big], m.gain_word(1.7)),                  # nodes and outputs saturate
            m.ChannelEq([(-(1 << 47), (1 << 47) - 1, 5, -3, 1 << 43)] * 4, m.gain_word(-7.9))]


@pytest.mark.parametrize("seed", range(4))
def test_random_changes(seed):
    """Every kind of command between blocks of every length; the state is compared after each."""
    rng = random.Random(seed)
    n = 64
    a, b = Chain(2, n, 20), FastChain(2, n, 20)
    x = _noise(20000, seed)
    taps = [fc.lcg_taps(n, s, sh) for s, sh in ((1, 3), (2, 3), (3, 4), (4, 0))]
    i, seen, sat = 0, set(), np.zeros(2, int)

    def cmd(letter, data=0) -> None:
        ok = a.command(letter, data)
        assert b.command(letter, data) == ok
        seen.add((letter, ok))

    while i < x.shape[1]:
        r = rng.random()
        if r < 0.3:
            k = rng.randrange(2)
            w = fc.fir_image(rng.choice(taps), rng.choice(taps), n)
            part = rng.choice((len(w), len(w), 9))                      # sometimes left open
            for c in [("H", k), *(("J", v) for v in w[:part]),
                      *([("Z", fc.fir_crc(k, w))] if part == len(w) else [])]:
                cmd(*c)
        elif r < 0.7:
            path = rng.choice(((KEEP, 0, 0), (F0, 20, 5), (F1, 63, 0), (DLY, 1, 20)))
            img = iir.bank_image(rng.choice(_eqs()), rng.choice(_eqs()), 2, path)
            for c in [("A", iir.start_data(rng.random() < 0.7, rng.randrange(9), rng.randrange(6),
                                            rng.random() < 0.4)),
                      *(("D", v) for v in img), ("X", iir.bank_crc(img))]:
                cmd(*c)
        elif r < 0.84:
            cmd("V", rng.randrange(2) | rng.randrange(9) << 4)
        elif r < 0.97:
            cmd("Y", fc.tap_data(rng.randrange(3), rng.randrange(9)))
        else:
            sat += a.iir.n_node_sat, a.iir.n_out_sat
            a.reset()
            b.reset()
        for _ in range(rng.randrange(1, 4)):
            k = rng.choice((1, 2, 3, 17, 150, 400))
            part = x[:, i:i + k]
            i += k
            ya, yb = a.run(*part)
            slow = rng.random() < 0.2                                   # the two can take turns
            za, zb = (b.run if slow else b.run_fast)(*part)
            assert np.array_equal(ya, za) and np.array_equal(yb, zb)
            assert _state(a) == _state(b)
    assert {(c, True) for c in "HJZADXYV"} <= seen
    assert a.iir.n_changes == b.iir.n_changes > 20
    sat += a.iir.n_node_sat, a.iir.n_out_sat
    assert sat.min() > 20                       # both kinds of saturation occurred


def test_full_size():
    """The board's size, 32 biquads and 8,192 taps, with a change from one FIR to the other."""
    a, b = Chain(), FastChain()
    m = iir
    ea = m.ChannelEq([m.stage_words(m.peak(30 * 1.2 ** i, 3, 6 if i % 2 else -6)) for i in range(32)],
                     m.gain_word_db(-9))
    cmds = []
    for k, seed in ((0, 5), (1, 6)):
        w = fc.fir_image(fc.lcg_taps(8192, seed, 9), fc.lcg_taps(8192, seed + 9, 9))
        img = m.bank_image(ea, m.ChannelEq(), path=(F0 + k, 1024, 1024))
        cmds.append([("H", k), *(("J", v) for v in w), ("Z", fc.fir_crc(k, w)),
                     ("A", m.start_data(True, 7, 3)), *(("D", v) for v in img), ("X", m.bank_crc(img))])
    x = _noise(1200, 3, FULL // 2)
    for part, c in ((x[:, :300], cmds[0]), (x[:, 300:500], [("Y", fc.tap_data(CHAIN))]),
                    (x[:, 500:], cmds[1])):
        for v in c:
            assert a.command(*v) and b.command(*v)
        assert np.array_equal(a.run(*part), b.run_fast(*part))
    assert a.iir.cur_bank == 0 and a.ctl.src[0] == F1 and not a.ctl.change
    assert _state(a) == _state(b)


def test_a_copy_goes_its_own_way():
    """The bench tries a change at several samples on copies of one chain."""
    c = FastChain(2, 64, 20)
    x = _noise(400, 8)
    c.run_fast(*x)
    d = copy.deepcopy(c)
    assert d.command("Y", fc.tap_data(DRY)) and not c.ctl.change
    before = _state(c)
    d.run_fast(*x)
    assert _state(c) == before and FIR_ONLY == 2
