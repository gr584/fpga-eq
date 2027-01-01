"""Bench test of the FIR and the whole chain on the board (docs/fir-plan.md, step F10): every
recorded sample against the model, bit for bit, also while the path changes.

    uv run python host/fir_bench.py                 # the bench, about a minute
    uv run python host/fir_bench.py --soak 1        # an hour of random changes
    uv run python host/fir_bench.py --soak 0.02 --seed 7 --xiao ""      # without the XIAO

Needs the coax output (J304) wired to the Juli@ on the test bed (host/juli.py), and the board on
USB. `host/selftest.py --fir` runs the bench after its own checks.

The generator plays past the resampler ('I' 0x13), so the chain's input is known bit for bit.

The bench:
  * taps: impulses ('W' 6) through the FIR alone ('Y' 2): each comes out as 32 times the taps,
    so the recording is the tap RAM. Both banks, small taps everywhere and the largest ones there
    are;
  * changes: white noise runs on while FIRs, delays, EQs and taps change, each with its warm-up and
    crossfade. The model (model/eq_fast.py) follows them (Follower);
  * refusals: damaged, short and misdirected uploads are refused, and the sound goes on unchanged;
  * both ports: an EQ comes through the XIAO in the middle of a FIR upload over USB.
The soak does the same at random until its time is over.

What this says about the latency: the model's output belongs to its input sample for sample, and
the recording follows it through every change without a sample lost or repeated. So all taps,
sources and presets have the same latency apart from their D, and a change of D moves it by exactly
that. The time from the box's input to its output needs input 2, which is not wired yet.

When a change begins is not known in advance (the command travels over USB). Follower finds it: the
output leaves the old path at some sample, and of the few starts that this allows one makes the
model equal to the whole recording.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import http.client
import json
import random
import sys
import threading
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import juli  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import eq_iir as iir  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model import testgen_model as tm  # noqa: E402
from model.eq_fast import FastChain, White  # noqa: E402
from model.eq_fir import (CHAIN, D_FILTER, DLY, DRY, F0, F1, FIR_ONLY, KEEP, N_TAPS)  # noqa: E402

FS = 48000
XIAO = "eq.local"
FRAME_S = 70 / pr.BAUD              # a command frame
SEARCH = 400                        # starts tried for a change, in samples
MARGIN_S = 0.25                     # a pause that is long for the USB and for the recording's lag
LATE_S = 0.3                        # a change must begin this soon after its last command
KEEP_S = 60                         # a generator command this often (it stops after 5.8 min)
NET_ERRORS = (OSError, http.client.HTTPException, ValueError)

Cmds = list[tuple[str, int]]


class Mismatch(Exception):
    """The board did something else than the model. `data`: arrays worth keeping."""

    def __init__(self, text: str, **data):
        super().__init__(text)
        self.data = data


class NoRecording(Exception):
    """The recorder or the network failed: this says nothing about the board."""


def fir_cmds(bank: int, ma, mb) -> Cmds:
    w = fc.fir_image(ma, mb)
    return [("H", bank), *(("J", x) for x in w), ("Z", fc.fir_crc(bank, w))]


def eq_cmds(ea, eb, path=(KEEP, 0, 0), clear: bool = True, fade: int = 10, warm: int = 0,
            load: bool = False) -> Cmds:
    """An EQ upload with its commit; warm in units of 16 samples. load: without switching to it."""
    img = iir.bank_image(ea, eb, path=path)
    return [("A", iir.start_data(clear, fade, warm, load)), *(("D", x) for x in img),
            ("X", iir.bank_crc(img))]


def frames(cmds: Cmds) -> bytes:
    return b"".join(pr.command(c, d) for c, d in cmds)


# --- the board and the model side by side ------------------------------------------------------

class Follower:
    """Keeps a model in step with the board. `pos` is the recording's frame that belongs to the
    model's next input sample; everything before it has been compared."""

    def __init__(self, link: stt.Link, rec):
        self.link, self.rec = link, rec
        self.compared = 0           # samples, since the start of the program
        self.n_changes = 0
        self.t_cmd = time.monotonic()
        self.ahead = -(1 << 62)     # the recording's frame minus the board's output count, at least

    def send(self, cmds: Cmds) -> None:
        """Commands to the board, with the time they take on the wire."""
        self.link.send_raw(frames(cmds))
        self.link.pump(len(cmds) * FRAME_S + 0.002)

    def status(self, timeout: float = 5.0) -> pr.Status:
        """A requested record once no change runs."""
        st = stt.eq_wait(self.link, timeout)
        if st is None:
            raise Mismatch("no answer to 'T'")
        if st.eq_change:
            raise Mismatch(f"a change still runs after {timeout:g} s")
        return st

    def recorded(self, st: pr.Status) -> int:
        """Wait until the recording has reached the outputs of this record and a little more (both
        count the same samples; how far the recording lags shows in the best case so far).
        Returns its length."""
        n = (st.out_count - self.base.out_count) & 0xFFFFFFFF
        self.ahead = max(self.ahead, self.rec.frames() - n)
        for _ in range(250):
            if self.rec.frames() >= n + self.ahead + 0.15 * FS:
                return self.rec.frames()
            if self.rec.eof:
                break
            self.link.pump(0.02)
        raise NoRecording("the recording does not go on")

    # --- set-up ---
    def begin(self) -> None:
        """The board on the generator past the resampler, silent and at rest, and a model in the
        same state: the delayed input through a flat EQ, both FIR banks known."""
        for c in (("I", pr.INPUT_GEN_BYPASS), ("L", 0), ("K", 3), ("M", pr.mute_data(False))):
            self.link.send(*c)
        if self.link.wait_status(lambda s: s.asrc_byp and s.rx_locked and s.track_locked
                                 and not s.muted and s.wave == pr.WAVE_SILENCE, 5.0) is None:
            raise Mismatch("no lock on the generator past the resampler")
        self.link.pump(N_TAPS / FS + 0.2)       # the FIR's history is all zeros
        st = self.status()
        self.base = st
        self.bad = 0
        c = self.model = FastChain()
        c.run_fast(*np.zeros((2, 4), int))      # past the reset's first samples
        c.iir.cur_bank = c.iir.nxt_bank = st.eq_bank
        c.iir.cur_bypass = c.iir.nxt_bypass = st.tap
        c.ctl.crcs = list(st.slot_crc)
        c.iir.committed = [x != 0 for x in st.slot_crc]
        c.iir.valid = [True, True]              # both at rest
        c.ctl.src[st.eq_bank], c.ctl.d[st.eq_bank] = st.src, [st.d_a, st.d_b]
        flat = iir.ChannelEq()
        for _ in range(2):                      # into both slots: what was in them is not known
            self.quiet(eq_cmds(flat, flat, (DLY, D_FILTER, D_FILTER), fade=0))
        self.quiet([("Y", fc.tap_data(CHAIN))])
        self.link.send("C")                     # only now: what played before may have saturated
        self.taps = [None, None]
        for k in (0, 1):
            self.load(k, *([0] * D_FILTER + [1 << 16],) * 2)
        self.check_status()

    def quiet(self, cmds: Cmds) -> None:
        """Commands in silence with the path at rest, where nobody hears when they take effect."""
        self.send(cmds)
        for c in cmds:
            if not self.model.command(*c):
                raise ValueError(f"the model refuses {c}")
        self.status()
        y = self.model.run_fast(*np.zeros((2, 1 << 12), int))
        assert not np.any(y) and not self.model.ctl.change

    def quiet_switch(self, slot: int) -> None:
        """To the other slot with the dry tap on, both with a dry gain and a delay of their own."""
        self.change([("V", pr.switch_data(slot))], f"to slot {slot}, bypassed")

    def load(self, bank: int, ma, mb) -> None:
        """A FIR into a bank that is not in use: nothing to hear."""
        self.apply(fir_cmds(bank, ma, mb))
        self.taps[bank] = ma, mb

    def apply(self, cmds: Cmds) -> None:
        """Commands without an audible effect, to both sides."""
        self.send(cmds)
        for c in cmds:
            if not self.model.command(*c):
                raise ValueError(f"the model refuses {c}")

    def start(self) -> None:
        """White noise, and where it begins in the recording."""
        self.noise = White()
        self.link.pump(MARGIN_S)
        f0 = self.rec.frames()
        self.link.send("W", pr.WAVE_WHITE)
        self.link.pump(MARGIN_S)
        y = np.array(self.rec.get(f0, self.recorded(self.status())))
        want = np.array(copy.deepcopy(self.model).run_fast(*White()(y.shape[1])))
        k, i = (np.nonzero(v.any(axis=0))[0] for v in (want, y))
        if not len(k) or not len(i) or i[0] < k[0]:
            raise Mismatch("the noise did not begin", y=y)
        n = y.shape[1] - (i[0] - k[0])
        self.compare(np.array(self.model.run_fast(*self.noise(n))), y[:, -n:], "the noise's beginning")
        self.pos = f0 + y.shape[1]

    # --- following ---
    def compare(self, want: np.ndarray, got: np.ndarray, what: str) -> None:
        bad = np.nonzero((want != got).any(axis=0))[0]
        if len(bad):
            raise Mismatch(f"{what}: {len(bad)} of {want.shape[1]} samples differ, the first is "
                           f"number {bad[0]}", want=want, got=got)
        self.compared += want.shape[1]

    def steady(self, what: str = "steady") -> None:
        """All that has been recorded meanwhile, with no change in it."""
        f1 = self.rec.frames()
        y = np.array(self.rec.get(self.pos, f1))
        if y.shape[1]:
            self.compare(np.array(self.model.run_fast(*self.noise(y.shape[1]))), y, what)
        self.pos = f1
        self.rec.drop(f1)

    def change(self, cmds: Cmds, what: str, send=None, after: Cmds = ()) -> int:
        """Send commands whose last one changes the path audibly, and follow the output through
        the whole change. `send`: how, if not over USB. `after`: inaudible commands that `send`
        also sent, behind the last one. Returns how many samples after the first command the change began."""
        self.steady(f"before: {what}")
        first = self.pos
        (send or self.send)(cmds)
        latest = self.rec.frames() - first + int(LATE_S * FS)
        f1 = self.recorded(self.status())
        y = np.array(self.rec.get(first, f1))
        x = self.noise(y.shape[1])
        for c in cmds[:-1]:
            if not self.model.command(*c):
                raise ValueError(f"{what}: the model refuses {c}")
        *_, last = cmds
        warm = self.model.ctl.params.warm * iir.WARM_UNIT if last[0] == "X" else 0

        old = np.array(copy.deepcopy(self.model).run_fast(*x))
        off = np.nonzero((old != y).any(axis=0))[0]
        if not len(off):                        # right only if nobody can hear this change
            m = copy.deepcopy(self.model)
            if not m.command(*last) or not np.array_equal(np.array(m.run_fast(*x)), y):
                raise Mismatch(f"{what}: nothing changed", want=old, got=y)
            self.compared += y.shape[1]
            return self._followed(m, f1, after, what)
        hi = int(off[0]) - warm                 # the change begins here or a little earlier
        if hi < 0:
            raise Mismatch(f"{what}: the output changed too early, at sample {off[0]}", want=old, got=y)
        lo = max(0, hi - SEARCH)
        base = copy.deepcopy(self.model)
        base.run_fast(*x[:, :lo])
        look = min(y.shape[1], int(off[0]) + 300)
        near = 0
        for at in range(hi, lo - 1, -1):
            m = copy.deepcopy(base)
            m.run_fast(*x[:, lo:at])
            if not m.command(*last):
                raise ValueError(f"{what}: the model refuses {last}")
            part = np.array(m.run_fast(*x[:, at:look]))
            if np.array_equal(part, y[:, at:look]):
                near += 1
                if np.array_equal(np.array(m.run_fast(*x[:, look:])), y[:, look:]):
                    break
        else:
            raise Mismatch(f"{what}: no start of the change fits (the output leaves the old path at "
                           f"sample {off[0]} of {y.shape[1]}; {near} starts fit at first)",
                           want=old, got=y)
        if at > latest:
            raise Mismatch(f"{what}: right, but it began {(at - latest) / FS + LATE_S:.2f} s after the "
                           "last command", want=old, got=y)
        self.compared += y.shape[1]             # (up to `at` it is the old path: off[0] > at)
        self._followed(m, f1, after, what)
        return at

    def _followed(self, m: FastChain, f1: int, after: Cmds, what: str) -> int:
        """The model behind a change, at the recording's frame f1."""
        if m.ctl.change:
            raise Mismatch(f"{what}: the board's change is over, the model's is not")
        self.model = m
        for c in after:
            if not m.command(*c):
                raise ValueError(f"{what}: the model refuses {c}")
        self.pos = f1
        self.rec.drop(f1)
        self.n_changes += 1
        self.check_status(what)
        return 0

    def refused(self, cmds: Cmds, what: str, n_bad: int, raw: bytes | None = None) -> None:
        """Commands of which the board must refuse n_bad, as the model does. raw: the frames, if
        they differ from the commands (a damaged one reaches no decoder)."""
        self.link.send_raw(frames(cmds) if raw is None else raw)
        self.link.pump(len(cmds) * FRAME_S + 0.005)
        no = sum(not self.model.command(*c) for c in cmds)
        if raw is None and no != n_bad:
            raise ValueError(f"{what}: the model refuses {no}, not {n_bad}")
        self.bad += n_bad
        self.check_status(what)
        self.link.pump(MARGIN_S)
        self.steady(what)

    def check_status(self, what: str = "status") -> pr.Status:
        """The record against the model's path, checksums and counters."""
        st, b, c = self.status(), self.base, self.model.ctl
        bank, src, d_a, d_b, tap = c.path
        u32 = lambda v: v & 0xFFFFFFFF          # noqa: E731
        checks = {
            "path": (st.eq_bank, st.src, st.d_a, st.d_b, st.tap) == (bank, src, d_a, d_b, tap),
            "the slots' checksums": st.slot_crc == tuple(c.crcs), "commits": u32(st.eq_commits - b.eq_commits) == c.commits,
            "FIR banks": (st.fir_valid, st.fir_crc) == (tuple(c.fvalid), tuple(c.fcrc)),
            "seals": u32(st.fir_seals - b.fir_seals) == c.seals,
            "uploads closed": not st.eq_open and not st.fir_open,
            f"{self.bad} commands refused": u32(st.cmd_bad - b.cmd_bad) == self.bad,
            "input": st.asrc_byp and st.rx_locked and st.track_locked and not st.muted and not st.mute,
            "no error": not (st.late or st.parity_err or st.frame_err or st.rx_unlocks
                             or st.track_unlocks),
        }
        if not all(checks.values()):
            raise Mismatch(f"{what}: the record disagrees: "
                           + ", ".join(k for k, v in checks.items() if not v) + f" ({st.line()})")
        return st

    def end(self) -> str:
        """Silence, and the saturation counters against the model's."""
        flat = iir.ChannelEq()                  # no delay: the output ends with the noise
        self.change(eq_cmds(flat, flat, (DLY, 0, 0), fade=0), "to the bare input")
        self.link.send("W", pr.WAVE_SILENCE)
        self.link.pump(MARGIN_S)
        y = np.array(self.rec.get(self.pos, self.recorded(self.status())))
        x = self.noise(y.shape[1])
        # the noise ends after some sample n: the first n of the model's output are the same
        want = np.array(copy.deepcopy(self.model).run_fast(*x))
        off = np.nonzero((want != y).any(axis=0))[0]
        x[:, int(off[0]) if len(off) else y.shape[1]:] = 0
        m = copy.deepcopy(self.model)
        self.compare(np.array(m.run_fast(*x)), y, "the noise's end")
        st = self.check_status("the end")
        if (st.out_sat, st.node_sat) != (m.iir.n_out_sat, m.iir.n_node_sat):
            raise Mismatch(f"saturated samples: the board counts {st.out_sat} at the output and "
                           f"{st.node_sat} at a node, the model {m.iir.n_out_sat} and {m.iir.n_node_sat}")
        return f"saturated samples as in the model: output {st.out_sat}, nodes {st.node_sat}"

    def keep_alive(self) -> None:
        if time.monotonic() - self.t_cmd > KEEP_S:
            self.link.send("L", 0)
            self.t_cmd = time.monotonic()


