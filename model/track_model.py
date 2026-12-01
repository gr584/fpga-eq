"""Bit-exact model of the ASRC rate/phase tracker (rtl/track/asrc_track.vhd).

The tracker turns the timestamps of input samples (s_time, s_idx) into a read
position for every output tick:

    rd_idx + rd_frac / 2^24 = p(t_o) - G_DELAY        (mod 256)

where p(t) is the continuous input-sample index at time t (in clocks).

Loop (one update per input sample, all fixed point):

    state: s_last (raw timestamp of the newest sample, 32 bit),
           tau    (smoothed time of that sample minus s_last, Q.24 clocks),
           p_acc  (sample period, UQ12.40 clocks)
    d      = s - s_last                      (32-bit modular)
    e      = d - tau - P                     (phase error vs. prediction, Q.24)
    tau'   = floor(e / 2^kp) - e             (= T_pred + Kp*e - s)
    p_acc' = p_acc + floor(e * 2^16 / 2^ki)  (Ki = 2^-ki, ki = 2*kp + KI_OFS)

i.e. a 2nd-order (type II) DPLL on the timestamps with Kp = 2^-kp and
Ki = 2^-(2kp+1) (damping ~0.7). It is gear-shifted: kp starts at KP_FIRST and
is incremented after 2^(kp + DWELL_OFS) good samples until KP_LAST. The period
is initialised from the first 2^INIT_LOG2 sample intervals.

A sample is "bad" when |e| > P / 2^E_LOCK_SH (~0.004 sample). locked rises once
kp >= LOCK_KP and the last GOOD_N samples were good; BAD_N bad samples in a row
while locked drop locked and re-widen the loop (kp = KP_FIRST). Gross errors
(index not consecutive, |e| >= 512 clocks, interval >= 2^15 clocks, period out
of 512..4095 clocks) restart acquisition from the current sample.

Read position at an out_tick (time t_o):

    N = (t_o - s_last) - tau + P16           (Q.16, i.e. time since T_hat plus one period)
    Q = floor(N * 2^24 / P16)                (restoring division, 29 quotient bits)
    rd = n_last - 1 - G_DELAY + Q / 2^24

The model is event driven but reproduces the RTL clock by clock where it
matters: the state update commits L_UPD clocks after s_valid, the position is
computed from a snapshot taken at the out_tick edge and rd_valid follows L_DIV
clocks later. Events at the same clock edge are resolved like the RTL process
(reads see pre-edge values; the divider's recentre request wins over the
commit clearing it; enable='0' overrides everything).

Run `uv run python -m model.track_model` for the performance report.
"""

from __future__ import annotations

import bisect
import heapq
import math
from dataclasses import dataclass, field

import numpy as np

CLK_HZ = 98_304_000
OUT_DIV = 2048
TIME_MOD = 1 << 32

FT = 24            # fractional bits of tau and e
FP = 40            # fractional bits of the period accumulator p_acc (UQ12.40)
FD = 16            # fractional bits used in the divider (P16 = period output, UQ12.16)
FRAC_W = 24        # rd_frac width
P_MIN = 512        # accepted period range (clocks): 24 kHz .. 192 kHz
P_MAX = 4096
D_MAX = 1 << 15    # |s - s_last| and t_o - s_last must stay below this (clocks)
E_BIG = 512        # |e| >= E_BIG clocks: timing jump, re-acquire
N_DIV_ITER = 29    # quotient bits: 5 integer + 24 fraction

IDLE, INIT, TRACK = 0, 1, 2


