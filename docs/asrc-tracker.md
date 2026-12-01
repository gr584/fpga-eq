# asrc_track — ASRC rate and phase tracker

Implementation notes for `rtl/track/asrc_track.vhd`. The interface and requirements
are in [rx-asrc-design.md](rx-asrc-design.md#asrc_track-rtltrackasrc_trackvhd--rate-and-phase-tracker).
The bit-exact reference is [model/track_model.py](../model/track_model.py)
(`uv run python -m model.track_model` prints every number quoted below).

Status 2026-11-30: RTL, model, VUnit testbench (GHDL + NVC, bit-exact against the
model) and Quartus check done. Not yet run against the real `spdif_rx` /
`asrc_datapath` (system integration is a separate part).

## What it computes

At each `out_tick` (timebase value `t_o`) it outputs

    rd_idx + rd_frac / 2^24 = p(t_o) - G_DELAY      (mod 256)

where `p(t)` is the continuous input-sample index defined by the timestamps
(`s_idx = n mod 256` written at `s_time`). `rd_valid` rises exactly **33 clocks**
after the `out_tick` edge.

## Algorithm

A 2nd-order (type II) DPLL on the input timestamps, kept relative to the newest
raw timestamp `s_last` so that every quantity is narrow and the 32-bit timebase
wrap is invisible (all timebase arithmetic is modular subtraction of nearby values).

State: `s_last` (raw timestamp of the newest sample), `n_last` (its index),
`tau` = estimated true time of that sample minus `s_last` (Q10.24 clocks),
`p_acc` = period estimate (UQ12.40 clocks).

Per input sample (time `s`, index `n`):

    d      = s - s_last                         32-bit modular; must be < 2^15
    e      = d - tau - P                        Q.24: arrival minus prediction
    tau'   = floor(e / 2^kp) - e                (= T_pred + Kp*e - s)
    p_acc' = p_acc + floor(e * 2^16 / 2^ki)     ki = 2*kp + G_KI_OFS

i.e. `T_hat += P_hat + Kp*e`, `P_hat += Ki*e` with `Kp = 2^-kp`, `Ki = 2^-(2kp+1)`
(damping ~0.71, +2.1 dB jitter peaking). Gains are powers of two applied by a serial
shifter: **no multipliers**.

Per output tick:

    N  = (t_o - s_last) - tau + P16             Q.16 clocks (time since T_hat, plus one period)
    Q  = floor(N * 2^24 / P16)                  29-step restoring divider (5 int + 24 frac bits)
    rd = n_last - 1 - G_DELAY + Q / 2^24

so `p(t_o) = n_last + (t_o - T_hat) / P_hat`. `P16` is the period truncated to 16
fraction bits (relative error < 3e-8; position error < 1e-6 sample). The divider
needs no reciprocal state: 2048 clocks per output leave plenty of time, and one
division per tick (29 clocks) keeps `rd_valid` latency fixed.

### Acquisition and gear shifting

1. `enable = '1'`, first sample: start INIT, remember `t0`.
2. After `2^G_INIT_LOG2` = 16 consecutive intervals: `P = (s - t0) / 16`, `tau = 0`,
   TRACK with `kp = G_KP_FIRST` = 2 (corner ~3 kHz at 48 kHz).
3. Gear `kp` lasts `2^(kp + G_DWELL_OFS)` good samples, then `kp += 1`, up to
   `G_KP_LAST` = 13. The gear only advances on good samples.
4. `locked` rises once `kp >= G_LOCK_KP` (6) and the last `G_GOOD_N` (16) samples
   were good. Good = `|e| <= P / 2^G_E_LOCK_SH` (= P/256, 0.0039 sample).

Lock arrives 5.4 ms (48 kHz), 5.8 ms (44.1), 8.0 ms (32), 2.7 ms (96) after the first
sample, at any ppm. The final gear is reached after 683 ms (48 kHz) / 1024 ms
(32 kHz); the position is already accurate long before that.

### Loss of lock, overrun/underrun, restarts

| Condition (checked per sample or per tick) | Action |
|---|---|
| `G_BAD_N` (2) bad samples in a row while locked | unlock, back to gear `G_KP_FIRST` (state kept) |
| `s_idx /= n_last + 1` (sample lost, buffer restarted) | restart INIT from this sample |
| `\|e\| >= 512` clocks, interval `>= 2^15` clocks, period outside 512..4095 | restart INIT |
| Read point would leave the safe window: `Q` integer part `>= Q_LIM` or `N < 0` or `t_o - s_last >= 2^15` | output the fallback `n_last - G_DELAY` (frac 0), raise a recentre request: `locked` drops at once, the next sample restarts INIT |
| `enable = '0'` | IDLE, unlocked, at once |

`Q_LIM = min(32, G_DELAY + 1 - G_MARGIN)`. The output is always in
`[n_last - 1 - G_DELAY, n_last - G_MARGIN]`. So with `G_MARGIN` = interpolator
`N/2` = 26 the newest tap `x[rd_idx + 26]` has always been written, and the oldest
(`rd_idx - 25 >= n_last - 66`) has not been overwritten. While not in TRACK, the
output is the fallback `n_last - G_DELAY` (frac 0). It is still inside written data
but frozen, and the system mutes on `locked = '0'` anyway. Restarted, the position is
recomputed from the newest timestamps, which re-centres the read point.

Accepted periods 512..4095 clocks: 24 kHz .. 192 kHz in timestamps. 176.4/192 kHz
inputs never reach the tracker (`spdif_rx` reports them as unsupported).

## Generics

| Generic | Default | Meaning |
|---|---|---|
| `G_DELAY` | 40 | read point behind `p(t_o)`, input samples (spec). `asrc_coef_pkg.ASRC_DELAY` recommends 36 |
| `G_KP_FIRST` | 2 | widest gear |
| `G_KP_LAST` | 13 | final gear: -3 dB 0.90 / 1.25 / 1.36 / 2.71 Hz at 32 / 44.1 / 48 / 96 kHz |
| `G_KI_OFS` | 1 | `ki = 2 kp + G_KI_OFS` |
| `G_LOCK_KP` | 6 | lowest gear in which `locked` may rise |
| `G_DWELL_OFS` | 2 | gear `kp` lasts `2^(kp+G_DWELL_OFS)` samples (simulation: 1) |
| `G_INIT_LOG2` | 4 | initial period from 16 intervals |
| `G_MARGIN` | 26 | = interpolator taps N/2 |
| `G_E_LOCK_SH` | 8 | bad sample: `\|e\| > P/256` |
| `G_BAD_N` | 2 | bad samples in a row that unlock |
| `G_GOOD_N` | 16 | good samples in a row needed to lock |

Simulation may shorten the schedule with `G_KP_LAST = 10, G_DWELL_OFS = 1`.

## Latency, hardware

- Update: a sample is captured on `s_valid`. The state commits **35 clocks** later
  (`8 + 2*G_KP_LAST + G_KI_OFS`). A second `s_valid` inside that window would be
  ignored; samples are >= 1000 clocks apart.
- Position: snapshot at the `out_tick` edge, `rd_valid` 33 clocks later.
- One clock per step: each step is a single add, compare or 1-bit shift.
- Quartus Prime Lite 25.1, 10M08SAU169C8G, standalone with virtual pins:
  **1,263 LEs, 807 registers, 0 multipliers, 0 memory bits**; Fmax **123.7 MHz** at
  slow 1200 mV 85 °C (slack 2.1 ns at 98.3 MHz). Worst paths are the 42-bit `e`
  versus threshold compare and the 33-bit divider subtract.

## Performance (Python model, bit-exact with the RTL)

Source: ideal at `fs (1 + ppm)`, timestamps rounded to the clock, plus 2 ns RMS
Gaussian jitter. Error = `rd - (p(t_o) - G_DELAY)`. RMS is in the final gear after
it settles; sideband = `20 log10(2 pi 20 kHz sigma_t)`.

| fs | ppm | lock [ms] | max \|err\| locked [sample] | RMS [clk] | 20 kHz sideband |
|---|---|---|---|---|---|
| 32000 | -1000 / 0 / +1000 | 8.0 | 7.3e-5 | 0.0023 / 0.0010 / 0.0034 | -110.5 / -117.6 / -107.2 dB |
| 44100 | -1000 / 0 / +1000 | 5.8 | 5.0e-5 | 0.0016 / 0.0028 / 0.0025 | -113.8 / -109.0 / -109.8 dB |
| 48000 | -1000 / 0 / +1000 | 5.35 | 1.1e-4 | 0.0024 / 0.0011 / 0.0021 | -110.3 / -117.1 / -111.6 dB |
| 96000 | -1000 / 0 / +1000 | 2.7 | 2.2e-4 | 0.0019 / 0.0012 / 0.0018 | -112.5 / -116.5 / -112.6 dB |

Why `G_KP_LAST = 13` and not 12: the white-noise floor is about
`0.35 clk * sqrt(Kp/2)`, where 0.35 clk = 2 ns jitter plus rounding. That gives
-106 dB at kp 12 and -109 dB at kp 13. On top of it, the rounding error forms beat
patterns that the loop's 20 dB/decade roll-off only partly removes. Worst of
ppm in {-1000, -300, +450, +1000}:

| G_KP_LAST | corner 32 / 48 kHz | worst sideband 32 kHz | worst sideband 48 kHz |
|---|---|---|---|
| 12 | 1.81 / 2.71 Hz | -100.0 dB | -104.5 dB |
| **13** | **0.90 / 1.36 Hz** | **-107.2 dB** | **-110.3 dB** |
| 14 | 0.45 / 0.68 Hz | -111.8 dB | -109.0 dB |

Rate steps while in the final gear: ±1000 ppm or +500 ppm steps unlock within
0.2 ms and relock within 8 ms. A 5 ppm step (44.1 kHz, +20 → +25 ppm) unlocks
after 18 ms (phase error > P/256) and relocks 23 ms after the step. Slow drift
does not unlock: the type II loop's steady error for a frequency ramp stays below
the threshold up to ~1 ppm/s at 32 kHz, ~1.4 ppm/s at 48 kHz.

### Known limitation: clock ratio within ~0.1 ppm of an integer period

When the input period is within ~0.1 ppm of a whole number of clocks (48 kHz source
vs 98.304 MHz / 2048 = 48 kHz), the rounding error of successive timestamps is not
noise. It is a sawtooth repeating at `|Δppm| · 1e-6 · 2048 · fs` Hz, below the
loop corner, so it passes into the read position. 48 kHz model, sideband:

| ppm from integer | no jitter | 0.5 ns | 2 ns |
|---|---|---|---|
| 0 (exactly integer) | -inf | -inf | -117 dB |
| 0.003 | -70 dB | -72 dB | -82 dB |
| 0.01 | -71 dB | -71 dB | -77 dB |
| 0.1 | -91 dB | -91 dB | -98 dB |
| 1 | -111 dB | -110 dB | -109 dB |

The modulation is a sub-Hz wow (sidebands < 1 Hz from the tone, peak ±~2.5 ns).
It is inaudible but shows in a jitter number. It only happens while the two
crystals happen to be within 0.1 ppm of each other. A loop setting cannot fix it,
because the information is lost at the rounding. The fix belongs in `spdif_rx`:
timestamps with sub-clock resolution, e.g. averaging the timestamps of several
transitions in a frame that sit at different UI offsets. Source jitter of a few ns
(real optical receivers) helps as dither.

## Tests

- `uv run pytest model/tests/test_track_model.py` (29 tests, ~16 s). Covers: divider =
  floor division, lock < 30 ms with |err| < 0.01 for 32/44.1/48/96 kHz × ±1000 ppm,
  final-gear sideband < -104 dB at 6 rate/ppm points, jitter corner, timebase wrap
  transparency, fixed `rd_valid` latency, rate steps, dropout (unlock, read point
  frozen and >= `G_MARGIN` behind the newest sample, relock), enable toggling,
  timing jump, index discontinuity, out-of-range rates never lock.
- VUnit `sim/tb/track/tb_asrc_track.vhd` + `vunit_cfg.py` (17 configurations; run with
  `EQ_PARTS=track uv run python sim/run.py`, and `VUNIT_SIMULATOR=nvc`). The testbench
  computes the ideal `p(t_o) - G_DELAY` in real arithmetic and checks |err| < 0.01
  whenever `locked`. It also checks lock within 30 ms of the reference event,
  `rd_valid` latency, and that the read point stays inside the written window.
  Every run's inputs and outputs are replayed through `model/track_model.py` in a
  post_check: **bit-exact** (`rd_idx`, `rd_frac`, `locked`, `period`, edge of every
  `rd_valid`). Scenarios:
  - `track`: 32 / 44.1 / 48 kHz at ±1000 ppm and 96 kHz at 0 ppm with hardware gears
    into the final gear. Steady-state RMS < 80 ps is required; 7.6–20 ps is
    measured over a 100 ms window. Also a fast-gear run, and a 2^32 timebase wrap
    while tracking.
  - `enable_toggle`: enable low for 1 ms, unlock within 3 clocks, relock.
  - `rate_step`: steps in the final gear.
  - `dropout`: 40 samples missing (underrun), unlock and relock.
  - `phase_jump`: timestamps jump by 2000 clocks or by 100 clocks.
  - `idx_skip`: buffer index jumps by 5 (overrun/restart).

## Integration notes

- `s_valid` must follow its `s_time` by less than about `G_DELAY - G_MARGIN - 2`
  sample periods (12 with 40/26, 8 with 36/26), or the read point would sit too
  close to the newest sample and the tracker would keep re-centring. For the 2:1
  decimator, use the `in_time` of the **newest** input frame of each output (the
  filter's group delay then only shifts the audio, harmlessly), not the centre frame.
- `timebase` is sampled only at `out_tick`; `s_time` and `timebase` must come from the
  same free-running counter.
- A constant latency in `frame_time` (rx) only shifts `p` and is harmless.
