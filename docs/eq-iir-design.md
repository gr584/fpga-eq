# IIR EQ — biquad engine

Status 2026-12-05: **the core is built, verified in simulation and in the build.**
[rtl/eq/eq_iir.vhd](../rtl/eq/eq_iir.vhd) matches the Python model
[model/eq_iir.py](../model/eq_iir.py) bit for bit (VUnit `tb_eq_iir`). It sits in
`eq_rx_asrc` between the ASRC and `spdif_tx`, and the MAX1000 build with it meets timing
and passed the hardware self-test at every rate (with its start contents, i.e. passing
the signal unchanged). No commands load coefficients yet (next steps,
[below](#next-steps)). Where this page and the model differ, the model wins.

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
shelf, low and high pass, notch, all-pass (`eq_iir.design(kind, f, q, gain_db)`). This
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
  the [filters scenario](../sim/tb/eq/vunit_cfg.py) moves one band by 0.5 dB this way
  and nothing saturates.

So the command layer should switch banks **with clear for big changes** (another preset,
other band types) and **without it for small edits** (a slider). A clear still starts the
filters with a step. A fade (ramp down, switch with clear, ramp up) would hide that and
is still open ([control-design.md section 13](control-design.md#13-open-questions)).

## Engine

One multiply-accumulate per clock does everything, one "op" (11 clocks) at a time:

| Op | Work |
|---|---|
| IN A, IN B | node 0 ← sample << 9 |
| ST A 0..15, ST B 0..15 | stage s: acc = e + −a1·y[n−1] + −a2·y[n−2] + b0·x[n] + b1·x[n−1] + b2·x[n−2]; node s+1 ← result and remainder |
| OUT A, OUT B | output ← gain × node 16 (node 0 with bypass), rounded and saturated to 24 bits |

That is (2N + 4) × 11 + 1 clocks. The clock-by-clock timeline is in the header of
`eq_iir.vhd`.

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

**In the MAX1000 build** (2026-12-05): 7,671 of 8,064 LEs (95 %; 7,320 before, so +351),
`eq_iir` itself 391; 18 M9K (+3), 18 multiplier elements (+8); setup slack +0.788 ns
(slow 85 °C; +0.714 ns before). Nothing writes the coefficient memory yet, so Quartus
builds it as a ROM; with the command port writing it, the figures will move a little.
That leaves **393 LEs** for the command layer (planned; estimate 100–200).

The largest single item left in the core is the input path into the accumulator
(64 LEs). Alternatives measured or estimated cost about the same.

Measured and rejected:
- a plain `opc * opn` with Quartus left to pipeline it (444 LEs, timing fails);
- sharing the accumulator's start value through a cleared product register (no saving).

The stage count costs almost no logic: more stages mean more RAM words and clocks.
32 stages per channel would take 749 clocks, 64 would take 1,453; with the ASRC's
output coming up to 330 clocks after `out_tick`, the limit is about 1,700.

## Quality

Model figures, `uv run pytest -s model/tests/test_eq_iir.py`. The input is a −3 dBFS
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

- **pytest, `model/tests/test_eq_iir.py` (23 tests):**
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
- **VUnit, `tb_eq_iir` on NVC (5 configurations,
  [sim/tb/eq/vunit_cfg.py](../sim/tb/eq/vunit_cfg.py)):** every output is compared with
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

## Next steps

1. **Into the system:** done 2026-12-05. `eq_iir` sits between the ASRC output and
   `spdif_tx` in `eq_rx_asrc` (its output registers replaced the hold registers; its
   control ports are `eq_rx_asrc`'s `eq_*` ports, which default to bank 0 and no
   writes). `tb_eq_system`'s `48000Hz_+200ppm_eq` configuration loads a −6 dB peak at
   1 kHz and a gain of 0.5 and checks the level at the tone against the quantized
   filter (within 0.007 dB). The system output now comes 397 clocks later in each
   period, and with real filters it decays to zero after a mute instead of stopping at
   once; the unmute is a hard step, and the filters ring on it like any filter would.
2. **Commands** on the existing USB UART ([control-design.md section 4](control-design.md#4-fpga-side)).
   The plan: write pointer and data words into the shadow bank, a checksummed commit
   that switches `bank` (with or without clear), and bypass. Status record format 4
   (bypass, bank checksum, commit counter).
3. **Hardware test:** the generator's sweep or noise through a known EQ, recorded on the
   Juli@ (`max1000/host/juli.py`), compared with the model's response.

Open: whether to fade on commit, and how long (it needs a gain ramp, i.e. a second
gain multiply or ramped gain words).