@dataclass(frozen=True)
class TrackParams:
    """Generics of asrc_track (defaults = hardware values)."""

    delay: int = 40        # G_DELAY: read point in input samples behind p(t_o)
    kp_first: int = 2      # G_KP_FIRST: Kp = 2^-kp in the widest gear
    kp_last: int = 13      # G_KP_LAST:  Kp in the final (narrow) gear
    ki_ofs: int = 1        # G_KI_OFS:   ki = 2*kp + ki_ofs (1 -> damping ~0.71)
    lock_kp: int = 6       # G_LOCK_KP:  locked once kp >= lock_kp
    dwell_ofs: int = 2     # G_DWELL_OFS: gear kp lasts 2^(kp + dwell_ofs) samples
    init_log2: int = 4     # G_INIT_LOG2: period from 2^init_log2 sample intervals
    margin: int = 26       # G_MARGIN: read point stays >= margin samples behind the newest (= N/2)
    e_lock_sh: int = 8     # G_E_LOCK_SH: |e| > P / 2^e_lock_sh is a bad sample (~0.004 sample)
    bad_n: int = 2         # G_BAD_N: this many bad samples in a row -> re-widen, unlock
    good_n: int = 16       # G_GOOD_N: locking also needs this many |e| <= e_lock in a row

    @property
    def ki_max(self) -> int:
        return 2 * self.kp_last + self.ki_ofs

    @property
    def l_upd(self) -> int:
        """Clocks from the s_valid edge to the commit edge."""
        return 8 + self.ki_max

    @property
    def l_div(self) -> int:
        """Clocks from the out_tick edge to the edge that raises rd_valid."""
        return 4 + N_DIV_ITER

    @property
    def q_lim(self) -> int:
        return min(32, self.delay + 1 - self.margin)

    def check(self) -> None:
        assert 1 <= self.kp_first <= self.kp_last
        assert self.ki_max <= 40
        assert 0 < self.margin and self.delay + 1 + self.margin <= 256
        assert self.q_lim >= 2
        assert 1 <= self.init_log2 <= 8
        assert 1 <= self.bad_n <= 15
        assert 4 <= self.e_lock_sh <= 12
        assert 1 <= self.good_n <= 255

    def generics(self) -> dict:
        return {
            "G_DELAY": self.delay, "G_KP_FIRST": self.kp_first, "G_KP_LAST": self.kp_last,
            "G_KI_OFS": self.ki_ofs, "G_LOCK_KP": self.lock_kp, "G_DWELL_OFS": self.dwell_ofs,
            "G_INIT_LOG2": self.init_log2, "G_MARGIN": self.margin, "G_E_LOCK_SH": self.e_lock_sh,
            "G_BAD_N": self.bad_n, "G_GOOD_N": self.good_n,
        }


@dataclass
class RdOut:
    cycle: int        # edge at which rd_valid was raised
    tick_cycle: int   # edge at which the out_tick was sampled
    t_o: int          # timebase at that edge
    rd_idx: int
    rd_frac: int
    locked: int
    period: int       # UQ16.16
    kp: int           # gear in use (model-only diagnostic)


def divide_restoring(n: int, p16: int) -> int:
    """The RTL's restoring division: floor(n * 2^24 / p16) for 0 <= n < 32*p16."""
    rem, dv, q = n, p16 << 4, 0
    for _ in range(N_DIV_ITER):
        if rem >= dv:
            rem, q = (rem - dv) << 1, (q << 1) | 1
        else:
            rem, q = rem << 1, q << 1
    return q


