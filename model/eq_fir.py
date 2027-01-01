"""Bit-exact model of the FIR ahead of the IIR EQ and of the whole chain with its commands.

Spec: docs/eq-fir-design.md. Where that page and this model differ, the model wins. EqFir is
rtl/eq/eq_fir.vhd, ChainIir eq_iir.vhd, ChainCtl eq_ctl.vhd and Chain eq_block.vhd (tested by
tb_eq_fir, tb_eq_iir and tb_eq_block). Quantization, the upload's words and the responses
are in model/fir_coef.py.

    EqFir      the FIR engine: one sample history, two coefficient banks F0 and F1, always
               computed, and the delay taps
    ChainIir   eq_iir.EqIir with an input node per bank, the dry node, three taps, the dry
               gain word and the "committed" flags
    ChainCtl   the commands H J Z (FIR) and A D X Y V: two slots (the IIR banks with their paths),
               loaded and switched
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

from dataclasses import replace
from pathlib import Path
from typing import Sequence

import numpy as np

from model import eq_iir as iir
from model.eq_iir import (K_DRY, NODE_F, SAMPLE_W, STAGE_LOG2, UNITY_GAIN, WARM_UNIT, EqCtl, EqIir,
                          Request, bank_crc, coef_addr, run_nodes)

TAP_W = 18
TAP_F = 17                  # h = m / 2^17
SUM_W = 45                  # bits of y that are kept
SUM_LIMIT = 1 << 21         # sum |m| of a channel must stay below: |y| < 2^44
NODE_SHIFT = NODE_F - TAP_F         # y * 2^3 is sample * 2^20
SEG_LOG2 = 10               # taps per segment, 2^n (G_SEG_LOG2)
SEGS = 8                    # segments per channel (G_SEGS)
N_TAPS = SEGS << SEG_LOG2   # 8192
D_RESET = 0                 # G_FIR_D: the bypass without the filters' delay
D_FILTER = 1024             # where a filter's main peak sits by default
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
    """The IIR engine (rtl/eq/eq_iir.vhd). Differences from EqIir: node 0 per bank; `tap`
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
    verdict (`word` as EqCtl's).

    A slot is an IIR bank with its source and delays. It is loaded if the bank is committed: from
    the hand-over of its 'X' until an 'A', or an 'H' for the FIR bank that it uses, empties it
    (the active slot can't be emptied). `settle`: samples that the spare slot still needs after
    a load without a switch; what is left of them is the warm-up of a 'V'."""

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
        self.settle = 0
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

    def _empty(self) -> None:
        """The spare slot holds nothing whole any more."""
        b = 1 - self.e.cur_bank
        self.e.committed[b] = False
        self.crcs[b] = 0
        self.settle = 0

    # --- FIR upload ---
    def _close_fir(self) -> None:
        self.fopen = self.f.busy_bank = None

    def fir_open(self, data: int) -> bool:
        """'H'."""
        self._close_fir()
        if data >> 1 or self.fir_in_use(data & 1):
            return False
        self.open = False               # an IIR upload may name this bank
        # (a commit that waits for T_IN gives the spare slot another path: nothing to empty)
        if self.src[1 - self.e.cur_bank] == F0 + (data & 1) and not (self.req and self.req[0].switch):
            self._empty()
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

    # --- path changes ('D' is EqCtl's word()) ---
    def start(self, data: int) -> bool:
        """'A'."""
        good = super().start(data)
        if good:
            self._empty()
        return good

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
        self.crcs[1 - cur] = crc & 0xFFFFFFFF
        self.commits = (self.commits + 1) & 0xFFFFFFFF
        return True

    def set_tap(self, data: int) -> bool:
        """'Y'."""
        tap = data & 3
        if self.change or tap == 3 or (tap != DRY and not self.e.committed[self.e.cur_bank]):
            return False
        self.req = Request(False, bypass=tap, fade=(data >> 4) & 15), None, None
        return True

    def switch(self, data: int) -> bool:
        """'V': to slot data & 1, loaded already."""
        b = 1 - self.e.cur_bank
        if self.change or data & 1 != b or not self.e.committed[b]:
            return False
        self.req = Request(True, keep=True, fade=(data >> 4) & 15), self.src[b], self.d[b]
        return True

    def set_bypass(self, data: int) -> bool:
        raise TypeError("ChainCtl has taps: set_tap()")

    def hand_over(self) -> None:
        """T_IN: a waiting request reaches the path registers and the engine together."""
        left, self.settle = self.settle, max(0, self.settle - 1)
        if self.req is None:
            return
        rq, src, d = self.req
        self.req = None
        if rq.switch:
            if rq.keep:                 # left - 1 samples, in units of 16
                rq = replace(rq, warm=(left + WARM_UNIT - 2) // WARM_UNIT)
            self.settle = rq.warm * WARM_UNIT if rq.stay else 0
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
                "Y": c.set_tap, "V": c.switch}[letter](data)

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


# --- vector files for tb_eq_iir ----------------------------------------------------------

class Replay:
    """Applies tb_eq_iir operations to a ChainIir one by one and collects the vector file's lines
    (write_vectors); scenario generators use it to follow the state.

    ops: ("w", addr, word)       coefficient write between samples
         ("wb", addr, word)      coefficient write during the next sample's computation
         ("c", bank, 0 | 1)      the bank's "committed" flag, between samples
         ("q", Request[, when])  change request: when = "gap" (default) in the idle gap
                                 before the next sample, "during" while the sample on the
                                 op before is computed (taken as "gap" unless right after
                                 a sample), "late" on the next sample's in_valid clock
                                 (taken one sample later; it belongs to that sample, so
                                 it counts after a reset in between); `ok` = whether the
                                 engine takes it (not busy)
         ("s", a, b)             one sample, the same 24-bit input for both banks and the dry
                                 tap; the expected output is computed here
         ("n", node0, dry)       one sample: node0[bank][ch] 48-bit nodes, dry[bank][ch]
                                 24-bit samples
         ("r",)                  reset (it clears the "committed" flags, too)
    File lines (decimal; a 48-bit word as hi = bits 47..32 signed and lo = bits 31..0 as a
    signed 32-bit integer): 0 addr hi lo | 1 addr hi lo | 2 (hi lo) x 4 dry x 4 ya yb bank tap
    change sat_node sat_out | 3 | 4 switch tap clear keep stay warm fade late ok | 5 switch tap
    clear keep stay warm fade ok | 6 bank committed."""

    def __init__(self, stage_log2: int = STAGE_LOG2):
        self.e = ChainIir(stage_log2)
        self.n = 0
        self.lines: list[str] = []
        self.prev: str | None = None
        self.late: Request | None = None        # a late request waits for its sample

    @property
    def busy(self) -> bool:
        """A change is pending or running, or a late request waits."""
        return self.e.busy or self.late is not None

    @staticmethod
    def _fields(q: Request) -> str:
        return " ".join(str(int(v)) for v in (q.switch, q.bypass, q.clear, q.keep, q.stay, q.warm, q.fade))

    def __call__(self, op: tuple) -> None:
        e = self.e
        w48 = lambda w: f"{wrap(w, 48) >> 32} {wrap(w, 32)}"        # noqa: E731
        if op[0] in ("w", "wb"):
            e.write(op[1], op[2])
            self.lines.append(f"{0 if op[0] == 'w' else 1} {op[1]} {w48(op[2])}")
        elif op[0] == "c":
            e.committed[op[1]] = bool(op[2])
            self.lines.append(f"6 {op[1]} {op[2]}")
        elif op[0] == "q":
            req, when = op[1], (op[2] if len(op) > 2 else "gap")
            if when == "during" and self.prev not in ("s", "n"):
                when = "gap"
            if when == "late":
                self.late = req
            else:
                ok = e.request(req)
                fl = self._fields(req)
                self.lines.append(f"5 {fl} {int(ok)}" if when == "during" else f"4 {fl} 0 {int(ok)}")
        elif op[0] in ("s", "n"):
            if self.late is not None:
                lt = self.late
                ok = e.request(lt, True)
                self.lines.append(f"4 {self._fields(lt)} 1 {int(ok)}")
                self.late = None
            if op[0] == "s":
                dry = [[op[1], op[2]]] * 2
                node0 = [[v << NODE_F for v in d] for d in dry]
            else:
                node0, dry = op[1], op[2]
            sat = e.n_node_sat, e.n_out_sat
            ya, yb = e.sample_nodes(node0, [[v << NODE_F for v in d] for d in dry])
            self.lines.append(" ".join(["2", *(w48(v) for d in node0 for v in d),
                                        *(str(v) for d in dry for v in d),
                                        f"{ya} {yb} {e.cur_bank} {e.cur_tap} {int(e.busy)} "
                                        f"{e.n_node_sat - sat[0]} {e.n_out_sat - sat[1]}"]))
            self.n += 1
        elif op[0] == "r":
            e.reset()
            self.lines.append("3")
        else:
            raise ValueError(op)
        self.prev = op[0]


def write_vectors(path: str | Path, ops: Sequence[tuple],
                  stage_log2: int = STAGE_LOG2) -> Replay:
    """Run `ops` (see Replay) through the model and write tb_eq_iir's vector file."""
    r = Replay(stage_log2)
    for op in ops:
        r(op)
    Path(path).write_text("".join(s + "\n" for s in r.lines), newline="\n")
    return r
