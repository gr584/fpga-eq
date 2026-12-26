"""The Cmod A7's IIR EQ: coefficient quantization, the upload format and the bit-exact
model of rtl/eq/eq_iir.vhd (engine) and rtl/eq/eq_ctl.vhd (command layer).

Spec: docs/eq-iir-design.md. Where that page and this model differ, the model wins.
Filter design (the RBJ "Audio EQ Cookbook") is in model/biquad.py; its names are
re-exported here.

Number formats (integers; "sample units" = 24-bit LSBs, full scale +/-2^23):

    coefficient  48-bit, Q4.44: value = word / 2^44, range [-8, 8)
    stage words  [b0, b1, b2, -a1, -a2] (a0 = 1; the a's are stored negated so the
                 engine only adds)
    gain word    a coefficient (unity = 2^44), applied to the last node
    node value   48-bit: sample * 2^20, range [-16, 16) of full scale (+24 dB headroom
                 inside the cascade, 20 bits below the sample LSB)
    stage        acc = e + sum of the five products c * v, exact (98-bit accumulator);
                 y = acc >> 44 (floor) saturated to 48 bits; remainder e = acc mod 2^44
    output       acc = 2^63 + v_cur * w_cur + v_next * w_next; out = acc >> 64 (round
                 half up) saturated to 24 bits
    weights      w_cur = (gain_cur * (2^16 - g)) >> 16, w_next = (gain_next * g) >> 16:
                 the crossfade position g in [0, 2^16] (0 outside a change)

Direct Form I: node 0 is the input (sample << 20), node k the output of stage k; stage
k reads node k at n-1, n-2 and node k-1 at n, n-1, n-2. Error feedback: each node also
keeps the whole remainder e of the sum that made it, and stage k starts its sum at
the e of node k at n-1, so y[n] = (S[n] + e[n-1] - e[n]) / 2^44: the rounding error is
shaped by (1 - z^-1), a zero at DC against the noise gain of poles near z = 1.

Both coefficient banks always run, each with its own filter history (node 0, the
input, is shared). The output comes from the active bank ("cur") or, during a change,
from a crossfade between cur and the next side; a side is a bank and a tap (the last
node, or node 0 for bypass), times that bank's gain word. A change:

  * bank switch (a commit): the other bank becomes the next side, with the current
    tap. Its filters restart in the first sample of the change, either cleared (the
    history counts as zero) or from the active bank's history (handoff: in that sample
    the terms of age 1 and 2 and the remainder come from the active bank, in the next
    sample the terms of age 2). Then `warm` samples with the output still all cur
    (the restarted filters settle), then the crossfade.
  * bypass change: the next side is the same bank with the other tap; no restart.
  * crossfade: g rises by 2^16 / 2^fade per sample, linearly in amplitude, so the
    output reaches the next side in 2^fade samples (fade 0: at once). In the sample
    after g reached 2^16 the next side becomes cur and the change is over.

A request is taken at the next sample that starts with no change running, and
requests while one is pending or running are ignored (`busy`); the command layer
rejects commands that would need one. A change never starts in the sample in which
the previous one ends, so a handoff always reads a bank whose whole history belongs
to it. A bank receives coefficient writes only while it is neither cur nor part of a
change; its history is then garbage, which no output ever uses (a change into it
restarts it first). After configuration and after a reset, the first sample clears
both banks.
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

from model.biquad import (  # noqa: F401  (re-exported: the design functions)
    DESIGNERS, FS, Biquad, all_pass, design, high_pass, high_shelf, low_pass, low_shelf,
    notch, peak)

SAMPLE_W = 24
COEF_W = 48
COEF_F = 44                 # coefficient fraction bits (Q4.44)
NODE_W = 48
NODE_F = 20                 # node fraction bits below the sample LSB
ACC_W = 98                  # |acc| < 5 * 2^94 + 2^44 < 2^97
OUT_SHIFT = COEF_F + NODE_F         # 64
ROUND_OUT = 1 << (OUT_SHIFT - 1)
FADE_F = 16                 # crossfade position g in [0, 2^16]
FULL = 1 << FADE_F
WARM_UNIT = 16              # the warm-up code counts 16 samples
FADE_MAX = 15               # fade code 0..15: 2^code samples

ONE = 1 << COEF_F                   # coefficient 1.0
UNITY_GAIN = ONE
IDENTITY = (ONE, 0, 0, 0, 0)        # a stage that passes its input unchanged

K_GAIN = 5                  # word 5 of stage 0 = the channel's output gain
# Words 6 and 7 of stage 0 are for the chain with the FIR (docs/eq-fir-design.md, model/
# eq_fir.py): today's hardware stores and ignores them.
K_PATH = 6                  # bits 15..0 the channel's delay; channel A bits 17..16 the source
K_DRY = 7                   # the gain of the dry tap
STAGE_LOG2 = 5              # default: 32 stages per channel (generic G_STAGE_LOG2)

EQ_KIND = 1                 # status byte 75 b3 (always 1; 0 was the retired MAX1000's EQ)


def _sat(x: int, w: int) -> int:
    hi = (1 << (w - 1)) - 1
    lo = -(1 << (w - 1))
    return hi if x > hi else lo if x < lo else x


def _wrap(x: int, w: int) -> int:
    x &= (1 << w) - 1
    return x - (1 << w) if x >> (w - 1) else x


# --- quantization ------------------------------------------------------------------

def q_coef(x: float) -> int:
    """A coefficient as a Q4.44 word (round to nearest); ValueError outside [-8, 8)."""
    w = int(round(x * ONE))
    if not -(1 << (COEF_W - 1)) <= w < (1 << (COEF_W - 1)):
        raise ValueError(f"coefficient {x} outside the Q4.44 range [-8, 8)")
    return w


def stage_words(bq: Biquad) -> tuple[int, int, int, int, int]:
    """The five words of one stage: [b0, b1, b2, -a1, -a2]."""
    return (q_coef(bq.b0), q_coef(bq.b1), q_coef(bq.b2), q_coef(-bq.a1), q_coef(-bq.a2))


def words_biquad(w: Sequence[int]) -> Biquad:
    """The filter the hardware actually runs for stage words w (exact as floats)."""
    return Biquad(w[0] / ONE, w[1] / ONE, w[2] / ONE, -w[3] / ONE, -w[4] / ONE)


def gain_word(g: float) -> int:
    """Output gain g (linear) as a word (Q4.44, |g| < 8)."""
    return q_coef(g)


def gain_word_db(db: float) -> int:
    return gain_word(10.0 ** (db / 20.0))


# --- coefficient RAM layout and the upload ---------------------------------------------

def coef_addr(bank: int, ch: int, stage: int, k: int, stage_log2: int = STAGE_LOG2) -> int:
    """Word address in the coefficient RAM: bank & ch & stage & k (k = 0..4, 5 = gain)."""
    if not (0 <= bank <= 1 and 0 <= ch <= 1 and 0 <= stage < (1 << stage_log2) and 0 <= k < 8):
        raise ValueError("coefficient address field out of range")
    return (((bank << 1 | ch) << stage_log2 | stage) << 3) | k


@dataclass
class ChannelEq:
    """One channel's settings: up to 2^stage_log2 stages (missing ones = identity), the
    output gain word, and the gain word of the dry tap (default: the same)."""
    stages: list[tuple[int, int, int, int, int]] = field(default_factory=list)
    gain: int = UNITY_GAIN
    dry: int | None = None


def path_words(source: int = 0, d_a: int = 0, d_b: int = 0) -> tuple[int, int]:
    """The K_PATH words of channels A and B: source 0 keeps the current source and delays
    (eq_fir.KEEP), 1 F0, 2 F1, 3 the delayed input."""
    if not (0 <= source <= 3 and 0 <= d_a < 1 << 16 and 0 <= d_b < 1 << 16):
        raise ValueError("source 0..3, delays 0..65535")
    return source << 16 | d_a, d_b


def bank_writes(bank: int, a: ChannelEq, b: ChannelEq, stage_log2: int = STAGE_LOG2,
                path: tuple[int, int, int] = (0, 0, 0)) -> list[tuple[int, int]]:
    """(address, word) writes that load a whole bank: every stage of both channels
    (identity where none is given), and the gain, path (source, D_A, D_B) and dry gain
    words."""
    n = 1 << stage_log2
    pw = path_words(*path)
    out = []
    for ch, eq in enumerate((a, b)):
        if len(eq.stages) > n:
            raise ValueError(f"{len(eq.stages)} stages, at most {n}")
        st = list(eq.stages) + [IDENTITY] * (n - len(eq.stages))
        for s, w in enumerate(st):
            for k in range(5):
                out.append((coef_addr(bank, ch, s, k, stage_log2), w[k]))
        out.append((coef_addr(bank, ch, 0, K_GAIN, stage_log2), eq.gain))
        out.append((coef_addr(bank, ch, 0, K_PATH, stage_log2), pw[ch]))
        out.append((coef_addr(bank, ch, 0, K_DRY, stage_log2),
                    eq.gain if eq.dry is None else eq.dry))
    for _, w in out:
        if not -(1 << (COEF_W - 1)) <= w < (1 << (COEF_W - 1)):
            raise ValueError(f"word {w} is not a 48-bit coefficient")
    return out


def bank_words(stage_log2: int = STAGE_LOG2) -> int:
    """Upload words per bank: 2 per coefficient RAM word (ch & stage & k, k = 0..7)."""
    return 1 << (stage_log2 + 5)


def bank_image(a: ChannelEq, b: ChannelEq, stage_log2: int = STAGE_LOG2,
               path: tuple[int, int, int] = (0, 0, 0)) -> list[int]:
    """A whole bank as the command layer (rtl/eq/eq_ctl.vhd) uploads it: for each RAM
    word in address order (ch & stage & k) its value as a 64-bit two's complement
    number in two 32-bit words, low word first (the FPGA keeps bits 47..0: the high
    word's bits 31..16 are the sign extension, ignored); unused words (k = 5..7 of the
    stages from 1 on) 0. Each word as an unsigned 32-bit value."""
    vals = [0] * (1 << (stage_log2 + 4))
    for addr, w in bank_writes(0, a, b, stage_log2, path):
        vals[addr] = w
    img = []
    for v in vals:
        u = v & 0xFFFFFFFFFFFFFFFF
        img += [u & 0xFFFFFFFF, u >> 32]
    return img


def image_value(lo: int, hi: int) -> int:
    """The 48-bit RAM word that the upload words lo, hi write."""
    return _wrap(((hi & 0xFFFF) << 32) | (lo & 0xFFFFFFFF), COEF_W)


def bank_crc(words: Sequence[int]) -> int:
    """The commit checksum of an upload: zlib's CRC-32 over the words as little-endian
    bytes, in order."""
    return zlib.crc32(b"".join((w & 0xFFFFFFFF).to_bytes(4, "little") for w in words))


def start_data(clear: bool = False, fade: int = 0, warm: int = 0) -> int:
    """The 'A' (start) command's data word: bit 0 = restart the new bank cleared (else
    from the active bank's history), bits 7..4 = fade code (2^fade samples), bits
    31..16 = warm-up in units of 16 samples."""
    if not (0 <= fade <= FADE_MAX and 0 <= warm < (1 << 16)):
        raise ValueError("fade code 0..15, warm-up code 0..65535")
    return int(bool(clear)) | fade << 4 | warm << 16


def bypass_data(on: bool, fade: int = 0) -> int:
    """The 'Y' (bypass) command's data word: bit 0 = bypass, bits 7..4 = fade code."""
    if not 0 <= fade <= FADE_MAX:
        raise ValueError("fade code 0..15")
    return int(bool(on)) | fade << 4