class TrackModel:
    def __init__(self, prm: TrackParams = TrackParams()):
        prm.check()
        self.prm = prm
        self.mode = IDLE
        self.n_last = 0
        self.s_last = 0
        self.t0 = 0
        self.init_cnt = 0
        self.tau = 0
        self.p_acc = 0
        self.kp = prm.kp_first
        self.dwell = 0
        self.bad = 0
        self.good = 0
        self.locked_r = 0
        self.req = 0
        self.max_gear_cycle = None  # first commit edge in the final gear (diagnostic)

    # ---- helpers -------------------------------------------------------
    def _dwell_load(self, kp: int) -> int:
        return (1 << (kp + self.prm.dwell_ofs)) - 1

    def _start_init(self, s: int) -> None:
        self.mode = INIT
        self.t0 = s
        self.init_cnt = 0
        self.locked_r = 0
        self.bad = 0
        self.good = 0
        self.req = 0

    @property
    def p16(self) -> int:
        return self.p_acc >> (FP - FD)

    @property
    def locked(self) -> int:
        return self.locked_r & (1 - self.req)

    # ---- state update (commit edge) ------------------------------------
    def commit(self, cycle: int, s: int, idx: int, enable: int) -> None:
        prm = self.prm
        # quantities the RTL computes in the steps before the commit
        d = (s - self.s_last) % TIME_MOD
        dbig = d >= D_MAX
        e = ((d % (1 << 17)) << FT) - self.tau - (self.p_acc >> (FP - FT))
        ebig = not (-(E_BIG << FT) <= e < (E_BIG << FT))
        thr = self.p_acc >> (FP - FT + prm.e_lock_sh)
        elock = e > thr or e < -thr
        kp = self.kp
        ki = 2 * kp + prm.ki_ofs
        kterm = e >> kp
        iterm = (e << (FP - FT)) >> ki
        tau_n = kterm - e
        p_n = self.p_acc + iterm
        p_bad = not ((P_MIN << FP) <= p_n < (P_MAX << FP))
        diff = (s - self.t0) % TIME_MOD
        init_ok = (P_MIN << prm.init_log2) <= diff < (P_MAX << prm.init_log2)
        idx_ok = idx == (self.n_last + 1) % 256

        if self.req or self.mode == IDLE:
            self._start_init(s)
        elif self.mode == INIT:
            if not idx_ok:
                self._start_init(s)
            elif self.init_cnt == (1 << prm.init_log2) - 1:
                if init_ok:
                    self.mode = TRACK
                    self.p_acc = diff << (FP - prm.init_log2)
                    self.tau = 0
                    self.kp = prm.kp_first
                    self.dwell = self._dwell_load(prm.kp_first)
                    self.locked_r = 0
                    self.bad = 0
                    self.good = 0
                else:
                    self._start_init(s)
            else:
                self.init_cnt += 1
        else:  # TRACK
            if (not idx_ok) or dbig or ebig or p_bad:
                self._start_init(s)
            else:
                self.tau = tau_n
                self.p_acc = p_n
                rewiden = False
                good_n = 0 if elock else min(self.good + 1, prm.good_n)
                if self.locked_r and elock:
                    if self.bad == prm.bad_n - 1:
                        rewiden = True
                    else:
                        self.bad += 1
                else:
                    self.bad = 0
                if rewiden:
                    self.kp = prm.kp_first
                    self.dwell = self._dwell_load(prm.kp_first)
                    self.bad = 0
                    self.locked_r = 0
                else:
                    if not elock:  # the gear only advances on good samples
                        if self.dwell == 0:
                            if self.kp < prm.kp_last:
                                self.kp += 1
                                self.dwell = self._dwell_load(self.kp)
                        else:
                            self.dwell -= 1
                    if not self.locked_r:
                        self.locked_r = int(self.kp >= prm.lock_kp and good_n == prm.good_n)
                self.good = good_n
                if self.kp == prm.kp_last and self.max_gear_cycle is None:
                    self.max_gear_cycle = cycle
        self.n_last = idx
        self.s_last = s
        if not enable:
            self._disable()

    def _disable(self) -> None:
        self.mode = IDLE
        self.locked_r = 0
        self.req = 0
        self.bad = 0
        self.good = 0

    # ---- position (out_tick snapshot -> rd_valid) -----------------------
    def snapshot(self, t_o: int) -> tuple:
        return (self.mode, self.s_last, self.tau, self.p16, self.n_last, t_o)

    def position(self, snap: tuple) -> tuple[int, int, bool]:
        """Returns (rd_idx, rd_frac, range_error)."""
        prm = self.prm
        mode, s_last, tau, p16, n_last, t_o = snap
        fb = ((n_last - prm.delay) % 256, 0, False)
        if mode != TRACK:
            return fb
        dt = (t_o - s_last) % TIME_MOD
        delta = ((dt % (1 << 17)) << FT) - tau
        n = (delta >> (FT - FD)) + p16
        if dt >= D_MAX or n < 0 or n >= (p16 << 5):
            return (fb[0], 0, True)
        q = divide_restoring(n, p16)
        q_int = q >> FRAC_W
        if q_int >= prm.q_lim:
            return (fb[0], 0, True)
        return ((n_last - 1 - prm.delay + q_int) % 256, q & ((1 << FRAC_W) - 1), False)

    # ---- event-driven run ------------------------------------------------
    def run(self, samples, ticks, enables=((0, 1),)) -> list[RdOut]:
        """Simulate.

        samples: iterable of (edge, s_time, s_idx)   -- edge at which s_valid is sampled
        ticks:   iterable of (edge, timebase)         -- edge at which out_tick is sampled
        enables: iterable of (edge, level)            -- enable level from that edge on
                 (before the first entry enable is '0')
        """
        prm = self.prm
        en_c = [c for c, _ in enables]
        en_v = [v for _, v in enables]

        def en_at(c: int) -> int:
            i = bisect.bisect_right(en_c, c) - 1
            return en_v[i] if i >= 0 else 0

        # priorities at one edge: snapshot(0) commit(1) div-done(2) enable(3) latches(4)
        heap: list = []
        seq = 0
        for c, s, i in samples:
            heap.append((c, 4, seq, ("S", s, i)))
            seq += 1
        for c, tb in ticks:
            heap.append((c, 0, seq, ("O", tb)))
            seq += 1
        for c, v in enables:
            heap.append((c, 3, seq, ("E", v)))
            seq += 1
        heapq.heapify(heap)
        upd_busy_until = -1
        div_busy_until = -1
        out: list[RdOut] = []
        while heap:
            c, pri, _, ev = heapq.heappop(heap)
            kind = ev[0]
            if kind == "S":
                if c > upd_busy_until:
                    upd_busy_until = c + prm.l_upd
                    heapq.heappush(heap, (upd_busy_until, 1, seq, ("C", ev[1], ev[2])))
                    seq += 1
            elif kind == "O":
                if c > div_busy_until:
                    div_busy_until = c + prm.l_div
                    heapq.heappush(heap, (div_busy_until, 2, seq, ("D", self.snapshot(ev[1]), c)))
                    seq += 1
            elif kind == "C":
                self.commit(c, ev[1], ev[2], en_at(c))
            elif kind == "D":
                snap = ev[1]
                rd_idx, rd_frac, err = self.position(snap)
                if err and snap[0] == TRACK:
                    self.req = 1
                if not en_at(c):
                    self._disable()
                out.append(RdOut(c, ev[2], snap[5], rd_idx, rd_frac, self.locked, self.p16, self.kp))
            elif kind == "E":
                if not ev[1]:
                    self._disable()
        return out


