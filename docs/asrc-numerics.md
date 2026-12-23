# ASRC numerics — interpolator and half-band decimator

Status: 2026-11-30. This is the bit-exact contract for `rtl/asrc/asrc_datapath.vhd`
(spec: [rx-asrc-design.md](rx-asrc-design.md)). The reference is the Python model
[model/asrc_model.py](../model/asrc_model.py); where this page and the model differ, the
model wins. Tables come from [model/asrc_design.py](../model/asrc_design.py), which
generates [rtl/asrc/asrc_coef_pkg.vhd](../rtl/asrc/asrc_coef_pkg.vhd)
(`uv run python -m model.asrc_design`; a pytest fails if the package is stale).

## Design

| | Interpolator | Half-band decimator (88.2/96 kHz only) |
|---|---|---|
| Structure | N = 52 taps per output, table of L = 96 points per input sample, linear interpolation between table points | 127 taps (K = 32 distinct outer taps), centre = 1/2, decimate 2:1 |
| Design | remez at 8× with a stopband weight rising as f³, resampled to L by a quintic spline | type-II remez → standard half-band |
| Coefficients | 18-bit ROM words + a left shift per 128-word segment (0..6) | 18-bit mantissas + a left shift per tap (0..6) |
| Passband (to 20 kHz) | ±0.0065 dB (0.4535 fs_in) | ±0.00012 dB (0.2268 fs_in) |
| Stopband | −97.3 dB from 0.5465 fs_in, including the images of the linear interpolation | −97.0 dB from 0.2732 fs_in |
| Storage | 2496 words used, ROM depth 2560 × 18 = 46,080 bits, **one dual-port block-RAM ROM** | 32 × 18 bit + 32 × 3 bit (logic) |
| Accumulator | 49 bit | 49 bit |

