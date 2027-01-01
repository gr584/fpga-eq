"""The chain model (model/eq_fir.py) for long signals: the same results, bit for bit, thousands of
times faster, so that hours of recorded output can be compared with it (host/fir_bench.py).

    c = FastChain()             # eq_fir.Chain with run_fast() beside its run()
    c.command("A", ...)         # the commands are Chain's own
    ya, yb = c.run_fast(xa, xb)

What is left out: a bank that no output uses and that is not committed is not computed. Its history
never reaches an output (the next request for it restarts it first), and the model marks it as not
valid. A committed one runs on: 'V' switches back to it. EqIir.sat, a coverage
counter, is not kept either. Everything else (histories, remainders, a change in progress, both
saturation counters) is written back after each call, so sample() and run_fast() can take turns.

Arithmetic in 64 bits: a product of two 48-bit numbers c, v is split at bit 24 of each,

    c v = ch vh 2^48 + (ch vl + cl vh) 2^24 + cl vl,    cl, vl in [0, 2^24)

and a stage adds five of each part, below 2^51. The FIR is a convolution by FFT, with the samples
split into two 12-bit halves: each half's sums are integers below 2^42, found to within 0.01.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np
from numba import njit
from scipy import fft

from model import testgen_model as tm
from model.eq_fir import (DLY, DRY, F0, FIR_ONLY, NODE_SHIFT, SAMPLE_W, SUM_W, Chain)
from model.eq_iir import (COEF_F, FADE_F, FULL, IDENTITY, K_DRY, K_GAIN, NODE_F, NODE_W,
                          OUT_SHIFT, UNITY_GAIN, WARM_UNIT, coef_addr)

M24 = (1 << 24) - 1
DIRECT = 1 << 22            # samples x taps below which the convolution is done directly


def convolve(m: np.ndarray, x: np.ndarray) -> np.ndarray:
    """sum m[k] x[i - k] for every i with a whole history in x (len(x) - len(m) + 1 results), as
    exact integers. 18-bit taps, 24-bit samples, up to 2^13 taps."""
    n = len(x) - len(m) + 1
    if n * len(m) <= DIRECT:
        return np.convolve(x, m, "valid")
    size = fft.next_fast_len(len(x), real=True)         # (what wraps round falls outside)
    hm = fft.rfft(m.astype(float), size)
    y = np.zeros(n, dtype=np.int64)
    for part, weight in ((x >> 12, 1 << 12), (x & 0xFFF, 1)):
        r = fft.irfft(fft.rfft(part.astype(float), size) * hm, size)[len(m) - 1:len(x)]
        k = np.rint(r)
        if np.abs(r - k).max() > 0.1:
            raise ArithmeticError("the FFT is not exact enough")
        y += k.astype(np.int64) * weight
    return y


@njit(cache=True)
def _cascade(c, p1, p2, e1, x0, out, sat):
    """Stages c[s] = b0, b1, b2, -a1, -a2 on node 0 = x0: the last node into out; sat[t] is set
    where a node saturates. p1, p2, e1: the history, updated."""
    n = c.shape[0]
    hi, lo = c >> 24, c & M24
    top = (np.int64(1) << (NODE_W - 1)) - 1
    for t in range(len(x0)):
        v = x0[t]
        for s in range(n):
            hh = mid = ll = np.int64(0)
            for k, w in enumerate((v, p1[s], p2[s], p1[s + 1], p2[s + 1])):
                wh, wl = w >> 24, w & M24
                hh += hi[s, k] * wh
                mid += hi[s, k] * wl + lo[s, k] * wh
                ll += lo[s, k] * wl
            ll += e1[s + 1] + ((mid & M24) << 24)
            y = ((hh + (mid >> 24)) << (48 - COEF_F)) + (ll >> COEF_F)
            e1[s + 1] = ll & ((np.int64(1) << COEF_F) - 1)
            if y > top or y < -top - 1:
                y = top if y > top else -top - 1
                sat[t] = 1
            p2[s], p1[s] = p1[s], v
            v = y
        p2[n], p1[n] = p1[n], v
        out[t] = v


@njit(cache=True)
def _mix(vc, gc, vn, gn, warm, step, g, out, sat):
    """The output stage: the current side's node times its gain, crossfaded into the next
    side's: `warm` samples of waiting, then g rises by `step`. Returns (warm, g)."""
    top = (np.int64(1) << (SAMPLE_W - 1)) - 1
    for t in range(len(vc)):
        if warm > 0:
            warm -= 1
        else:
            g += step
        hh = mid = ll = np.int64(0)
        for v, q, f in ((vc[t], gc, FULL - g), (vn[t], gn, g)):
            w = (((q >> 24) * f) << (24 - FADE_F)) + (((q & M24) * f) >> FADE_F)
            hh += (w >> 24) * (v >> 24)
            mid += (w >> 24) * (v & M24) + (w & M24) * (v >> 24)
            ll += (w & M24) * (v & M24)
        ll += (mid & M24) << 24
        y = (hh + (mid >> 24) + (1 << (OUT_SHIFT - 1 - 48)) + (ll >> 48)) >> (OUT_SHIFT - 48)
        if y > top or y < -top - 1:
            y = top if y > top else -top - 1
            sat[t] = 1
        out[t] = y
    return warm, g