# ======================================================================
# Stimulus generation and analysis (same conventions as the VHDL testbench)
# ======================================================================

@dataclass
class Source:
    """Ideal input-sample source. Times are in clock edges (floating point)."""

    fs: float                    # nominal input rate (Hz)
    ppm: float = 0.0             # source offset
    jitter_ns: float = 0.0       # RMS Gaussian jitter on each timestamp
    t_first: float = 1000.25     # true time of sample 0 (edge units)
    latency: int = 300           # s_valid edge = ceil(true time) + latency
    clk_hz: float = CLK_HZ
    steps: list = field(default_factory=list)   # [(sample_k, new_ppm)] rate steps

    def times(self, n: int) -> np.ndarray:
        """True times of samples 0..n-1 (piecewise-linear for rate steps)."""
        k = np.arange(n, dtype=np.float64)
        per = self.clk_hz / (self.fs * (1 + self.ppm * 1e-6))
        t = self.t_first + k * per
        for ks, ppm in self.steps:
            per2 = self.clk_hz / (self.fs * (1 + ppm * 1e-6))
            m = k >= ks
            t[m] = (self.t_first + ks * per) + (k[m] - ks) * per2
            per = per2
            # subsequent steps measured from this segment
        return t

    def position(self, c: np.ndarray, n: int) -> np.ndarray:
        """Ideal continuous sample index p at edge(s) c."""
        t = self.times(n)
        return np.interp(c, t, np.arange(n, dtype=np.float64), left=np.nan, right=np.nan)


