"""Bit-exact model of the FIR ahead of the IIR EQ and of the whole chain with its commands.

Spec: docs/eq-fir-design.md. Where that page and this model differ, the model wins. EqFir is
rtl/eq/eq_fir.vhd (step F8, tested by tb_eq_fir); the rest follows in step F9, and until then
the hardware on the board is model/eq_iir.py's EqIir and EqCtl alone. Quantization, the upload's words and the responses
are in model/fir_coef.py.

    EqFir      the FIR engine: one sample history, two coefficient banks F0 and F1, always
               computed, and the delay taps
    ChainIir   eq_iir.EqIir with an input node per bank, the dry node, three taps, the dry
               gain word and the "committed" flags
    ChainCtl   the commands H J Z (FIR) and A D X Y
    Chain      all of it, one output sample per `sample()`

Numbers (integers): a tap m is 18-bit, h = m * 2^-17. y[n] = sum m[k] x[n - k], exact; its low
45 bits are kept (all of it, if sum |m| < 2^21). Node 0 = y * 2^3 = sample * 2^20.

Time: two steps per output sample, as in the hardware. t_in() is T_IN: a waiting change is handed
on, the FIR takes the sample and reads its taps. t_iir() is T_IIR, 1,090 clocks later: the IIR
starts, and a change begins or ends there. sample() is both, so a command given between two
sample() calls lies between T_IIR and the next T_IN. One given between t_in() and t_iir() still
sees the change that this sample ends, and the change that it begins as pending. The hardware's
two output periods of processing are not in here (LATENCY): the output returned belongs to the
input just given, so the dry tap is x[n - D].
"""

from __future__ import annotations

from typing import Sequence

import numpy as np

from model import eq_iir as iir
from model.eq_iir import (K_DRY, NODE_F, SAMPLE_W, STAGE_LOG2, UNITY_GAIN, EqCtl, EqIir, Request,
                          bank_crc, coef_addr, run_nodes)

TAP_W = 18
TAP_F = 17                  # h = m / 2^17
SUM_W = 45                  # bits of y that are kept
SUM_LIMIT = 1 << 21         # sum |m| of a channel must stay below: |y| < 2^44
NODE_SHIFT = NODE_F - TAP_F         # y * 2^3 is sample * 2^20
SEG_LOG2 = 10               # taps per segment, 2^n (G_SEG_LOG2)
SEGS = 8                    # segments per channel (G_SEGS)
N_TAPS = SEGS << SEG_LOG2   # 8192
D_RESET = 1024              # G_FIR_D
LATENCY = 2                 # output periods from a sample's tick to its output (Cmod A7)

KEEP, F0, F1, DLY = range(4)        # sources (path word; KEEP: the current one, with its delays)
CHAIN, DRY, FIR_ONLY = range(3)     # taps ('Y')


def wrap(v: int, w: int) -> int:
    v &= (1 << w) - 1
    return v - (1 << w) if v >> (w - 1) else v


def fir_exact(m: Sequence[int], x: Sequence[int]) -> np.ndarray:
    """y[n] of one channel for a whole signal that starts from an empty history, wrapped to
    SUM_W bits: EqFir's result without the engine, for long signals."""
    m, x = np.asarray(m, dtype=np.int64), np.asarray(x, dtype=np.int64)
    if len(m) * (1 << (TAP_F + SAMPLE_W - 1)) >= 1 << 62:
        raise ValueError("too many taps for 64-bit sums")
    y = np.convolve(x, m)[:len(x)]
    s = 64 - SUM_W
    return (y << s) >> s


def chain_mono(m: Sequence[int], stages: Sequence[Sequence[int]], x: Sequence[int],
               gain: int = UNITY_GAIN) -> np.ndarray:
    """One channel through a FIR, a cascade and the gain, with no change running: what
    Chain gives at its chain tap when it starts from silence."""
    return run_nodes(stages, (int(v) << NODE_SHIFT for v in fir_exact(m, x)), gain)


