# IIR EQ for the Cmod A7 — biquad engine with crossfaded changes

Status 2026-12-06: **built and verified in simulation; not on hardware yet** (the board
is not in hand). [rtl/eq/eq_iir.vhd](../rtl/eq/eq_iir.vhd) (engine) and
[rtl/eq/eq_ctl.vhd](../rtl/eq/eq_ctl.vhd) (commands), joined in
[rtl/eq/eq_block.vhd](../rtl/eq/eq_block.vhd), match the Python model
[model/eq_iir.py](../model/eq_iir.py) bit for bit. The block sits in `eq_rx_asrc`
between the ASRC and `spdif_tx` in the Cmod A7 build. Where this page and the model
differ, the model wins.

This is the second IIR EQ of the project. The first, sized to fit the MAX1000's 10M08,
stays on that board: [max1000-eq-iir.md](max1000-eq-iir.md) (user decision,
2026-12-06: the A7 has more fabric, so its EQ is redesigned for quality, and the old one
becomes MAX1000-only). Both use the same command letters, the same block ports and the
same filter designs ([model/biquad.py](../model/biquad.py)); `eq_board_core`'s generic
`G_EQ_M10` picks the board's EQ, and status byte 62 tells a host which one it talks to.

## Contents

1. [What changed against the MAX1000's EQ, and why](#1-what-changed-against-the-max1000s-eq-and-why)
2. [Number formats](#2-number-formats)
3. [Changes: bank switches, bypass, crossfade](#3-changes-bank-switches-bypass-crossfade)
4. [Commands](#4-commands)
5. [Engine](#5-engine)
6. [Resources and timing](#6-resources-and-timing)
7. [Quality](#7-quality)
8. [Tests](#8-tests)
9. [Open points](#9-open-points)

## 1. What changed against the MAX1000's EQ, and why

The MAX1000's engine was already numerically good: its own error is the final rounding
to 24 bits (0.29 LSB rms, −149 dBFS), about 45 dB below the ASRC's (THD+N about
−105 dB, [asrc-numerics.md](asrc-numerics.md)). So "more quality" is mostly not in the
noise floor. It is in four places where the MAX1000's EQ falls short:

| | MAX1000 (`eq_iir_m10`) | Cmod A7 (`eq_iir`) | Why it matters |
|---|---|---|---|
| **Changes** | bank switch between two samples; big changes need a clear, which restarts the filters with a step | **both banks always run; a change crossfades** from the old filters to the new ones, after an optional **warm-up** in which the restarted filters settle unheard; bypass crossfades too | the only audible artefact left: a preset switch with clear deviates by −19 dBFS from the ideal transition, with warm-up and fade by −104 dBFS ([7](#7-quality)) |
| **Coefficients** | 32-bit Q3.29, range ±4 | **48-bit Q4.44, range ±8** | response error ≤ 0.00001 dB instead of up to 0.05 dB for low-frequency, high-Q filters (2 dB in the null of a 15 Hz Q 30 notch); single bands up to +18 dB instead of +12 dB |
| **Headroom inside the cascade** | ±4 × full scale (+12 dB) | **±16 × full scale (+24 dB)** | stacked boosts ahead of a negative preamp (the gain word sits after the cascade) clip inside the cascade on the MAX1000 from +12 dB on |
| **Bands** | 16 biquads per channel | **32** (generic, `G_STAGE_LOG2` = 5) | room for a room-correction set plus shelves, crossovers (an LR8 is 4 biquads) and subsonic filters |
| Node precision | 9 bits below the sample LSB, 12-bit remainder | 20 bits below the LSB, whole 44-bit remainder | the error feedback is exact; the engine adds nothing measurable to the output rounding, also for 32 bands |

Kept: Direct Form I with first-order error feedback (its noise shaping is what keeps
low-frequency poles quiet), two banks and whole-bank uploads with a CRC-checked commit,
the RBJ cookbook designs. Not done, because they would not change the output: TPDF dither
or noise shaping to 24 bits (the engine's error is already the output rounding, 30 dB
below any DAC's noise floor, and the ASRC's own error dithers it), a wider input from
the ASRC (the ASRC's error is 45 dB above its 24-bit rounding).

## 2. Number formats

| Quantity | Format |
|---|---|
| Sample (in, out) | 24-bit, full scale ±2^23 |
| Coefficient word | 48-bit Q4.44, range [−8, 8). Each stage is 5 words: `b0, b1, b2, −a1, −a2` (a0 = 1; the a's are stored negated so the engine only adds) |
| Gain word | a coefficient (unity 2^44), applied to the last node. Word 5 of stage 0 of each channel |
| Node (a stage's output) | 48-bit, sample × 2^20: 20 bits below the 24-bit LSB, ±16 × full scale (+24 dB headroom) |
| Stage sum | acc = e + the five products c × v, exact (98-bit accumulator; \|acc\| < 5 × 2^94 + 2^44 < 2^97, so it cannot overflow for any words and inputs) |
| Stage result | node = acc >> 44, floored, saturated to 48 bits; remainder e = acc mod 2^44, stored with the node |
| Weights | w_cur = (gain_cur × (2^16 − g)) >> 16, w_next = (gain_next × g) >> 16; g in [0, 2^16] is the crossfade position (0 outside a change) |
| Output | acc = 2^63 + v_cur × w_cur + v_next × w_next; out = acc >> 64 (round half up), saturated to 24 bits |

- **Why ±8:** RBJ boosts reach b0 → A² ≈ 7.9 at +18 dB, the most a sane room EQ asks
  of one band; shelves stay below 8 as well (`test_coef_range`).
- **Error feedback:** each node keeps the whole remainder of the sum that made it, and
  the stage starts its next sum at it, so y[n] = (S[n] + e[n−1] − e[n]) / 2^44: the
  rounding error is shaped by (1 − z⁻¹), a zero at DC against the noise gain of poles
  near z = 1, and there is no DC bias although the result is floored (as on the MAX1000,
  [max1000-eq-iir.md](max1000-eq-iir.md#error-feedback-and-why), now with the whole
  remainder instead of 12 bits of it).
- **Exactness:** with unity gain and no change, bypass is bit-exact; a crossfade between
  two sides that carry the same signal at unity gain is exact too, because the two
  weights add up to exactly 2^44.

## 3. Changes: bank switches, bypass, crossfade

**Both banks always run**, each with its own filter history (node 0, the input, is
shared). The output comes from the active side ("cur"); during a change it is a linear
crossfade from cur to the next side. A side is a bank and a tap (the last node, or node 0
for bypass) times that bank's gain word. A change is one of:

- **Bank switch** (a commit): the other bank becomes the next side, with the current
  tap. Its filters restart in the first sample of the change, either
  - **cleared:** the history counts as zero (the terms of age 1 and 2 and the remainder
    in that sample, the terms of age 2 in the next), as on the MAX1000; or
  - **handoff:** the same terms are read from the active bank, i.e. the new filters
    continue the old ones' history (the MAX1000's switch without clear).
- **Bypass change:** the next side is the same bank with the other tap; nothing
  restarts.

Then **warm-up** samples (`warm` × 16) in which the output stays all cur while the
restarted filters settle unheard, then the **crossfade**: g rises by 2^16 / 2^fade per
sample, so the output reaches the next side in 2^fade samples (fade 0: at once). In the
sample after g reached 2^16 the next side becomes cur and the change is over.

Rules (the engine's, enforced by the command layer):

- A request is taken at the next sample that starts with no change running; a change
  never starts in the sample in which the previous one ends, so a handoff always reads a
  bank whose whole history belongs to it.
- Requests while one is pending or running are ignored, and the commands that would
  need one are rejected ([4](#4-commands)).
- Writes go only to the bank that is neither cur nor part of a change. That bank keeps
  running on the garbage of half-written coefficients; no output ever uses it, because a
  change into it restarts it first.
- After configuration and reset: bank 0, bypass on, no change; the first sample clears
  both banks.

**Why linear in amplitude:** both sides are filtered versions of the same input, so they
are strongly correlated; a linear crossfade keeps the level of correlated signals (an
equal-power fade would bulge by up to 3 dB in the middle). A one-LSB-per-sample step of
g also means there is no zipper.

**Choosing warm-up and fade** (the host decides; model helpers `settle_samples()`,
`warm_code()`). The restarted filters start with a transient (their response to the
signal "switching on"); it decays with their slowest pole, whose radius r gives
20 log10(r) dB per sample (a peak: r ≈ 1 − sin ω0 / (2QA), A = 10^(gain/40), so boosts at
low frequencies are slowest: a 40 Hz Q 4 +6 dB peak takes about 10,000 samples for
40 dB). Recommended:

| Change | Restart | Warm-up | Fade |
|---|---|---|---|
| Another preset, other band types, big changes | clear | `warm_code(new stages, db=80)` | 10 (21 ms) |
| A slider edit (one band a little) | handoff | `warm_code(new stages, db=40)` | 10 |
| Bypass on / off | – | 0 | 10 |
| Instant (as on the MAX1000) | either | 0 | 0 |

A warm-up delays the audible change by its length (0.2 s for the slider example, 0.4 s
for the preset example), which the web page's 150 ms debounce already makes the user
wait for in part. Figures: [7](#7-quality).

## 4. Commands

The letters are the MAX1000's (`A`, `D`, `X`, `Y`); only the data of `A` and `Y`, the
upload length and the "a change runs" rejections are new.
[rtl/eq/eq_ctl.vhd](../rtl/eq/eq_ctl.vhd) takes one-clock strobes and a data word from
the board's decoder.

| Command | Data | Effect |
|---|---|---|
| `A` start | bit 0 = restart cleared (else handoff), bits 7..4 = fade code (2^code samples), bits 31..16 = warm-up (× 16 samples) | opens an upload into the shadow bank: word pointer 0, CRC restarted; the parameters are kept for the commit. **Rejected** (and any open upload closed) while a change is pending or running |
| `D` word | one 32-bit word | the next word of the bank, two per coefficient (below); into the CRC; the second of a pair writes the 48-bit RAM word into the shadow bank. Rejected (and the upload closed) if none is open or all words are in |
| `X` commit | CRC-32 | if the upload is open, complete and the CRC matches **and no change runs**: the engine gets a bank switch with the start's parameters. Otherwise rejected, nothing changes. Closes the upload either way |
| `Y` bypass | bit 0 = bypass, bits 7..4 = fade code | a bypass change (it fades even if the tap does not change). **Rejected** while a change is pending or running |

- **Upload format:** always a whole bank, 2^(G+5) words: 1024 for 32 biquads. Each RAM
  word (address ch & stage & k in the bank, k = 0..4 the stage words, k = 5 of stage 0
  the gain, the rest 0) as its 64-bit two's complement value in two words, low word
  first; the FPGA keeps bits 47..0 (the high word's bits 31..16 are the sign extension
  and ignored, but in the CRC). An upload is 1026 frames, 72 ms at 1 Mbaud.
  `bank_image()` makes the words, `bank_crc()` the CRC, `start_data()` and
  `bypass_data()` the `A` and `Y` data; `selftest_proto.eq_upload()` the frames.
- **CRC-32** as zlib's, over the words as little-endian bytes, one bit per clock (32
  clocks per word), as on the MAX1000.
- **Writes** happen on the clock after the second word of a pair, at any time: the
  shadow bank is never in use (an upload opens only while no change runs, a commit
  closes it, and a bypass change during an upload keeps the bank). Unlike the MAX1000,
  nothing waits for the engine.
- **"A change runs"** (`st_change`) is the engine's `sw_busy` or a request on its way to
  it. A host sends a command, then `T`, and waits for a record without the flag before
  the next change; the XIAO does that anyway after every commit.
- **Status** (format 5, [max1000/README.md](../max1000/README.md#commands)): byte 0 has
  bypass, the active bank and "upload open" as before (the active side: during a change
  still the old one); byte 62: b2..0 = log2 of the biquads per channel (5), b3 = 1 (the
  Cmod A7's EQ; 0 = the MAX1000's), b4 = a change is pending or running. Bytes 57..61:
  the CRC of the last accepted upload and the commit counter.

## 5. Engine

One multiply-accumulate per clock, fully pipelined. Per sample (in_valid = clock 0):

| Clock | Work |
|---|---|
| 1, 2 | IN: node 0 of ch A, B ← sample << 20 (the inputs are registered with in_valid) |
| 1..4 | W: the gain words of (cur, A), (next, A), (cur, B), (next, B); a separate multiplier makes the four weights by clock 9 |
| 5 .. 20N + 4 | ST: for each stage s, for each of the four streams (bank 0 ch A, bank 0 ch B, bank 1 ch A, bank 1 ch B), the five terms on five clocks: −a1 · node s+1 [n−1] (with its remainder), −a2 · node s+1 [n−2], b1 · node s [n−1], b2 · node s [n−2], b0 · node s [n] |
| 20N + 14 .. +17 | OUT: per channel v_cur · w_cur, v_next · w_next |
| 20N + 27 | out_valid: **667 clocks for N = 32** (6.8 µs at 98.3 MHz, 7.4 µs at 90.625 MHz) |

- **Term pipeline:** RAM read address at t, RAM output register t + 1, operands t + 2,
  multiplier t + 3 .. t + 6 (a 48 × 48 product in nine DSP48E1 slices, registered),
  accumulator t + 7. After an op's last term: node and remainder at t + 8, written at
  t + 9. A stream's next op needs that node at its last term, 20 clocks after the
  previous last term, so it is always there 10 clocks early: interleaving the four
  streams hides the pipeline.
- **Memories** (both inferred as block RAM by Vivado): coefficient RAM 2^(G+5) × 48
  (address bank & ch & stage & k; after configuration identity stages and unity gains in
  both banks), node RAM 2^(G+5) × 92 (node and remainder; address bank & ch & node &
  slot, slot = sample count − age mod 4; node 0 lives at bank 0 for both).
- **Restart flags** per bank and sample: zero (clear) or other-bank (handoff) for the
  terms of age 1 (and the remainder) and of age 2, set at in_valid; the next sample
  keeps the age-2 flag.
- **Interface:** `in_valid` while `busy` is ignored; `out_a`, `out_b` are final at
  `out_valid` and hold until the next sample's OUT; `rst` sets them to 0 and restarts the
  control (bank 0, bypass `G_BYPASS_RST`, no change, the next sample clears both banks).
  The coefficient RAM keeps its contents through `rst`.
- **In the system:** `eq_rx_asrc` feeds it the ASRC's output; the ASRC's sample comes up
  to about 330 clocks after `out_tick`, so the EQ's output is ready at most about 1,000
  clocks after it, of the 2,048 (clock step 1) or 1,888 (plan D) per output sample. The
  transmitter takes it at the next `out_tick`.

## 6. Resources and timing

Vivado 2026.2, `tools/vivado_check.sh -c 98.3077 eq_iir` (out of context, post-synthesis
estimate), 2026-12-06:

| | |
|---|---|
| Slice LUTs | 796 |
| Registers | 748 |
| Block RAM | 4.5 tiles (coefficients 1024 × 48, nodes 1024 × 92) |
| DSP48E1 | 12 (9 for the 48 × 48 multiplier, 3 for the weights) |
| Setup slack at 98.3 MHz | +4.07 ns |

In the whole Cmod build (`cmoda7/build.sh`, placed and routed, 2026-12-06) the block
(`eq_ctl` + `eq_iir`) takes 756 LUTs, 978 registers, 4.5 block RAM tiles and 12 DSP48E1;
the design meets 98.3 MHz with +2.29 ns of setup slack
([cmoda7/README.md](../cmoda7/README.md#results)). The MAX1000's build does not contain
this EQ: Quartus maps it to about 2,300 LEs for the 10M08 (`tools/quartus_check.sh`),
ten times the 224 the MAX1000 build leaves free.

## 7. Quality

Model figures, `uv run pytest -s model/tests/test_eq_iir.py`.

**Coefficient quantization** (largest deviation of the magnitude response from the
unquantized design, 10 Hz .. 20 kHz):

| Filter | Cmod A7 (Q4.44) | MAX1000 (Q3.29) |
|---|---|---|
| 20 Hz Q 10, ±12 dB | 3.5e-7 dB | 0.013 dB |
| 12 Hz Q 16, −10 dB | 1.6e-6 dB | 0.044 dB |
| 30 Hz Q 20, +6 dB | 2.7e-7 dB | 0.0098 dB |
| 15 Hz notch Q 30 | 1.0e-5 dB | 2.2 dB (around the null) |
| 50 Hz notch Q 30 | 7.5e-6 dB | 0.047 dB |

**Fixed point against double precision** (the same quantized cascade; input a −3 dBFS
1 kHz tone plus a −14 dBFS 41 Hz tone, gain −12 dB):

| Filters | Error rms | Max |
|---|---|---|
| 20 Hz Q 10 −12 dB / +12 dB | 0.288 / 0.287 LSB (−149.3 dBFS) | 0.50 LSB |
| 12 Hz Q 16 −10 dB | 0.288 LSB | 0.50 LSB |
| 10 Hz high pass Q 0.5 | 0.289 LSB | 0.50 LSB |
| 8-band room EQ | 0.289 LSB | 0.50 LSB |
| 32 bands (the room EQ four times) | 0.288 LSB | 0.50 LSB |

0.289 LSB rms and 0.50 LSB max are the final rounding to 24 bits alone: the engine adds
nothing measurable (the MAX1000's: 0.29–0.30 LSB rms, max 0.67 LSB). No limit cycles:
after the input stops, the output decays to exactly 0.

**Changes.** Worst deviation of the output from the ideal transition (the crossfade of
the old and the new EQ, both running in steady state) for a preset switch from flat to
a 40 Hz Q 4 +6 dB peak and a 70 Hz Q 4 −8 dB cut, on 41/70 Hz tones at −8/−12 dBFS:

| How | Deviation |
|---|---|
| Hard switch with clear (the MAX1000's way) | −18.6 dBFS |
| Clear, fade 1024, no warm-up | −23.1 dBFS |
| Clear, warm-up for 40 dB (9,952 samples), fade 1024 | −65.3 dBFS |
| Clear, warm-up for 80 dB (19,888 samples), fade 1024 | −104.4 dBFS |

And for a slider edit (the 40 Hz peak from +6 to +6.5 dB): handoff with no warm-up
−38 dBFS whatever the fade (a smooth settling over the filter's time constant, not a
click); handoff with a 40 dB warm-up and fade 1024 −82 dBFS, with an 80 dB warm-up
−121 dBFS (clear: −62 and −102 dBFS, so handoff is the better restart for small edits).

## 8. Tests

- **pytest, `model/tests/test_eq_iir.py` (29 tests):** coefficient range; quantized
  response (against the MAX1000's words too); RAM layout and start contents; the upload
  image and CRC; identity, bypass and equal-side crossfades bit-exact; fixed point
  against floating point; the fast single-channel path against the engine; no limit
  cycles; settling times; +24 dB headroom (where the MAX1000's nodes clip); output and
  node saturation; random words never overflow the accumulator; change timing (warm-up,
  fade, completion, busy, ignored and late requests); clear against a fresh engine and
  handoff against the MAX1000's switch without clear; the crossfade against the
  steady-state mix; change transients (above); reset; writes into a bank in use refused;
  the command layer's rules; the vector file format.
- **VUnit `tb_eq_iir` on NVC (5 configurations,
  [sim/tb/eq/vunit_cfg.py](../sim/tb/eq/vunit_cfg.py)):** every output compared with the
  model, every sample's latency, `busy`, and the change status after each in_valid;
  requests in the idle gap, during a sample and on an in_valid clock, some while busy
  (ignored); coefficient writes during samples; `in_valid` pulses while busy; resets,
  also in the middle of a fade.
  - `init`: start contents, bypass and bank changes with fades on identity banks.
  - `filters`: realistic EQs (including 12 Hz Q 16 and 15 Hz Q 30 notches), every kind
    of change, a reset in a fade; nothing may saturate.
  - `saturate`: node and output saturation, also during a fade.
  - `random`: random 48-bit words, requests and resets (`G_STAGE_LOG2` = 2).
  - `small`: `G_STAGE_LOG2` = 1, bypass off after reset.
- **VUnit `tb_eq_block` (2 configurations, `small` with 64-word banks and `full` with
  1024):** commands, status and audio together against `EqCtl` on `EqIir`: uploads with
  clear and handoff, warm-up and fades; start, commit and bypass rejected while a change
  runs; a commit rejected after a bypass change during the upload; wrong CRC, word
  counts, no start, restarted uploads; a reset in a change; random uploads.
- **VUnit `tb_eq_system` `48000Hz_+200ppm_eq`:** the system path (receiver, ASRC, this
  EQ, transmitter) with an upload through the commands: the tone levels match the
  quantized filter.
- **VUnit `tb_selftest` `eq` (`_a7`):** the board core with an upload over the 1 Mbaud
  UART (8 biquads, so 256 words as on the MAX1000), committed with clear and a 256-sample
  crossfade: the change flag in the requested record, the second upload's start rejected
  while the fade runs, the EQ kind and size in every record, the tone levels.
- **Hardware:** `selftest.py --board cmoda7 --eq` reads the EQ kind from the status
  record and runs the MAX1000's EQ checks with 1024-word uploads and 64-sample fades.
  Not run yet (no board).

## 9. Open points

- Hardware test on the Cmod A7 (Phase 1 of [cmod-a7-transition.md](cmod-a7-transition.md)).
- The XIAO firmware chooses warm-up and fade per change ([3](#3-changes-bank-switches-bypass-crossfade));
  its filter design must reproduce `stage_words()` bit for bit (48-bit words now).
- A whole-response hardware check (pink noise or a sweep through a known EQ), still open
  from the MAX1000 too.
- The FIR filter (Phase 3) comes after this EQ in the chain; the EQ's output is ready
  about 1,000 clocks after `out_tick`, so the FIR either works in the remaining ~900
  clocks or one sample later.