**The band edges scale with the input rate** (0.4535 / 0.5465 fs_in). At 44.1 and 48 kHz
the transition band (20.0–24.1 kHz at 44.1 kHz) lies above 20 kHz. At **32 kHz input it is
14.5–17.5 kHz, inside the audible band**: the response is flat (±0.01 dB) only to about
14 kHz, −0.59 dB at 15 kHz, −9.8 dB at 16 kHz; and content at f between 14.5 and 16 kHz
leaves an image at 32 kHz − f that is not fully rejected: −42.5 dB at 17 kHz (for a 15 kHz
tone), −108.7 dB at 17.5 kHz. These figures come from the ROM contents (an independent
check, 2026-11-30, review finding). This is accepted: 32 kHz material (broadcast, DAT long
play) is band-limited to about 15 kHz, so the attenuation costs little, and the worst
image is 42 dB below a tone that is itself near the top of the material's band. A
proper fix needs a narrower transition band centred on 16 kHz (about 1.5× the taps per
output) or a second coefficient set for 32 kHz (another 2560 × 18 ROM). Neither is done.
On the Cmod A7 a second ROM (about 1.5 block RAM tiles, our estimate) would fit beside
the planned FIR (36.5 of 50 tiles, [fir-plan.md](fir-plan.md#54-resources)); to decide.

Why the segment shifts: one fixed 2^17 scale for an 18-bit coefficient puts coefficient
noise near −96 dB, which misses the −100 dB THD+N target. The tails of h are small, so they
get up to 6 more fraction bits. The datapath therefore multiplies by an 18-bit mantissa
and shifts the product left: one 24×18 multiply per tap. On the Artix-7 a 24×18 multiply
fits one DSP48E1 (its multiplier is 25 × 18); a 24×24 one would not.

Memories of the datapath: coefficient ROM 2560 × 18, sample buffer 256 × 24 × 2 channels,
decimator delay lines 127 × 24 × 2 (a 256 × 24 RAM). Multipliers: one 24×18 data multiplier
(shared by the interpolator and the decimator) and one 18×18 for the coefficient
interpolation. Vivado 2026.2 maps `asrc_datapath` to 3 block RAM tiles and 2 DSP48E1
(`tools/vivado_check.sh -c 90.625`, out of context, 2026-12-22; 864 LUTs, setup slack
+4.149 ns post-synthesis). Cycle count per 48 kHz output: 2 × 52 interpolator taps, plus
2 × 64 decimator products at 88.2/96 kHz. That is about 240 of the 1888 clocks per output
on the Cmod A7 (2048 at the simulation default of 98.304 MHz).

**Recommended tracker delay `ASRC_DELAY` = 40** input samples (N/2 + 14), the
`asrc_track` default. The newest sample a read needs is `rd_idx + 26`.

## Quality (Python bit-exact model, exact read positions)

Recorded by `uv run pytest -s model/tests/test_asrc_model.py`. The input is a −1 dBFS
tone, 24-bit, and the output is 48 kHz. THD+N is measured over 20 Hz–20 kHz with a
Blackman-Harris-7 window ([model/analysis.py](../model/analysis.py)).

| Input | 1 kHz THD+N |
|---|---|
| 44.1 kHz | **−108.7 dB** (target ≤ −100) |
| 44.1 kHz +200 ppm | −107.7 dB |
| 48 kHz ±200 ppm | −107.6 dB |
| 32 kHz (0 / −200 ppm) | −117.1 / −108.0 dB |
| 88.2 kHz +200 ppm (via decimator) | −107.7 dB |
| 96 kHz −200 ppm (via decimator) | −107.6 dB |

- Ripple measured through the model (44.1 → 48 kHz, 20 Hz…20 kHz): −0.0066…+0.0061 dB.
- Largest spurious line anywhere in 0–24 kHz (44.1 → 48 kHz): −113.3 dB for a 1 kHz
  tone, −103.7 dB at 10 kHz, −91.7 dB at 20 kHz. The 20 kHz image sits at the stopband
  edge.
- Decimator aliases into the audio band: −99.8 dB (26.3 kHz at 96 kHz), −101.8 dB
  (24.15 kHz at 88.2 kHz), −103 to −108 dB elsewhere.
- Higher tones at 44.1 kHz (no target set): THD+N is −107.0 dB at 5 kHz, −98.9 dB at
  10 kHz, −94.8 dB at 15 kHz and −88.9 dB at 19 kHz. The sum of all the images of a
  high tone dominates; the unquantized float design gives the same numbers.
- The coefficient arithmetic itself, compared with a float evaluation of the same table,
  has an rms error of 17 LSB on random full-scale data, about −109 dB.

## Interpolator algorithm (one channel, one output)

Inputs are the 256-entry buffer `x[]` (signed 24 bit), `rd_idx` (0..255) and `rd_frac`
(unsigned 24 bit). In the steps below, `>>` is an arithmetic shift right (floor), as
`shift_right` on `signed`. Every intermediate value is exact: no overflow is possible.
The bounds below are checked in the generator.

```
pl  = rd_frac * 96                     -- 31 bit (rd_frac*64 + rd_frac*32)
p   = pl >> 24                         -- phase 0..95
mu  = (pl mod 2^24) >> 7               -- 17 bit unsigned (top 17 of the 24 low bits)
acc = 0                                -- 49 bit signed
for k in -25 .. 26:                    -- any order
    a     = k*96 - p                   -- -2495 .. 2496
    ia    = |a|                        -- 0 .. 2496
    ib    = |a - 1|                    -- 0 .. 2496 (index 2496 holds 0)
    i0    = min(ia, ib)                -- = a-1 if a > 0 else -a
    ha    = ROM(ia) << SHL(ia >> 7)    -- aligned, scale 2^23, |ha| <= 8265216 (24 bit)
    hb    = ROM(ib) << SHL(ib >> 7)
    delta = hb - ha                    -- |delta| <= 116224: 18 bit signed
    c     = ha + ((delta*mu + 2^16) >> 17)    -- 18 x 17(unsigned) multiply, round half up; 24 bit
    s     = SHL(i0 >> 7)               -- 0..6
    m     = c                   if s = 0
            (c + 2^(s-1)) >> s  if s > 0      -- round half up; 18 bit signed [-111029, 129144]
    acc   = acc + ((x[(rd_idx + k) mod 256] * m) << s)   -- 24 x 18 = 42 bit product
y = (acc + 2^22) >> 23                 -- round half up
y = min(max(y, -2^23), 2^23 - 1)       -- saturate
```

`ROM` = `ASRC_ROM`, `SHL` = `ASRC_ROM_SHL` (indexed by segment = index >> `ASRC_SEG_BITS`).
`SHL` never increases with the segment number. This, together with the choice of `s` from
the smaller index, keeps `m` within 18 bits.

Accumulator bound: |c| ≤ max(|ha|, |hb|), because the rounded interpolation term lies
between 0 and delta. Then |m·2^s| ≤ max(|ha|, |hb|) + 2^(s−1), and the largest sum of
these over all taps and all p is 22 458 187, or 2.68 in units of 2^23. So
|acc| ≤ 2^23 · 22 458 187 < 2^48, and 49 bits signed are enough (`ASRC_ACC_W`). The
largest possible output is about 2.68 × full scale before saturation (a sign-of-taps
input), so saturation is reachable; the vectors cover it.

Hardware notes. These are suggestions only: any order or pipeline gives the same result,
because the sum is exact.

- Read ha and hb in the same clock from the two ports of the dual-port ROM. Use `ia`
  and `ib` as the addresses; a 5-bit segment number selects each shift.
- Do the shifts `<< SHL` (0..6) on 18-bit words, giving 24-bit values. Compute `delta`,
  then `delta*mu` on the 18×18 multiplier, then `c`, `m`, and `x*m` on the 24×18
  multiplier. Shift the product by `s`, then accumulate.
- **ROM inference.** `asrc_coef_rom` copies `ASRC_ROM` into a `signal` array of
  `std_logic_vector`, initialized by a function, with two registered read ports whose
  addresses are `natural range 0 to ASRC_ROM_DEPTH-1`. Vivado infers one dual-port
  2560×18 block-RAM ROM from that (2026-12-06); indexing the `constant` directly can end
  up in logic. The contents come with the bitstream.

## Decimator algorithm (one channel, streaming)

Number the inputs `n = 0, 1, 2, …` from reset. After each **odd** input `n = 2m + 1`,
output `m` is produced from the window `x[n-126] .. x[n]`, with centre index
`c = n - 63`:

```
acc = x[c] << 23                                            -- centre tap 1/2 (no multiply)
for i in 0 .. 31:                                           -- 64 products, any order
    acc += (HB(i) * x[c + 2i + 1]) << HS(i)                 -- 24 x 18, HS(i) in 0..6
    acc += (HB(i) * x[c - 2i - 1]) << HS(i)
y[m] = sat((acc + 2^23) >> 24)                              -- 49-bit acc, round half up
```

`HB` = `ASRC_HB_COEF`, `HS` = `ASRC_HB_SHL`. Pre-adding `x[c+2i+1] + x[c-2i-1]` is also
exact, but makes a 25-bit operand that does not fit a 24×18 multiplier. The model counts
inputs before `n = 0` as zero. Decimator output `m` is written to buffer index `m mod 256`.
`s_time` should be the `in_time` of input `2m+1` (or of any other fixed input). The
resulting constant 63-input-sample offset is only latency.

## Test vectors

Write them with `uv run python -m model.asrc_model vectors <dir>`, or from a VUnit
pre_config with `model.asrc_model.write_all_vectors(output_path)`, which returns
`{file name: number of checks}`. The output is deterministic. All values are decimal,
separated by single spaces, with no header and no comments.

| File | Content |
|---|---|
| `asrc_interp_vectors.txt` | stream, no decimation (32/44.1/48 kHz); 2027 reads |
| `asrc_dp_hb_vectors.txt` | stream through the decimator (88.2/96 kHz); 1667 reads |
| `asrc_hb_in.txt` / `asrc_hb_out.txt` | decimator alone: 3188 inputs, 1594 outputs |

**Stream format.** One operation per line:

- `0 <a> <b>`: write. One stereo input frame, `in_valid` with `in_a = a` and
  `in_b = b`.
- `1 <rd_idx> <rd_frac> <ya> <yb>`: read. `rd_valid` with this position; the expected
  `out_a` and `out_b` are `ya` and `yb`.

Without decimation, the j-th write after reset goes to buffer index `j mod 256`. With
decimation, writes are decimator inputs, and output `m` goes to index `m mod 256`. A read
sees everything written before it. Every buffer entry is written before the first read,
and the decimating file starts with 128 zero inputs, so the expected values do not
depend on the reset contents of the RAMs.

The streams cover:

- random full-scale data and random positions;
- every `rd_idx` 0..255, including the wraparound of the read window;
- edge fracs: 0, 1, 2^23, 2^24−2, 2^24−1, and the phase boundaries ±1;
- constant ±full scale;
- sign-of-taps data, which saturates at +full scale and −full scale;
- single impulses, which expose individual coefficients;
- tiny values, for rounding near 0;
- a 997 Hz sine at 44.1 → 48 kHz with one read per write, read `ASRC_DELAY` behind
  the newest sample.

**Decimator files.** The input file has `<a> <b>` per input `n`. The output file has
`<m> <ya> <yb>` per output `m`. Outputs with `m < 63` include samples from before the
first input, which are zeros in the model, so skip them unless the delay line is
cleared on reset.

## Files

- [model/asrc_design.py](../model/asrc_design.py): filter design, quantization, bounds,
  and the package generator (`--check` prints the figures).
- [model/asrc_model.py](../model/asrc_model.py): the bit-exact model and float references.
  - `interp_sample` takes a circular buffer; `interp_linear` is the vectorized version.
  - `interp_coef` and `coef_arrays` give the coefficients.
  - The decimator is `hb_decimate`, with `hb_decimate_np` as the vectorized version.
  - `resample` runs with ideal positions.
  - The vector writers are listed in [Test vectors](#test-vectors).
- [model/analysis.py](../model/analysis.py): THD+N and SNR, sine fit, filter helpers, and
  `"<a> <b>"` sample files.
- Tests: `uv run pytest model/tests/test_analysis.py model/tests/test_asrc_design.py
  model/tests/test_asrc_model.py`. 53 tests run in about 8 s.