# --- the XIAO ------------------------------------------------------------------------------------

def xiao_post(host: str, cmds: Cmds, timeout: float = 8.0) -> None:
    c = http.client.HTTPConnection(host, timeout=timeout)
    try:
        c.request("POST", "/api/debug/commands", json.dumps({"commands": [list(x) for x in cmds]}),
                  {"Content-Type": "application/json"})
        r = c.getresponse()
        body = r.read()
        if r.status != 200:
            raise OSError(f"the XIAO answered {r.status}: {body[:200]!r}")
    finally:
        c.close()


def xiao_there(host: str) -> bool:
    if not host:
        return False
    try:
        xiao_post(host, [("T", 0)])
        return True
    except NET_ERRORS as e:
        print(f"  note: no XIAO at {host} ({type(e).__name__}: {e}): its part is left out")
        return False


def both_ports(f: Follower, host: str, bank: int, ma, mb, eq: Cmds, what: str) -> int:
    """A FIR over USB into a free bank, and in the middle of it a whole EQ through the XIAO."""
    up = fir_cmds(bank, ma, mb)
    err: list = []

    def post() -> None:
        try:
            xiao_post(host, eq)
        except NET_ERRORS as e:
            err.append(e)

    def send(_) -> None:
        f.send(up[:1000])                       # 'H' first: it would close an open EQ upload
        t = threading.Thread(target=post)
        t.start()
        for i in range(1000, 9000, 1000):
            f.send(up[i:i + 1000])
        t.join()                                # the EQ is through, and the FIR is still open
        if err:
            raise NoRecording(f"the XIAO: {type(err[0]).__name__}: {err[0]}")
        f.send(up[9000:])

    at = f.change(up[:-1] + eq, what, send, after=up[-1:])
    f.taps[bank] = ma, mb
    return at