def make_stimulus(src: Source, duration_s: float, tb0: int = 0, tick_phase: int = 5,
                  seed: int = 1, drop: tuple | None = None):
    """Return (samples, ticks, truth) for model.run.

    samples: (edge, s_time, s_idx); timestamps = tb0 + round(true + jitter) mod 2^32
    ticks:   (edge, timebase) every OUT_DIV edges
    drop:    (k0, k1): samples k0..k1-1 are not delivered (dropout)
    """
    n_cyc = int(duration_s * src.clk_hz)
    per = src.clk_hz / src.fs
    n = int(n_cyc / per * 1.01) + 64
    t = src.times(n)
    rng = np.random.default_rng(seed)
    jit = rng.standard_normal(n) * (src.jitter_ns * 1e-9 * src.clk_hz) if src.jitter_ns else np.zeros(n)
    st = np.floor(t + jit + 0.5).astype(np.int64)
    edge = np.ceil(t).astype(np.int64) + src.latency
    keep = edge < n_cyc
    if drop is not None:
        k = np.arange(n)
        keep &= ~((k >= drop[0]) & (k < drop[1]))
    samples = [(int(edge[k]), int((tb0 + st[k]) % TIME_MOD), k % 256) for k in np.nonzero(keep)[0]]
    ticks = [(c, (tb0 + c) % TIME_MOD) for c in range(tick_phase, n_cyc, OUT_DIV)]
    return samples, ticks, (t, n)


def position_errors(outs: list[RdOut], src_t: np.ndarray, delay: int) -> np.ndarray:
    """Error of rd_idx + rd_frac/2^24 against p(t_o) - delay, in samples (wrapped)."""
    c = np.array([o.tick_cycle for o in outs], dtype=np.float64)
    ideal = np.interp(c, src_t, np.arange(len(src_t), dtype=np.float64), left=np.nan, right=np.nan) - delay
    est = np.array([o.rd_idx + o.rd_frac / 2.0**FRAC_W for o in outs])
    return (est - ideal + 128.0) % 256.0 - 128.0


def sideband_db(err_rms_samples: float, fs: float, f_tone: float = 20e3) -> float:
    """Jitter sideband level of a tone, relative to the tone: 20 log10(2 pi f sigma_t)."""
    sigma_t = err_rms_samples / fs
    return 20 * math.log10(2 * math.pi * f_tone * sigma_t) if sigma_t > 0 else -math.inf


def loop_response(kp: int, ki: int, f: np.ndarray, fs: float) -> np.ndarray:
    """|H| from timestamp jitter to the estimated sample time (linear alpha-beta loop)."""
    a, b = 2.0**-kp, 2.0**-ki
    z = np.exp(2j * np.pi * f / fs)
    # T_k = T_{k-1} + P_{k-1} + a e_k ; P_k = P_{k-1} + b e_k ; e_k = s_k - T_{k-1} - P_{k-1}
    # => H(z) = (a z^2 + (b - a) z) / (z^2 + (a + b - 2) z + (1 - a))
    return np.abs((a * z**2 + (b - a) * z) / (z**2 + (a + b - 2) * z + (1 - a)))