class EqFir:
    """The FIR engine. coef[bank][ch] holds the taps; `busy_bank` is the bank with an open
    upload. `touched`: the banks that were open at some time since the last sample was taken; the
    MAC run may have met them half-written, so that sample's results are undefined."""

    def __init__(self, n_taps: int = N_TAPS):
        self.n = n_taps
        self.coef = [[np.zeros(n_taps, dtype=np.int64) for _ in range(2)] for _ in range(2)]
        self.room = max(4096, n_taps)
        self.busy_bank: int | None = None
        self.touched: set[int] = set()
        self.reset()

    def reset(self) -> None:
        """rst: the history is cleared, and the next sample is not stored; its results are 0.
        The coefficient RAM keeps its contents."""
        self.buf = np.zeros((2, self.room + self.n), dtype=np.int64)
        self.pos = self.room            # the newest sample is at buf[ch, pos]
        self.first = True

    def write(self, bank: int, tap: int, m: int) -> None:
        """Tap `tap` of the bank in upload order: channel A's, then channel B's."""
        if not (0 <= tap < 2 * self.n and -(1 << (TAP_W - 1)) <= m < (1 << (TAP_W - 1))):
            raise ValueError((bank, tap, m))
        self.coef[bank][tap // self.n][tap % self.n] = m

    def sample(self, xa: int, xb: int, d) -> tuple[list, list]:
        """Take a sample. d[b][ch] = the delays of IIR bank b. Returns (y, dly): y[k][ch] of FIR
        bank k (not meaningful if k is in `touched` when it is used), dly[b][ch]."""
        self.touched = set() if self.busy_bank is None else {self.busy_bank}
        if self.first:
            self.first = False
            return [[0, 0], [0, 0]], [[0, 0], [0, 0]]
        if self.pos == 0:
            self.buf[:, self.room:] = self.buf[:, :self.n].copy()
            self.pos = self.room
        self.pos -= 1
        self.buf[:, self.pos] = (xa, xb)
        win = self.buf[:, self.pos:self.pos + self.n]
        y = [[wrap(int(np.dot(self.coef[k][ch], win[ch])), SUM_W) for ch in (0, 1)]
             for k in (0, 1)]
        return y, [[int(win[ch, d[b][ch]]) for ch in (0, 1)] for b in (0, 1)]


class ChainIir(EqIir):
    """The IIR engine as step F9 changes it. Differences from EqIir: node 0 per bank; `tap`
    (CHAIN, DRY, FIR_ONLY) in place of the bypass (Request.bypass carries it); the dry tap is
    a value of its own with a gain word of its own (K_DRY); a bank that is not committed plays
    at unity gain; two saturation counters."""

    def __init__(self, stage_log2: int = STAGE_LOG2):
        super().__init__(stage_log2, bypass_rst=DRY)

    def reset(self) -> None:
        super().reset()
        self.committed = [False, False]
        self.n_node_sat = 0             # samples with a saturated node in a bank in use
        self.n_out_sat = 0              # samples with a saturated output

    @property
    def cur_tap(self) -> int:
        return int(self.cur_bypass)

    def _side(self, nodes, bank: int, ch: int, tap: int) -> tuple[int, int]:
        v = (nodes[bank][ch][self.n], self.dry[bank][ch], nodes[bank][ch][0])[tap]
        if not self.committed[bank]:
            return v, UNITY_GAIN
        k = K_DRY if tap == DRY else iir.K_GAIN
        return v, self.coef[coef_addr(bank, ch, 0, k, self.sl)]

    def sample_nodes(self, node0, dry) -> tuple[int, int]:
        """node0[b][ch], dry[b][ch]: 48-bit nodes. node0[b] = None: undefined (its FIR bank is
        being written); allowed only for the bank that no output uses."""
        for b in (0, 1):
            if node0[b] is None:
                self.valid[b] = False
        self.dry = dry
        out = self._step([v or (0, 0) for v in node0])
        used = {self.cur_bank, self.nxt_bank}
        assert all(node0[b] is not None for b in used), "a FIR bank in use was written"
        # a bank that is not committed may hold leftovers: its stages don't count
        self.n_node_sat += any(self.node_sat[b] and self.committed[b] for b in used)
        self.n_out_sat += self.out_sat
        return out

    def sample(self, xa: int, xb: int):
        raise TypeError("ChainIir takes nodes: sample_nodes()")


class ChainCtl(EqCtl):
    """The command layer on a ChainIir and an EqFir. Every command method returns the
    verdict (`word` as EqCtl's)."""

    def __init__(self, eng: ChainIir, fir: EqFir, d_reset: int = D_RESET):
        if not 0 <= d_reset < fir.n:
            raise ValueError("the reset delay must be below the number of taps")
        super().__init__(eng)
        self.f = fir
        self.d_reset = d_reset
        self.nw_fir = 2 * fir.n * TAP_W // 32
        if 2 * fir.n * TAP_W % 32:
            raise ValueError("the taps of a bank must fill whole words")
        self.reset()

    def reset(self) -> None:
        super().reset()
        self.src = [DLY, DLY]           # per IIR bank
        self.d = [[self.d_reset] * 2, [self.d_reset] * 2]
        self.req: tuple | None = None   # accepted, not handed on yet
        self.fopen: int | None = None   # the FIR bank being uploaded
        self.fcount = 0
        self.fvalid = [False, False]
        self.fcrc = [0, 0]
        self.seals = 0
        if hasattr(self, "f"):
            self.f.busy_bank = None

    # --- state ---
    @property
    def change(self) -> bool:
        """A change is pending or running (byte 84 b3)."""
        return getattr(self, "req", None) is not None or self.e.busy

    @property
    def path(self) -> tuple[int, int, int, int, int]:
        """The current path: IIR bank, source, D_A, D_B, tap."""
        b = self.e.cur_bank
        return b, self.src[b], *self.d[b], self.e.cur_tap

    def fir_in_use(self, k: int) -> bool:
        """FIR bank k (0, 1) is the source of the current path or of a change's, from the
        accepted 'X' to the change's end: waiting for T_IN (req), handed on but not started
        (the engine's pend, from T_IN to T_IIR), and running (trans)."""
        used = {self.src[self.e.cur_bank]}
        if self.e.trans:
            used.add(self.src[self.e.nxt_bank])
        if self.e.pend is not None and self.e.pend.switch:
            used.add(self.src[1 - self.e.cur_bank])
        if self.req is not None and self.req[0].switch:
            used.add(self.req[1])
        return F0 + k in used

    # --- FIR upload ---
    def _close_fir(self) -> None:
        self.fopen = self.f.busy_bank = None

    def fir_open(self, data: int) -> bool:
        """'H'."""
        self._close_fir()
        if data >> 1 or self.fir_in_use(data & 1):
            return False
        self.open = False               # an IIR upload may name this bank
        self.fopen = self.f.busy_bank = data & 1
        self.f.touched.add(data & 1)
        self.fvalid[data & 1] = False
        self.fcrc[data & 1] = 0
        self.fcount = 0
        self.fwords = [data]            # the CRC runs over the H word too
        self.sh = self.nbit = self.ntap = 0
        self.fsum = [0, 0]
        return True

    def fir_word(self, w: int) -> bool:
        """'J': one bit after the other, LSB first; every 18th completes a tap."""
        if self.fopen is None or self.fcount == self.nw_fir:
            self._close_fir()
            return False
        w &= 0xFFFFFFFF
        self.fwords.append(w)
        self.fcount += 1
        self.sh |= w << self.nbit
        self.nbit += 32
        while self.nbit >= TAP_W:
            m = wrap(self.sh, TAP_W)
            self.sh >>= TAP_W
            self.nbit -= TAP_W
            self.f.write(self.fopen, self.ntap, m)
            self.fsum[self.ntap // self.f.n] += abs(m)
            self.ntap += 1
        return True

    def fir_seal(self, crc: int) -> bool:
        """'Z'."""
        k = self.fopen
        good = (k is not None and self.fcount == self.nw_fir and crc == bank_crc(self.fwords)
                and max(self.fsum) < SUM_LIMIT)
        self._close_fir()
        if good:
            self.fvalid[k], self.fcrc[k] = True, crc & 0xFFFFFFFF
            self.seals = (self.seals + 1) & 0xFFFFFFFF
        return good

    # --- path changes ('A' and 'D' are EqCtl's start() and word()) ---
    def _image_path(self) -> tuple[int, int, int]:
        """(source, D_A, D_B) of the uploaded image."""
        lo = [self.words[2 * coef_addr(0, ch, 0, iir.K_PATH, self.e.sl)] for ch in (0, 1)]
        return (lo[0] >> 16) & 3, lo[0] & 0xFFFF, lo[1] & 0xFFFF

    def commit(self, crc: int) -> bool:
        """'X'."""
        good = (self.open and len(self.words) == self.nw and crc == bank_crc(self.words)
                and not self.change)
        self.open = False
        if not good:
            return False
        cur = self.e.cur_bank
        now = (self.src[cur], *self.d[cur])
        src, *d = self._image_path()
        if src == KEEP:
            src, *d = now
        elif max(d) >= self.f.n:
            return False
        if src in (F0, F1) and not self.fvalid[src - F0]:
            return False
        if not self.params.clear and not (self.e.committed[cur] and (src, *d) == now):
            return False
        self.req = self.params, src, d
        self.crc = crc & 0xFFFFFFFF
        self.commits = (self.commits + 1) & 0xFFFFFFFF
        return True

    def set_tap(self, data: int) -> bool:
        """'Y'."""
        tap = data & 3
        if self.change or tap == 3 or (tap != DRY and not self.e.committed[self.e.cur_bank]):
            return False
        self.req = Request(False, bypass=tap, fade=(data >> 4) & 15), None, None
        return True

    def set_bypass(self, data: int) -> bool:
        raise TypeError("ChainCtl has taps: set_tap()")

    def hand_over(self) -> None:
        """T_IN: a waiting request reaches the path registers and the engine together."""
        if self.req is None:
            return
        rq, src, d = self.req
        self.req = None
        if rq.switch:
            b = 1 - self.e.cur_bank
            self.src[b], self.d[b] = src, list(d)
            self.e.committed[b] = True
        assert self.e.request(rq), "the engine was busy"


class Chain:
    """FIR, IIR and commands together."""

    def __init__(self, stage_log2: int = STAGE_LOG2, n_taps: int = N_TAPS,
                 d_reset: int = D_RESET):
        self.fir = EqFir(n_taps)
        self.iir = ChainIir(stage_log2)
        self.ctl = ChainCtl(self.iir, self.fir, d_reset)

    def reset(self) -> None:
        self.fir.reset()
        self.iir.reset()
        self.ctl.reset()

    def command(self, letter: str, data: int = 0) -> bool:
        c = self.ctl
        if letter == "D":
            return c.word(data)[0]
        return {"H": c.fir_open, "J": c.fir_word, "Z": c.fir_seal, "A": c.start, "X": c.commit,
                "Y": c.set_tap}[letter](data)

    def t_in(self, xa: int, xb: int) -> None:
        for v in (xa, xb):
            if not -(1 << (SAMPLE_W - 1)) <= v < (1 << (SAMPLE_W - 1)):
                raise ValueError(f"input {v} is not a {SAMPLE_W}-bit sample")
        self.ctl.hand_over()
        self.y, self.dly = self.fir.sample(xa, xb, self.ctl.d)

    def t_iir(self) -> tuple[int, int]:
        dry = [[v << NODE_F for v in self.dly[b]] for b in (0, 1)]
        node0 = []
        for b in (0, 1):
            k = self.ctl.src[b] - F0
            node0.append(dry[b] if k == DLY - F0 else None if k in self.fir.touched else
                         [v << NODE_SHIFT for v in self.y[k]])
        return self.iir.sample_nodes(node0, dry)

    def sample(self, xa: int, xb: int) -> tuple[int, int]:
        self.t_in(xa, xb)
        return self.t_iir()

    def run(self, xa: Sequence[int], xb: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
        out = [self.sample(int(a), int(b)) for a, b in zip(xa, xb)]
        y = np.array(out, dtype=np.int64).reshape(-1, 2)
        return y[:, 0], y[:, 1]