def settle_samples(stages: Sequence[Sequence[int]], db: float = 60.0) -> int:
    """Samples until the slowest pole of the stages (quantized words) has decayed by `db`:
    how long a restarted bank needs before its start transient is that far below the
    signal it started on. A pole pair at radius r = sqrt(a2) decays by 20 log10(r) dB
    per sample (a peak at f0: r ~ 1 - sin(w0) / (2 Q A), A = 10^(gain / 40))."""
    worst = 0.0
    for w in stages:
        bq = words_biquad(w)
        roots = np.roots([1.0, bq.a1, bq.a2])
        r = float(np.max(np.abs(roots))) if len(roots) else 0.0
        if r >= 1.0:
            raise ValueError(f"unstable stage {w}: pole radius {r}")
        if r > 0.0:
            worst = max(worst, db / (-20.0 * math.log10(r)))
    return int(math.ceil(worst))


def warm_code(stages_a: Sequence[Sequence[int]], stages_b: Sequence[Sequence[int]] = (),
              db: float = 60.0) -> int:
    """The 'A' warm-up code (x 16 samples) for a commit with clear: long enough for both
    channels' new filters to settle by `db` (settle_samples), at most 65535. A commit's
    deviation from the ideal crossfade is then about db + 10 dB below the signal: 90 dB keeps it
    below -100 dBFS even for a full-scale tone at the slowest pole."""
    n = max(settle_samples(stages_a, db), settle_samples(stages_b, db))
    return min((n + WARM_UNIT - 1) // WARM_UNIT, 0xFFFF)


def coef_ram_init(stage_log2: int = STAGE_LOG2) -> list[int]:
    """The coefficient RAM's contents after configuration (the RTL's init function):
    identity stages and unity gains in both banks, every other word 0. (The dry gain word,
    which today's engine never reads, is in the RTL's init from step F9 on.)"""
    mem = [0] * (1 << (stage_log2 + 5))
    for bank in (0, 1):
        for addr, w in bank_writes(bank, ChannelEq(), ChannelEq(), stage_log2):
            mem[addr] = w
    return mem


# --- bit-exact engine model ------------------------------------------------------------

@dataclass(frozen=True)
class Request:
    """A change request (the engine's sw_* inputs)."""
    switch: bool                # True: to the other bank (a commit); False: same bank
    bypass: bool = False        # the next tap, for switch = False
    clear: bool = False         # switch: restart cleared (else handoff)
    warm: int = 0               # warm-up code (x 16 samples)
    fade: int = 0               # fade code (2^fade samples)


class _BankState:
    """One bank's view of the filter history: per channel, nodes 0..N at n-1 and n-2,
    and the remainders of nodes 1..N at n-1."""

    def __init__(self, n: int):
        self.p1 = [[0] * (n + 1) for _ in range(2)]
        self.p2 = [[0] * (n + 1) for _ in range(2)]
        self.e1 = [[0] * (n + 1) for _ in range(2)]

    def zero(self) -> None:
        for lst in (self.p1, self.p2, self.e1):
            for row in lst:
                row[:] = [0] * len(row)

    def copy_from(self, o: "_BankState") -> None:
        for d, s in ((self.p1, o.p1), (self.p2, o.p2), (self.e1, o.e1)):
            for ch in (0, 1):
                d[ch][:] = s[ch]


class EqIir:
    """The engine of rtl/eq/eq_iir.vhd, one output sample per `sample()` call.

    State: the coefficient RAM (`write`), both banks' filter histories, the active side
    (cur_bank, cur_bypass), a pending request and the change in progress. `reset()` is
    the hardware's rst: the control restarts (bank 0, bypass = bypass_rst, no change),
    the next sample clears both banks; the coefficient RAM keeps its contents."""

    def __init__(self, stage_log2: int = STAGE_LOG2, bypass_rst: bool = True):
        self.sl = stage_log2
        self.n = 1 << stage_log2
        self.bypass_rst = bypass_rst
        self.coef = coef_ram_init(stage_log2)
        self.bank = [_BankState(self.n), _BankState(self.n)]
        self.sat = {NODE_W: 0, SAMPLE_W: 0}    # saturated results so far (coverage)
        self.n_changes = 0
        self.reset()

    def reset(self) -> None:
        self.cur_bank = 0
        self.cur_bypass = self.bypass_rst
        self.nxt_bank = 0
        self.nxt_bypass = self.bypass_rst
        self.pend: Request | None = None
        self.late: Request | None = None     # requested on an in_valid clock (next one)
        self.trans = False
        self.warm = 0
        self.step = FULL
        self.g = 0
        self.clr_pd = True
        self.valid = [True, True]           # history usable (no writes since a restart)

    @property
    def busy(self) -> bool:
        """The engine's sw_busy: a request is pending or a change is running."""
        return self.pend is not None or self.late is not None or self.trans

    def _in_use(self, bank: int) -> bool:
        if bank == self.cur_bank:
            return True
        if self.trans and bank == self.nxt_bank:
            return True
        req = self.pend or self.late
        return req is not None and req.switch and bank != self.cur_bank

    def write(self, addr: int, word: int) -> None:
        """A coefficient write (cw_*). Only to a bank that no output uses and no pending
        change goes to; that bank's history becomes garbage until its next restart."""
        bank = addr >> (self.sl + 4)
        if self._in_use(bank):
            raise AssertionError(f"coefficient write to bank {bank}, which is in use")
        self.coef[addr] = _wrap(word, COEF_W)
        self.valid[bank] = False

    def request(self, req: Request, late: bool = False) -> bool:
        """sw_req. late: on the clock of the next sample's in_valid (it then counts from
        the sample after). Ignored (False) while busy."""
        if self.busy:
            return False
        if not (0 <= req.fade <= FADE_MAX and 0 <= req.warm < (1 << 16)):
            raise ValueError(req)
        if late:
            self.late = req
        else:
            self.pend = req
        return True

    def _gain(self, bank: int, ch: int) -> int:
        return self.coef[coef_addr(bank, ch, 0, K_GAIN, self.sl)]

    def sample(self, xa: int, xb: int) -> tuple[int, int]:
        for v in (xa, xb):
            if not -(1 << (SAMPLE_W - 1)) <= v < (1 << (SAMPLE_W - 1)):
                raise ValueError(f"input {v} is not a {SAMPLE_W}-bit sample")
        x = (xa << NODE_F, xb << NODE_F)
        return self._step((x, x))

    def _side(self, nodes, bank: int, ch: int, tap: int) -> tuple[int, int]:
        """(value, gain word) of a side: its bank and tap (0 the last node, 1 the input)."""
        return nodes[bank][ch][0 if tap else self.n], self._gain(bank, ch)

    def _step(self, x) -> tuple[int, int]:
        """One sample with x[bank][ch] as node 0 of the banks (the same for both here)."""
        # --- control, at in_valid ---
        was_trans = self.trans
        if self.trans and self.g == FULL:                    # the change is over
            self.cur_bank, self.cur_bypass = self.nxt_bank, self.nxt_bypass
            self.trans = False
            self.g = 0
        start = None
        if not was_trans and self.pend is not None:
            start, self.pend = self.pend, None
        self.pend, self.late = self.pend or self.late, None
        if start is not None:
            self.trans = True
            self.n_changes += 1
            if start.switch:
                self.nxt_bank, self.nxt_bypass = 1 - self.cur_bank, self.cur_bypass
            else:
                self.nxt_bank, self.nxt_bypass = self.cur_bank, start.bypass
            self.warm = start.warm * WARM_UNIT
            self.step = FULL >> start.fade
            self.g = 0
        if not self.trans:
            self.nxt_bank, self.nxt_bypass = self.cur_bank, self.cur_bypass
        elif self.warm > 0:
            self.warm -= 1
        else:
            self.g += self.step
        # restarts: clear after reset, then the new bank of a commit
        if self.clr_pd:
            for b in (0, 1):
                self.bank[b].zero()
                self.valid[b] = True
            self.clr_pd = False
        if start is not None and start.switch:
            nb = self.nxt_bank
            if start.clear:
                self.bank[nb].zero()
            else:
                assert self.valid[self.cur_bank], "handoff from a bank without a history"
                self.bank[nb].copy_from(self.bank[self.cur_bank])
            self.valid[nb] = True
        assert self.valid[self.cur_bank] and self.valid[self.nxt_bank], "output from garbage"

        # --- stages, both banks ---
        cur_nodes = [[None, None], [None, None]]        # [bank][ch] -> nodes 0..N at n
        self.node_sat = [False, False]                  # per bank: a node saturated
        for b in (0, 1):
            st = self.bank[b]
            base = coef_addr(b, 0, 0, 0, self.sl)
            for ch in (0, 1):
                cf = self.coef
                p1, p2, e1 = st.p1[ch], st.p2[ch], st.e1[ch]
                v = [x[b][ch]] + [0] * self.n
                e = [0] * (self.n + 1)
                ca = base + (ch << (self.sl + 3))
                for s in range(self.n):
                    c = ca + (s << 3)
                    acc = (e1[s + 1] + cf[c + 3] * p1[s + 1] + cf[c + 4] * p2[s + 1]
                           + cf[c + 1] * p1[s] + cf[c + 2] * p2[s] + cf[c] * v[s])
                    assert -(1 << (ACC_W - 1)) <= acc < (1 << (ACC_W - 1)), "accumulator overflow"
                    r = acc >> COEF_F
                    y = _sat(r, NODE_W)
                    if y != r:
                        self.sat[NODE_W] += 1
                        self.node_sat[b] = True
                    v[s + 1] = y
                    e[s + 1] = acc & ((1 << COEF_F) - 1)
                cur_nodes[b][ch] = v
                st.p2[ch] = p1
                st.p1[ch] = v
                st.e1[ch] = e

        # --- output: crossfade of cur and next ---
        gn = self.g if self.trans else 0
        self.out_sat = False
        out = []
        for ch in (0, 1):
            vc, gc = self._side(cur_nodes, self.cur_bank, ch, self.cur_bypass)
            vn, gx = self._side(cur_nodes, self.nxt_bank, ch, self.nxt_bypass)
            wc = (gc * (FULL - gn)) >> FADE_F
            wn = (gx * gn) >> FADE_F
            acc = ROUND_OUT + vc * wc + vn * wn
            assert -(1 << (ACC_W - 1)) <= acc < (1 << (ACC_W - 1)), "accumulator overflow"
            r = acc >> OUT_SHIFT
            y = _sat(r, SAMPLE_W)
            if y != r:
                self.sat[SAMPLE_W] += 1
                self.out_sat = True
            out.append(y)
        return out[0], out[1]

    def run(self, xa: Iterable[int], xb: Iterable[int]) -> tuple[np.ndarray, np.ndarray]:
        ya, yb = [], []
        for a, b in zip(xa, xb):
            u, v = self.sample(int(a), int(b))
            ya.append(u)
            yb.append(v)
        return np.array(ya, dtype=np.int64), np.array(yb, dtype=np.int64)


def load(e: EqIir, bank: int, a: ChannelEq, b: ChannelEq) -> None:
    for addr, w in bank_writes(bank, a, b, e.sl):
        e.write(addr, w)


def run_mono(stages: Sequence[Sequence[int]], x: Iterable[int], gain: int = UNITY_GAIN) -> np.ndarray:
    """One channel through a cascade of `stages` and the gain, as the engine computes
    it with no change running and no bypass (the same arithmetic as EqIir, one bank
    and one channel only, for long quality runs)."""
    return run_nodes(stages, (int(v) << NODE_F for v in x), gain)


def run_nodes(stages: Sequence[Sequence[int]], x0: Iterable[int],
              gain: int = UNITY_GAIN) -> np.ndarray:
    """run_mono() with node 0 given (48-bit values, sample * 2^20)."""
    n = len(stages)
    p1 = [0] * (n + 1)
    p2 = [0] * (n + 1)
    e1 = [0] * (n + 1)
    mask = (1 << COEF_F) - 1
    out = []
    for xv in x0:
        v = [xv] + [0] * n
        e = [0] * (n + 1)
        for s, c in enumerate(stages):
            acc = (e1[s + 1] + c[3] * p1[s + 1] + c[4] * p2[s + 1]
                   + c[1] * p1[s] + c[2] * p2[s] + c[0] * v[s])
            v[s + 1] = _sat(acc >> COEF_F, NODE_W)
            e[s + 1] = acc & mask
        p2, p1, e1 = p1, v, e
        out.append(_sat((ROUND_OUT + v[n] * gain) >> OUT_SHIFT, SAMPLE_W))
    return np.array(out, dtype=np.int64)


def float_cascade(stages: Sequence[Sequence[int]], x: np.ndarray,
                  gain: int = UNITY_GAIN) -> np.ndarray:
    """The same cascade in double precision (the quantized coefficients, no rounding
    of the signal): the reference for the fixed-point noise and error checks."""
    from scipy.signal import sosfilt
    y = np.asarray(x, dtype=float)
    if stages:
        sos = np.array([[*words_biquad(w).b, *words_biquad(w).a] for w in stages])
        y = sosfilt(sos, y)
    return y * (gain / UNITY_GAIN)


# --- the command layer -------------------------------------------------------------------

class EqCtl:
    """The command layer of rtl/eq/eq_ctl.vhd on top of an engine model: uploads into
    the shadow bank (two words per coefficient), a checked commit that requests a bank
    switch, bypass changes; verdicts and status. A start, commit or bypass command is
    rejected while the engine is busy with a change (`change`)."""

    def __init__(self, eng: EqIir):
        self.e = eng
        self.nw = bank_words(eng.sl)
        self.open = False
        self.params = Request(True)
        self.words: list[int] = []
        self.crc = 0                # CRC of the active bank's upload (0: none since reset)
        self.commits = 0            # 32 bits

    def reset(self) -> None:
        self.open = False
        self.words = []
        self.crc = 0
        self.commits = 0

    @property
    def change(self) -> bool:
        return self.e.busy

    def start(self, data: int) -> bool:
        if self.change:
            self.open = False
            return False
        self.open, self.words = True, []
        self.params = Request(True, clear=bool(data & 1), fade=(data >> 4) & 15,
                              warm=(data >> 16) & 0xFFFF)
        return True

    def word(self, w: int) -> tuple[bool, tuple[int, int] | None]:
        """(ok, the RAM write (address with the bank bit, value) this word completes)."""
        if not self.open or len(self.words) == self.nw:
            self.open = False
            return False, None
        self.words.append(w & 0xFFFFFFFF)
        i = len(self.words) - 1
        if i % 2 == 0:
            return True, None
        addr = (1 - self.e.cur_bank) << (self.e.sl + 4) | (i >> 1)
        val = image_value(self.words[i - 1], w)
        self.e.write(addr, val)
        return True, (addr, val)

    def commit(self, crc: int) -> bool:
        good = (self.open and len(self.words) == self.nw and crc == bank_crc(self.words)
                and not self.e.busy)
        self.open = False
        if good:
            assert self.e.request(self.params)
            self.crc = crc & 0xFFFFFFFF
            self.commits = (self.commits + 1) & 0xFFFFFFFF
        return good

    def set_bypass(self, data: int) -> bool:
        if self.e.busy:
            return False
        assert self.e.request(Request(False, bypass=bool(data & 1), fade=(data >> 4) & 15))
        return True


# --- vector files for tb_eq_iir ----------------------------------------------------------

class Replay:
    """Applies tb_eq_iir operations to an engine model one by one and collects the
    vector file lines (write_vectors); scenario generators use it to follow the state.

    ops: ("w", addr, word)       coefficient write between samples
         ("wb", addr, word)      coefficient write during the next sample's computation
         ("q", Request[, when])  change request: when = "gap" (default) in the idle gap
                                 before the next sample, "during" while the sample on the
                                 op before is computed (taken as "gap" unless right after
                                 an "s"), "late" on the next sample's in_valid clock
                                 (taken one sample later; it belongs to that sample, so
                                 it counts after a reset in between); `ok` = whether the
                                 engine takes it (not busy)
         ("s", a, b)             one sample; the expected output is computed here
         ("r",)                  reset
    File lines (decimal; a 48-bit word as hi = bits 47..32 signed and lo = bits 31..0 as
    a signed 32-bit integer): 0 addr hi lo | 1 addr hi lo | 2 a b ya yb bank byp change
    | 3 | 4 switch byp clear warm fade late ok | 5 switch byp clear warm fade ok."""

    def __init__(self, stage_log2: int = STAGE_LOG2, bypass_rst: bool = True):
        self.e = EqIir(stage_log2, bypass_rst)
        self.n = 0
        self.lines: list[str] = []
        self.prev: str | None = None
        self.late: Request | None = None        # a late request waits for its sample

    @property
    def busy(self) -> bool:
        """A change is pending or running, or a late request waits."""
        return self.e.busy or self.late is not None

    def __call__(self, op: tuple) -> None:
        e = self.e
        if op[0] in ("w", "wb"):
            e.write(op[1], op[2])
            w = _wrap(op[2], COEF_W)
            self.lines.append(f"{0 if op[0] == 'w' else 1} {op[1]} {w >> 32} {_wrap(w, 32)}")
        elif op[0] == "q":
            req, when = op[1], (op[2] if len(op) > 2 else "gap")
            if when == "during" and self.prev != "s":
                when = "gap"
            if when == "late":
                self.late = req
            else:
                ok = e.request(req)
                fl = f"{int(req.switch)} {int(req.bypass)} {int(req.clear)} {req.warm} {req.fade}"
                self.lines.append(f"5 {fl} {int(ok)}" if when == "during" else f"4 {fl} 0 {int(ok)}")
        elif op[0] == "s":
            if self.late is not None:
                lt = self.late
                ok = e.request(lt, True)
                self.lines.append(f"4 {int(lt.switch)} {int(lt.bypass)} {int(lt.clear)} "
                                  f"{lt.warm} {lt.fade} 1 {int(ok)}")
                self.late = None
            ya, yb = e.sample(op[1], op[2])
            self.lines.append(f"2 {op[1]} {op[2]} {ya} {yb} {e.cur_bank} {int(e.cur_bypass)} "
                              f"{int(e.busy)}")
            self.n += 1
        elif op[0] == "r":
            e.reset()
            self.lines.append("3")
        else:
            raise ValueError(op)
        self.prev = op[0]


def write_vectors(path: str | Path, ops: Sequence[tuple], stage_log2: int = STAGE_LOG2,
                  bypass_rst: bool = True) -> tuple[int, dict[int, int], int]:
    """Run `ops` (see Replay) through the model and write tb_eq_iir's vector file.
    Returns the number of samples, the saturation counts {48: nodes, 24: outputs} and
    the number of changes started."""
    r = Replay(stage_log2, bypass_rst)
    for op in ops:
        r(op)
    Path(path).write_text("".join(s + "\n" for s in r.lines), newline="\n")
    return r.n, dict(r.e.sat), r.e.n_changes