def corner_hz(kp: int, ki: int, fs: float) -> tuple[float, float]:
    """(-3 dB frequency, peak gain in dB) of the jitter transfer."""
    f = np.logspace(-3, math.log10(fs / 2), 20000)
    h = loop_response(kp, ki, f, fs)
    i = np.nonzero(h < 10 ** (-3 / 20))[0][0]
    return float(f[i]), float(20 * np.log10(h.max()))


@dataclass
class RunResult:
    lock_ms: float | None
    max_err_locked: float
    rms_final: float
    sideband_db: float
    final_gear_ms: float | None
    n_unlock: int
    outs: list
    err: np.ndarray


def run_case(fs: float, ppm: float = 0.0, jitter_ns: float = 2.0, duration_s: float = 0.2,
             prm: TrackParams = TrackParams(), tb0: int = 0, seed: int = 1, steps=(),
             drop=None, enable_at: int = 200, final_skip_s: float | None = None,
             latency: int = 300) -> RunResult:
    src = Source(fs, ppm, jitter_ns, latency=latency, steps=list(steps))
    samples, ticks, (t, n) = make_stimulus(src, duration_s, tb0=tb0, seed=seed, drop=drop)
    m = TrackModel(prm)
    outs = m.run(samples, ticks, enables=[(enable_at, 1)])
    err = position_errors(outs, t, prm.delay)
    locked = np.array([o.locked for o in outs], dtype=bool)
    lock_ms = None
    if locked.any():
        lock_ms = (outs[int(np.argmax(locked))].cycle - enable_at) / CLK_HZ * 1e3
    max_err = float(np.nanmax(np.abs(err[locked]))) if locked.any() else math.nan
    fg_ms = None if m.max_gear_cycle is None else m.max_gear_cycle / CLK_HZ * 1e3
    # steady state: after the final gear has run for final_skip_s (default 4 time constants)
    rms = math.nan
    if m.max_gear_cycle is not None:
        if final_skip_s is None:
            final_skip_s = 4 * 2.0 ** (prm.kp_last + 1) / fs
        c0 = m.max_gear_cycle + final_skip_s * CLK_HZ
        sel = np.array([o.cycle > c0 for o in outs]) & locked & ~np.isnan(err)
        if sel.sum() > 100:
            rms = float(np.std(err[sel]))
    n_unlock = int(np.sum(np.diff(locked.astype(int)) < 0))
    return RunResult(lock_ms, max_err, rms, sideband_db(rms, fs), fg_ms, n_unlock, outs, err)


