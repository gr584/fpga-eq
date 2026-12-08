# The MAX1000's IIR EQ — biquad engine

**MAX1000 only (since 2026-12-06).** This is the EQ of the exploration board, sized to
fit next to everything else in the 10M08. The Cmod A7 has its own, redesigned for
quality: [eq-iir-design.md](eq-iir-design.md) (48-bit coefficients, 32 biquads,
crossfaded changes). Both sit behind the same command letters and the same block ports
(`eq_block_m10` / `eq_block`), and `eq_board_core`'s generic `G_EQ_M10` picks this one
for the MAX1000 build. The status record says which EQ a board has (byte 62).

Status 2026-12-05: **the core and its commands are built, verified in simulation and on
the board.** [max1000/rtl/eq/eq_iir_m10.vhd](../max1000/rtl/eq/eq_iir_m10.vhd) matches
the Python model [model/eq_iir_m10.py](../model/eq_iir_m10.py) bit for bit (VUnit
`tb_eq_iir_m10`). It sits in `eq_rx_asrc` between the ASRC and `spdif_tx`.
[max1000/rtl/eq/eq_ctl_m10.vhd](../max1000/rtl/eq/eq_ctl_m10.vhd) loads it from the UART
commands `A`, `D`, `X`, `Y` ([commands](#commands));
[max1000/rtl/eq/eq_block_m10.vhd](../max1000/rtl/eq/eq_block_m10.vhd) joins the two. On
the MAX1000, an EQ uploaded over USB gives the tone levels the model predicts, measured
on the Juli@ recording. Next steps [below](#next-steps). Where this page and the model
differ, the model wins. (Until 2026-12-06 these files were `rtl/eq/eq_iir.vhd`,
`rtl/eq/eq_ctl.vhd`, `model/eq_iir.py` and this page `docs/eq-iir-design.md`; the
Cmod A7's EQ has those names now.)

## What it does

- Two channels. Each has a cascade of **16 biquads** (generic `G_STAGE_LOG2` = 4) and
  an **output gain**.
- The filters are **Direct Form I**, with **first-order error feedback**.
- Coefficients sit in **two banks**. `bank` selects the one in use for each sample; the
  other can be written meanwhile.
- **`bypass`:** the output is the input times the gain word, so exactly the input at
  unity gain.
- **`clear`:** restarts the filters from silence.
- **Timing:** one sample takes 397 clocks (4.0 µs at 98.3 MHz) of the 2,048 available
  per 48 kHz sample.

Filter design is the RBJ "Audio EQ Cookbook" in double precision: peak, low and high
shelf, low and high pass, notch, all-pass (`design(kind, f, q, gain_db)` in
[model/biquad.py](../model/biquad.py), shared with the Cmod A7's EQ). This
is the set in [control-design.md section 6](control-design.md#6-http-api). The model
quantizes a design to coefficient words, which the hardware uses as they are.

## Number formats

| Quantity | Format |
|---|---|
| Sample (in, out) | 24-bit, full scale ±2^23 |
| Coefficient word | 32-bit Q3.29, range [−4, 4). Each stage is 5 words: `b0, b1, b2, −a1, −a2` (a0 = 1; the a's are stored negated so the engine only adds) |
| Gain word | 32-bit; output = node × word / 2^29, so gain = word / 2^20 (unity 2^20). Word 5 of stage 0 of each channel |
| Node (a stage's output) | 35-bit, sample × 2^9: 9 bits below the 24-bit LSB, ±4 full scale (+12 dB headroom between stages) |
| Product | (coefficient × node) >> 17, floored |
| Accumulator | 52 bits; it cannot overflow for any words and inputs (5 × 2^48 < 2^51) |
| Result | acc >> 12, floored, saturated to 35 bits (a node) or 24 bits (an output). The remainder e = acc mod 2^12 is stored with the node |

**Why ±4:** RBJ boosts reach b0 → A² = 4 at +12 dB, so boosts up to +12 dB per band fit.
32-bit coefficients keep the response within 0.009 dB of the unquantized design for a
20 Hz Q 10 peak, the worst case tested (`test_quantized_response`).

**Preamp:** the planned `P` command needs no hardware of its own. It is the gain word,
applied after the cascade. The nodes have 12 dB of headroom, so a boost followed by a
negative gain clips only if a node goes above 4 × full scale.

## Error feedback, and why

Plain DF1 rounds each stage's output, and the poles amplify that rounding noise. For a
low-frequency, high-Q filter the noise gain is large: about 84 dB for a 20 Hz Q 10 peak.
With 9 fraction bits that would leave the error at about −115 dBFS near 20 Hz (model,
first version).

The fix is almost free. Each node word also holds its 12-bit remainder e, and the next
sample's accumulation for that stage starts at e instead of at a rounding constant. Then

    y[n] = (S[n] + e[n-1] - e[n]) / 2^12

so the error is shaped by (1 − z⁻¹). That zero at DC cancels the poles' gain at low
frequencies, and there is no DC bias although the result is floored. The cost is 12 more
bits in the node RAM word (in block RAM) and a 12-bit start value for the accumulator.

## Bank switches, bypass, clear

The history of a DF1 stage is its own past inputs and outputs. If the filter changes
and keeps a history that belongs to another filter, a low-frequency resonator turns the
mismatch into an oscillation about 1 / sin(ω₀) times larger: about 150× at 50 Hz. In a
test, a switch from a mild EQ to one with a 50 Hz notch and a 42 Hz Q 8 cut rang at
**full scale for hundreds of samples** (`test_clear_restarts_the_filters`). Hence:

- **The stages always run, also with bypass.** Bypass only makes the output read node 0,
  so the history stays in step and bypass can be turned off without a transient.
- **`clear`, sampled with the sample:** the stages compute as if their history were
  zero. In that sample the terms of age 1 and 2 and the remainder are left out; in the
  next sample the terms of age 2. From then on the output equals that of a freshly
  started engine. It is implemented by gating the accumulator enable.
- **`rst`** makes the next sample a clearing one, because the ring index restarts.
- **Without clear,** a bank switch keeps the history. That is right for small edits:
  the [filters scenario](../sim/tb/eq_m10/vunit_cfg.py) moves one band by 0.5 dB this way
  and nothing saturates.

So the command layer should switch banks **with clear for big changes** (another preset,
other band types) and **without it for small edits** (a slider). A clear still starts the
filters with a step. A fade (ramp down, switch with clear, ramp up) would hide that and
is still open ([control-design.md section 13](control-design.md#13-open-questions)).

## Commands

[max1000/rtl/eq/eq_ctl_m10.vhd](../max1000/rtl/eq/eq_ctl_m10.vhd) sits between the
board's command decoder and
the engine. It is portable: it takes one-clock strobes and a data word, not letters.
On the MAX1000 the letters are `A`, `D`, `X`, `Y`
([max1000/README.md, Commands](../max1000/README.md#commands)).

| Command | Data | Effect |
|---|---|---|
| `A` start | d0 bit 0 = clear | opens an upload into the shadow bank (the one not in use): word pointer 0, CRC restarted |
| `D` word | one 32-bit word | writes it at the pointer, pointer + 1, adds it to the CRC; rejected (and the upload closed) if none is open or all 256 words are in |
| `X` commit | CRC-32 | if the upload is open, complete and the CRC matches: the shadow becomes the active bank from the engine's next sample, with a clear if `A` asked for one. Otherwise rejected, nothing changes. Closes the upload either way |
| `Y` bypass | d0 bit 0 | the engine's `bypass` (on after configuration and reset) |

- **Always a whole bank** (256 words: 2 channels × 16 stages × 8 word slots; 5 used per
  stage, plus the gain word as slot 5 of stage 0; the others are sent as 0). Then the
  shadow never has to be a copy of the active bank, so no copy engine is needed. The
  CRC of the last accepted upload identifies the whole active bank: status bytes 57..60,
  which tell a host (the XIAO after a restart) whether the FPGA holds the settings it
  expects. An upload is 258 frames, 18 ms at 1 Mbaud.
  [model/eq_iir_m10.py](../model/eq_iir_m10.py) `bank_image()` makes the 256 words, `bank_crc()`
  the CRC, and `max1000/host/selftest_proto.py` `eq_upload()` the frames.
- **CRC-32** as zlib's (reflected polynomial 0xEDB88320, init and final xor
  0xFFFFFFFF), over the words as little-endian bytes. It is computed one bit per clock,
  32 clocks per word; ESP-IDF has the same CRC in ROM (`esp_rom_crc32_le`; to check when
  the firmware exists). A lost, repeated or foreign frame, an interrupted upload, or
  uploads from both ports at once all end in a rejected commit, and the sender starts
  again.
- **When the switch happens:** `bank` and `clear` take effect at the engine's next
  sample. `clear` is held from the commit until a sample has started with it, so the
  first sample with the new bank is the clearing one, also if a sample starts on the
  commit's own clock (that sample still uses the old bank).
- **No write reaches a bank in use:** a sample that started before a commit still reads
  the old bank, which is the shadow afterwards. Writes therefore wait while the engine is
  busy (at most one sample, 397 clocks), so the next upload can follow a commit at once.
  The board's arbiter takes no new frame while a word is in work.
- **Status** (format 4): bypass, active bank and "upload open" in byte 0; the CRC; a
  commit counter. Rejected commands count with the others.
- **Cost** in the MAX1000 build: `eq_ctl` (now `eq_ctl_m10`) 162 LEs (106 registers: CRC 32, the
  active CRC 32, the pointer and write address, counters); the decoder and status
  fields about 50 more.

## Engine

One multiply-accumulate per clock does everything, one "op" (11 clocks) at a time:

| Op | Work |
|---|---|
| IN A, IN B | node 0 ← sample << 9 |
| ST A 0..15, ST B 0..15 | stage s: acc = e + −a1·y[n−1] + −a2·y[n−2] + b0·x[n] + b1·x[n−1] + b2·x[n−2]; node s+1 ← result and remainder |
| OUT A, OUT B | output ← gain × node 16 (node 0 with bypass), rounded and saturated to 24 bits |

That is (2N + 4) × 11 + 1 clocks. The clock-by-clock timeline is in the header of
`eq_iir_m10.vhd`.

**Memories:** both are inferred M9K.

- **Coefficient RAM:** 512 × 32. The address is `bank & ch & stage & k`. After
  configuration every stage is identity and every gain unity, in both banks.
- **Node RAM:** 256 × 47 (node plus remainder). The address is `ch & node & slot`;
  each node keeps its last four values in a ring indexed by the sample count mod 4, so
  nothing is ever copied. It is zero after configuration.

The read-during-write cases never arise: an op writes in its last clock, before the
next op's first read.

**Multiplier:** a 32 × 35 product split into four 18 × 18 multipliers, registered in the
multiplier blocks. One adder combines them in the next clock; the high and low products
are a concatenation, with no adder. In a single clock, product and adder tree missed
10.2 ns by 0.5 ns.

**Interface constraints:**
- `in_a` and `in_b` must hold for 14 clocks after `in_valid`.
- `in_valid` while busy is ignored.
- `out_a` changes 11 clocks before `out_b`, and both are final at `out_valid`. In
  `eq_rx_asrc` the transmitter takes them at the next `out_tick`, at least 1,300 clocks
  later.
- Coefficient writes (`cw_*`) can happen at any time, but only to the bank not in use.

## Resources and timing

Standalone fit on the 10M08 (Quartus Lite 25.1, I/O virtual, 98.3 MHz), 2026-12-05:

| | |
|---|---|
| Logic elements | **397** (206 registers). 48 of them are the output registers, which replace `eq_rx_asrc`'s hold registers, so the net is about 350 |
| Memory | 28,416 bits: 2 M9K coefficient, 2 M9K node |
| Multipliers | 8 nine-bit elements (4 × 18 × 18) |
| Timing | setup +2.06 ns, hold +0.28 ns (slow 85 °C model) |

**In the MAX1000 build** (2026-12-05, with the commands): 7,809 of 8,064 LEs (97 %),
`eq_iir` 396, `eq_ctl` 162; 19 M9K, 18 multiplier elements; setup slack +1.166 ns (slow
85 °C). **255 LEs are left.** Without the commands (coefficient memory built as a ROM)
it was 7,671 LEs and 18 M9K; before the EQ, 7,320 LEs.

The largest single item left in the core is the input path into the accumulator
(64 LEs). Alternatives measured or estimated cost about the same.

Measured and rejected:
- a plain `opc * opn` with Quartus left to pipeline it (444 LEs, timing fails);
- sharing the accumulator's start value through a cleared product register (no saving).

The stage count costs almost no logic: more stages mean more RAM words and clocks.
32 stages per channel would take 749 clocks, 64 would take 1,453; with the ASRC's
output coming up to 330 clocks after `out_tick`, the limit is about 1,700.

## Quality

Model figures, `uv run pytest -s model/tests/test_eq_iir_m10.py`. The input is a −3 dBFS
1 kHz tone plus a −14 dBFS 41 Hz tone, with the gain word at −12 dB. The reference is
the same quantized cascade in double precision.

| Filters | Error rms | Max |
|---|---|---|
| 20 Hz Q 10 peak −12 dB | 0.292 LSB (−149.2 dBFS) | 0.62 LSB |
| 20 Hz Q 10 peak +12 dB | 0.296 LSB (−149.0 dBFS) | 0.64 LSB |
| 15 Hz high pass | 0.300 LSB (−148.9 dBFS) | 0.60 LSB |
| 8-band room EQ (peaks, shelves, notch) | 0.297 LSB (−149.0 dBFS) | 0.67 LSB |

The final rounding to 24 bits alone is 0.289 LSB rms, so the engine adds almost nothing.
After the input stops, the output decays to exactly 0; no limit cycles were found
(`test_no_limit_cycles`).

## Tests

- **pytest, `model/tests/test_eq_iir_m10.py` (23 tests):**
  - the designs against the cookbook definitions (gain at f0, shelf plateaus, −3 dB
    points, notch depth, all-pass flatness);
  - coefficient range and quantization error;
  - the RAM layout and start contents;
  - identity and bypass bit-exact;
  - fixed point against floating point;
  - no limit cycles;
  - clear and reset (from then on equal to a fresh engine);
  - output and node saturation (equal to the clipped ideal, no wrap-around);
  - random words never overflow the accumulator;
  - the vector file format.
- **VUnit, `tb_eq_iir_m10` on NVC (5 configurations,
  [sim/tb/eq_m10/vunit_cfg.py](../sim/tb/eq_m10/vunit_cfg.py)):** every output is compared with
  the model, and every sample's latency and busy flag are checked.
  - `init`: start contents, both banks, bypass, clear.
  - `filters`: realistic EQs; bank 1 written while bank 0 runs; switches with and
    without clear; bypass; reset. Nothing may saturate.
  - `saturate`: node and output saturation, both of which must occur.
  - `random`: random 32-bit words: 8,329 node and 634 output saturations, writes during
    the computation, random bank, bypass and clear, resets.
  - `small`: `G_STAGE_LOG2` = 1.
  - In every configuration the testbench also changes the inputs after their hold time,
    and pulses `in_valid` while busy (which must be ignored).
- **Fault check (2026-12-05):** three planted RTL faults were each caught by at least
  one configuration: clear not reaching the second sample, the remainder not cleared,
  and the saturation detection one bit off.
- **VUnit, `tb_eq_ctl_m10` (2 configurations: `small` with `G_STAGE_LOG2` = 1, `full` with
  4):** the command sequence and every verdict and status come from the model
  (`EqCtl`). Covered:
  - uploads with and without clear, including a real EQ's `bank_image()`;
  - rejected commits: a wrong CRC, one word short, one too many, the words in another
    order, a word or commit without `A`, a restarted upload;
  - commits at every phase around an engine sample (the in_valid clock, while busy);
  - commits while the engine is stopped, one and two in a row;
  - a commit on the clock of the first sample after a stop, with a clear still pending.

  An engine stand-in checks, to the clock, that the first sample after a commit carries
  that commit's clear and every other sample none. Every write must come while the
  engine is idle, into the shadow, at the right address. Fault check: dropping the
  "no commit on that clock" guard, and letting writes through while the engine is busy,
  each fail both configurations.
- **VUnit, `tb_selftest` `eq` (`_m10` configuration) and `tb_eq_system`
  `48000Hz_+200ppm_eq_m10`:** the whole board core with a real upload over the 1 Mbaud
  UART ([max1000/README.md](../max1000/README.md#simulation)), and the system path with
  an upload through the block's command ports.
- **Hardware (`selftest.py`, `--eq`):** an incomplete upload rejected; a real EQ live
  with clear; bypass; a small edit without clear; flat again. Tone levels on the Juli@
  recording within 0.007 dB of the model (2026-12-05; again on 2026-12-07 after the move
  to `max1000/rtl/eq/` with status format 5, the same levels to 0.0001 dB:
  [max1000/README.md](../max1000/README.md#hardware-results-2026-11-30)).

## Next steps

1. **Into the system:** done 2026-12-05. `eq_iir` (now `eq_iir_m10`) sits between the ASRC output and
   `spdif_tx` in `eq_rx_asrc` (its output registers replaced the hold registers; its
   control ports are `eq_rx_asrc`'s `eq_*` ports, which default to bank 0 and no
   writes). `tb_eq_system`'s `48000Hz_+200ppm_eq` configuration loads a −6 dB peak at
   1 kHz and a gain of 0.5 and checks the level at the tone against the quantized
   filter (within 0.007 dB). The system output now comes 397 clocks later in each
   period, and with real filters it decays to zero after a mute instead of stopping at
   once; the unmute is a hard step, and the filters ring on it like any filter would.
2. **Commands:** done 2026-12-05 ([above](#commands)), on both command ports, status
   format 4.
3. **Hardware test of the response:** done at two frequencies (the dual sine's tones,
   within 0.007 dB). Still open: a whole response, e.g. pink noise or the sweep through
   a known EQ, recorded on the Juli@ and compared with the model's curve.

Open: whether to fade on commit, and how long (it needs a gain ramp, i.e. a second
gain multiply or ramped gain words).
