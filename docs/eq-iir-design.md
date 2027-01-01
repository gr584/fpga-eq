# IIR EQ for the Cmod A7 — biquad engine with crossfaded changes

Status: **built, verified in simulation and on the Cmod A7. Since 2026-12-27 a FIR sits ahead of
it** ([eq-fir-design.md](eq-fir-design.md)), which brought each bank an input
of its own, a third tap and more commands; that page describes them, this one the filters.
[rtl/eq/eq_iir.vhd](../rtl/eq/eq_iir.vhd) (engine) and
[rtl/eq/eq_ctl.vhd](../rtl/eq/eq_ctl.vhd) (commands), joined in
[rtl/eq/eq_block.vhd](../rtl/eq/eq_block.vhd), match the Python model
[model/eq_iir.py](../model/eq_iir.py) bit for bit (2026-12-06; with the FIR's additions
`ChainIir` and `ChainCtl` in [model/eq_fir.py](../model/eq_fir.py)). The block sits in
`eq_rx_asrc` between the ASRC and `spdif_tx`. On the board, `host/selftest.py`'s EQ
checks pass: status only on 2026-12-11, and with audio on 2026-12-12 (upload, crossfade,
bypass and edit, tone levels on the Juli@ recording;
[cmoda7/README.md](../cmoda7/README.md#on-the-board)). Where this page and the model
differ, the model wins.

Filter design is the RBJ "Audio EQ Cookbook" in double precision: peak, low and high
shelf, low and high pass, notch, all-pass (`design(kind, f, q, gain_db)` in
[model/biquad.py](../model/biquad.py)), the set of the control API
([control-design.md section 6](control-design.md#6-http-api)). The model quantizes a
design to coefficient words, which the hardware uses as they are. Status byte 75 names
this EQ to a host (kind 1, [4](#4-commands)).

## Contents

1. [Design choices](#1-design-choices)
2. [Number formats](#2-number-formats)
3. [Changes: bank switches, bypass, crossfade](#3-changes-bank-switches-bypass-crossfade)
4. [Commands](#4-commands)
5. [Engine](#5-engine)
6. [Resources and timing](#6-resources-and-timing)
7. [Quality](#7-quality)
8. [Tests](#8-tests)
9. [Open points](#9-open-points)

## 1. Design choices

The engine's own error is the final rounding to 24 bits (0.29 LSB rms, −149 dBFS),
about 45 dB below the ASRC's (THD+N about −105 dB, [asrc-numerics.md](asrc-numerics.md)).
So quality is mostly not in the noise floor. It is in the four places below, where a
smaller engine falls short (the user's decision of 2026-12-06 was to design this EQ for
quality, since the Artix-7 has the fabric). The figures for 32-bit coefficients and
+12 dB nodes come from the project's first, smaller EQ engine (the retired MAX1000's, in
git history up to commit 59794ce).

| Choice | Why it matters |
|---|---|
| **Both banks always run; a change crossfades** from the old filters to the new ones, after an optional **warm-up** in which the restarted filters settle unheard; bypass crossfades too | without it, a hard bank switch with clear would be the only audible artefact left: it deviates by −19 dBFS from the ideal transition, with warm-up and fade by −104 dBFS ([7](#7-quality)) |
| **48-bit Q4.44 coefficients, range ±8** | response error ≤ 0.00001 dB; 32-bit Q3.29 words err up to 0.05 dB for low-frequency, high-Q filters (2.2 dB in the null of a 15 Hz Q 30 notch). The range allows single bands up to +18 dB (±4 would stop at +12 dB) |
| **±16 × full scale (+24 dB) inside the cascade** | stacked boosts ahead of a negative preamp (the gain word sits after the cascade) would clip inside the cascade from +12 dB on with ±4 × full scale nodes |
| **32 bands** per channel (generic, `G_STAGE_LOG2` = 5) | room for a room-correction set plus shelves, crossovers (an LR8 is 4 biquads) and subsonic filters |
| **Nodes 20 bits below the sample LSB, the whole 44-bit remainder** kept | the error feedback is exact; the engine adds nothing measurable to the output rounding, also for 32 bands (nodes 9 bits below the LSB with a 12-bit remainder measured 0.29–0.30 LSB rms, max 0.67 LSB) |

Also part of the design:

- **Direct Form I with first-order error feedback.** Plain DF1 rounds each stage's
  output, and the poles amplify that rounding: the noise gain of a 20 Hz Q 10 peak is
  about 84 dB. With error feedback each node keeps the remainder of the sum that made
  it, and the stage's next sum starts at it, so the error is shaped by (1 − z⁻¹); that
  zero at DC cancels the poles' gain at low frequencies, and the floored result has no
  DC bias ([2](#2-number-formats)). The cost is the remainder bits in the node RAM word
  and a start value for the accumulator.
- **The stages always run, also with bypass.** The history of a DF1 stage is its own
  past inputs and outputs. If the filter changes and keeps a history that belongs to
  another filter, a low-frequency resonator turns the mismatch into an oscillation
  about 1 / sin(ω₀) times larger: about 150× at 50 Hz. A switch from a mild EQ to one
  with a 50 Hz notch and a 42 Hz Q 8 cut, keeping the old history, rings at full scale
  (`test_clear_restarts_and_handoff_continues` checks that it saturates). Hence the
  restart choices of [3](#3-changes-bank-switches-bypass-crossfade), and a bypass that
  only changes the tap, so the history stays in step.
- **Two banks and whole-bank uploads with a CRC-checked commit** ([4](#4-commands)).
- **The preamp is the gain word** (word 5 of stage 0 per channel), applied after the
  cascade; it needs no command or hardware of its own.

Not done, because they would not change the output: TPDF dither or noise shaping to
24 bits (the engine's error is already the output rounding, 30 dB below any DAC's noise
floor, and the ASRC's own error dithers it), a wider input from the ASRC (the ASRC's
error is 45 dB above its 24-bit rounding).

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
  near z = 1, and there is no DC bias although the result is floored.
- **Exactness:** with unity gain and no change, bypass is bit-exact; a crossfade between
  two sides that carry the same signal at unity gain is exact too, because the two
  weights add up to exactly 2^44.

## 3. Changes: bank switches, bypass, crossfade

**Both banks always run**, each with its own input (node 0: a FIR bank or the delayed input,
[eq-fir-design.md](eq-fir-design.md#2-signal-path)) and filter history. The output comes from the
active side ("cur"); during a change it is a linear crossfade from cur to the next side. A side
is a bank and a tap: chain (the last node) times that bank's gain word, dry (the delayed input,
"bypass") times its dry gain word, or FIR only (node 0) times the gain word. A change is one of:

- **Bank switch** (a commit): the other bank becomes the next side, with the current
  tap. Its filters restart in the first sample of the change, either
  - **cleared:** the history counts as zero (the terms of age 1 and 2 and the remainder
    in that sample, the terms of age 2 in the next), so from then on the bank's output
    equals that of a freshly started engine; or
  - **handoff:** the same terms are read from the active bank, i.e. the new filters
    continue the old ones' history (a switch without clear).
- **Tap change** (bypass on or off): the next side is the same bank with the other tap; nothing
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
  both banks. Until the first commit the gain is unity, and only the dry tap can be chosen.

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
| Instant (a hard switch) | either | 0 | 0 |

A warm-up delays the audible change by its length (0.2 s for the slider example, 0.4 s
for the preset example), which the web page's 150 ms debounce already makes the user
wait for in part. Figures: [7](#7-quality).

## 4. Commands

The letters `A`, `D`, `X`, `Y` come in on both command ports (USB and the XIAO's); their
frames, the board's decoder and the record fields are in
[uart-link.md](uart-link.md#commands). [rtl/eq/eq_ctl.vhd](../rtl/eq/eq_ctl.vhd) is
portable: it takes one-clock strobes and a data word from the decoder, not letters.

| Command | Data | Effect |
|---|---|---|
| `A` start | bit 0 = restart cleared (else handoff), bits 7..4 = fade code (2^code samples), bits 31..16 = warm-up (× 16 samples) | opens an upload into the shadow bank: word pointer 0, CRC restarted; the parameters are kept for the commit. **Rejected** (and any open upload closed) while a change is pending or running |
| `D` word | one 32-bit word | the next word of the bank, two per coefficient (below); into the CRC; the second of a pair writes the 48-bit RAM word into the shadow bank. Rejected (and the upload closed) if none is open or all words are in |
| `X` commit | CRC-32 | if the upload is open, complete and the CRC matches **and no change runs**: the engine gets a bank switch with the start's parameters. Otherwise rejected, nothing changes. Closes the upload either way |
| `Y` tap | bits 1..0 = tap (0 chain, 1 dry = bypass, 2 FIR only), bits 7..4 = fade code | a tap change (it fades even if the tap does not change). **Rejected** while a change is pending or running, and for any tap but dry before the first commit |

With the FIR came more conditions for `X` (the path in the image) and the commands `H`, `J`, `Z`:
[eq-fir-design.md](eq-fir-design.md#7-commands).

- **Upload format:** always a whole bank, 2^(G+5) words: 1024 for 32 biquads. Each RAM
  word (address ch & stage & k in the bank, k = 0..4 the stage words, k = 5 of stage 0
  the gain; k = 6 and 7 of stage 0 the path (0: keep source and delays) and the gain of the dry
  tap ([eq-fir-design.md](eq-fir-design.md#6-path-changes)); the rest 0) as its 64-bit two's complement value in two words, low word
  first; the FPGA keeps bits 47..0 (the high word's bits 31..16 are the sign extension
  and ignored, but in the CRC). An upload is 1026 frames, 72 ms at 1 Mbaud.
  `bank_image()` makes the words, `bank_crc()` the CRC, `start_data()` and
  `bypass_data()` the `A` and `Y` data; `host/selftest_proto.py` `eq_upload()` the
  frames.
- **Why a whole bank:** the shadow bank never has to be a copy of the active one, so no
  copy engine is needed, and the CRC of the last accepted upload identifies the whole
  active bank. The status record has it for both banks (bytes 76..83) and tells a host (the XIAO after a restart)
  whether the FPGA holds the settings it expects.
- **CRC-32** as zlib's (reflected polynomial 0xEDB88320, init and final xor
  0xFFFFFFFF), over the words as little-endian bytes, computed one bit per clock (32
  clocks per word). The XIAO computes it in plain C (`fpga_crc32` in
  [esp32/components/fpga_proto](../esp32/components/fpga_proto)). A lost, repeated or
  foreign frame, an interrupted upload, or uploads from both ports at once all end in a
  rejected commit, and the sender starts again.
- **Writes** happen on the clock after the second word of a pair, at any time: the
  shadow bank is never in use (an upload opens only while no change runs, a commit
  closes it, and a bypass change during an upload keeps the bank). Nothing waits for the
  engine.
- **"A change runs"** (`st_change`) is the engine's `sw_busy` or a request that waits for T_IN
  or is on its way to it. A host sends a command, then `T`, and waits for a record without the flag before
  the next change; the XIAO does that anyway after every commit.
- **Status** (format 12, [uart-link.md](uart-link.md#record-format)): byte 88 has the tap,
  the active bank, its source and "upload open" (the active side: during a change still the
  old one), and b3 = a change is pending or running; byte 75: b2..0 = log2 of the biquads
  per channel (5), b3 = the EQ's kind, always 1 (this EQ). Bytes 76..83: the CRC of each bank's
  upload (0: empty); 84..87 the commit counter. Rejected commands count with the others
  (the record's command counters).

## 5. Engine

One multiply-accumulate per clock, fully pipelined. Per sample (in_valid = clock 0):

| Clock | Work |
|---|---|
| 1..8 | IN: node 0 of the four streams, then their dry values as node N + 1 (the inputs must hold for these clocks) |
| 1..4 | W: the gain words of (cur, A), (next, A), (cur, B), (next, B); a separate multiplier makes the four weights by clock 9 |
| 5 .. 20N + 4 | ST: for each stage s, for each of the four streams (bank 0 ch A, bank 0 ch B, bank 1 ch A, bank 1 ch B), the five terms on five clocks: −a1 · node s+1 [n−1] (with its remainder), −a2 · node s+1 [n−2], b1 · node s [n−1], b2 · node s [n−2], b0 · node s [n] |
| 20N + 14 .. +17 | OUT: per channel v_cur · w_cur, v_next · w_next |
| 20N + 27 | out_valid: **667 clocks for N = 32** (7.4 µs at 90.625 MHz) |

- **Term pipeline:** RAM read address at t, RAM output register t + 1, operands t + 2,
  multiplier t + 3 .. t + 6 (a 48 × 48 product in nine DSP48E1 slices, registered),
  accumulator t + 7. After an op's last term: node and remainder at t + 8, written at
  t + 9. A stream's next op needs that node at its last term, 20 clocks after the
  previous last term, so it is always there 10 clocks early: interleaving the four
  streams hides the pipeline.
- **Memories** (both inferred as block RAM by Vivado): coefficient RAM 2^(G+5) × 48
  (address bank & ch & stage & k; after configuration identity stages and unity gains in
  both banks), node RAM 2^(G+5) × 92 (node and remainder; address bank & ch & node &
  slot, slot = sample count − age mod 4).
- **Restart flags** per bank and sample: zero (clear) or other-bank (handoff) for the
  terms of age 1 (and the remainder) and of age 2, set at in_valid; the next sample
  keeps the age-2 flag.
- **Interface:** `in_valid` while `busy` is ignored; `out_a`, `out_b` are final at
  `out_valid` and hold until the next sample's OUT; `rst` sets them to 0 and restarts the
  control (bank 0, tap dry, no change, the next sample clears both banks). `sat_node` and `sat_out`
  come with `out_valid`: a node in a bank in use, or an output, saturated in this sample.
  The coefficient RAM keeps its contents through `rst`.
- **In the system** it starts at a fixed clock after the FIR, 1,500 clocks after `out_tick`, and
  is done at 2,167, of 1,888 per output sample: the transmitter takes the sample 2 output
  periods after its tick ([eq-fir-design.md](eq-fir-design.md#schedule)).
- **More stages** cost almost no logic, only RAM words and clocks (20 per stage): by
  the formula, 64 stages per channel (`G_STAGE_LOG2` = 6) would take 1,307 clocks, which
  still fits the period (our estimate; not built or simulated).

## 6. Resources and timing

Vivado 2026.2, `tools/vivado_check.sh -c 90.625 eq_iir` (out of context, post-synthesis
estimate), 2026-12-22, before the FIR's additions:

| | |
|---|---|
| Slice LUTs | 796 |
| Registers | 748 |
| Block RAM | 4.5 tiles (coefficients 1024 × 48, nodes 1024 × 92) |
| DSP48E1 | 12 (9 for the 48 × 48 multiplier, 3 for the weights) |
| Setup slack at 90.625 MHz | +4.93 ns (+4.07 ns at 98.3 MHz, 2026-12-06, the same resources) |

In the whole Cmod build of 2026-12-06 (`cmoda7/build.sh`, placed and routed, then on the
board's 12 MHz through the MMCM at 98.3077 MHz) the block (`eq_ctl` + `eq_iir`) takes
756 LUTs, 978 registers, 4.5 block RAM tiles and 12 DSP48E1. The current build (clock
plan D, 90.625 MHz, 2026-12-12) meets timing with +2.791 ns of setup slack
([cmoda7/README.md](../cmoda7/README.md#results)).

## 7. Quality

Model figures, `uv run pytest -s model/tests/test_eq_iir.py`.

**Coefficient quantization** (largest deviation of the magnitude response from the
unquantized design, 10 Hz .. 20 kHz, Q4.44):

| Filter | Deviation |
|---|---|
| 20 Hz Q 10, ±12 dB | 3.5e-7 dB |
| 12 Hz Q 16, −10 dB | 1.6e-6 dB |
| 30 Hz Q 20, +6 dB | 2.7e-7 dB |
| 15 Hz notch Q 30 | 1.0e-5 dB |
| 50 Hz notch Q 30 | 7.5e-6 dB |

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
nothing measurable. No limit cycles: after the input stops, the output decays to
exactly 0.

**Changes.** Worst deviation of the output from the ideal transition (the crossfade of
the old and the new EQ, both running in steady state) for a preset switch from flat to
a 40 Hz Q 4 +6 dB peak and a 70 Hz Q 4 −8 dB cut, on 41/70 Hz tones at −8/−12 dBFS:

| How | Deviation |
|---|---|
| Hard switch with clear (no warm-up, fade 0) | −18.6 dBFS |
| Clear, fade 1024, no warm-up | −23.1 dBFS |
| Clear, warm-up for 40 dB (9,952 samples), fade 1024 | −65.3 dBFS |
| Clear, warm-up for 80 dB (19,888 samples), fade 1024 | −104.4 dBFS |

And for a slider edit (the 40 Hz peak from +6 to +6.5 dB): handoff with no warm-up
−38 dBFS whatever the fade (a smooth settling over the filter's time constant, not a
click); handoff with a 40 dB warm-up and fade 1024 −82 dBFS, with an 80 dB warm-up
−121 dBFS (clear: −62 and −102 dBFS, so handoff is the better restart for small edits).

## 8. Tests

- **pytest, `model/tests/test_biquad.py` (6 tests):** the RBJ designs against the
  cookbook definitions (gain at f0, shelf plateaus, −3 dB points, notch depth, all-pass
  flatness) and their input checks.
- **pytest, `model/tests/test_eq_iir.py` (29 tests):** coefficient range; quantized
  response; RAM layout and start contents; the upload image and CRC; identity, bypass
  and equal-side crossfades bit-exact; fixed point against floating point; the fast
  single-channel path against the engine; no limit cycles; settling times; +24 dB
  headroom; output and node saturation; random words never overflow the accumulator;
  change timing (warm-up, fade, completion, busy, ignored and late requests); clear
  against a fresh engine, and handoff with fade 0 as a hard switch that keeps the
  history (a big change that way rings at full scale); the crossfade against the
  steady-state mix; change transients (above); reset; writes into a bank in use
  refused; the command layer's rules; the vector file format.
- **VUnit `tb_eq_iir` on NVC (5 configurations,
  [sim/tb/eq/vunit_cfg.py](../sim/tb/eq/vunit_cfg.py)):** every output compared with the
  model, every sample's latency, `busy`, and the change status after each in_valid;
  requests in the idle gap, during a sample and on an in_valid clock, some while busy
  (ignored); coefficient writes during samples; `in_valid` pulses while busy; resets,
  also in the middle of a fade.
  - `init`: start contents, tap and bank changes with fades on identity banks.
  - `filters`: realistic EQs (including 12 Hz Q 16 and 15 Hz Q 30 notches), every kind
    of change, a reset in a fade; nothing may saturate.
  - `saturate`: node and output saturation, also during a fade.
  - `random`: random 48-bit words, nodes, taps, requests and resets (`G_STAGE_LOG2` = 2).
  - `small`: the same with `G_STAGE_LOG2` = 1.
- **VUnit `tb_eq_block` (3 configurations):** the whole chain with its commands
  ([eq-fir-design.md](eq-fir-design.md#10-tests)).
- **VUnit `tb_eq_system` `48000Hz_+200ppm_eq` and `48000Hz_+200ppm_eq_planD`:** the
  system path (receiver, ASRC, this EQ, transmitter) with an upload through the
  commands, at the simulation default clock and at clock plan D's: the tone levels
  match the quantized filter.
- **VUnit `tb_selftest` `eq` (`44100Hz_upload_commit_bypass`):** the board core with an
  upload over the 1 Mbaud UART (8 biquads, `G_EQ_STAGE_LOG2` = 3, so a 256-word upload),
  committed with clear and a 256-sample crossfade: the change flag in the requested
  record, the second upload's start rejected while the fade runs, the EQ kind and size
  in every record, the tone levels ([uart-link.md](uart-link.md#simulation)).
- **Hardware:** `host/selftest.py --eq` (on by default) reads the EQ's kind and size
  from the status record, uploads 1024-word banks and commits with 64-sample fades
  ([uart-link.md](uart-link.md#self-test)). It passed on the Cmod A7: status only on
  2026-12-11, with audio on 2026-12-12 and through that day's one-hour soak
  ([cmoda7/README.md](../cmoda7/README.md#on-the-board)). Since 2026-12-26 `--exact` also
  compares white noise through all 32 biquads of both channels with the model: equal in
  every bit, with the [resampler bypassed](uart-link.md#resampler-bypass).

## 9. Open points

- The XIAO firmware chooses warm-up and fade per change ([3](#3-changes-bank-switches-bypass-crossfade));
  its filter design must reproduce `stage_words()` bit for bit (48-bit words), checked
  against the golden vectors of `model/eq_coef.py`.
- The chain with the FIR passed its bench test on the board, an hour of random changes included
  (step F10, 2026-12-27; [eq-fir-design.md](eq-fir-design.md#10-tests)).
