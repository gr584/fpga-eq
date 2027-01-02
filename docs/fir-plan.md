# FIR room and speaker correction: research and plan

Status: research and plan, 2026-12-13. Built since: steps F0, F2 and F7 to F10 (2026-12-27, F10 without the latency check; [work plan](#10-work-plan)). The plan draws on five research tracks (FPGA architecture, correction DSP, measurement, lip sync, and integration/control/testing) and on three reviews of the first draft. It replaces the rough FIR budget that the Cmod A7 transition plan (now [cmoda7-board.md](cmoda7-board.md), which points here for the FIR) had in its Phase 3. The detailed spec is [eq-fir-design.md](eq-fir-design.md) (step F0, 2026-12-26, with the user's decisions on §11 questions 1, 3, 4, 5 and 18). **Where the two differ, the spec wins**; it lists the [differences](eq-fir-design.md#11-differences-from-the-plan).

**unverified** marks facts that come from memory, from forums, or from sources that could not be read in full. Every number has its derivation in the text or in a table. Numbers marked "computed" were checked with numpy/scipy for this plan on 2026-12-13.

## Contents

1. [Summary of decisions](#1-summary-of-decisions)
2. [Requirements](#2-requirements)
3. [Correction approach](#3-correction-approach)
4. [Lip sync and latency budget](#4-lip-sync-and-latency-budget)
5. [FPGA architecture](#5-fpga-architecture)
6. [Measurement and test-generator tooling](#6-measurement-and-test-generator-tooling)
7. [Design pipeline on the PC](#7-design-pipeline-on-the-pc)
8. [Control path](#8-control-path)
9. [Verification](#9-verification)
10. [Work plan](#10-work-plan)
11. [Open questions and decisions for the user](#11-open-questions-and-decisions-for-the-user)
12. [Sources](#12-sources)

---

## 1. Summary of decisions

- **Chain order:** S/PDIF receiver → ASRC (48 kHz) → **FIR → IIR** → `spdif_tx`.
  - The FIR takes the exact 24-bit ASRC samples. It writes its result, unrounded, into the IIR's 48-bit node 0 (sample × 2^20, ±16 FS = +24 dB).
  - The IIR's final rounding and saturation to 24 bits stay the only ones in the chain.
  - This reverses the "FIR after the IIR" note in [eq-iir-design.md](eq-iir-design.md) §9.
- **Who corrects what:**
  - **IIR calibration stages** (minimum phase, written by the PC tool, at most 12 of the 32 per channel): room-mode cuts and the subsonic high-pass.
  - **IIR user stages** (at least 20 of the 32): house curve and tone. A default house-curve preset ships with every calibration.
  - **FIR:**
    - magnitude correction toward a neutral target (designed in the log domain, exactly unity outside the band);
    - the crossover's excess phase;
    - optionally, linearization of the woofer high-pass phase from about 100 Hz up. That high-pass is *minimum* phase, so this is a deliberate linear-phase target, not an excess-phase inverse (§3.3);
    - L/R time and level alignment, with fractional precision.
  - The FIR is designed against the measured response multiplied by the **bit-exact, quantized** IIR calibration stages.
- **Filter size:** **8,192 taps per channel** (170.7 ms).
- **Latency:**
  - **The latency is a per-calibration constant, not a build constant.** The peak sits at D_c per channel; D_c is carried in the IIR bank image and also sets the delay tap.
  - **Default latency class D = 1,024 samples (21.33 ms)**, which gives a box total of 1,066 samples = **22.21 ms** at 48 kHz (0.85 ms today).
  - Smaller classes: 512 (11.54 ms total) and 256 (6.21 ms total). The class drops after F12 if the A/B test (§3.3) finds no gain from LF phase linearization, or if lip sync needs it (§4). A class change needs no rebuild.
- **Formats:**

  | Quantity | Format |
  |---|---|
  | Samples | 24 bits |
  | Coefficients | **18-bit Q1.17, no exponent**. The host normalizes each FIR to max\|H_FIR\| < 1, which guarantees \|h[n]\| < 1 |
  | Products | 24 × 18 |
  | Accumulation | exact, in 48 bits |
  | Overflow rule | Σ\|h\| < 16 per channel, checked by the host and again by the FPGA at seal time, so node 0 cannot overflow |
  | Coefficient error | −74.0 dB rms, about −64 dB max, relative to max\|H_FIR\| (computed) |

- **Engine:**
  - Direct form, 16 lanes in lockstep (one 1,024-tap segment of one channel each). Both coefficient banks are resident and **both are always computed**.
  - Clock: 90.625 MHz, the one existing clock domain. The MAC run takes 1,024 of the 1,888 clocks per sample. Processing latency becomes 2 output periods instead of 1 (+20.8 µs).

  | Resource | FIR | Whole design | Free |
  |---|---|---|---|
  | DSP48E1 | 32 | **48 of 90** | 42 |
  | Block RAM tiles | 27 | **36.5 of 50** | 13.5 |

- **Changes:**
  - Each IIR bank gets its **own node 0**, fed from a selectable source: FIR bank 0, FIR bank 1, or "DLY" (x[n−D_c]). The IIR's existing clear, warm-up and linear crossfade then switch the complete old chain to the complete new chain.
  - The deviation from the ideal transition is the warm-up residue, ≤ −100 dBFS at an 80 dB warm-up. A commit that changes the source must use clear plus that warm-up.
  - The FIR itself needs no warm-up: both of its banks share one sample history.
  - "FIR off" for listening = a resident **alignment-only** FIR (an exact crossfade). DLY and the new **dry** tap (x[n−D_c], the whole-box bypass) are the safety and boot paths, and both keep the latency.
- **Control:**
  - New commands: `H` (FIR upload open), `J` (FIR words, 18-bit taps **packed**, 16 taps in 9 words) and `Z` (seal: CRC-32 plus the Σ|h| check).
  - `A` gains a FIR-source field, so one `X` commits IIR + FIR + preamp + D_c atomically. `Y` gains a tap code (chain / dry / FIR only).
  - Status format 9 (now 10: the stored lock losses took 9 on 2026-12-26; [eq-fir-design.md](eq-fir-design.md#9-status-format-10)): the FIR's and the generator's fields after format 8's (§8.3). Formats 6 (the board sensors in the record, no `V` command), 7 (their minimum, average and maximum, the PLL's lock) and 8 (32-bit error, frame, command and commit counters) were built ahead of the FIR on 2026-12-24.
  - A FIR upload is 9,218 frames = **0.645 s** at 1 Mbaud. It goes into the inactive bank while audio plays.
  - Switching costs an IIR re-upload (72 ms), a warm-up from the slowest new pole (0.41–2.1 s, §8.1), and a 21 ms fade.
- **Measurement:**
  - The FPGA's generator plays a bit-exactly modelled stimulus through input 3 with the resampler bypass: a non-looping sequence L, R, L+R, L of gated 8 s sweeps.
  - The UMIK-1 records on a PC in WASAPI exclusive mode. Our Python tool deconvolves, removes the clock drift (about 0.01 ppm from the bookend sweeps) and applies the mic calibration.
  - REW is used for viewing and as a cross-check, not for the design.

---

## 2. Requirements

Derived from the user's goals and the playback chain:
- **Goals:** speaker and room correction; quality first; measurement with the UMIK-1; tooling in the test-signal generator; some flexibility on lip sync.
- **Chain:** Apple TV → TV (HDMI) → TV optical out → FPGA → AV receiver → speakers.

### 2.1 Quality

| # | Requirement | Value | Derivation / reason |
|---|---|---|---|
| Q1 | Added noise | nothing beyond today's single rounding: −149.3 dBFS (0.289 LSB rms) | FIR first, exact accumulation, no intermediate rounding (§5.3) |
| Q2 | Coefficient quantization | response error ≤ −70 dB rms and ≤ −60 dB max, relative to max\|H_FIR\|; magnitude deviation ≤ 0.1 dB wherever \|H_FIR\| ≥ −20 dB relative to its max | expected −74.0 / −64.2 dB (§5.3); at −20 dB the max error is −40 dB relative = 0.086 dB |
| Q3 | LF frequency resolution of the FIR | ≤ 7 Hz | post-peak length 8,192 − 1,024 = 7,168 taps = 149.3 ms → 6.7 Hz; modes go to the IIR (§3.1) |
| Q4 | Preset changes | no click, no mute; deviation from the ideal transition of the whole chain ≤ −100 dBFS | IIR alone: −104.4 dBFS at an 80 dB warm-up ([eq-iir-design.md](eq-iir-design.md) §7); to be recomputed in F7 with a realistic FIR and preamp |
| Q5 | Pre-ringing | the FIR's pre-peak band energy within the mask of §3.5 | pre-echo is audible; post-ringing is mostly masked |
| Q6 | Boost and protection limits | FIR ≤ +6 dB broad, ≤ +3 dB narrower than 1/3 octave, cut ≥ −15 dB; no correction boost below f_ext·2^(1/3); subsonic high-pass mandatory per §3.4 | DRC-FIR `PLMaxGain` ≈ 2; REW never boosts below the point where the response first reaches the target; woofer excursion |
| Q7 | L/R match | direct sound (FDW), 500 Hz–10 kHz, 1/3 octave: ±0.5 dB; arrival-time difference at the main seat ≤ 30 µs (about 1 cm) | below f_S, L/R is judged on the multi-position average; 10 µs (3.4 mm) cannot be measured (mic ±1 cm ≈ ±30 µs) |
| Q8 | Robustness | improves the multi-position average, and leave-one-out improves every position | §7.3 |

### 2.2 Latency

| # | Requirement | Value |
|---|---|---|
| L1 | Constant latency | the same for every preset of one calibration, for FIR off (alignment-only), during fades, after a relock and after power-up; DLY and dry within 0.5 sample (§3.6) |
| L2 | Box latency at 48 kHz | 22.21 ms (class 1,024); 11.54 ms (512); 6.21 ms (256) |
| L3 | Lip sync | electrical error at the speaker terminals E_el = (A_tv − V) + F + R: audio 0 to +30 ms late, never early. Air (2.9 ms/m) comes on top and is accepted, as with any loudspeaker. At 3 m: ≤ 38.7 ms, inside ATSC's 45 ms (§4) |

### 2.3 Control

- C1: Uploads go to the inactive bank while audio plays. Commits are CRC-checked. IIR, FIR, preamp and D_c change atomically.
- C2: Two FIRs are resident at once, for example the correction and the alignment-only filter. Switching between them needs no FIR upload: IIR image (72 ms), then warm-up (0.41–2.1 s, depending on the slowest new pole, §8.1), then the fade (21 ms).
- C3: Status shows the FIR banks' validity and CRCs, the active path (source and tap), D_A and D_B, saturation counters, peak meters, and a late-sample flag.
- C4: The XIAO stores calibrations and presets and restores them at boot. Until it does, the box plays x[n−D] (D = 1,024 by reset value) at unity gain.

### 2.4 Measurement

- M1: The stimulus is known bit-exactly at the FIR input (input 3 with the resampler bypass).
- M2: Relative L/R timing is exact up to clock drift, and the drift is removed to ≤ 0.1 ppm.
- M3: SNR ≥ 35 dB per 1/3 octave from 30 Hz to 10 kHz.
- M4: Distortion: H2+H3 < 5 % from 30 to 100 Hz and H2 < 1 % from 100 Hz to 10 kHz, at the measurement level.
- M5: 5–9 positions. The raw recordings are archived with full metadata.
- M6: Speaker-safe defaults:
  - −20 dBFS by default; above −6 dBFS refused without an override;
  - lowest sweep edge ≥ 15 Hz, with a fade-in;
  - a quiet test sweep first (§6.4).
- M7: Capture integrity: WASAPI exclusive mode, 48 kHz, 24/32-bit. The host API and format are logged. |ε| < 200 ppm; a larger value means a hidden resampler.

---

## 3. Correction approach

### 3.1 What corrects what

| FIR (measured, fixed per calibration) | IIR calibration stages (≤ 12 per channel, PC tool) | IIR user stages (≥ 20 per channel, web page) |
|---|---|---|
| Magnitude toward a *neutral* target: finer below f_S, broad above | Room-mode peaks below f_S: cuts only, f0 ≥ 20 Hz, Q ≤ 20, down to −15 dB | House curve: shelves and tilt; a default preset per calibration (§3.4 item 6) |
| Crossover excess phase, where it is consistent across positions | Subsonic high-pass (BW4), mandatory per §3.4 item 5 | Tone, loudness |
| Option A: linear-phase target for the woofer/port high-pass from about 100 Hz up (§3.3) | With bass management: identical in L and R below the AVR crossover + ½ octave, designed from L+R | Preamp: the bank's gain word |
| L/R alignment (integer part through D_c, fraction in the taps) and level | | |

**Why modes go in the IIR.**
- A mode at f0 with quality Q decays with τ = Q/(π f0), and T60 = 6.91 τ.
- For 40 Hz and Q 10: τ = 10/(π·40) = 79.6 ms, so T60 = 550 ms = 26,394 samples.
- An FIR inverse must be about as long as the ringing it cancels, which is far beyond 8k taps. That is why DRC-FIR uses 0.37–1.5 s filters.
- A minimum-phase peaking cut cancels the mode's pole pair with 5 coefficients and also shortens its decay.

**Why the house curve goes in the IIR.**
- Preferred targets differ by listener and room. Olive 2009 found a smooth downward slope with some room gain kept; the exact slope is **unverified**.
- A minimum-phase tone control on top of a corrected system is what a user expects. It changes live without touching the FIR.

**Above f_S the FIR only corrects the speaker.**
- A move of "a few tenths of a wavelength" ruins an inverse (Radlović et al.).

  | Frequency | 0.2 λ (c = 343 m/s) |
  |---|---|
  | 50 Hz | 1.37 m |
  | 100 Hz | 0.69 m |
  | 500 Hz | 14 cm |
  | 2 kHz | 3.4 cm |
  | 10 kHz | 0.7 cm |

- f_S ≈ 2000·√(T60/V). For 60 m³ and 0.4 s: 2000 × √(0.4/60) = 2000 × 0.0816 = **163 Hz**.
- Above f_S, only the direct sound is position-stable. EQ cannot fix directivity (Toole). So the target keeps the speaker's natural smoothed in-room slope above f_S and corrects only deviations from it.

### 3.2 Length versus latency

- Write the filter as h = h_min ∗ h_ph. The minimum-phase magnitude part is causal. The phase part is anticausal.
- Shift the filter so its main peak sits at D and truncate before tap 0. Then **latency = D** and **LF resolution ≈ 1/(N − D)**.
  - Linear phase forces D = (N−1)/2.
  - Mixed phase lets D be chosen freely.
  - So the record's premise "lip sync limits a linear-phase FIR to ~4k taps (43 ms)" holds only for linear phase, and is dropped.

| N | Length | Post-peak at D = 1,024 | Resolution | Cycles at 20 / 40 / 100 Hz after the peak |
|---|---|---|---|---|
| 4,096 | 85.3 ms | 64.0 ms | 15.6 Hz | 1.3 / 2.6 / 6.4 |
| **8,192** | 170.7 ms | **149.3 ms** | **6.7 Hz** | **3.0 / 6.0 / 14.9** |
| 10,240 | 213.3 ms | 192.0 ms | 5.2 Hz | 3.8 / 7.7 / 19.2 |

**What the FIR can resolve.**
- 1/b-octave smoothing needs a window of about 1/BW, with BW = f·(2^(1/2b) − 2^(−1/2b)).
- At 1/3 octave: 216 ms at 20 Hz, 108 ms at 40 Hz, 43 ms at 100 Hz.
- 149 ms therefore resolves about 1/2 octave at 20 Hz, 1/4 at 40 Hz and 1/10 at 100 Hz: enough for broad LF shaping after the modal cuts. The gates in §7.3 use these resolutions.

### 3.3 Phase: what is excess phase and what is not

| Phase component | Kind | Group delay (computed, 48 kHz) | Treatment |
|---|---|---|---|
| Crossover sum, LR4 at 2 kHz | all-pass = **excess** phase | 0.22 ms at 100 Hz, 0.26 ms at 1 kHz | corrected (parametric model fitted to the position-averaged FDW excess phase, only where positions agree within ±0.2 ms). Needs ≈ 1 ms before the peak. Its audible benefit is small (below the −0.56/+0.64 ms thresholds, Liski et al. 2021) |
| Crossover sum, LR4 at 300 Hz (3-way) | excess | 1.54 ms at 50 Hz, 1.50 ms at 300 Hz | corrected. The inverse's slowest pole decays with τ = 1/(ζω0) = 0.75 ms, so 80 dB takes 9.2 τ = 6.9 ms |
| Woofer/port high-pass, modelled as BW4 at 40 Hz | **minimum** phase: zeros at z = 1, poles inside the unit circle | 14.7 ms @40, 6.0 @60, 4.1 @70, 1.8 @100, 0.42 @200 Hz | **not touched by an excess-phase inverse.** Only option A changes it |
| Room, LF | mixed, position-dependent | — | **never inverted** |

**Option A (recommended for the first calibration): LF phase linearization.**
- The target gets linear phase (constant delay) from f_lin = 100 Hz up, faded in over 70–100 Hz.
- The FIR's phase = target phase − phase of a **parametric speaker model**: the high-pass order and corner, and the crossover all-passes. The model is fitted to the near-field or in-room minimum-phase magnitude roll-off, or taken from the user's speaker data. It is not inverted from in-room phase.
- It needs about 20 ms before the peak, so latency class 1,024. It is accepted only if it passes the pre-ringing mask (§3.5).

**Option B: crossover only.**
- Needs at most ~7 ms (the 300 Hz LR4 case, ≥ 60 dB of its inverse's pre-ring at D = 256, since 5.33 ms / 0.75 ms = 7.1 τ = 62 dB).
- So latency class 256 (box 6.21 ms).

**Decision rule.**
- Build both designs at D = 1,024 so the comparison is fair: same latency and same magnitude. Add a magnitude-only (minimum-phase) design as a third variant.
- Compare all three blind (§9.6) in F12.
- If A brings no preference over B, recalibrate at D = 256. That is no rebuild: D_c is a calibration value.

### 3.4 Magnitude design, limits, target

1. **Log-domain design.** Kirkeby regularization is used only inside the deconvolution (`meas.py`). It is not used to shape the correction, because a regularized inverse tends to 0, not to unity, as β grows: with β = 1 at |H| = 1 it gives −6.0 dB.
   - G_dB(f) = w(f) · clip(T_dB(f) − S_dB(f), −15, +6), where S is the smoothed, position-averaged response multiplied by H_cal.
   - Narrow boosts: limit G_dB − smooth_1oct(G_dB) to ≤ +3 dB.
   - w(f) = 1 inside [f_ext·2^(1/3), f_hi] and falls to 0 over 1/3 octave at each edge. So **the filter is exactly 0 dB outside the band**.
   - Then take the minimum phase (cepstrum), add the phase of §3.3, and window (§7.1).
   - Any iteration toward the target clamps to the caps after every step. The caps are re-checked on the final quantized filter.
2. **No null filling.**
   - Smooth with an envelope bias (peaks weigh more, as DRC's psychoacoustic target does).
   - Correct only dips present in the multi-position power average. The +3 dB narrow cap applies.
3. **Bands.**

   | Range | What is corrected |
   |---|---|
   | below f_ext·2^(1/3) | nothing (0 dB). f_ext = the frequency where the smoothed in-room response first falls 3 dB below the target |
   | f_ext·2^(1/3) to f_S | magnitude at the resolution of §3.2 (½ octave at 20 Hz, ¼ at 40, 1/10 at 100) |
   | f_S to 1 kHz | broad, 1/3–1/1 octave, position average |
   | 1 kHz to 12 kHz | speaker only, ≤ ±3 dB, ≥ 1/3-octave smoothing, from the position-averaged FDW responses (6 cycles), and only where the vertical positions (±10 cm) agree within ±1 dB |
   | above 12–16 kHz | nothing, or a broad tilt (mic calibration and position sensitivity) |

   - **Floor bounce.** With speaker and ear at about 1 m height and 3 m apart, the floor bounce arrives 0.61 m = 1.77 ms late. Windowing it out at 1 kHz would need < 1.8 cycles, which leaves no useful resolution. So above 1 kHz the plan relies on position averaging, smoothing and the consistency gate instead.
4. **Target.**
   - Flat from f_ext to f_S.
   - Above f_S: the natural slope, defined as a least-squares line of dB against log2 f, fitted from f_S to 10 kHz to the 1/3-octave power average. The fit is stored in the calibration.
   - L and R share target, band and smoothing.
5. **LF protection.**
   - The subsonic high-pass (BW4) is **mandatory** whenever the net gain (FIR × all IIR stages, before the preamp) below 2·f_ext is above 0 dB. Its corner is max(port tuning if known, 0.7·f_ext).
   - The design report shows the net gain below 50 Hz. More than 0 dB there needs a user override.
6. **Default house curve.**
   - Each calibration comes with a default user-stage preset: a low shelf of +4 dB below about 100 Hz. Without it the flat in-room target sounds thin, and the first comparison would be biased against the correction.
   - The user can change it or turn it off.
7. **Bass management** (if the AVR sends the bass of L and R to a subwoofer):
   - Below the AVR crossover + ½ octave, **both** the IIR calibration stages and the FIR's low band are designed from the L+R measurement and are identical in L and R.
   - The check is the predicted L+R response in the sub band.
8. **Alignment.**
   - Per-channel arrival: cross-correlation peak above 1 kHz on the FDW responses, with sub-sample interpolation.
   - One sample = 20.83 µs = 7.15 mm. A half-sample error is 3.8° at 1 kHz, 18.8° at 5 kHz and 37.5° at 10 kHz, so the fraction goes into the taps.
   - The later channel's peak sits at D. The earlier channel's sits at D + Δ, with Δ ≤ about 3 ms (1 m of path difference = 2.9 ms). D_c = D + round(Δ_c).
   - The AVR's distance settings for the mains stay equal; the FIR aligns them. With a subwoofer, the sub's distance, level and phase are set in the AVR before measuring (§4.4).
   - The mic is placed equidistant from both tweeters (string or laser check). The timing goal (Q7) holds only for that geometry.

### 3.5 Pre-ringing mask (project rule, to be validated by listening)

**Metric, defined on the FIR, not on the room.** *(2026-12-26: this definition does not work and is replaced in F6: [filter-design.md](filter-design.md#pre-ringing). It ignores the delay of the causal analysis filters; with that corrected, even a minimum-phase filter fails it. [Details](eq-fir-design.md#12-open-points).)*
- For each band b of a fixed 1/3-octave analysis bank (6th-order Butterworth band-passes, causal, to be specified in F6):
  - e_h(t) = band envelope (Hilbert) of h_FIR;
  - e_δ(t) = band envelope of a delta at D_c, scaled by the FIR's mean gain in that band.
- Rule: the excess energy Σ_{t < D_c − W_pre(f_b)} max(0, e_h² − e_δ²) must be ≤ −30 dB relative to max_t e_h².
- Subtracting the reference delta removes the analysis filter's own spread. Measuring on the FIR rather than the in-room system keeps the direct sound and the modal build-up from counting as pre-ringing.
- Unit tests: an identity FIR passes; a linear-phase 4k-tap low-pass at 100 Hz fails.

W_pre(f) = min(D, max(0.5 ms, 1.5 cycles/f))

| Frequency | W_pre (D = 1,024) |
|---|---|
| 50 Hz | 21.3 ms (cap D) |
| 100 Hz | 15 ms |
| 300 Hz | 5 ms |
| 1 kHz | 1.5 ms |
| ≥ 3 kHz | 0.5 ms |

**Basis.**
- Backward masking of about 15–20 ms (**unverified**, Zwicker/Fastl from memory).
- Codec short blocks of 4–5 ms (**unverified**).
- DRC-FIR's pre-echo windows, about 12–46 ms low and 0.25–1.5 ms high. Reading these as pre-peak halves is our interpretation (**unverified**).
- Dirac bounds both the duration and the level of pre-ringing.

The FIR's pre-peak window is built from this mask, as an FDW before the peak (DRC's sliding low-pass).

### 3.6 Constant latency

**Latency is defined by construction.**
- The design puts the bulk delay at D_c. The check: the FIR's mean excess group delay from 300 Hz to 3 kHz (its group delay minus that of its minimum-phase part) equals D_c ± 0.1 sample.
- The argmax tap is not used, because fractional Δ and LF boosts move it by ±1.
- Imported FIRs: cross-correlate with a delta in the 500 Hz–4 kHz band, shift by the integer part, and set D_c from the result.

**Paths and their delays.**

| Path | Delay | Use |
|---|---|---|
| Correction FIR | D_c | normal |
| **Alignment-only FIR** (fractional Δ and level only) | D_c exactly | "FIR off" for A/B. Fades to it are exact |
| DLY source, dry tap | integer D_c | boot, reset, safety bypass |

- The delay tap is an integer, so a fade between a FIR path and DLY or dry mixes signals up to 0.5 sample (10.4 µs) apart. The mid-fade response is cos(π f τ): −0.47 dB at 10 kHz and −2.0 dB at 20 kHz, for the length of one fade (21 ms). This is accepted for safety and boot paths only.
- A change of the latency class crossfades between two different delays (a comb filter for the length of the fade). It is a deliberate, rare act that requires re-checking sync.

---

## 4. Lip sync and latency budget

> **Measured 2027-01-01: [lip-sync.md](lip-sync.md), which wins over this section.** From the Apple TV the sound is 80 ms (60 fps) to
> 151 ms (24 fps) **before** the picture, so lip sync does not limit the filter's delay. The target is now the longest one,
> **4,096 samples** (86.2 ms for the box; user decision), instead of class 1,024. There is no AVR in the chain.

### 4.1 The chain can only add audio delay

- **Apple TV Wireless Audio Sync** (Settings > Video and Audio > Calibration, with an iPhone):
  - Apple says it "plays tones through your wired speakers in order to measure the TV's audio/visual latency, then it matches the output for the wireless speakers".
  - It is documented to delay *wireless* (AirPlay) speakers. It is not documented to advance HDMI audio or delay the picture, and tvOS has no manual offset.
  - **Treat it as no help** (**unverified**; tested once in F12, and moot if the user has no AirPlay speakers, §11).
- **TV:** optical-output delay settings only add delay (Samsung "Digital Output Audio Delay"; LG "AV Sync Adjust", Bypass = none). Whether the TV aligns its PCM optical output with its picture is model-specific (**unverified**); F5 measures it (§4.3a).
  - **The user's TV is an LG OLED C1** (2026-12-13). LG's webOS menu: Sound > Additional Settings > AV Sync Adjustment, with an External Speaker slider (0–15, higher = audio later; covers the optical output) and a **Bypass** switch. LG's help pages describe Bypass as output "without delay" and say the sound "may appear racing ahead of the image" because of the time the TV needs to process the picture. So with Bypass off the TV probably delays the optical audio to match its own picture latency, and with Bypass on the audio leaves early by about that latency. One LG page says the slider can also delay the picture; others contradict it. No C1-specific manual page was found: all of this is **unverified** for the C1.
  - **Where it helps:** the slider cannot advance audio, but if Bypass on leaves the audio early, our FIR's delay fills that gap instead of adding to it. Up to that lead, the latency class costs nothing.
- **AVR:** Audio Delay only adds (Denon: 0–500 ms per input). Auto Lip Sync needs HDMI latency data that an optical link does not carry: set it Off on that input.
- **Our box:** adds F. Nothing downstream can take it back, except a TV or AVR delay that was already above 0.

### 4.2 Our latency

| Part (48 kHz input) | Samples at 48 kHz | ms | Source |
|---|---|---|---|
| ASRC read point, `ASRC_DELAY` = 40 input samples | 40 | 0.833 | [asrc_coef_pkg.vhd](../rtl/asrc/asrc_coef_pkg.vhd), [asrc-tracker.md](asrc-tracker.md) |
| Processing, 2 output periods (today 1) | 2 | 0.042 | §5.5 |
| FIR bulk delay D (class 1,024) | 1,024 | 21.333 | this plan |
| **Total** | **1,066** | **22.21** | plus receive and transmit framing, ≤ 1 frame each (measured relatively in F1) |

- The ASRC part at other input rates:

  | Input rate | ASRC part | Derivation |
  |---|---|---|
  | 32 kHz | 1.250 ms | 40/32,000 |
  | 44.1 kHz | 0.907 ms | 40/44,100 |
  | 48 kHz | 0.833 ms | 40/48,000 |
  | 88.2 kHz | 1.621 ms | 0.907 + 63/88,200 (the decimator adds 63 input samples) |
  | 96 kHz | 1.490 ms | 0.833 + 63/96,000 |

  The TV sends one fixed rate, so the per-rate difference does not matter.
- Today the box adds about 0.854 ms (41 samples), derived and not measured.

### 4.3 Budget

**Error model.** E_el = (A_tv − V) + F + R, at the speaker terminals; air P = 2.9 ms/m comes on top.
- A_tv − V: the TV's optical-audio-versus-picture skew;
- F: our box (D/48 + 0.875 ms);
- R: the AVR's processing delay.

**Example, with A_tv ≈ V.**

| Class D | F (ms) | E_el, R = 5 ms | E_el, R = 20 ms |
|---|---|---|---|
| 256 | 5.33 + 0.875 = 6.21 | 11.2 | 26.2 |
| 512 | 10.67 + 0.875 = 11.54 | 16.5 | 31.5 |
| **1,024** | 21.33 + 0.875 = **22.21** | **27.2** | 42.2 |

**Limits** (positive = audio late):

| Source | Late | Early |
|---|---|---|
| ITU-R BT.1359-1, detectability | +125 ms | −45 ms |
| ITU-R BT.1359-1, acceptability | +185 ms | −90 ms |
| EBU R37, end to end (via Wikipedia, **unverified**) | +60 ms | −40 ms |
| ATSC IS-191 (via Wikipedia, **unverified**) | +45 ms | −15 ms |

Content itself may be off by up to half a frame (±20.8 ms at 24 fps).

**Decision.**
- **Class 1,024** for the first calibration (quality first; the user accepts some slack; miniDSP's Dirac units report 23 ms).
- F5 measures (A_tv − V) + R at box latency 0.85 ms, then predicts E_el for each class:
  - keep 1,024 if E_el ≤ 30 ms;
  - otherwise use 512, or 256 if option B is chosen.
- If E_el comes out early, add AVR Audio Delay until it is between 0 and +30 ms.
- Classes above 1,024 (up to N − 1 is possible) only if the TV's optical output is measured ≥ 25 ms early.

### 4.3a TV Bypass test (LG C1, in F5)

Done 2027-01-01 without the box: at 60 fps no difference between Bypass on and off with the slider at 0 (sound 79 and 81 ms early); at 24 fps the runs
differ too much from each other to tell ([lip-sync.md](lip-sync.md#result)).

At box latency 0.85 ms (no FIR), in the picture mode the user watches in (and again in game mode if it is used: it changes the picture latency):

1. Measure E with the C1's AV Sync Adjustment **Bypass on** (method §9.6).
2. Measure E with **Bypass off, External Speaker 0**.
3. Their difference is the TV's own optical-audio compensation; it confirms or refutes the reading of §4.1.

Then:
- **Audio early with Bypass on** by L ms: use Bypass on. The FIR's delay F up to L is free; choose the largest class with E_el (Bypass on, with the FIR) between 0 and +30 ms. If even class 1,024 leaves audio early, add AVR Audio Delay (or the C1's slider, Bypass off) to reach 0 to +30 ms.
- **Audio in sync or late with Bypass on:** the TV cannot help. Use whichever setting gives the smaller E, and choose the class by the rule above.
- Re-check after a TV firmware update, a picture-mode change or a change between 24p and 60p content.

### 4.4 Settings for measurement and use

| Device | Setting |
|---|---|
| Apple TV | Enhance Dialogue **Off**; Reduce Loud Sounds **Off** (content-dependent, breaks a fixed correction); Audio Mode Auto (24-bit); Audio Format Auto or Stereo Only (compare the TV's and Apple TV's downmix by ear) |
| Apple TV, high rates | tvOS 27 Hi-Res Lossless (up to 192 kHz over HDMI, **unverified**). If the TV passed 176.4/192 kHz to optical, the box mutes by design (it supports up to 96 kHz; the optical receiver tops out at 96 kHz). Check the rate in the status record |
| TV (LG C1) | digital output **PCM**; AV Sync Adjustment as chosen by the Bypass test (§4.3a); level fixed, not following TV volume (check with the peak meters, G7); sound effects off on the optical output; calibrate in the film picture mode, re-check at 24p and 60p |
| AVR | room EQ (Audyssey/YPAO/Dirac) **Off**; Dynamic EQ, Dynamic Volume and loudness **Off**; tone flat; one fixed listening mode, the same for measurement and use ("Direct" may drop the sub, **unverified**); mains' distances equal (the FIR aligns them); sub distance, level, phase and crossover set first (AVR's own setup or by hand), then fixed and written down; Audio Delay 0 for the baseline |

---

## 5. FPGA architecture

### 5.1 Options compared

**Baseline** ([cmoda7/README.md](../cmoda7/README.md) Results, 2026-12-12): 16 of 90 DSP, 9.5 of 50 RAMB36 tiles, 4,681 of 20,800 LUTs. Setup slack +2.791 ns, hold slack +0.006 ns.

**Free:** 74 DSP; 40.5 tiles = 40.5 × 36,864 = 1,492,992 bits. A sample period is 90.625 MHz / 48,000 Hz = 1,888 clocks.

| Option | Taps/ch (2 banks) | DSP | Tiles | Latency added | Quality | Complexity | Verdict |
|---|---|---|---|---|---|---|---|
| **(a) Direct form, 1K-tap lanes in lockstep, 18-bit coefficients, both banks computed** | **8,192** (ceiling 10,240) | **32** | **27** | D + 1 period | −74 dB rms coefficient error; exact accumulation | lowest: one address counter, inferred RAMs and DSPs, trivial bit-exact model | **chosen** |
| (a') same, 25–27-bit coefficients (2 DSP per MAC) | 8,192 | 64 → 80 of 90 | 34.7 | same | −116 dB | medium | too tight; 4k would fit but halves the LF resolution |
| (a'') one resident bank, new sets staged in the 512 KB SRAM | 12,288–16,384 | 24–32 | 28–37.5 | same | a change = fade out → copy → fade in, so the correction is briefly missing | medium-high | rejected: Q4 not met; an in-place morph does not meet it either ([sram-study.md](sram-study.md) §6.3) |
| (b) Partitioned FFT convolution (B = 256) | 4k: 30 tiles; 8k does not fit | ~4–8 | 136N bits/ch against 60N | ≥ B–2B samples (5–11 ms) without a direct-form head | FFT rounding in the signal path; ≥ 32-bit data needed | high (~2–3k lines) | rejected: saves MACs (plentiful), costs BRAM (scarce) |
| (c) Multirate: full-rate FIR + decimated LF FIR (R = 8) | 4k at 48k + 4k at 6k ≈ LF reach of 32k | ~22 | ~28 | about +5 ms | alias and image residue must be ≤ −140 dB | high (RTL and host split) | later, only if < 5 Hz resolution is needed that the IIR cannot give |
| (f) FIR at 181.25 MHz (second PLL output) | same | half | same | same | same | breaks the one-clock-domain rule | rejected: BRAM, not DSP, is the limit |

### 5.1a Why not FFT convolution on this chip

**In short:** FFT convolution saves arithmetic and spends memory. On the XC7A35T, memory is the scarce resource and arithmetic is not. It solves a problem the design does not have and worsens the one it does.

**Which resource is scarce.**
- After the current design, 74 DSP48E1 are free but only 40.5 block RAM tiles (1.49 Mb).
- Direct form at 8,192 taps per channel, both banks computed: 4 × 8,192 = 32,768 multiply-adds per sample, which is 32 DSPs busy for 1,024 of the 1,888 clocks. Plenty of DSPs remain.
- Its memory: 24 bits of shared history + 2 × 18 bits of coefficients = 60 bits per tap per channel, 0.98 Mb (27 tiles) at 8k. That is the binding limit (ceiling about 10k taps, §5.4).

**What FFT convolution changes.** Uniformly partitioned overlap-save cuts the filter into P = N/B partitions of B taps, transforms each input block, multiplies it by every partition's spectrum and transforms the sum back.
- **Arithmetic:** for N = 16k and B = 256 (512-point FFTs, 257 bins), the spectral MACs are 64 × 257 × 4 real / 256 samples ≈ 257 per sample and the FFT plus IFFT ≈ 72 per sample. About 330 per sample per channel and bank, some 50× less than direct form; 4–8 DSPs would do.
- **Memory about doubles**, for three reasons:
  1. *Zero padding.* Filtering with B taps needs a 2B-point FFT, so each partition spectrum holds 2B reals for B taps: coefficients 2 banks × 2N × 18 = 72N bits per channel, against 36N.
  2. *Frequency-domain delay line.* It stores the spectra of the last P input blocks, 2N reals instead of N samples.
  3. *Wider words.* Values grow through the FFT and every butterfly rounds; keeping today's −149 dBFS floor needs about 32-bit spectra instead of 24-bit samples: 2N × 32 = 64N bits, against 24N.

| Per channel, 2 banks | Direct form | Partitioned FFT |
|---|---|---|
| Coefficients | 36N bits | 72N bits |
| Input history | 24N bits | 64N bits |
| **Total** | **60N bits** | **136N bits** |
| 8k taps, both channels | 0.98 Mb, fits | 136 × 8,192 × 2 = 2.23 Mb > 1.49 Mb free: **does not fit** |
| 4k taps, both channels | 13.5 tiles | 30 tiles |

The same block RAM holds fewer than half the taps, and taps are what buy bass resolution (8k: 6.7 Hz, 4k: 15.6 Hz, §3.2).

**Further costs.**
- **Latency:** a block of B samples must arrive before it is transformed: B to 2B samples, 5.3–10.7 ms at B = 256, on top of D. Non-uniform partitions (Gardner) avoid it only with a direct-form head, which means more hardware.
- **Quality and modelling:** rounding moves inside the signal path, and a bit-exact Python model must copy the FFT's exact order of operations. Direct form with exact 48-bit sums is plain integer convolution.
- **Effort and portability:** a portable FFT in VHDL is about 2,000–3,000 lines plus its model; Vivado's FFT IP breaks the rule of portable cores in `rtl/`.

**Where it wins:** wherever memory is cheap and arithmetic is the cost: on a PC (CamillaDSP, BruteFIR use partitioned FFTs), on FPGAs with external DDR or far more block RAM per DSP, and for filters of 64k taps and more. The Cmod's external SRAM as the FFT's memory, and every other use of it, is studied in [sram-study.md](sram-study.md): usable, but no quality gain worth its cost.

### 5.2 Engine (a)

- **Lanes.** L = 2 ch × 8,192 / 1,024 = **16**. Lane j owns taps 1,024·(j mod 8) … 1,024·(j mod 8) + 1,023 of channel j div 8.
  - All lanes read the same address k on the same clock: one counter, replicated 4–6 times for the fan-out to 27 RAMB36 (or up to 54 RAMB18).
  - The segment depth is a generic, `G_SEG_LOG2` (10 here), so the small test configurations keep several segments per channel.
- **History RAM.** 1,024 deep × 16 × 24 = 384 bits wide, inferred as 11 RAMB36. Each lane's column is a circular buffer.
  - Once per sample, row `base` is written with the new word:
    - column j takes the new sample of channel j div 8 when j mod 8 = 0 (columns 0 and 8);
    - otherwise it takes the word leaving column j−1.
  - The leaving words are read into a 384-bit register in the previous idle window (§5.5).
  - The history is shared by both banks, which is what removes the FIR's warm-up.
- **Coefficient RAM.** One 1K × 18 RAM per (lane, bank): 32 RAMB18 = 16 tiles. Write port = upload, read port = MAC. No byte enables.
- **DSP use.** Per lane, two DSP48E1 (one per bank). A = 24-bit sample, B = 18-bit coefficient, with A/B/M/P registers inferred. Each accumulates 1,024 products in its 48-bit P register.
- **Lane sum.** For each (bank, channel) group, the 8 lane accumulators are added in fabric (48 bits, about 8 clocks, pipelined), shifted left by 3 and saturated to 48 bits. That is the node-0 value.
- **Delay taps.** For each IIR bank b and channel c, x[n − D_{b,c}] is read from history column (D_{b,c} div 1,024) of that channel, at offset D_{b,c} mod 1,024, then widened to node format (× 2^20). That makes 4 reads per sample (§5.5).
  - It is stored in IIR node 33 of bank b. Nodes 33..63 are free: the node RAM is 2^(G+5) = 1,024 deep, addressed by bank, ch, node (6 bits) and slot, and only nodes 0..32 are used.
  - It serves as both the DLY source and the dry tap.
- **D registers.** D_{b,c} (13 bits, ≤ N − 1) is held in registers per IIR bank. `eq_ctl` latches them from a spare word of the IIR bank image (word k = 6 of stage 0 of each channel; k = 5..7 of other stages and k = 6..7 of stage 0 are unused today).
  - So D_c is CRC-covered and commits with the bank.
  - Reset value: generic `G_FIR_D` = 1,024.
- **No PCIN cascade inference.** It is not portable, and the 35T's DSP column lengths are **unverified**.

**DS181 v1.27, speed grade −1:**

| Primitive | Fmax | Margin at 90.625 MHz |
|---|---|---|
| DSP48E1, fully pipelined | 464 MHz | 5.1× |
| BRAM | 388 MHz | 4.3× |

The risks are fan-out, the fabric sum and **hold** slack (today +0.006 ns), not the primitives.

### 5.3 Numerics

| Quantity | Format | Derivation |
|---|---|---|
| Sample x | 24-bit signed, \|x\| ≤ 2^23 | the ASRC output (or the generator in input 4), exact |
| Coefficient | h = m · 2^−17, m 18-bit signed (Q1.17), \|m\| ≤ 2^17 − 1 | the host normalizes to max\|H_FIR\| ≤ 1 − 2^−16. Since \|h[n]\| = \|(1/2π)∫H e^{jωn} dω\| ≤ max\|H\|, every tap fits with no exponent; checked again after rounding |
| Product | \|x·m\| ≤ 2^23 · 2^17 = 2^40 | |
| Accumulator | 48-bit, exact | Σ\|h\| < 16 ⇒ Σ\|m\| < 2^21 ⇒ \|acc\| < 2^23 · 2^21 = 2^44 for every partial sum, lane and total |
| FIR → IIR node 0 | node = acc << 3, saturated to 48 bits | acc · 2^−17 is in sample units and the node is sample × 2^20, so the shift is 3. \|node\| < 2^47 = ±16 FS: never saturates under the rule. **No rounding** |
| Output | the IIR's existing rounding and saturation to 24 bits, once | −149.3 dBFS, unchanged |
| Rule check | the host and XIAO check Σ\|h\| < 16; the FPGA re-checks Σ\|m\| < 2^21 per channel while unpacking (an 18-bit abs and a 31-bit accumulator: 2^17 · 2^13 = 2^30 at most), and `Z` refuses the bank otherwise | guards against garbage reaching the speakers |

**Coefficient-quantization error** (computed: 20 Monte Carlo trials, N = 8,192, 65,536-point FFT):
- rms |E| = q·√(N/12) = 2^−17 × √(8,192/12) = 7.63e-6 × 26.13 = 1.99e-4 → **−74.0 dB**. Max over frequency ≈ **−64.2 dB**.
- These are relative to max|H_FIR| (= 1 after normalization). At full level that is 20·log10(1 + 6.2e-4) = 0.005 dB worst case. At |H_FIR| = −20 dB it is −44 dB relative → 0.055 dB.
- Normalizing a +6 dB-boost FIR moves its 0 dB region to −6 dB: −68 dB rms, −58 dB max relative → ≤ 0.011 dB.
- The error is a fixed linear response error, not noise. It is white in frequency, including the low bass (no pole sensitivity), and far below the UMIK-1's ±1 dB tolerance.
- **Spending block RAM on taps (6.7 Hz instead of 15.6 Hz resolution) is the larger quality lever than 25-bit coefficients.**
- Later refinement: a per-segment exponent, one 2-bit shift per lane before the lane sum. The tail segments' floor would drop to about √(1,024/12)·2^−17 ≈ −83 dB rms. Not in the first build.

**Gain staging.** §5.7.

### 5.4 Resources

**Bits per tap per channel:** 24 (history) + 2 × 18 (two banks) = **60**. The record's "42" was the one-bank case. Pure bit bound: 1,492,992 / (2 × 60) = 12,441 taps per channel.

| Item | 8,192 taps (chosen) | 10,240 taps (ceiling) |
|---|---|---|
| Lanes | 16 | 20 |
| History | 384 bits × 1K → 384/36 = 10.67 → **11 RAMB36** | 480 bits → 13.5 tiles |
| Coefficients | 32 × (1K × 18) = **32 RAMB18 = 16 tiles** | 40 RAMB18 = 20 tiles |
| FIR total | **27 tiles, 32 DSP** | 33.5 tiles, 40 DSP |
| Design total | **36.5/50 tiles, 48/90 DSP** | 43/50 tiles, 56/90 DSP |
| LUTs (estimate) | engine 700–1,200, control/CRC/unpack/Σ\|m\| ~350, IIR changes ~150, generator and meters ~300–500, status ~100 → design ≈ **6,700 (32 %)** | ≈ 6,900 |
| FFs (estimate) | +2,500–3,000 (lane-sum registers 32 × 48 = 1,536; leaving-word register 384; control) | |

- The generic `G_FIR_SEGS` (segments per channel) is 8 in the first build. 10 is allowed if F6's data show a benefit and timing allows.
- **Power:** +32 DSP48E1 and 27 RAMB36 active every clock. Run `report_power` in F9 and compare with the board's regulator and the USB 500 mA budget (**unverified**, not in the repo).

### 5.5 Timing inside the 1,888-clock sample

| Event | Clock after `out_tick` (sample n) | Derivation |
|---|---|---|
| ASRC sample ready / generator sample ready | ≤ ~330 / ≤ 400 | `eq_rx_asrc` header ("~150..330", not a hard bound); `TG_LAT_MAX`. F2 derives the hard ASRC bound and adds an assertion (≤ 409) plus a sticky late-sample status flag |
| FIR input registered | 410 | fixed |
| History write at `base` | 411 | {x_A, leave_0..6, x_B, leave_8..14}; the leaving words were read in the previous idle window |
| Delay-tap reads (2 banks × 2 ch) | 412–415 | after the write, so x[n] is visible for D_c = 0 |
| MAC run | 416–1,446 | 2 (address, BRAM register) + 1,024 + 4 (DSP pipeline) |
| Lane sums, shift, saturate | ≤ ~1,456 | ~8 + 2 |
| IIR (IN step now 4 writes + 2 delay-tap node writes, ≈ 669 clocks) | ~1,458–2,127 | the FIR holds its outputs until the IIR has read them; FIR n+1 finishes at 1,888 + 1,456 = 3,344 |
| Output ready | ≤ ~2,150 | |
| `spdif_tx` takes it | 3,776 = 2 periods | margin ≈ 1,600 clocks; the IIR for n+1 starts at 3,346, so the IIR never overlaps itself |
| Idle window | ~1,456 to 1,888 + 410 = 2,298 | ~842 clocks: leaving-word read (row base+1), coefficient writes (≤ 2 taps per `J` word), history clear after reset |

- Finishing within one period would need lanes of ≤ ~780 taps (25 % of the BRAM depth wasted) or a faster clock. Not worth it: the cost is +20.8 µs.
- The 2-period pipeline applies only when `G_FIR` = true. Builds without the FIR keep 1 period.

### 5.6 Changes, crossfade and interaction with the IIR

**Path.** A path = (IIR bank b, FIR source s_b ∈ {F0, F1, DLY}, output tap t ∈ {chain, FIR only, dry}). The bank's D_{b,c} sets DLY and dry.

| Change | Next path | Exactness |
|---|---|---|
| IIR-only commit (today's `A`/`D`/`X`, source = keep) | other IIR bank, **same** source, same tap | as today |
| **Chain commit** (new FIR, FIR switch, latency class) | other IIR bank, source from `A`, same tap. **Must** use clear and warm-up ≥ warm_code(stages, 80); `A` rejects handoff with a changed source | (1−g)·IIR_old(FIR_old x) + g·IIR_new(FIR_new x), within the warm-up residue (≤ −100 dBFS, Q4). The FIR needs no warm-up: its only state is the shared history |
| Tap change (`Y`) | same bank and source, other tap | exact output-side crossfade (chain and FIR only share D_c; dry within 0.5 sample, §3.6) |

**Taps.**
- chain = the last IIR node.
- FIR only = node 0 of this bank (IIR bypassed).
- dry = node 33 of this bank, x[n−D_c] (whole-box bypass).
- Each is multiplied by the bank's gain word, as today's bypass is. So `Y` is a safety and diagnosis tool, not a loudness-matched A/B tool: A/B uses presets (§9.6).

**IIR changes** (model and RTL together):
- Node 0 per bank. In [eq_iir.vhd](../rtl/eq/eq_iir.vhd) the node-0 read forces bank 0 today ("node 0 is shared").
- IN writes 4 node-0 values and 4 delay-tap values (to node 33).
- Source select and the third tap.
- A node-saturation detector, which feeds a status counter.
- The D registers.
- Error feedback, warm-up and the fade rules are unchanged.

**Rejected: FIR after the IIR.**
- An exact atomic crossfade would need two FIR histories ≥ 35 bits wide, one per IIR side: 4,096 × 2 × 144 bits = 32 tiles even at 4k.
- Without them, simultaneous fades give the cross term ¼(F_old − F_new)(I_old − I_new).
- Example: where IIR ×1 → ×2 and FIR ×1 → ×0.5, mid-fade gives 1.5 × 0.75 = 1.125 against the ideal (1·1 + 2·0.5)/2 = 1.0, a **+1.0 dB bump** for the length of the fade.

**After configuration:**
- path (IIR bank 0, DLY, dry) with D = `G_FIR_D` = 1,024 and unity gain;
- the output is the input delayed by 1,066 samples, bit for bit;
- both FIR banks are invalid.

**After `rst`** (block RAM keeps its contents):
- the history is cleared over 2 sample periods (1,024 row writes in the idle windows) while the output is forced to 0;
- the FIR banks are marked invalid, and the path returns to the configuration state.

**Mute:** unchanged. The ASRC outputs zeros and the history fills with zeros. Input 4 is not muted.

### 5.7 Gain staging

1. **FIR normalization.** The FIR is scaled to max|H_FIR| ≤ 1 (§5.3). The scale factor s_F (≥ −6 dB, since boosts are capped at +6 dB) is recorded.
2. **Preamp** (gain word, after the cascade): preamp = −max(max_f |H_total| in dB, P99.9 peak gain) − 1 dB, compensated for s_F.
   - The peak gain is measured by running the quantized chain model over a short corpus: the user's own music and film WAVs plus synthetic worst cases (clipped pink noise, square waves).
   - Mixed-phase correction raises the crest factor, and steady-state max|H| alone misses it.
   - The preamp is at most −3 dB whenever a phase correction is active.
   - Expect about −4 to −8 dB in total. The AVR volume makes up for it.
3. **Node headroom inside the IIR.** max over k and f of |H_FIR · Π_{i≤k} H_i| ≤ +18 dB (24 dB − 6 dB margin for crest). Checked by the host and by the XIAO on every preset apply, because user stages change.
4. **Observability:** output and node saturation counters, plus per-channel peak meters, in the status record (§8.3). The XIAO warns when a counter moves during use.

---

## 6. Measurement and test-generator tooling

*(Built 2026-12-27, steps F2 and F3. How to measure, the checks and the results: [measurement.md](measurement.md).)*

### 6.1 The UMIK-1

| Fact | Value | Source |
|---|---|---|
| Interface | USB Audio Class 1, 24-bit, 48 kHz (the only certain rate) | miniDSP datasheet |
| Response | 20 Hz–20 kHz ±1 dB with its calibration file | datasheet |
| Calibration | per-serial file, 0° and 90° versions; first line `Sens Factor =x.xxxdB, SERNO: …` | datasheet; miniDSP support |
| Which file | **90°, mic pointing up**, for listening-area work (miniDSP). Valid for the HF direct sound when the tweeters are near ear height; otherwise use the 0° file aimed at each speaker for the speaker-only HF data | miniDSP |
| Max SPL | 133 dB SPL at 1 % THD at 0 dB gain; the device name "Gain: 18dB" suggests ≈ 115 dB (**unverified**) | datasheet, forum |
| Clock | its own, not tied to the FPGA; forum reports of −20 to −30 ppm against PCs (**unverified**) | forums |

- **Capture on Windows** (`measure.py`):
  - WASAPI **exclusive** mode through `sounddevice` (`WasapiSettings(exclusive=True)`), 48 kHz, int24 or int32. Refuse to run otherwise.
  - Windows' shared mode can resample, apply capture effects and scale by the input-volume slider.
  - Log the device name, host API and format. A 2 s silence self-check (noise floor and DC stable) runs before each session.
- **Calibration in our tool:** the cal file's magnitude is applied as a minimum-phase correction. REW does not apply it on IR import.
- **Level (SPL):** set with REW's SPL meter on the generator's pink noise. Store a dBFS→SPL offset per session; this sidesteps the unverified Sens Factor formula. Keep mic peaks ≤ −6 dBFS.

### 6.2 Why our own sweep tool rather than REW's

- REW plays its sweeps on its own output.
- Offline import accepts only REW's own sweep files, with their timing reference, searched on channel 1. Automated API sweeps need REW Pro.
- The PC has no S/PDIF output, and the FPGA's generator is the natural stimulus.
- **The split:** the FPGA plays the stimulus, our Python tool deconvolves, and the IRs go to REW through `/import/impulse-response-data` for viewing and waterfalls.

**Drift, derivation.**
- A rate mismatch ε delays frequency f by τ(f) = ε·t(f), with t(f) = T·ln(f/f1)/ln(f2/f1).
- For 15 Hz–22 kHz and T = 8 s: ln(22,000/15) = 7.291, and t(1 kHz) = 8 × ln(66.7)/7.291 = 4.61 s.
- At 50 ppm (FPGA +13.5 ppm from plan D and X501; UMIK tens of ppm): τ = 230 µs = 1.45 rad (83°) at 1 kHz.
- Over the 10 s L→R spacing that is a 500 µs (17 cm) L/R error. Unusable unless removed.

**Drift removal.**
- The sequence repeats L at its end (the "bookend"). The two L IRs share the same path.
- Cross-correlate them with sub-sample interpolation; ε = measured spacing / nominal spacing − 1.
- Precision: σ_τ ≈ 1/(2π·B_rms·√(2·SNR)). With B_rms ≈ 5 kHz and SNR 40 dB: 1/(2π × 5,000 × 141) = 0.23 µs = 0.011 samples per peak.
- Over the 30 s (1,440,000-sample) spacing: √2 × 0.011/1.44e6 ≈ **0.011 ppm**.
- Then resample the capture by (1+ε) and deconvolve again.

**Harmonics (Farina).**
- Harmonic k arrives Δt_k = T·ln k/ln(f2/f1) before the linear IR.
- For T = 8 s: Δt_2 = 8 × 0.693/7.291 = 0.76 s and Δt_3 = 1.21 s. So T = 8 s holds a room tail up to 0.76 s (living rooms are about 0.3–0.6 s).

**SNR.**
- Per 1/3-octave band with IR window W: SNR = (P/N_band) · T · ln(2^(1/3)) / (ln r · W).
- With T = 8, ln r = 7.291, W = 0.5 s: 8 × 0.231/(7.291 × 0.5) = 0.507 (−3.0 dB).
- At 80 dB SPL: against 20 dB of room noise at 1 kHz, ≈ 57 dB; against 40 dB at 50 Hz, ≈ 37 dB. The noise levels are assumptions. +3 dB per doubling of T.

### 6.3 Test-generator tooling to add

Repo facts ([testgen.vhd](../rtl/testgen/testgen.vhd), [testgen_model.py](../model/testgen_model.py), [eq_board_core.vhd](../rtl/system/eq_board_core.vhd)):
- Today's generator feeds an internal `spdif_tx` (NCO at +150 ppm) → receiver → **ASRC**, so it is not bit-exact at the EQ.
- Its sweep loops back to back, with no gap and no fade, on both channels. `K` switches channels from the PC, with millisecond jitter.
- Status: byte 3 b1..0 = selected input (`sel` is 2 bits; b3..2 are free); byte 53 b2..0 = waveform (3 bits, codes 6 and 7 free; b3 is free).
- `tb_selftest` uses `I` 4 and `W` 6 as "must be rejected" examples. The Cmod's generator starts with rate code 2 (44.1 kHz) defaults.

| # | Addition | Value | Cost (estimate) | Decision |
|---|---|---|---|---|
| G1 | *(Replaced 2026-12-26 by input 3 with a [resampler bypass](eq-fir-design.md#8-test-generator-and-resampler-bypass); "input 4" and "direct" elsewhere in this plan mean that.)* **Input 4 "direct"**: `I 4`; generator `req` = `out_tick` (a new `out_tick` port out of `eq_rx_asrc` and a `req` mux in the core); its sample enters at the FIR input (clock 410), after the ASRC and its mute. `sel` widens to 3 bits (byte 3 b2..0); the button keeps cycling 1→3 only. `I 4` changes no generator parameter: `measure.py` always sets E, S, L, K, W, P, O explicitly for 48 kHz | bit-exact stimulus at the EQ → bit-exact Juli@ tests of the IIR now, FIR + IIR later; exact sample index | ~50–100 LUTs | **yes (F2)** |
| G2 | **W 7 measurement sequence**: segments of silence and sweep (channel mask L / R / L+R), raised-cosine fade-in over the lowest 1/3 octave, 5 ms fade-out, no looping. Default: 2 s, L, 2 s, R, 2 s, L+R, 2 s, L, 2 s = 5 × 2 + 4 × 8 = 42 s (2,016,000 samples), 8 s sweeps 15 Hz–22 kHz; sync strobe and segment counter | exact L/R offsets; drift from the bookend L; L+R for bass-managed systems; one command per measurement, so Wi-Fi jitter does not matter | ~200–400 LUTs + a small segment table; the fade is one more op on the shared multiplier (the sweep uses ≤ 108 of ~400 clocks) | **yes (F2)** |
| G3 | **W 6 impulse train**: one sample at level `L` every `P` samples | tap-by-tap hardware check of the FIR (§9.4); quick electrical IR | low | **yes (F2)** |
| G4 | New letters **`P`** (gap/period × 64 samples) and **`O`** (sequence options: pattern, repeats, fade); waveform field widened to 4 bits (byte 53 b3..0) for later waveforms | parameters for G2/G3 | low | **yes** |
| G5 | **Safety**: sequences at ≥ 6 dB attenuation unless overridden; W 7 never loops; optional timeout for continuous noise or sine in direct mode | a dropped Wi-Fi link cannot leave a loud loop playing | low | **yes** |
| G6 | **Status**: direct flag, segment index, sequence count, `out_count` latched at sequence start | diagnostics; exact bench alignment | low | **yes** |
| G7 | **Peak meters and saturation counters**: per-channel peak at the ASRC output and at the EQ output; output and IIR node saturation counters | shows whether the TV's optical level follows its volume; real-program headroom; PCM present | low | **yes (F2; node counter F9)** |
| G8 | Timing-marker chirp (REW-style) | redundant with the bookend sweep | low | no |
| G9 | Periodic pink noise / MLS | an asynchronous mic (±50 ppm moves a 2^16 period by ~3.3 samples per period) defeats coherent averaging; sweeps are more robust | low | no |
| G10 | Arbitrary playback from the 512 KB SRAM (REW's own sweep files) | REW-native files; but a 256k sweep with references is ≈ 659 KB at 16 bits > 512 KB, upload ≈ 7 s, and the format changes between REW versions | moderate–high | no |
| G11 | Optional A/V probe: phototransistor on a spare pin + electret mic on a spare XADC input; the FPGA timestamps flash, beep and click | (A_tv − V) to ~0.1 ms | moderate, plus hardware | later, only if the phone method (§9.6) is not precise enough |

**Stays on the PC.**
- Band-limited noise: filter on the PC, or load a band-pass into the EQ, which sits after G1.
- The moving-mic RTA with ordinary pink noise (magnitude only).
- Offline auralization.
- All analysis.

**Cross-checks.**
- REW → a USB S/PDIF dongle → input 2: REW-native sweeps through the real ASRC path.
- A REW sweep file played once from the Apple TV → TV → optical, to validate the TV stage (level, PCM, processing). Its codec path is **unverified**.

### 6.4 Living-room procedure

1. **Settings** from §4.4, written into the session metadata.
   - UMIK on a stand at ear height, pointing up, 90° file. Main-seat position checked equidistant from the tweeters (string or laser).
   - The tool sets the path to dry and selects `I 4`.
2. **Level.**
   - Pink noise on L at about 75–80 dB SPL C at the main position (typical practice, **unverified**). Check R.
   - The generator's pink-to-sine rms ratio is recorded once from the model, so the sweep level at 1 kHz is set to the same SPL.
   - A quiet test sweep (−20 dB below that) predicts the maximum LF SPL and H2/H3 before the full sequence.
3. **Positions.** One W 7 sequence per position. **9 positions**: the main seat plus 8 within ±30 cm horizontally and ±10 cm vertically; the main seat is weighted ×2. Other sofa seats per §11 question 15.
4. **Gates per run** (rerun a position that fails):

   | Gate | Limit |
   |---|---|
   | SNR per 1/3 octave, 30 Hz–10 kHz | ≥ 35 dB |
   | H2+H3, 30–100 Hz / H2, 100 Hz–10 kHz | < 5 % / < 1 % (else −6 dB and repeat) |
   | \|ε\| | < 200 ppm |
   | First L vs last L (1/6 oct, 100 Hz–5 kHz) | < 0.2 dB |

5. **Time-variance check:** repeat the main seat at the end of the session; it must match the first run within 0.3 dB (1/6 oct, 100 Hz–5 kHz).
6. **Optional speaker data:** a gated on-axis measurement of each speaker at 1 m (0° file) and a near-field woofer and port measurement. These feed the speaker model of §3.3.
7. **Archive** the raw WAVs plus JSON: generator words, FPGA status, cal-file hash, ε, host API and format, AVR and TV settings, position.
8. **Re-measurement after correction** (F6, F12): the same session as a fresh dry run, with the stand left at the main seat for the before/after pair. Compare the measured improvement with the predicted one on the multi-position average.

---

## 7. Design pipeline on the PC

### 7.1 Modules

Python with uv (`uv add sounddevice soundfile`). Each module has pytest tests. Host tools go in [host/](../host/), beside `selftest.py` (§11 question 16).

| Module | Inputs → outputs |
|---|---|
| `host/measure.py` (capture CLI, beside `selftest.py`) | generator settings over the USB UART or the XIAO API; UMIK-1 capture (WASAPI exclusive, 48 kHz, 2 s pre-roll discarded) → WAV + JSON |
| `host/abx.py` | blind, randomized preset switching over the API, with a trial log (§9.6) |
| `model/meas.py` | capture + exact stimulus from `TestGen` → drift ε, resampled capture, regularized deconvolution H = Y·X\*/(\|X\|² + λ(f)), harmonic split, UMIK calibration (minimum phase), IRs per channel and position with sub-sample arrival times, SNR and THD gates |
| `model/fdw.py` (built in F3 without the 1/3-octave bank, which comes with F6) | FDW (right-half Hann window of c(f)/f; speaker magnitude 6 cycles, excess phase 3 cycles), power and complex fractional-octave smoothing, the fixed 1/3-octave analysis bank of §3.5, minimum/excess-phase split (cepstrum) |
| `model/target.py` | neutral target, f_ext, band limits, slope fit, L/R linking, bass-management rule, default house curve |
| `model/iir_cal.py` | modal-peak detection on the power average → ≤ 12 minimum-phase cuts per channel (f0 ≥ 20 Hz, Q ≤ 20) + subsonic HP; quantized with `eq_coef.py`; H_cal from the bit-exact `eq_iir.py`; optional cross-check against REW's auto-EQ through its API |
| `model/fir_design.py` | (a) residual S = H_avg·H_cal; (b) log-domain magnitude G (§3.4) → minimum phase; (c) phase per option A/B (§3.3) from the parametric speaker model, applied only where positions agree; (d) fractional alignment; (e) peak to D_c, pre-peak mask window (§3.5), post-peak half-Hann over the last 10–15 %, truncated to N, designed on a 2^17 FFT; (f) clamped iteration to ±0.2 dB (1/6 oct) where the caps allow; (g) normalization and preamp (§5.7) |
| `model/eq_fir.py` | bit-exact FIR model: quantization, packing, bank image, delay taps, Σ\|m\| check, CRC; `Chain` = FIR + extended `EqIir` with sources, taps, D registers, the 2-period pipeline and commits |
| `model/fir_coef.py` | bank image and CRC-32, `start_data`/`bypass_data` extensions; golden vectors `model/golden/eq_fir.json` for the XIAO's C code and the page's JS |
| `model/fir_verify.py` | metrics (§7.3), plots, HTML/PNG report, WAV export (REW import; float cross-check against numpy or CamillaDSP), offline auralization (music convolved with H_cal × FIR for headphones) |
| `model/fir_import.py` | external FIR WAV → checked, aligned, normalized, quantized bank (§7.2) |

**Outputs per calibration:**
- the IIR calibration stages;
- two FIR images (correction, alignment-only);
- JSON with N, D_c, Δ_c, f_ext, f_hi, caps, the slope fit, measurement hashes, the predicted responses per position, H_FIR at 480 log-spaced points, Σ|h|, peak gain and preamp;
- the default house curve;
- the report.

### 7.2 External FIRs (rePhase, DRC-FIR, Acourate, Audiolense, REW)

**Import rules** (`fir_import.py`; the XIAO applies the same checks):
1. 48,000 Hz WAV only; 1 or 2 channels; PCM 16/24/32 or float 32/64.
2. Length ≤ 8,192.
3. Latency from the band cross-correlation (§3.6). Shift by the integer part so it lands at D_c. If the file is longer, or its peak is late, trim with a window and report the energy lost; it must be < −60 dB, else refuse.
4. Normalization (§5.3), the caps, Σ|h| < 16, node headroom and preamp (§5.7) are checked.

| Tool | How to use it |
|---|---|
| **rePhase** | ≤ 2,048 taps, centred ("middle"); the importer finds the latency (1,023 or 1,024 depending on the convention) and sets D_c |
| **DRC-FIR** | 48 kHz, output length ≤ 8,192, pre-echo window ≤ D; the importer moves the peak to D. DRC ships 44.1/48 kHz sample configs (**unverified**) |
| **Acourate / Audiolense** | export a 48 kHz WAV with the peak at ≤ D; supported by the same rules, not needed |
| **REW** | designs no FIRs. Its "filters impulse response" WAV is the IR of its IIR EQ. REW biquads go into the IIR through the planned coefficient import ([control-design.md](control-design.md) §9) |

External FIRs know nothing about our IIR calibration stages: leave those empty. DRC-FIR on the F5 dataset also serves as the cross-check of our tool (F6).

### 7.3 Quality metrics (pass before any upload)

| Metric | Limit |
|---|---|
| Predicted corrected magnitude vs target, **weighted power average** of the positions, f_ext..f_hi; smoothing 1/2 oct at 20–60 Hz, 1/3 oct above; bins where the uncorrected average dip exceeds the no-fill limit excluded | ±1 dB below f_S, ±1.5 dB above |
| Every position, including the main seat (reported) | no 1/3-oct band worse than uncorrected by > 1 dB |
| Leave-one-out (design without position p, evaluate on p) | RMS deviation improves at every p |
| FIR max boost / narrow boost / max cut | ≤ +6 / +3 / −15 dB; 0 dB below f_ext·2^(1/3) |
| Net LF gain below 50 Hz; subsonic HP present when required | ≤ 0 dB unless overridden; §3.4 item 5 |
| Pre-ringing mask (§3.5) on the FIR | passes in every 1/3-oct band |
| Phase: deviation of the corrected FDW response's group delay from the target's, 500 Hz–10 kHz, position average | ≤ ±0.5 ms; below 500 Hz reported only |
| L/R (Q7) | ±0.5 dB FDW 500 Hz–10 kHz; ≤ 30 µs at the main seat |
| Latency | mean excess group delay 300 Hz–3 kHz = D_c ± 0.1 sample |
| Quantization (quantized vs float) | max\|H_q − H_f\| ≤ −60 dB relative to max\|H_FIR\|; ≤ 0.1 dB where \|H_FIR\| ≥ −20 dB |
| Σ\|h\|, node headroom, preamp | Σ\|h\| < 16; node ≤ +18 dB; preamp per §5.7 |
| After upload: measured improvement vs predicted (multi-position average, same session; FDW above f_S) | ±1 dB below 1 kHz, ±2 dB above |

---

## 8. Control path

### 8.1 Commands

**Letters.** In use: `I R U T B C M N G W F L S E K A D X Y`. `Q` is reserved. `M` is the mute (since 2026-12-26; it was the stream mode before). New: `H`, `J`, `Z` (FIR) and `O`, `P` (generator). `B` is the lock test (since 2026-12-24). `V` (the sensor packet's, until 2026-12-24) is rejected like any unknown letter.

The core's decoder ([eq_board_core.vhd](../rtl/system/eq_board_core.vhd)) routes A, D, X and Y to the EQ and everything else to the generator, so it gains H, J and Z. There is one FIR upload pointer for both ports, as for the IIR: `H` from either port restarts it, and interleaved `J` words from two ports fail the CRC.

| Letter | Data | Effect and rules |
|---|---|---|
| `H` FIR open | b0 = target FIR bank; b31..1 = 0 | Opens an upload into that bank: pointer 0, CRC restarted (its own CRC unit, so an IIR edit can run during a FIR upload), the bank marked invalid. **Rejected** if the bank is the source of the current path or of a pending or running change, or if b31..1 ≠ 0. |
| `J` FIR word | 32 bits of the packed tap stream | Taps as an 18-bit two's-complement bit stream, LSB first: tap t of the bank (channel A taps 0..N−1, then channel B) at stream bits 18t..18t+17; 16 taps per 9 words; 2N·18/32 = 9,216 words for N = 8,192. Unpacked by a 50-bit shift register; completed taps are written in the idle window; Σ\|m\| per channel accumulates. Rejected (and the upload closed) if none is open or the bank is full. |
| `Z` FIR seal | CRC-32 (zlib, over the `H` word and then all `J` words, little-endian, as `X`) | If open, complete, CRC matching and Σ\|m\| < 2^21 per channel: the bank becomes **valid**, its CRC shown in the status. Closes the upload either way. Switches nothing. |
| `A` (extended) | b0 clear/handoff, b7..4 fade, b31..16 warm-up (×16 samples), as now; **b3..2 FIR source for the next path: 0 = keep, 1 = F0, 2 = F1, 3 = DLY** | Kept for `X`. Rejected while a change runs (as now), and **rejected if the source changes with b0 = handoff**. |
| `X` (data unchanged) | IIR CRC | As now. If the source is 1 or 2, that FIR bank must be valid and not open, else rejected. Latches D_A and D_B from the image. The change runs as in §5.6. |
| `Y` (extended) | **b1..0 tap: 0 = chain, 1 = dry, 2 = FIR only**; b7..4 fade | Old hosts sending 0/1 keep their meaning (EQ on / bypass, now delayed by D_c). Rejected while a change runs. |
| `O`, `P` | generator sequence options, gap/period | §6.3 |

**Times.** One 7-byte frame = 70 bits at 1 Mbaud = 70 µs.

| Operation | Frames / samples | Time |
|---|---|---|
| FIR bank, 8,192 taps/ch, packed | 9,216 + 2 = 9,218 frames (64.5 KB) | **0.645 s** |
| IIR bank | 1,026 frames | 71.8 ms |
| Warm-up, 80 dB, slowest new pole (computed, RBJ peaking) | 40 Hz Q4 +6 dB: 19,878 | 0.41 s |
| | 30 Hz Q20 −15 dB (calibration cut): 39,562 | 0.82 s |
| | 20 Hz Q20 −15 dB (worst permitted calibration cut): 59,343 | 1.24 s |
| | 30 Hz Q10 +6 dB (user boost): 66,260 | 1.38 s |
| | 20 Hz Q10 +6 dB (user boost): 99,389 | 2.07 s |
| Fade 2^10 | 1,024 | 21 ms |
| Switch between resident FIRs (incl. FIR off = alignment-only) | IIR + warm-up + fade | **0.50–2.17 s** |
| New FIR preset, end to end | FIR + IIR + warm-up + fade | **1.15–2.81 s** |

- The warm-up is **required** on every chain commit, and the host computes it with `warm_code(stages, 80)` over the new bank.
- Whether a 60 dB warm-up is acceptable for quick A/B switches is measured in F7: its deviation from the ideal transition gets its own figure.
- **Corrections to existing docs:**
  - [control-design.md](control-design.md) §3 assumed packed taps ("about 24 KB as data, 42 KB of commands, 0.4 s" for 4,096 × 24-bit taps). That stays right in kind; this plan's 8k × 18-bit bank is 64.5 KB and 0.645 s.
  - Its baud ceiling (corrected there on 2026-12-22): `selftest_uart` asserts 32·G_BAUD ≤ G_CLK_HZ, so G_BAUD ≤ 90.625e6/32 = 2.83 Mbaud. 2 Mbaud would work and is not needed.
  - The figures assume no gaps between frames. Whether the XIAO streams 9,218 frames quite without gaps from LittleFS was not measured by itself; a restore with FIR, EQ and warm-up takes 0.9 s in all (2026-12-30).

### 8.2 Atomic IIR + FIR changes

Host sequence for a preset with a new FIR:
1. `H` (free bank), 9,216 × `J`, `Z`. Audio is untouched.
2. `A` (clear, warm-up = warm_code(80), fade 10, source = that bank), 1,024 × `D` (the IIR image, including the gain word and D_A/D_B), `X`.
3. `T` until byte 84 b3 = 0. Check both CRCs and D_A/D_B.

**One `X` switches FIR, IIR, preamp and latency together.** An IIR-only edit (a slider) is `A` with source = keep: no FIR traffic.

### 8.3 Status format 9

Superseded by [eq-fir-design.md](eq-fir-design.md#9-status-format-10), where it is format 10.

Format 8, built 2026-12-24 (every 21.3 ms and with the mute's two bits in byte 1 since 2026-12-26), is the base ([uart-link.md](uart-link.md#record-format)): 164 payload bytes with the board sensors in them, one packet type, no `V`, no FIFO (the record is a shift register, so its length costs flip-flops, not buffer space, and every record is one snapshot). The FIR adds its fields; `ST_VERSION` 9, `LEN_STATUS` 193 (packet 200 bytes, 2.00 ms at 1 Mbaud, about 2.3 kB/s at one record per 85 ms). Nothing has to stay compatible with format 8 (user decision, 2026-12-24), so F0 may still rearrange the layout, for example to put these fields before the sensors.

| Bytes | Content |
|---|---|
| 0..163 | as format 8, except: byte 0 = 9; byte 3 b2..0 = selected input (1–4); byte 53 b3..0 = waveform; byte 84 b3 = any change (IIR, chain or tap) pending or running |
| 164 | b0 FIR present; b2..1 tap of the current path; b4..3 FIR source of the current path; b5 FIR upload open; b6 its target bank; b7 late ASRC sample seen (sticky) |
| 165 | b0 F0 valid, b1 F1 valid; b7..4 segments per channel (8) |
| 166..167, 168..169 | D_A, D_B of the current path (samples) |
| 170 | processing latency in output periods (2) |
| 171..174, 175..178 | CRC-32 of F0, of F1 (0 = invalid) |
| 179 | FIR seals mod 256 |
| 180..183 | peaks, 0.5 dB steps: ASRC out L/R, EQ out L/R |
| 184..185 | output saturation count |
| 186 | node saturation count (mod 256) |
| 187 | generator: b0 direct, b4..1 segment index |
| 188 | sequence count |
| 189..192 | `out_count` latched at sequence start |

The layout is frozen in F0 and implemented whole in F2: the FIR bytes read 0 until F9, and byte 164 b0 = 0 means "no FIR".

Updates come **in F2**: `selftest_proto` (`RECORD`, `Status`), `esp32/components/fpga_proto`, `web.c` and the page, `fpga_mock.c`, `check_api.py`, `selftest.py`, and the command and record tables in [uart-link.md](uart-link.md#commands). The XIAO's new firmware goes on first, then the FPGA build; in between the page says that the two don't match (`wrong_format`). The XIAO's update runs over Wi-Fi and doesn't need the FPGA link.

### 8.4 XIAO side

- **Calibration object** (from the PC tool):
  - the two FIR images as packed words (2 × 9,216 × 4 B = 72 KiB);
  - D_c, Δ_c, the IIR calibration stages;
  - H_FIR at 480 log-spaced points (complex, both channels), Σ|h|, peak gain;
  - the default house curve, the predicted response, design metadata.
- **Preset:** {calibration name, which FIR (correction or alignment-only), user IIR stages, preamp}. The XIAO merges calibration and user stages and writes D_c into the image's spare words; the bank format is unchanged.
- **On every apply:** the XIAO evaluates the merged IIR at the 480 points (soft float, 32 biquads × 480 × 2 ch), combines it with H_FIR, and enforces the preamp and node-headroom rules of §5.7, even for API clients that bypass the page. Golden vectors cover this check.
- **Storage:** LittleFS `storage` is 0xD0000 = 832 KiB ([esp32/partitions.csv](../esp32/partitions.csv)), so about 10 calibrations at ~75 KiB besides the page. Uploads stream from flash to the UART.

**API additions** (the 1,100-command debug endpoint is too small for taps):

| Endpoint | Purpose |
|---|---|
| `PUT /api/calibrations/{name}` | JSON + taps, or a WAV through the §7.2 rules |
| `GET /api/calibrations`, `GET …/{name}/taps`, `DELETE …` | list, read, delete |
| `POST /api/presets/{name}/apply` | the §8.2 sequence; 200, or 409/504 |
| `PUT /api/bypass {"tap": "chain"\|"dry"\|"fir_only"}` | `Y` taps (safety and diagnosis) |
| `PUT /api/input {"input": 4}`, `PUT /api/generator` | measurement, with M6's limits |

- The XIAO reloads the active preset at boot and whenever a CRC or D in the status record differs from the expected one.
- **Combined response on the page:** computed in the browser (the ESP32-C6 has no FPU). 8,192 taps × 480 points ≈ 3.9 M complex MACs per channel, tens of ms in JS. It shows magnitude, phase and group delay for IIR, FIR and their product, the clipping warning and Σ|h|.
- **IIR stage split:** ≤ 12 calibration and ≥ 20 user stages per channel. [control-design.md](control-design.md) treats all 32 as user bands today and must be updated.
- **Safety bypass without a link:** a long press of the user button forces `Y` dry (F9). Today the button only cycles inputs 1–3.

---

## 9. Verification

### 9.1 Models (pytest)

- **Exactness:**
  - dry = the input delayed by 1,066 samples, bit-exact;
  - FIR = float convolution within the final 0.5 LSB;
  - a crossfade between identical paths is exact;
  - Σ|h| < 16 ⇒ no node-0 saturation for any input (random and worst-case signs);
  - normalization ⇒ every |m| ≤ 2^17 − 1;
  - packing round-trips.
- **Quality figures:**
  - quantization (−74 dB rms, ≈ −64 dB max);
  - chain-commit deviation ≤ −100 dBFS at an 80 dB warm-up, recomputed with a +6 dB FIR, the normalization and a realistic preamp;
  - the 60 dB warm-up figure;
  - the FIR-after-IIR counterexample (+1.0 dB), kept as a documented test.
- **Commands:**
  - H/J/Z/A/X/Y rules: a write never reaches a bank in use;
  - seal failures (CRC, count, Σ|m|);
  - `A` rejects handoff with a source change;
  - IIR-only commits leave the FIR untouched;
  - D registers follow commits.
- **Pre-ringing metric:** an identity FIR passes; a linear-phase 4k low-pass at 100 Hz fails.
- **Golden vectors** (`eq_fir.json`): quantization (including ties), packing, WAV parsing, images, CRC, `start_data`/`bypass_data`, `chain_response` (JS within 1e-6 dB), and the XIAO's preamp check.
- **Measurement tool:**
  - synthetic room IR + 50 ppm drift + noise → IR error ≤ −60 dB and ε within 0.1 ppm;
  - resampled captures at ±100 ppm → group-delay error < 10 µs and L/R timing < 1 µs.

### 9.2 VUnit on NVC (every test must pass on NVC)

- **`tb_eq_fir`:**
  - `small`: `G_SEG_LOG2` = 5, 2 segments per channel, so chaining, the channel boundary (column 8 takes channel B's sample) and the address wrap are covered quickly. Different A and B inputs.
  - `full`: 8,192 taps, 16 lanes, 8,192 + 300 samples ≈ 16 M clocks, so every tap meets non-zero history. NVC run time is estimated before F8. If it exceeds ~30 min it runs on request, with a `mid` configuration (4 segments of 256) in the default suite.
  - `random`: random taps, uploads during computation.
  - `limits`: Σ|m| at the bound, seal refusals.
  - `reset`: mid-sample; history clear, output forced to 0.
  - `impulse`: the §9.4 step 3 rule.
  - Every configuration checks every output, the latency, the busy flag and the late-sample assertion against the model.
- **`tb_eq_iir`:** new configurations for per-bank node 0, sources, delay taps, D registers and the node-saturation counter.
- **`tb_eq_block`** (`small`, `full`): command sequences against `EqCtl` + `Chain`.
- **`tb_eq_system`**, a `_fir` configuration: tones through a known FIR × IIR; latency constant at 2 periods + D_c for every tap, source and fade.
- **`tb_selftest`:**
  - `fir`: a small-generic UART upload (a full bank would be 0.645 s = 58 M clocks), a chain commit, status format 9, `I 4`.
  - The "must be rejected" list changes to `I` 5 and `W` 8 (or another code that stays invalid).
- **`tb_testgen`:** W 6, W 7, `O`, `P`, safety.
- The whole existing suite still passes, including the IIR-only `--eq` paths.

### 9.3 Vivado

| Check | Target |
|---|---|
| RAM-inference probe (F8 first): 1K×384 history and 32 × 1K×18 coefficient RAMs through `tools/vivado_check.sh` | 11 RAMB36 + 32 RAMB18 |
| `tools/vivado_check.sh -c 90.625 eq_fir …` | out-of-context slack ≥ +1 ns |
| `cmoda7/build.sh` | setup ≥ +0.5 ns at 90.625 MHz, hold met (today +0.006 ns: add pipeline registers or pblocks if needed), 362.5 MHz serializer unchanged; ≤ 37 tiles; ≤ 50 DSP; `report_power` recorded |

Results go into [cmoda7/README.md](../cmoda7/README.md).

### 9.4 Bench (test bed `phenom`, Juli@ on `IEC958 In`, [juli.py](../host/juli.py))

1. **Direct, dry:** 60 s of white noise = the generator model delayed, bit for bit.
2. **Direct through an uploaded IIR:** bit-exact. This is the first whole-response hardware check of the A7's IIR, an open point in [eq-iir-design.md](eq-iir-design.md) §9.
3. **Impulse train through the FIR:**
   - Settings: `Y` 2 (FIR only), unity gain word, amplitude 2^22 (the native level, `L` 0), period ≥ N + 64 (`P` 129 → 8,256 samples).
   - Because |h| < 1, out = 2^22·m·2^−17 = 32·m exactly. Every one of the 2 × 8,192 taps must satisfy out/32 = m.
   - Then noise and a sweep through a known FIR × IIR, exact against `Chain`.
4. **Transitions:** chain commits, FIR ↔ alignment-only switches and `Y` fades, recorded across the transition. The model is aligned at the commit sample and must then match exactly.
5. **Soak:** 1 h of direct white noise with random chain commits every ~10 s, bit-exact (as the 48 min coax soak of 2026-12-04).
6. **Robustness:** corrupted frames → seal or commit refused; both ports interleaved.
7. **ASRC path (inputs 1–3):** levels and THD+N against the model, as today.

### 9.5 Latency on the bench

*(2026-12-30: done differently, without input 2: [test-rig.md](test-rig.md#latency).)*

- **Rig:** Juli@ coax out → J305 → coax input circuit (T302, U301) → DIP pin 21 (input 2, not tested yet) → FPGA → Juli@ coax in.
  - `juli.py` gains a play-and-record function (aplay and arecord in one SSH session).
  - The Juli@ must be on `IEC958 In` to record, so it plays at the FPGA's 48 kHz.
  - A direct cable loop for the card's own offset is impossible in that mode: the card would clock from its own output. So the card's play-to-record offset stays in every result.
- **Acceptance (relative, exact):**
  - every tap, source, preset, relock and power cycle gives the same latency within ±0.1 sample;
  - changing D_c by ΔD changes it by exactly ΔD.
- **Absolute value:** derived (40 + 2 + D_c samples plus framing), with the measured total reported.
- 44.1 and 96 kHz: later, with the VT1708S optical out once input 1 works (F4).

### 9.6 Living room

**Acoustic.**
- Re-measure in the same session as a fresh dry run (§6.4 item 8) against the prediction (§7.3).
- Listening:
  - presets (correction A, correction B, magnitude-only, alignment-only), loudness-matched by their gain words;
  - the gain words come from the predicted pink-noise loudness (ITU-R BS.1770 weighting, **not read**) and are confirmed with the UMIK at ±0.2 dB (pink noise, 500 Hz–2 kHz);
  - blind, randomized switching by `abx.py`, at least 10 trials per pair, logged.
- `Y` dry is not used for A/B (it shares the gain word).
- **Mute fade** (user, 2026-12-26: revisit it here): it is a straight line over 1,024 samples (21.3 ms), chosen without listening. Mute and unmute during music, speech and a steady bass tone: is a click or thump left, does it feel slow? Lengths from 1 to 32,768 samples (powers of two) need no FPGA change: `MUTE_FADE` in `esp32/main/web.c` and `host/selftest_proto.py`. Another shape than a straight line would.

**Lip sync.**
- The bench result (§9.5) accepts the box latency.
- The living-room check measures only the absolute E:
  - a flash-plus-beep clip on the Apple TV at 24p and 60p, with TV and AVR delays at 0, filmed at 240 fps (4.17 ms per frame) from the seat;
  - the phone's own A/V offset is calibrated first with a hand clap at 0.3 m;
  - average ≥ 5 events per clip, for about ±5 ms per measurement. Subtract air (measured distance × 2.9 ms/m) to get E_el.
- Run it at box latency 0.85 ms (F5) and with the FIR (F12). The difference must equal the bench figure within ±10 ms.
- Then run Wireless Audio Sync once and repeat (if AirPlay speakers exist).
- If E_el is early, add AVR Audio Delay until it is 0 to +30 ms. If it is > 30 ms late, lower the latency class.

---

## 10. Work plan

Each step starts only on the user's go-ahead. "User" marks steps that need the user's hands, rooms or decisions.

**Dependencies:**
- F0 → F1, F2, F4, F7.
- F2 → F3; F3 + F4 → F5 → F6.
- F7 → F8 → F9 → F10 → F11; F9 also needs F2 (status format 9), and F10 needs F2's impulses, the resampler bypass and, for its latency check, F1.
- F12 needs F6, F10 and F11: in the room the XIAO is the only connection (since 2026-12-28).
- F7–F10 run alongside F3–F6. Proposed order (2026-12-26): F0, F7, F8, F2, F9, F10. None of them needs the optical board (F4), only F10's latency check needs F1's wiring.

| Step | Deliverables | Acceptance | User |
|---|---|---|---|
| **F0 Decisions and spec** (done 2026-12-26, except the analysis bank, FDW and pre-ringing metric: moved to F6) | `docs/eq-fir-design.md` from this plan (formats, engine, timing, path model, D registers, commands with packing, status 9 frozen whole, generator additions, analysis bank and FDW, pre-ringing metric); corrections to [cmoda7-board.md](cmoda7-board.md) §1 (its summary of this plan's FIR budget), [control-design.md](control-design.md) (§3 upload figures; stage split), [eq-iir-design.md](eq-iir-design.md) §9 (FIR first); the command and status tables in [uart-link.md](uart-link.md#commands); CLAUDE.md conventions ("~42 bits per tap", "4k taps ≈ 43 ms") and dated decisions in its Memories | user signs off §11 | **yes (decisions)** |
| **F1 Bench latency rig and input 2** (2026-12-30: that the latency never changes is measured, with the VT1708S on input 1; open: the absolute latency, planned as an optical loopback, both in [test-rig.md](test-rig.md#latency), and input 2) | J305 wired from the Juli@ coax out; first test of input 2; `juli.py` play-and-record; cross-correlation latency script | input 2 passes the status and audio checks at 48 kHz; latency equal within ±0.1 sample across today's IIR presets, bypass and relocks; absolute total reported | **yes (wiring)** |
| **F2 Generator measurement features** (done 2026-12-27; status format 10, the start at T_IN with the late flag, and the meters came with F9) | model first: G1–G7 in `testgen_model.py` with vectors; RTL (`testgen.vhd`, `out_tick` port, `I 4`, 3-bit `sel`, 4-bit wave field, meters, output saturation counter, the whole status 9 with FIR bytes 0); hard ASRC latency bound with assertion and late flag; `tb_testgen`, `tb_selftest` (`direct`, new reject list); parsers updated (`selftest_proto`, `fpga_proto`, `fpga_mock`, `check_api.py`); `selftest.py --direct` | NVC suite passes; `cmoda7/build.sh` meets timing; **bench §9.4 steps 1–2 bit-exact**; `selftest.py --sensors` and `check_api.py` pass on the board | no |
| **F3 Measurement tool** (done 2026-12-27, results in [measurement.md](measurement.md#test-results); not yet tried with a real UMIK-1 or a running REW) | `measure.py` (WASAPI exclusive), `model/meas.py`, `fdw.py`; pytest (§9.1); REW IR import | synthetic tests pass; electrical loopback (direct sequence → Juli@ as a "perfect mic") recovers an uploaded IIR's response within 0.01 dB and its group delay within 1 µs; at ±100 ppm resampling, GD error < 10 µs | no |
| **F4 Living-room installation** | optical board built (or a TOSLINK-to-coax converter into input 2 as a stopgap); input 1 checked on the bench at 32–96 kHz with the VT1708S optical out; box-to-AVR link chosen (coax J304 or optical U202) and the AVR input confirmed; power and enclosure; control link from the seat (long USB cable, or the XIAO once its power question is closed and the wiring is requested) | the box plays TV programme dry for 1 h with no unlock; status shows PCM at 48 kHz from the TV | **yes (hardware, room)** |
| **F5 Living-room baseline** | TV, AVR, sub and Apple TV settings (§4.4) checked with the F2 meters; 9-position dataset (§6.4) dry, plus the optional speaker data; lip-sync baseline at box latency 0.85 ms, including the C1 Bypass test (§4.3a) | all §6.4 gates pass; dataset archived; (A_tv − V) + R measured with Bypass on and off → **TV setting and latency class chosen** (§4.3, §4.3a) | **yes (room, UMIK, laptop, phone)** |
| **F6 Design tool, IIR-only first** (the tool built 2026-12-30 on synthetic rooms, ahead of F5: [filter-design.md](filter-design.md); open: everything that needs the room) | `target.py`, `iir_cal.py`, `fir_design.py`, `fir_verify.py`, `fir_import.py`; run on F5's data; DRC-FIR cross-check on the same data; offline auralization; **upload the IIR calibration stages alone now** (the IIR exists) | float FIRs (options A, B, magnitude-only) pass §7.3; leave-one-out improves every position; IIR-only correction re-measured as predicted (§7.3 last row); 8,192 vs 10,240 taps decided from the data | **yes (re-measure, listen)** |
| **F7 FIR and chain models** (done 2026-12-26) | `model/eq_fir.py`, `fir_coef.py`, extended `EqIir`/`EqCtl`, `Chain`, golden `eq_fir.json` | §9.1 identities and figures; chain-commit deviation ≤ −100 dBFS with a realistic FIR and preamp; 60 dB warm-up figure; numbers into `eq-fir-design.md` | no |
| **F8 FIR engine RTL** (done 2026-12-27; results in [eq-fir-design.md](eq-fir-design.md#resources)) | RAM-inference probe; NVC run-time estimate; `rtl/eq/eq_fir.vhd`; `tb_eq_fir` | bit-exact on NVC; OOC slack ≥ +1 ns at 90.625 MHz; 27 tiles, 32 DSP | no |
| **F9 Integration** (done 2026-12-27, first test on the board passed; [eq-fir-design.md](eq-fir-design.md)) | `eq_iir` (per-bank node 0, sources, delay taps, D registers, node-saturation counter); `eq_ctl` (H/J/Z with unpacking and its own CRC, A, X, Y); `eq_fir` inside `eq_block`; separate component declarations with a `G_FIR` generate in `eq_rx_asrc`; 2-period pipeline; decoder routing of H/J/Z; reset clear; button long-press → dry; `tb_eq_iir`, `tb_eq_block`, `tb_eq_system`, `tb_selftest fir` | full NVC suite passes; board build meets setup and hold; resources and power in README | no |
| **F10 Host tools and HIL** (done 2026-12-27, except the absolute latency, which needs F1's wiring, and `abx.py`, which needs F11's presets) | `selftest_proto` (frames, packed `fir_upload`), `selftest.py --fir` and [`fir_bench.py`](../host/fir_bench.py), upload CLI ([`fir_load.py`](../host/fir_load.py)), `abx.py` | bench §9.4 steps 3–6 pass; 1 h soak bit-exact; §9.5 relative latency acceptance for every tap, source and preset | Juli@ rig as now |
| **F11 XIAO** (first part done 2026-12-30: stored FIRs, named by the settings and restored after a reset, replaced 2026-12-31 by [filter sets](filter-sets.md), with the curves on the page; open: the level check on the XIAO, which the PC does) | `fpga_proto` C (status 9, packing, CRC, WAV, quantization, preamp check) against the golden vectors on the Linux target; mock; LittleFS calibrations and presets; API (§8.4); page plot; `check_api.py` | golden vectors exact; `check_api` passes against the mock, then the FPGA; frame streaming measured gap-free (or the times corrected); preset apply time = predicted (upload + warm-up + fade) +10 %; plot matches the model within 0.01 dB | flash the XIAO; its wiring per [control-board.md](control-board.md), only on request |
| **F12 Room end to end** | upload the F6 designs; re-measure (same session as dry); blind A/B of options A, B, magnitude-only and alignment-only; lip-sync check incl. Wireless Audio Sync; AVR delay set if audio is early | measured improvement vs predicted within §7.3; no audible artefact on preset switches; E_el 0 to +30 ms; latency change matches the bench within ±10 ms; **latency class confirmed or lowered** | **yes** |
| **F13 Refinements (only if F12 asks)** | 10,240 taps; per-segment exponent; multirate LF band; A/V probe (G11); default preset in the Cmod's QSPI flash; 2 Mbaud | each with its own measured benefit | decide |

---

## 11. Open questions and decisions for the user

| # | Question | Recommended default |
|---|---|---|
| 1 | Latency class (decided 2026-12-26: as recommended; **replaced 2027-01-01 by 4,096 samples**, [lip-sync.md](lip-sync.md)) | **1,024 (22.2 ms box total)** for the first calibration; 512 or 256 after F5/F12 if lip sync or the A/B test say so (no rebuild) |
| 2 | Phase correction: option A (LF linearization from ~100 Hz), B (crossover only), or magnitude only | **build all three, A as the default**, decided by the blind test in F12 |
| 3 | Taps per channel (decided 2026-12-26: as recommended) | **8,192**; 10,240 only if F6's data show a gain |
| 4 | Chain order FIR → IIR, with per-bank IIR node 0 (an IIR model and RTL change) (decided 2026-12-26: as recommended) | **yes** |
| 5 | 18-bit coefficients with normalization (8k taps) vs 25-bit (4k taps) (decided 2026-12-26: as recommended) | **18-bit, 8k** |
| 6 | Split of the 32 IIR stages; limits on calibration cuts | **≤ 12 calibration (f0 ≥ 20 Hz, Q ≤ 20, cuts only), ≥ 20 user** |
| 7 | Default house curve | **+4 dB low shelf below ~100 Hz**, editable |
| 8 | TV (answered 2026-12-13: **LG OLED C1**), AVR and speaker models; port tuning; is there a subwoofer with bass management? | needed for F4/F5: decides the L+R rule, the subsonic corner and the AVR settings |
| 9 | Does the AVR have a coax or optical input for the box, and which one? | **coax (J304)**: the coax output is built and verified |
| 10 | Optical input: build the optical board, or a TOSLINK-to-coax converter first | **build the optical board**; converter only as a stopgap |
| 11 | Control link in the living room | a laptop on a long USB cable first; the XIAO when its power question is closed and the wiring is requested |
| 12 | Wire the Juli@ coax out to the coax input (input 2) | **yes (F1)** |
| 13 | AirPlay or HomePod speakers in use? | if none, Wireless Audio Sync is irrelevant and its test is skipped |
| 14 | UMIK orientation and file | **90°, pointing up**; 0° per speaker for the optional speaker data |
| 15 | Seats: main seat only, or the whole sofa? | **main seat ±30 cm** (9 positions); add other seats as extra positions at weight 1 if wanted |
| 16 | Folder for new host tools | **`host/`**, beside `selftest.py` (moved there from `max1000/host/` in the clean-up of 2026-12-22) |
| 17 | Apple TV Audio Format | try **Stereo Only** and **Auto** by ear; Enhance Dialogue and Reduce Loud Sounds **off** |
| 18 | UART speed (decided 2026-12-26: as recommended) | **keep 1 Mbaud** (0.645 s per packed FIR upload) |
| 19 | Default preset in the Cmod's QSPI flash (MX25L3233F, room beside the bitstream), so the box comes up corrected without the XIAO | **later (F13)**; until then it boots to dry at the same latency |
| 20 | REW Pro | **not needed** |
| 21 | Lip-sync method | **phone at 240 fps**; the FPGA A/V probe only if needed |

---

## 12. Sources

Read on 2026-12-13 by the research tracks and reviews. "Abstract" means only the abstract or a snippet could be read.

**AMD / Xilinx**
- DS181 v1.27 (2022-02-10), full PDF mirror, Tables 30–32: https://cdn.sparkfun.com/assets/0/f/b/6/2/Artix_7_Data_Sheet.pdf . AMD's own page gave metadata only: https://docs.amd.com/v/u/en-US/ds181_Artix_7_Data_Sheet
- UG953 RAMB36E1, RAMB18E1, DSP48E1: https://docs.amd.com/r/en-US/ug953-vivado-7series-libraries/RAMB36E1 , https://docs.amd.com/r/en-US/ug953-vivado-7series-libraries/RAMB18E1 , https://docs.amd.com/r/en-US/ug953-vivado-7series-libraries/DSP48E1
- UG473 and UG479 copies (not read in full): https://www.fdi.ucm.es/profesor/mendias/das/docs/ug473_7Series_Memory_Resources.pdf , https://www.fdi.ucm.es/profesor/mendias/das/docs/ug479_7Series_DSP48E1.pdf
- DS180 copy: https://eng.auburn.edu/~nelson/courses/elec4200/FPGA/ds180_7Series_Overview.pdf

**Convolution and correction DSP**
- Wefers, partitioned convolution, RWTH 2015: https://publications.rwth-aachen.de/record/466561
- DRC-FIR manual (ranges, not the exact defaults): https://drc-fir.sourceforge.net/doc/drc.html ; mailing list (snippet): https://sourceforge.net/p/drc-fir/mailman/message/4178663/
- rePhase thread (forum): https://www.diyaudio.com/forums/software-tools/221434-rephase-loudspeaker-phase-linearization-eq-fir-filtering-tool.html
- Acourate and Audiolense (forums only; official docs not read): https://audiophilestyle.com/forums/topic/60855-optimizing-acourate-roomspeakersub-correction/ , https://www.avnirvana.com/threads/measurement-correction-ttd-windows.13147
- Dirac: https://www.audioholics.com/room-acoustics/dirac-room-correction-interview , https://community.roonlabs.com/t/understanding-the-state-of-the-art-of-digital-room-correction/175521?page=2
- Kirkeby et al. 1998: https://www.ioa.org.uk/system/files/proceedings/o_kirkeby_p_a_nelson_h_hamada_f_orduna-bustamante_fast_deconvolution_of_multi-channel_systems_using_regula.pdf ; Kirkeby & Nelson 1999 (abstract): https://eprints.soton.ac.uk/468712/
- Hatziantoniou & Mourjopoulos, JAES 2000 (abstract): https://aes2.org/publications/elibrary-page/?id=12070
- Karjalainen et al. (abstracts): https://asp-eurasipjournals.springeropen.com/counter/pdf/10.1155/2007/60949.pdf , https://doi.org/10.17743/jaes.2022.0016
- Farina 2000 (abstract): https://aes2.org/publications/elibrary-page/?id=10211 ; Farina 2007: https://angelofarina.it/Public/papers/226-AES122.pdf
- Novak et al., synchronized swept sine: https://hal-univ-lemans.archives-ouvertes.fr/hal-02504321v1
- Radlović, Williamson, Kennedy (abstract): https://researchportalplus.anu.edu.au/en/publications/equalization-in-an-acoustic-reverberant-environment-robustness-re/
- Toole: https://www.ioa.org.uk/system/files/proceedings/fe_toole_art_and_science_in_the_control_room.pdf , https://acousticstoday.org/issues/2013AT/Apr2013/files/basic-html/page43.html
- Schroeder frequency: https://Www.Wikipedia.org/wiki/Room_acoustics
- Olive 2009: https://seanolive.blogspot.ca/2009/11/subjective-and-objective-evaluation-of.html
- Liski et al. 2021 (abstract; the PDF was not readable): https://aaltodoc.aalto.fi/items/720fa641-5c7f-44d9-9405-43aa254687c4 ; 2018: https://www.aes.org/e-lib/browse.cfm?elib=19404
- Smith, linear-phase pre-ring: https://ccrma.stanford.edu/~jos/filters/Linear_Phase_Really_Ideal.html
- ITU-R BS.1770 (loudness; **not read**, cited for the method only): https://www.itu.int/rec/R-REC-BS.1770

**Measurement**
- UMIK-1 datasheet: https://cdn.shopify.com/s/files/1/0809/2387/files/miniDSP-Umik-1-datasheet.pdf (minidsp.com returned HTTP 403)
- miniDSP support: https://support.minidsp.com/support/solutions/articles/47000681633-which-direction-should-i-point-the-umik-1 , https://support.minidsp.com/support/solutions/articles/47000681537-where-is-my-umik-1-2-calibration-file-
- Parts Express listing: https://www.parts-express.com/miniDSP-UMIK-1-Omni-directional-USB-Measurement-Calibrated-Microphone-230-332
- Forums on sensitivity, Linux and clock adjust: https://www.avnirvana.com/threads/umik-1-sensitivity.10637/latest , https://www.avnirvana.com/threads/umik-1-on-linux-the-input-is-not-a-recognised-usb-mic.12720 , https://www.avnirvana.com/threads/propper-use-of-clock-adjustment.7839/latest , https://www.diyaudio.com/community/posts/7380386 , https://www.avnirvana.com/threads/can-i-import-a-wave-sine-sweep-rather-than-recording-one-directly-into-rew.17329/latest
- REW help:
  - Making Measurements: https://www.roomeqwizard.com/help/help_en-GB/html/makingmeasurements.html
  - Offline Measurements: https://roomeqwizard.com/help/help_en-GB/html/offlinemeasurements.html
  - API: https://www.roomeqwizard.com/help/help_en-GB/html/api.html
  - EQ window: https://www.roomeqwizard.com/help/help_en-GB/html/eqwindow.html
  - EQ settings: https://www.roomeqwizard.com/help/help/html/eqsettings.html
  - Signal Generator: https://www.roomeqwizard.com/help/help_en-GB/html/siggen.html
  - Cal files: https://www.roomeqwizard.com/help/help/html/calfiles.html
  - Analysis: https://www.roomeqwizard.com/help/help/html/analysis.html
  - File menu: https://www.roomeqwizard.com/betahelp/help/html/file.html

**Lip sync and playback chain**
- Apple: https://support.apple.com/guide/tv/atvb228b7711/tvos , https://support.apple.com/en-us/HT210526 , https://support.apple.com/guide/tv/atvba773c3c9/tvos
- Third-party on Apple TV: https://www.imore.com/how-set-and-use-wireless-audio-sync-apple-tv , https://discussions.apple.com/thread/253442785 , https://www.macrumors.com/2026/06/10/tvos-27-apple-music-hi-res-lossless-audio-apple-tv/ , https://developer.apple.com/forums/thread/858277
- ITU-R BT.1359-1: https://www.itu.int/dms_pubrec/itu-r/rec/bt/R-REC-BT.1359-1-199811-I!!PDF-E.pdf ; EBU R37 and ATSC IS-191 via https://en.wikipedia.org/wiki/Audio-to-video_synchronization (primary documents not read)
- Samsung: https://www.samsung.com/au/support/tv-audio-video/Audio-delay-on-tv , https://www.samsung.com/us/support/answer/ANS10005199/ , https://us.community.samsung.com/t5/LED-and-OLED-TVs/S95C-Audio-Delay-on-Output-to-External-Stereo/m-p/2774657/highlight/true
- LG: https://www.lg.com/ca_en/support/product-help/CT20098005-1412236386115 , https://www.lg.com/us/support/help-library/lg-tv-troubleshooting-audio-and-video-out-of-sync-on-webos-60--20153130430724
- LG, read 2026-12-13 for the C1 question (search snippets; no C1-specific page found): https://www.lg.com/ca_en/support/product-help/CT20098005-1399374324873-audio-out-of-sync , https://www.lg.com/ae/support/product-help/CT20076005-20153130430842 (Bypass, webOS 6.0 and later), https://www.lg.com/np/support/product-help/CT40009243-20153218948984OLT , https://www.lg.com/us/support/help-library/tv-audio-delay-issues--20150911461740 ; LG monitor manual, External Speaker 0–15: https://www.manualslib.com/manual/3334187/Lg-Magnit.html?page=63
- Game-mode and soundbar-delay blogs (**unverified** claims): https://www.webs-tv.net/why-is-there-a-delay-between-my-tv-and-soundbar-audio , https://iptvmn.ca/blog/iptv-audio-out-of-sync-fix/
- Denon: https://manuals.denon.com/avrx1700h/eu/en/DRDZSYdwbwwnyp.php , https://manuals.denon.com/avrs760h/EU/en/DRDZSYdwbwwnyp.php
- AVR latency anecdote: https://forums.whathifi.com/threads/audio-delay-in-new-av-receiver-whats-normal.113439/latest
- HDMI latency data: https://www.manualslib.com/manual/2966329/Felston-Hd940.html?page=33 , https://hdmi.org/spec2sub/lip
- miniDSP DDRC-22 latency: https://support.minidsp.com/support/solutions/articles/47000681671-what-is-the-processing-latency-through-a-ddrc-22-unit-

**Other**
- Espressif, cores with FPU (the ESP32-C6 has none): https://developer.espressif.com/blog/2025/10/cores_with_fpu/

**Repo files**
- Design docs: [eq-iir-design.md](eq-iir-design.md) §2, §3, §4, §5, §7, §9; [cmoda7-board.md](cmoda7-board.md) (Clock; read as the Cmod A7 transition plan, whose Phase 3 then held the rough FIR budget); [control-design.md](control-design.md) §3, §9; [rx-asrc-design.md](rx-asrc-design.md), [asrc-tracker.md](asrc-tracker.md), [asrc-numerics.md](asrc-numerics.md); [optical-board.md](optical-board.md) (planned, not built); [control-board.md](control-board.md)
- Board: [cmoda7/README.md](../cmoda7/README.md) (Results: setup +2.791 ns, hold +0.006 ns); [cmoda7/rtl/cmoda7_top.vhd](../cmoda7/rtl/cmoda7_top.vhd) (`G_FS_CODE` 2)
- RTL:
  - [rtl/eq/eq_iir.vhd](../rtl/eq/eq_iir.vhd) (node RAM addressing, "node 0 is shared")
  - [rtl/eq/eq_ctl.vhd](../rtl/eq/eq_ctl.vhd) (upload, commit and bypass rules)
  - [rtl/system/eq_rx_asrc.vhd](../rtl/system/eq_rx_asrc.vhd)
  - [rtl/system/eq_board_core.vhd](../rtl/system/eq_board_core.vhd) (`sel` 2 bits, status bytes 3/53, decoder, button)
  - [rtl/system/selftest_pkg.vhd](../rtl/system/selftest_pkg.vhd) (`LEN_STATUS`, `ST_VERSION`; 164 and 8 when this was written)
  - [rtl/system/selftest_uart.vhd](../rtl/system/selftest_uart.vhd) (32·G_BAUD ≤ G_CLK_HZ)
  - [rtl/asrc/asrc_coef_pkg.vhd](../rtl/asrc/asrc_coef_pkg.vhd) (`ASRC_DELAY` 40)
  - [rtl/testgen/testgen.vhd](../rtl/testgen/testgen.vhd)
- Tests: [sim/tb/selftest/tb_selftest.vhd](../sim/tb/selftest/tb_selftest.vhd) (`I` 4 and `W` 6 in the reject list)
- Models: [model/testgen_model.py](../model/testgen_model.py), [model/eq_iir.py](../model/eq_iir.py) (`settle_samples`, `warm_code`, `bank_writes`: k = 5..7 spare except the gain word), [model/eq_coef.py](../model/eq_coef.py)
- Host and firmware: [host/selftest_proto.py](../host/selftest_proto.py), [host/juli.py](../host/juli.py) (capture only), [esp32/partitions.csv](../esp32/partitions.csv) (`storage` 0xD0000), `esp32/components/fpga_proto/include/fpga_proto.h` (`FPGA_STATUS_LEN` 164), [pyproject.toml](../pyproject.toml) (no `sounddevice` yet)
- Design record: [fpga-room-eq-conversation.md](../fpga-room-eq-conversation.md) Part 6