def report() -> None:
    prm = TrackParams()
    print("asrc_track model report (defaults: kp %d..%d, ki = 2kp+%d, dwell 2^(kp+%d), lock at kp>=%d)"
          % (prm.kp_first, prm.kp_last, prm.ki_ofs, prm.dwell_ofs, prm.lock_kp))
    print("latency: update commit %d clocks after s_valid, rd_valid %d clocks after out_tick"
          % (prm.l_upd, prm.l_div))
    print("\nJitter transfer (timestamp -> read position), -3 dB corner / peaking:")
    for fs in (32e3, 44.1e3, 48e3, 96e3):
        row = []
        for kp in (prm.kp_first, prm.lock_kp, prm.kp_last):
            fc, pk = corner_hz(kp, 2 * kp + prm.ki_ofs, fs)
            row.append("kp=%2d: %8.2f Hz (+%.1f dB)" % (kp, fc, pk))
        print("  fs=%6.0f  " % fs + "   ".join(row))
    print("\nAcquisition and steady state (2 ns RMS source jitter + timestamp rounding):")
    print("  fs      ppm   lock[ms]  final gear[ms]  max|err| locked  RMS err [samples]  [clk]   20 kHz sideband")
    for fs in (32e3, 44.1e3, 48e3, 96e3):
        for ppm in (-1000, 0, 1000):
            dur = 4 * 2.0 ** (prm.kp_last + prm.dwell_ofs) / fs + 0.05
            r = run_case(fs, ppm, 2.0, duration_s=dur)
            print("  %6.0f %+5d  %7.2f  %10.1f  %12.2e    %12.3e   %7.4f   %6.1f dB"
                  % (fs, ppm, r.lock_ms, r.final_gear_ms, r.max_err_locked, r.rms_final,
                     r.rms_final * CLK_HZ / fs, r.sideband_db))
    print("\nTimestamp rounding near an integer period (48 kHz source, clock/2048 * (1 + ppm)):")
    print("  the rounding error repeats at |ppm| * 1e-6 * 2048 * fs Hz; inside the loop bandwidth")
    print("  it is not filtered. RMS error [clk] / 20 kHz sideband [dB]:")
    print("  ppm from integer      jitter 0          0.5 ns            2 ns")
    dur = 4 * 2.0 ** (prm.kp_last + prm.dwell_ofs) / 48e3 + 0.05
    for ppm in (0.0, 0.003, 0.01, 0.03, 0.1, 1.0, 35.0):
        row = []
        for jit in (0.0, 0.5, 2.0):
            r = run_case(48e3, ppm, jit, duration_s=dur)
            row.append("%7.4f / %6.1f" % (r.rms_final * 2048, r.sideband_db))
        print("  %8.3f          %s" % (ppm, "   ".join(row)))
    print("\nRate steps in the final gear (2 ns jitter):")
    for fs, p0, p1 in ((32e3, 1000, -1000), (44.1e3, 20, 25), (48e3, 0, 500), (96e3, -1000, 1000)):
        fg = ((1 << prm.init_log2)
              + sum(1 << (k + prm.dwell_ofs) for k in range(prm.kp_first, prm.kp_last))) / fs
        ks = int((fg + 0.02) * fs)
        r = run_case(fs, p0, 2.0, duration_s=fg + 0.12, steps=[(ks, p1)])
        ev = Source(fs, p0).times(ks + 1)[ks] / CLK_HZ          # true time of the step
        lk = np.array([o.locked for o in r.outs])
        cyc = np.array([o.cycle for o in r.outs])
        d = np.diff(lk)
        rises, falls = cyc[1:][d > 0], cyc[1:][d < 0]
        rises, falls = rises[rises > ev * CLK_HZ], falls[falls > ev * CLK_HZ]
        print("  %6.0f Hz %+5d -> %+5d ppm: unlocked %s ms after the step, relocked %s ms after;"
              " max |err| while locked %.4f sample"
              % (fs, p0, p1, [round(float(x - ev * CLK_HZ) / CLK_HZ * 1e3, 2) for x in falls],
                 [round(float(x - ev * CLK_HZ) / CLK_HZ * 1e3, 2) for x in rises],
                 float(np.nanmax(np.abs(r.err[lk.astype(bool)])))))
    print("\nOther final gears (G_KP_LAST), 2 ns jitter; worst of ppm in (-1000, -300, +450, +1000):")
    for kpl in (12, 13, 14):
        pk = TrackParams(kp_last=kpl)
        for fs in (32e3, 48e3):
            fc, _ = corner_hz(kpl, 2 * kpl + pk.ki_ofs, fs)
            dur = 4 * 2.0 ** (pk.kp_last + pk.dwell_ofs) / fs + 0.05
            rs = [run_case(fs, ppm, 2.0, duration_s=dur, prm=pk) for ppm in (-1000, -300, 450, 1000)]
            r = max(rs, key=lambda x: x.rms_final)
            print("  kp_last=%d fs=%6.0f: corner %.2f Hz, final gear after %.0f ms, RMS %.4f clk, "
                  "sideband %.1f dB" % (kpl, fs, fc, r.final_gear_ms, r.rms_final * CLK_HZ / fs,
                                        r.sideband_db))


if __name__ == "__main__":
    report()