# --- filters to test with --------------------------------------------------------------------------

def small_taps(seed: int) -> list[int]:
    """Random taps in all places, as large as the sum rule allows."""
    return fc.lcg_taps(N_TAPS, seed, 9)


def large_taps(seed: int) -> list[int]:
    """The largest taps there are, in 15 random places: every bit of the tap RAM's words."""
    rng = random.Random(seed)
    m = [0] * N_TAPS
    for i, k in enumerate(rng.sample(range(N_TAPS), 15)):
        m[k] = (-(1 << 17), (1 << 17) - 1, 0x15555, -0x15556)[i % 4]
    m[rng.randrange(8)] = 1                     # one in the beginning, to find it
    return m


def shaped_taps(rng: random.Random):
    """A filter like a correction: a boost and a cut, its main peak at up to 1,024."""
    n = rng.choice((512, 4096, N_TAPS))
    h = fc.example_filter(n, rng.choice((64, 200, n // 8)))
    return fc.quantize(h, fc.scale(h)).tolist()


def random_taps(rng: random.Random):
    k = rng.randrange(3)
    s = rng.randrange(1, 1 << 30)
    return small_taps(s) if k == 0 else large_taps(s) if k == 1 else shaped_taps(rng)


def random_eq(rng: random.Random, n: int | None = None) -> iir.ChannelEq:
    """1 to 32 biquads of every kind, a gain and another one for the dry tap."""
    st = []
    n = rng.choice((1, 5, 32)) if n is None else n
    while len(st) < n:
        kind = rng.choice(("peak", "peak", "peak", "low_shelf", "high_shelf", "low_pass", "high_pass",
                           "notch", "all_pass"))
        f = 25.0 * (20000 / 25.0) ** rng.random()
        if kind == "low_pass":
            f = max(f, 4000.0)
        elif kind == "high_pass":
            f = min(f, 200.0)
        q = rng.uniform(0.5, 1.0) if "shelf" in kind else rng.uniform(0.5, 6.0)
        try:
            st.append(iir.stage_words(iir.design(kind, f, q, rng.uniform(-6.0, 4.0))))
        except ValueError:
            continue
    return iir.ChannelEq(st, iir.gain_word_db(rng.uniform(-24.0, 0.0)),
                         iir.gain_word_db(rng.uniform(-24.0, 0.0)))


def warm_for(rng: random.Random, ea, eb) -> int:
    """The proper warm-up (90 dB), a short one or none: at most a second."""
    return rng.choice((0, rng.randrange(1, 200),
                       min(FS // iir.WARM_UNIT, iir.warm_code(ea.stages, eb.stages, 90.0))))


# --- the bench ------------------------------------------------------------------------------------

def tap_readback(f: Follower, chk) -> None:
    """The tap RAM through impulses, for both banks and two kinds of taps."""
    link, period = f.link, 129 * tm.GAP_UNIT            # 8,256: 64 zeros between two responses
    f.begin()
    for name, make in (("random taps", small_taps), ("the largest taps", large_taps)):
        for k in (0, 1):                                # (the other bank is then in use)
            m = [make(10 * k + ch + 1) for ch in (0, 1)]
            f.load(k, *m)
            f.quiet(eq_cmds(iir.ChannelEq(), iir.ChannelEq(), (F0 + k, D_FILTER, D_FILTER), fade=0))
            f.quiet([("Y", fc.tap_data(FIR_ONLY))])
            link.send("P", 129)
            f0 = f.rec.frames()
            link.send("W", pr.WAVE_IMPULSES)
            link.pump(3 * period / FS + 2 * MARGIN_S)
            a, b = f.rec.get(f0, f.rec.frames())
            link.send("W", pr.WAVE_SILENCE)
            link.send("P", pr.GAP_DEFAULT)
            link.pump(N_TAPS / FS + 0.1)                # at rest again
            one = np.zeros((period, 2), dtype=np.int64)
            one[:N_TAPS] = 32 * np.array(m).T
            n, bad, i = stt.exact_match(a, b, np.tile(one, (3, 1)))
            got = np.stack([a[i:i + N_TAPS], b[i:i + N_TAPS]], axis=1) if n else one[:0]
            right = int(np.count_nonzero(got == one[:len(got)]))
            chk(n == 3 * period and bad == 0,
                f"tap RAM F{k}, {name}: {right} of {2 * N_TAPS} taps read back"
                + (f"; {bad} of {n} samples wrong" if bad or n != 3 * period else ", three times"))


def changes(f: Follower, chk, xiao: str) -> None:
    """A fixed list of changes and refusals on running noise."""
    rng = random.Random(1)
    e = [random_eq(rng, n) for n in (32, 32, 5, 1, 32, 7)]
    w90 = lambda a, b: min(FS // 16, iir.warm_code(a.stages, b.stages, 90.0))     # noqa: E731
    f.begin()
    f.start()
    ms = lambda at: f"begins {at / FS * 1e3:.0f} ms after the first command"         # noqa: E731

    def step(what: str, cmds: Cmds) -> None:
        chk(True, f"{what}: {ms(f.change(cmds, what))}, equal to the model throughout")

    fa, fb = (shaped_taps(rng), small_taps(3)), (small_taps(4), shaped_taps(rng))
    f.load(0, *fa)
    step("delayed input -> F0 with 32 biquads, 90 dB warm-up",
         eq_cmds(e[0], e[1], (F0, 1024, 1024), warm=w90(e[0], e[1])))
    f.load(1, *fb)
    step("F0 -> F1 with another EQ and delays", eq_cmds(e[2], e[3], (F1, 700, 8191), warm=w90(e[2], e[3])))
    edit = copy.deepcopy(e[2])
    edit.stages[0] = iir.stage_words(iir.peak(1000.0, 1.0, 2.0))
    step("one biquad edited, handoff", eq_cmds(edit, e[3], clear=False, fade=8))
    step("chain -> FIR only", [("Y", fc.tap_data(FIR_ONLY, 10))])
    step("FIR only -> dry", [("Y", fc.tap_data(DRY, 13))])
    step("dry -> chain, at once", [("Y", fc.tap_data(CHAIN, 0))])
    step("F1 -> F0 at once, no warm-up", eq_cmds(e[4], e[5], (F0, 0, 1), fade=0))
    step("a delay alone", eq_cmds(e[4], e[5], (F0, 5, 1), fade=5))

    # F0 is in use here, F1 is free
    good = fir_cmds(1, *fa)
    flip = [*good[:4000], ("J", good[4000][1] ^ 1 << 17), *good[4001:]]
    f.refused([("H", 0)], "an upload into the bank in use", 1)
    f.refused(flip, "a FIR with one bit wrong", 1)
    f.refused(eq_cmds(e[0], e[1], (F1, 9, 9)), "an EQ that names the invalid bank", 1)
    f.refused([*good[:-2], good[-1]], "a FIR one word short", 1)
    f.refused([*good[:-1], ("J", 0), good[-1]], "a FIR one word too long", 2)
    f.refused(fir_cmds(1, [fc.M_MAX] * 17, fa[1]), "taps beyond the sum rule", 1)
    lost = bytearray(frames(good))
    lost[7 * 5000 + 3] ^= 0x40                  # a byte damaged on the wire: a bad checksum
    f.refused([*good[:5000], *good[5001:]], "a FIR frame damaged on the wire", 2, bytes(lost))
    bad = eq_cmds(e[0], e[1], (F0, 1024, 1024))
    f.refused([*bad[:-1], ("X", bad[-1][1] ^ 1)], "an EQ with a wrong checksum", 1)
    f.refused(eq_cmds(e[0], e[1], (F0, 5, 2), clear=False), "a handoff to another delay", 1)
    f.refused(eq_cmds(e[0], e[1], (F0, 8192, 2)), "a delay beyond the history", 1)
    f.refused([("Y", 3)], "tap 3", 1)
    chk(True, "11 damaged or impossible uploads and commands refused, the sound unchanged")
    f.load(1, *fa)
    f.check_status("the same FIR undamaged")
    step("and it plays", eq_cmds(e[1], e[0], (F1, 1024, 1024), warm=50))
    if xiao_there(xiao):
        at = both_ports(f, xiao, 0, *fb, eq_cmds(e[2], e[2], warm=20), "an EQ through the XIAO during a FIR")
        chk(True, f"an EQ through the XIAO in the middle of a FIR upload over USB: {ms(at)}, equal "
                  "to the model throughout, the FIR valid")
        step("that FIR plays", eq_cmds(e[3], e[2], (F0, 1024, 1024), warm=50))
    chk(True, f.end())


def slots(f: Follower, chk) -> None:
    """Two loaded slots: to and fro with no upload. The second is loaded in silence, so that it doesn't matter
    at which sample its filters start."""
    rng = random.Random(2)
    e = [random_eq(rng, n) for n in (32, 32, 9, 32)]
    f.begin()
    for k in (0, 1):
        f.load(k, shaped_taps(rng), small_taps(5 + k))
        f.quiet(eq_cmds(e[2 * k], e[2 * k + 1], (F0 + k, 0, 0), warm=100, load=k == 1))
    f.link.pump(2048 / FS)                      # (the warm-up is over)
    f.start()

    def step(what: str, cmds: Cmds) -> None:
        at = f.change(cmds, what)
        chk(True, f"{what}: begins {at / FS * 1e3:.0f} ms after the command, equal to the model throughout")

    for n, fade in enumerate((10, 10, 0, 5)):
        to = 1 - f.model.iir.cur_bank
        step(f"to slot {to} over {1 << fade} samples", [("V", pr.switch_data(to, fade))])
    here = f.model.iir.cur_bank
    f.refused([("V", pr.switch_data(here))], "a switch to the active slot", 1)
    step("bypass", [("Y", fc.tap_data(DRY, 10))])
    f.quiet_switch(1 - here)
    step("and off, in the other slot", [("Y", fc.tap_data(CHAIN, 10))])
    k = next(k for k in (0, 1) if not f.model.ctl.fir_in_use(k))
    f.load(k, small_taps(9), small_taps(8))
    f.refused([("V", pr.switch_data(here))], "a switch to a slot whose FIR was replaced", 1)
    chk(True, "switches to the active slot and to an emptied one refused, the sound unchanged")
    chk(True, f.end())


def bench(link: stt.Link, rec, xiao: str = XIAO) -> bool:
    """The whole bench; leaves the path flat and bypassed and the generator silent."""
    print("== FIR: the recording against the model, bit for bit")
    ok = True

    def chk(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {what}")
        ok &= bool(cond)

    f = Follower(link, rec)
    for part in (lambda: tap_readback(f, chk), lambda: changes(f, chk, xiao), lambda: slots(f, chk)):
        try:
            part()
        except (Mismatch, NoRecording) as e:
            chk(False, str(e))
            if isinstance(e, Mismatch):
                keep(e)
    chk(not rec.problems(), f"the recording is whole; {f.compared} samples of noise compared, "
                            f"{f.n_changes} changes")
    finish(link)
    return ok


def finish(link: stt.Link) -> None:
    link.send("W", pr.WAVE_SILENCE)
    stt.eq_wait(link, 5.0)
    stt.eq_reset(link, stt.EqBoard(link.status))


def keep(e: Mismatch) -> None:
    """Save a mismatch's samples."""
    if e.data:
        p = HERE.parent / "soak_runs" / f"fir_{time.strftime('%Y%m%d_%H%M%S')}.npz"
        p.parent.mkdir(exist_ok=True)
        np.savez_compressed(p, **e.data)
        print(f"       samples in {p}")


# --- the soak ----------------------------------------------------------------------------------------

def random_round(f: Follower, rng: random.Random, xiao: str) -> str:
    """One random change, sometimes with a refused upload before it. Returns its kind."""
    c = f.model.ctl
    _, src, *_, tap = c.path
    path = lambda s: (s, rng.randrange(N_TAPS), rng.choice((1024, rng.randrange(N_TAPS))))  # noqa: E731
    r = rng.random()
    if r < 0.08:
        k = next(k for k in (0, 1) if not c.fir_in_use(k))
        up = fir_cmds(k, random_taps(rng), random_taps(rng))
        i = rng.randrange(1, len(up) - 1)
        f.refused([*up[:i], ("J", up[i][1] ^ 1 << rng.randrange(32)), *up[i + 1:]], "a damaged FIR", 1)
        f.load(k, random_taps(rng), random_taps(rng))
        return "refused FIR"
    if r < 0.30:
        new = rng.choice([t for t in (CHAIN, DRY, FIR_ONLY) if t != tap])
        f.change([("Y", fc.tap_data(new, rng.randrange(16)))], f"tap {tap} -> {new}")
        return "tap"
    if r < 0.38 and f.model.iir.committed[1 - f.model.iir.cur_bank]:
        f.change([("V", pr.switch_data(1 - f.model.iir.cur_bank, rng.randrange(15)))], "back to the other slot")
        return "other slot"
    ea, eb = random_eq(rng), random_eq(rng)
    fade, warm = rng.randrange(15), warm_for(rng, ea, eb)
    if r < 0.45:
        f.change(eq_cmds(ea, eb, clear=False, fade=fade, warm=rng.randrange(100)), "EQ, handoff")
        return "EQ, handoff"
    if r < 0.60:
        f.change(eq_cmds(ea, eb, fade=fade, warm=warm), "EQ, cleared")
        return "EQ, cleared"
    if r < 0.70:
        s = rng.choice([s for s in (F0, F1, DLY) if s != src])
        f.change(eq_cmds(ea, eb, path(s), fade=fade, warm=warm), f"source {src} -> {s}")
        return "source"
    k = next(k for k in (0, 1) if not c.fir_in_use(k))
    ma, mb = random_taps(rng), random_taps(rng)
    if r < 0.80 and xiao:
        both_ports(f, xiao, k, ma, mb, eq_cmds(ea, eb, fade=fade, warm=warm), "both ports")
        return "both ports"
    f.load(k, ma, mb)
    f.change(eq_cmds(ea, eb, path(F0 + k), fade=fade, warm=warm), "a new FIR and EQ")
    return "new FIR"


def soak(link: stt.Link, args) -> int:
    """Random changes for args.soak hours. A lost PLL lock is reported and the test set up again:
    it is a fault of its own (docs/control-board.md#rail-results), not one of the chain. So are
    failures of the recorder and of the network; they cost time, and the run passes only if more
    than half of it was compared."""
    rng = random.Random(args.seed)
    xiao = args.xiao if xiao_there(args.xiao) else ""
    kinds: dict[str, int] = {}
    faults: list[str] = []
    t0, t_rep = time.monotonic(), time.monotonic()
    total = args.soak * 3600
    say = lambda e: f"{type(e).__name__}: {e}"                                   # noqa: E731
    log = lambda s: print(f"{time.strftime('%H:%M:%S')} {(time.monotonic() - t0) / 60:6.1f} min  {s}",  # noqa: E731
                          flush=True)
    log(f"soak of {args.soak:g} h, seed {args.seed}")
    f, rec, lost, nets = None, None, 0, 0
    old = 0, 0                      # compared, changes of the followers before
    losses = link.status.sensors.pll_losses

    def report(what: str) -> None:
        n, m = (old[0] + (f.compared if f else 0), old[1] + (f.n_changes if f else 0))
        log(f"{what}: {n} samples equal ({n / FS / 60:.1f} min of audio), {m} changes; "
            f"faults {len(faults)}, lock losses {lost}, recorder and network errors {nets}; "
            + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())))

    try:
        while time.monotonic() - t0 < total:
            try:
                if f is None:
                    if rec is None:
                        rec = juli.JuliRec(max_seconds=int(total) + 3600)
                    f = Follower(link, rec)
                    f.begin()
                    f.start()
                kind = random_round(f, rng, xiao)
                kinds[kind] = kinds.get(kind, 0) + 1
                f.link.pump(rng.choice((0.0, 0.0, 0.5, 2.0)))
                f.steady()
                f.keep_alive()
                if rec.problems():
                    raise Mismatch(f"arecord: {rec.problems()}")
            except (Mismatch, NoRecording, OSError, juli.JuliError) as e:
                link.pump(1.0)
                now = link.status.sensors.pll_losses
                if now != losses:
                    lost += now - losses
                    losses = now
                    log(f"the PLL lost its lock ({e}); set up again")
                elif not isinstance(e, Mismatch) or rec.eof or rec.problems():
                    nets += 1
                    log(f"recorder or network: {say(e)}"
                        + (f"; arecord: {rec.problems() or 'ended'}"
                           if rec is not None and (rec.eof or rec.problems()) else "") + "; set up again")
                else:
                    faults.append(str(e))
                    log(f"FAULT: {e}")
                    keep(e)
                if f is not None:
                    old = old[0] + f.compared, old[1] + f.n_changes
                f = None
                if rec is not None and (rec.eof or rec.problems()):
                    rec.close()
                    rec = None
                if len(faults) > 20 or nets > 60:
                    log("too many failures: stopped")
                    break
            if time.monotonic() - t_rep > 300:
                t_rep = time.monotonic()
                report("running")
        if f is not None:
            try:
                log(f.end())
            except Mismatch as e:
                faults.append(str(e))
                log(f"FAULT: {e}")
                keep(e)
            except NoRecording as e:
                log(f"the end was not compared: {say(e)}")
    finally:
        report("END")
        if rec is not None:
            rec.close()
        finish(link)
    n = old[0] + (f.compared if f else 0)
    print("== soak " + ("PASS" if not faults and n > 0.5 * total * FS else f"FAIL: {faults or 'too little compared'}"))
    return 0 if not faults and n > 0.5 * total * FS else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default=None, help="serial port (default: found by the board's serial number)")
    ap.add_argument("--soak", type=float, default=None, metavar="HOURS", help="random changes for so long")
    ap.add_argument("--seed", type=int, default=1, help="with --soak: another sequence")
    ap.add_argument("--xiao", default=XIAO, metavar="HOST",
                    help=f"the XIAO for the second port (default {XIAO}; \"\": leave it out)")
    args = ap.parse_args()
    link = stt.Link(args.port or stt.find_port(), pr.BAUD, verbose=False)
    first = link.wait_status(lambda s: s.sensors is not None, 2.0)
    if first is None:
        print("FAIL: no status record with board sensors within 2 s")
        return 2
    print(f"FPGA build {first.sensors.build}, input {first.input_sel}, mute {'on' if first.mute else 'off'}")
    try:
        if args.soak:
            with stt.NoRestoring(args.xiao) if args.xiao else contextlib.nullcontext():
                return soak(link, args)
        rec = juli.JuliRec()
        try:
            ok = bench(link, rec, args.xiao)
        finally:
            rec.close()
        print(f"== summary: FIR {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    finally:
        link.send("I", first.input_sel)             # (3: the generator stays silent)
        stt.mute_as(link, first)
        link.pump(0.1)


if __name__ == "__main__":
    sys.exit(main())