class FastChain(Chain):
    """Chain with run_fast()."""

    def run_fast(self, xa: Sequence[int], xb: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
        """run() of the same samples. Commands given before it are handed on at its first one."""
        x = np.array([xa, xb], dtype=np.int64).reshape(2, -1)
        if x.size and np.abs(x + 0.5).max() > 1 << (SAMPLE_W - 1):
            raise ValueError("an input is not a 24-bit sample")
        out = np.zeros_like(x)
        i = 0
        while i < x.shape[1] and (self.fir.first or self.iir.clr_pd):   # right after a reset
            out[:, i] = self.sample(int(x[0, i]), int(x[1, i]))
            i += 1
        if i < x.shape[1]:
            self._block(x[:, i:], out[:, i:])
        return out[0], out[1]

    def _block(self, x: np.ndarray, out: np.ndarray) -> None:
        self.ctl.hand_over()
        f, n = self.fir, self.fir.n
        hist = np.concatenate([f.buf[:, f.pos:f.pos + n][:, ::-1], x], axis=1)
        self._nodes: dict = {}          # node 0 and the dry node, per IIR bank and channel
        i = 0
        while i < x.shape[1]:
            i += self._phase(hist, i, out)
        # the new history: the newest sample first
        f.buf[:, f.room:] = hist[:, -n:][:, ::-1]
        f.pos = f.room
        f.touched = set() if f.busy_bank is None else {f.busy_bank}
        self._nodes = {}
        self.ctl.settle = max(0, self.ctl.settle - (x.shape[1] - 1))     # (hand_over() took one)

    def _inputs(self, hist: np.ndarray, b: int, ch: int) -> tuple[np.ndarray, np.ndarray]:
        """(node 0, dry node) of IIR bank b for the whole block."""
        if (b, ch) not in self._nodes:
            n, src, d = self.fir.n, self.ctl.src[b], self.ctl.d[b][ch]
            dry = hist[ch, n - d:hist.shape[1] - d] << NODE_F
            if src == DLY:
                x0 = dry
            else:
                assert src - F0 != self.fir.busy_bank, "a FIR bank in use was written"
                s = 64 - SUM_W
                y = convolve(self.fir.coef[src - F0][ch], hist[ch, 1:])
                x0 = ((y << s) >> s) << NODE_SHIFT
            self._nodes[b, ch] = x0, dry
        return self._nodes[b, ch]

    def _phase(self, hist: np.ndarray, i: int, out: np.ndarray) -> int:
        """The samples from i on up to the next begin or end of a change; returns how many."""
        e = self.iir
        left = out.shape[1] - i
        ended = e.trans and e.g == FULL             # as in EqIir._step()
        if ended:
            e.cur_bank, e.cur_bypass = e.nxt_bank, e.nxt_bypass
            e.trans, e.g = False, 0
        elif not e.trans and e.pend is not None:
            rq, e.pend = e.pend, None
            other = 1 - e.cur_bank
            if not rq.stay:
                e.trans = True
                e.n_changes += 1
                e.nxt_bank = other if rq.switch else e.cur_bank
                e.nxt_bypass = e.cur_bypass if rq.switch else rq.bypass
                e.warm, e.step, e.g = rq.warm * WARM_UNIT, FULL >> rq.fade, 0
            if rq.switch and not rq.keep:
                if rq.clear:
                    e.bank[other].zero()
                else:
                    assert e.valid[e.cur_bank], "handoff from a bank without a history"
                    e.bank[other].copy_from(e.bank[e.cur_bank])
                e.valid[other] = True
        if not e.trans:
            e.nxt_bank, e.nxt_bypass = e.cur_bank, e.cur_bypass
            k = 1 if e.pend is not None else left
        else:
            k = min(left, e.warm + (FULL - e.g) // e.step)
        used = {e.cur_bank, e.nxt_bank}
        spare = {b for b in {0, 1} - used if e.committed[b] and e.valid[b]}
        for b in {0, 1} - used - spare:
            e.valid[b] = False
        assert all(e.valid[b] for b in used), "output from garbage"

        node_sat = np.zeros(k, dtype=np.uint8)
        out_sat = np.zeros(k, dtype=np.uint8)
        warm, g = e.warm, e.g
        for ch in (0, 1):
            taps = {}
            for b in used:
                x0, dry = (v[i:i + k] for v in self._inputs(hist, b, ch))
                ns = node_sat if e.committed[b] else np.zeros(k, dtype=np.uint8)
                last = self._run_bank(b, ch, x0, ns)
                taps[b] = (last, dry, x0)           # CHAIN, DRY, FIR_ONLY
            for b in spare:
                self._run_bank(b, ch, self._inputs(hist, b, ch)[0][i:i + k], np.zeros(k, dtype=np.uint8))
            vc = taps[e.cur_bank][e.cur_bypass]
            vn = taps[e.nxt_bank][e.nxt_bypass]
            y = np.zeros(k, dtype=np.int64)
            warm, g = _mix(vc, self._gain_of(e.cur_bank, ch, e.cur_bypass),
                           vn, self._gain_of(e.nxt_bank, ch, e.nxt_bypass),
                           e.warm if e.trans else k, e.step, e.g if e.trans else 0, y, out_sat)
            out[ch, i:i + k] = y
        if e.trans:
            e.warm, e.g = int(warm), int(g)
        e.n_node_sat += int(np.count_nonzero(node_sat))
        e.n_out_sat += int(np.count_nonzero(out_sat))
        return k

    def _gain_of(self, b: int, ch: int, tap: int) -> int:
        e = self.iir
        if not e.committed[b]:
            return UNITY_GAIN
        return e.coef[coef_addr(b, ch, 0, K_DRY if tap == DRY else K_GAIN, e.sl)]

    def _run_bank(self, b: int, ch: int, x0: np.ndarray, sat: np.ndarray) -> np.ndarray:
        """One channel of a bank's cascade over x0; its history moves on. Identity stages at the
        end pass their input on exactly, so only their history is written."""
        e, st = self.iir, self.iir.bank[b]
        a = coef_addr(b, ch, 0, 0, e.sl)
        c = np.array([e.coef[a + 8 * s:a + 8 * s + 5] for s in range(e.n)], dtype=np.int64)
        n = e.n
        while n and tuple(c[n - 1]) == IDENTITY:
            n -= 1
        p1, p2, e1 = (np.array(h[ch], dtype=np.int64) for h in (st.p1, st.p2, st.e1))
        y = np.zeros(len(x0), dtype=np.int64)
        _cascade(c[:n], p1, p2, e1, x0, y, sat)
        for s in range(n + 1, e.n + 1):
            p1[s], p2[s] = y[-1], y[-2] if len(y) > 1 else p1[s]
        st.p1[ch], st.p2[ch], st.e1[ch] = p1.tolist(), p2.tolist(), e1.tolist()
        return y


assert (DRY, FIR_ONLY) == (1, 2)        # the order of `taps` in _phase()


@njit(cache=True)
def _white(s, n, out):
    mask = np.uint32(tm.LFSR_MASK)
    one = np.uint32(1)
    s = np.uint32(s)
    for t in range(n):
        for ch in range(2):
            for _ in range(32):
                s = np.uint32((s >> one) ^ (mask if s & one else np.uint32(0)))
            v = np.int64(s) & 0x7FFFFF
            out[ch, t] = v - (1 << 23) if v & (1 << 22) else v
    return s


class White:
    """The generator's white noise at 'L' 0 (testgen_model, 'W' 3), in blocks."""

    def __init__(self):
        self.s = tm.LFSR_SEED

    def __call__(self, n: int) -> np.ndarray:
        """The next n samples: [channel, sample]."""
        out = np.zeros((2, n), dtype=np.int64)
        self.s = int(_white(self.s, n, out))
        return out
