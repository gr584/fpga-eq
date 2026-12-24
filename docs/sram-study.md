# The Cmod A7's SRAM: can we use it, and what would it buy?

Status: study, 2026-12-13. Nothing is built. This is the separate study that [fir-plan.md](fir-plan.md) §5.1a refers to, widened to every use of the SRAM, not only FFT convolution.

**unverified** marks facts from memory, rough estimates, or sources that could not be read in full. Each use was evaluated, then checked by an independent reviewer who recomputed the arithmetic and looked for missed designs. Where the reviewer changed a finding, this document gives the reviewer's version.

## Contents

1. [Summary](#1-summary)
2. [The part and its wiring](#2-the-part-and-its-wiring)
3. [Timing at 90.625 MHz](#3-timing-at-90625-mhz)
4. [Bandwidth, capacity, power](#4-bandwidth-capacity-power)
5. [Where quality is limited today](#5-where-quality-is-limited-today)
6. [Candidate uses](#6-candidate-uses)
7. [If the SRAM is ever used](#7-if-the-sram-is-ever-used)
8. [Open points](#8-open-points)
9. [Sources](#9-sources)

---

## 1. Summary

- **Usable: yes.**
  - All 30 SRAM signals go straight to bank 14, with no pin conflicts with [cmoda7.xdc](../cmoda7/cmoda7.xdc).
  - At the 90.625 MHz core clock, a read takes 2 clocks with about 4 ns of margin.
  - A write takes 2 clocks with the write strobe shaped by an ODDR, otherwise 3.
  - That gives **944 bytes per 48 kHz sample** (45 MB/s) and 512 KiB.
- **Higher quality: no.**
  - The SRAM cannot feed the FIR's per-sample multiply-accumulate. That needs 16k–32k coefficient reads per sample; the SRAM gives about 420 18-bit words.
  - With batching, it could feed a longer FIR tail: 16k taps per channel with both banks kept, maybe 32k by FFT. But going past 8k taps improves only bass resolution (6.7 → about 3 Hz). That is finer than hearing resolves there, and the IIR's high-Q cuts already treat the room modes.
  - Wider coefficients (18 → 25 bits) are already below anything measurable acoustically.
  - Every steady-state floor the SRAM could touch is 40 dB or more below the floors it cannot touch: the ASRC, the AVR's converter and the room.
- **Not in the FIR plan.** Keep the plan's block-RAM-only engine (a) with two banks. The second bank is what keeps changes exact (Q4, chain commits); an SRAM-staged single bank loses that.
- **Worth considering later:** a capture buffer (up to 1.8 s) for checking the TV's PCM path and for regression tests without the test bed. It is also the natural first test of an SRAM controller.
- **Not worth it:** a preset cache, a lip-sync delay line, a bigger ASRC table, moving block RAM users out. Each works, but each gains little or is already covered.
- **Optional, cheap:** declare `RamCEn` in the XDC and drive it high, so the unused SRAM sits in full CMOS standby (§2.2).

## 2. The part and its wiring

### 2.1 Part

| Item | Value | Source |
|---|---|---|
| Part | ISSI IS61WV5128BLL-10BLI: 524,288 × 8, 36-ball mini-BGA, industrial | schematics B.1/C.0 sheet 6; ISSI datasheet Rev. I (08/10/09) |
| Speed | 10 ns over 2.4–3.6 V; 8 ns at VDD = 3.3 V ± 5 % | ISSI p. 6 note 1 |
| Supply | VCC3V3, 3.135–3.465 V (±5 % exactly, no margin for the 8 ns grade); 3.279 V measured by the XADC | Digilent manual Table 1.1 (unverified reading); `host/selftest.py --sensors` |
| I/O levels | VIH 2.0 V, VIL 0.8 V, VOH 2.4 V at −4 mA, VOL 0.4 V at 8 mA, Cin 6 pF, CI/O 8 pF: compatible with LVCMOS33 | ISSI p. 4, DS181 |

Read and write timing (ns), the -10 figures used throughout (-8 in brackets):

| Read | | Write | |
|---|---|---|---|
| tRC min | 10 (8) | tWC min | 10 (8) |
| tAA max | 10 (8) | tSCE, tAW min | 8 (6.5) |
| tOHA min | 2.0 | tPWE1 min (OE high) | 8 (6.5) |
| tACE max | 10 (8) | tPWE2 min (OE low) | 10 (8) |
| tDOE max | 4.5 | tSD min | 6 (5) |
| tHZOE max | 4 (3) | tSA, tHA, tHD min | 0 |

Supply current, industrial, VDD max: Icc 45 mA at fmax, Icc1 40 mA (CE low, f = 0), Isb1 15 mA (TTL standby), Isb2 10 mA (CMOS standby, CE ≥ VDD − 0.2 V). Typical: 25 mA active, 2 mA standby.

### 2.2 Wiring and state today

All bank 14, LVCMOS33, the same in board revisions B.1 and C.0 (ours is C.0: MX25L3233F flash). Matches Digilent's `Cmod-A7-Master.xdc`.

| Signal | FPGA pins |
|---|---|
| MemAdr[0..7] | M18, M19, K17, N17, P17, P18, R18, W19 |
| MemAdr[8..10] | U19, V19, W18 (dual-purpose RDWR_B, DOUT_CSO_B, CSI_B: plain user I/O after Master-SPI configuration) |
| MemAdr[11..18] | T17, T18, U17, U18, V16, W16, W17, V15 |
| MemDB[0..7] | W15, W13, W14, U15, U16, V13, V14, U14 |
| RamOEn / RamWEn / RamCEn | P19 / R19 / N19 |

- **Board parts:** no series resistors on any SRAM net; R64 1 kΩ pulls CE up to VCC3V3; two 100 nF decoupling capacitors (C76, C77).
- **Pin conflicts:** none. [cmoda7.xdc](../cmoda7/cmoda7.xdc) uses none of these pins.
- **During configuration:** PUDC_B is tied high, so the I/O pull-ups are off; the pins float and R64 holds CE high, so the SRAM is deselected.
- **Today, unused:** `BITSTREAM.CONFIG.UNUSEDPIN` is not set, so Vivado's default pull-down applies to every unused pin (68–330 µA, DS181).
  - CE stays at ≥ 2.97 V (3.3 V − 1 kΩ × 0.33 mA), well above VIH, so the SRAM is deselected and safe.
  - WE and OE are pulled low, which is harmless while CE is high.
  - But 2.97 V is not full CMOS standby (CE ≥ VDD − 0.2 V), so the SRAM may draw up to Isb1 (15 mA max, about 2 mA typical; my inference, unverified). Driving `RamCEn` high from the design removes this.

## 3. Timing at 90.625 MHz

T = 11.034 ns. All flip-flops in the IOBs (`IOB TRUE`), core clock on the BUFG. Figures from DS181 v1.27.1, speed grade −1:
- output delay TIOOP for LVCMOS33: 3.90 ns at SLOW/8 mA, 2.93 ns at FAST/12 mA; input delay TIOPI 1.41 ns; TOCKQ 0.56 ns; clock skew 0.26 ns;
- added allowances (unverified): 1.0 ns for about 10 pF of load (TIOOP is specified into 0 pF), 0.2 ns of trace each way, 0.2 ns of PLL jitter. Vivado with real I/O constraints replaces these.

| Access | Scheme | Margin | Verdict |
|---|---|---|---|
| Read | address held 2 clocks, data captured at the edge that launches the next address | path 17.74 ns (SLOW/8 mA, -10) vs 22.07: **+4.3 ns**; FAST/12 mA +5.3 ns; hold is set by tOHA 2 ns | **safe** |
| Read | one new address per clock | data-valid window T + tOHA − tAA = 3.0 ns (-10) or 5.0 ns (-8), against about 3.5 ns of round-trip spread (unverified) | **marginal**: needs a phase-shifted or IDELAY-calibrated capture (the plan-D VCO 1450 MHz ÷ 7 = 207.1 MHz fits IDELAYCTRL's 200 ± 10 MHz); not recommended |
| Write | 2 clocks, WE low from 0.5 T to 1.5 T through an ODDR, OE high | tSA/tHA +2.7 ns, tSD +7.7 ns, tAW +5.7 ns, tPWE1 +2.8 ns | **safe** (with OE low, tPWE2 leaves only 0.3–0.8 ns: keep OE high) |
| Write | 2 clocks, WE on the same edges as the address | tSA or tHA violated by skew: may write to a wrong address | **unsafe**: use 3 clocks |
| Write | 1 per clock | WE pulse plus setup and hold do not fit 11 ns | not feasible |
| Turnaround | read → write: raise OE one clock early | SRAM releases within 9.7 ns | 1 idle clock |
| Turnaround | write → read | delay OE by half a clock with an ODDR, or add 1 idle clock | 0–1 clock |

SLOW slew at 8 mA is recommended: the read margin allows it, and it lowers switching noise (§4.2).

## 4. Bandwidth, capacity, power

### 4.1 Bandwidth and capacity

A 48 kHz sample period is 1,888 clocks. The SRAM has no page or burst penalty: any address order costs the same.

| Pattern | Bytes per sample | Rate |
|---|---|---|
| Reads, 2 clocks | **944** | 45.3 MB/s |
| Writes, 2 clocks (ODDR) | 944 | 45.3 MB/s |
| Writes, 3 clocks | 629 | 30.2 MB/s |
| Mixed, one burst each | about 471 read + 471 write | |
| Reads, 1 per clock (marginal scheme) | 1,888 | 90.6 MB/s |

| Width | Words per sample (2 clocks per byte) | Words in 512 KiB | Stereo audio at 48 kHz |
|---|---|---|---|
| 16 bit | 472 | 262,144 | 2.73 s |
| 18 bit, packed | 419 | 233,016 | 2.43 s |
| 24 bit | 314 | 174,762 | 1.82 s |
| 32 bit | 236 | 131,072 | 1.37 s |

For scale: the planned FIR reads 32,768 coefficients per sample (2 banks × 2 channels × 8,192); the UART uploads about 0.53 taps per sample.

### 4.2 Power and noise

- **Current:** about 40 mA typical, at most about 75 mA (unverified estimate: Icc plus the I/O's C·V·f) with the bus busy, on the 0.6 A VCC3V3 regulator that also feeds the FT2232HQ, the Pmod and all I/O. The external loads take about 69 mA of it ([cmoda7-wiring.md](cmoda7-wiring.md#6-33-v-power-budget)); the board's own draw on VCC3V3 is not documented (to check), so the headroom left for the SRAM is not known; `report_power` and a measurement would settle it.
- **Switching noise:**
  - Up to 27 outputs toggle on bank 14, which also carries the optical output (`spdif_out1`, N18), the UART and Pmod JA.
  - The coax output to the AVR (`spdif_out2`, W6 since 2026-12-23) is on bank 34, the coax input (N1) and X501's clock input (N3) on bank 35. So they see the SRAM bus only through the shared 3.3 V rail and the core supply.
  - Whether that adds jitter that matters is **unverified**. Checks: Vivado `report_ssn`, SLOW slew at 8 mA, a J-test on the bench.

## 5. Where quality is limited today

What the SRAM could improve has to be measured against the chain's other floors:

| Stage | Figure | Source | Could external memory help? |
|---|---|---|---|
| Programme | streaming, 16-bit dithered floor about −98 dBFS | general, unverified | no |
| ASRC | THD+N −107.6 dB at 1 kHz; images −92 dB at 19 kHz (48 kHz in, today's table, computed with `model/asrc_design`) | [asrc-numerics.md](asrc-numerics.md), model | yes in principle (§6.7), but block RAM suffices and the gain is inaudible |
| FIR + IIR | −149.3 dBFS, the single final rounding (Q1) | [fir-plan.md](fir-plan.md) §2.1, [eq-iir-design.md](eq-iir-design.md) §7 | — |
| FIR coefficients | 18-bit: −74 dB rms response error, 0.0054 dB worst ripple | fir-plan §5.3 | yes (§6.4), inaudible |
| Digital preamp | −4 to −8 dB headroom toward the AVR's DAC floor | fir-plan §5.7 | no |
| AVR | DAC and analog chain, about −100 to −110 dB | typical, unverified | no |
| Room | ambient noise 25–35 dBA against 75–85 dB listening level | typical, unverified | no |

Our own DSP sits 40–50 dB below the ASRC and the AVR, which in turn sit far below the room's acoustic floor.

## 6. Candidate uses

| # | Use | Feasible | What it gains | Verdict |
|---|---|---|---|---|
| 6.1 | Longer FIR, direct-form tail streamed from the SRAM | marginal (batched) | 16k taps/ch: 6.7 → 3.1 Hz | not worth it |
| 6.2 | Longer FIR, FFT-convolution tail in the SRAM | marginal | about 19.5k taps/ch (32k with on-chip recompute, unverified) | not worth it |
| 6.3 | One resident FIR bank, changes morphed in place from the SRAM | marginal | frees 8 tiles, or 16k taps, or 25-bit coefficients; loses exact changes | not worth it |
| 6.4 | Wider FIR coefficients (via 6.3) | yes | −74 → −116 dB coefficient error | not worth it |
| 6.5 | Multirate bass FIR in the SRAM | yes (batched) | nothing block RAM cannot also give | not worth it |
| 6.6 | Preset cache | yes | switch about 0.65 s faster | not worth it |
| 6.7 | Bigger ASRC table | yes | bench figures only | not worth it |
| 6.8 | Lip-sync delay line up to 1.8 s | yes | convenience | not worth it alone |
| 6.9 | Capture / playback buffer | yes | diagnostics | **worth considering later** |
| 6.10 | Move block RAM users to the SRAM | yes | about 3.5–4 tiles | not worth it |
| 6.11 | IIR warm-up fast-forward | unverified | shorter IIR switch (2.1 → about 0.6 s) | probably not worth it |

### 6.1 Longer FIR: direct-form tail

- **Naive streaming fails.** Each tail tap needs 15 B per sample (6 B history for 2 channels, 9 B of coefficients for 2 banks × 2 channels × 18 bits). 937 B / 15 B = 62 extra taps per channel.
- **Batching works** (reviewer's design). Tail inputs are at least 8,192 samples old, so the tail sums for M consecutive outputs can be computed together, reusing each word M times.
  - Traffic per sample: (9T + 6(T + M)) / M + 6 B write-back.
  - T = 8,192 (16k taps per channel in total), M = 256: **486 B read + 6 B write** per sample, about 52 % of the bus. M = 128 does not fit (966 B).
  - No added latency; both banks are kept, so Q4 and chain commits stay exact.
- **Cost** (unverified estimates):
  - 18–24 more DSPs (4T / 1,888 = 17.4 products per clock), so about 66–72 of 90;
  - about 3 tiles of accumulators and window, so about 40 of 50 tiles; +2–4k LUTs.
  - The 42 free DSPs cap the tail at about 19.8k taps per channel.
- **Other costs:**
  - clearing the tail history after reset takes about 52 periods, against §5.6's 2;
  - uploads double to about 1.3 s;
  - CRC and commit must span block RAM and SRAM;
  - the tail must be reloaded at every power-up;
  - the bus is busy continuously;
  - timing closure with about 20 more DSP lanes, where hold slack is +0.006 ns today.
- **Gain:** resolution 6.7 → 3.1 Hz. That is below hearing's resolution in the bass (ERB about 29–35 Hz at 40–100 Hz, Glasberg and Moore, unverified). The IIR's Q 20 cuts already do the modal work (a Q 20 cut at 40 Hz is 2 Hz wide, 1/14 octave; 16k taps reach 1/9 octave there). And the plan's 9-position average with leave-one-out gates rejects detail that fine (fir-plan §3.1, §7.3). Measurement-only.

### 6.2 Longer FIR: FFT tail in the SRAM

- The direct-form head in block RAM stays as planned. An overlap-save tail starts after it, so its block delay (2B = 2,048 samples at B = 1,024) hides behind the head: no added latency.
- **Best layout found:** B = 1,024, P = 11 partitions, 36-bit words, spectra stored. About 644–656 B per sample, 494 KB of 512 KiB, 19,456 taps per channel in total.
  - Spectra take 34–36 B per tail tap against 15 B in direct form, so capacity, not bandwidth, is the limit (at most about 14.5k tail taps).
  - A reviewer's variant recomputes the coefficient spectra on chip (15 B per tap) and might reach 32k; unverified.
- **Cost:** +8–16 DSPs, +1–2 tiles, +2.5–4.5k LUTs, and 2,000–3,000 lines of FFT plus its bit-exact model (fir-plan §5.1a).
- **Quality:** FFT rounding enters the signal path. With 36-bit words and 25-bit twiddles a rough simulation gave −158 dBFS, raising the −149.3 dBFS floor by about 0.5 dB. So Q1's "single final rounding" no longer holds strictly.
- **Gain:** as 6.1, measurement-only. 64k does not fit.

### 6.3 One resident FIR bank, changes morphed from the SRAM

The idea: keep one coefficient bank in block RAM and stage new sets in the SRAM. Instead of fir-plan's rejected (a'') (fade out, copy, fade in), morph the coefficients in place.

- **Exact in principle.** The FIR's only state is the shared history, so if every tap holds h_old + g[n]·(h_new − h_old) at sample n, then y[n] = (1 − g)·y_old + g·y_new exactly: an output crossfade.
- **But exactness needs every tap updated every sample.** That is 36,864 B per sample at 8k taps, 39× the bus. So the morph must be stepped: K sweeps of R samples each, R = 40–48 samples per sweep at 8k (768–922 B per sample).
  - The block RAM write port is not the limit: a writer trailing the MAC rewrites all lanes in about 1,024 clocks.
  - Error against the ideal crossfade is about (R/T)·|y_new − y_old|. Simulated with two ±4 dB 8k corrections at −20 dBFS rms, T = 1 s: −87 dBFS at R = 40, −81 at R = 80.
  - **Q4 (−100 dBFS) is missed by 15–35 dB** unless a morph lasts about 6 s (8k) to 12 s (16k) at −20 dBFS rms, or 18–37 s at −10 dBFS. The error is smooth and signal-shaped, probably inaudible (unverified by listening), but it does not meet the requirement.
- **It loses exact chain commits.** In the plan each IIR bank has its own node 0, fed from FIR bank 0 or 1 (fir-plan §5.6). With one FIR, a simultaneous FIR and IIR change gives the cross term g(1 − g)(I_new − I_old)(F_old − F_new): the plan's +1.0 dB bump. Changing them one after the other leaves FIR_new·IIR_old in place for 0.4–2.1 s.
- **What it would free:**

  | Variant | FIR tiles | FIR DSP | Design tiles |
  |---|---|---|---|
  | Plan: 2 banks, 8k × 18 | 27 | 32 | 36.5 / 50 |
  | 1 bank, 8k × 18 | 19 | 16 + 1 | 28.5 |
  | 1 bank, 16k × 18 | about 38.5 | 32 + 1 | about 48 (over the plan's 37-tile gate) |
  | 1 bank, 8k × 25–27 | 23–27 | 32 + 1 | 32.5–36.5 |

  Plus +500–900 LUTs for the controller, loader and morph sequencer (unverified). The SRAM holds 7–14 staged sets.
- **Verdict:** it trades a real property (exact, fast changes) for gains no one would hear. Keep two banks.

### 6.4 Wider coefficients

- rms error q·√(N/12) at N = 8,192: −74.0 dB at 18 bits, −116.2 dB at 25, −128.2 dB at 27, relative to max|H|.
- Worst ripple: 0.0054 dB at 18 bits, the same size as the ASRC's accepted passband ripple (±0.0065 dB), and 200× below the UMIK-1's ±1 dB tolerance.
  - At the lowest level the caps allow (−21 dB re max) it is 0.06 dB.
  - Only an imported FIR with a −40 dB crossover stopband would see 0.5 dB.
- The error is a fixed linear deviation: no noise, no signal-dependent error. It shows only in a digital loopback against the float design.
- Reachable at the plan's budget only through the one-bank design of 6.3, so it inherits that design's loss.

### 6.5 Multirate bass FIR in the SRAM

- fir-plan's option (c): a decimated low-frequency FIR (R = 8, for example).
- With blocked outputs (K = 16 per pass, about +5.3 ms, which the latency class absorbs), a 4k-tap R = 8 branch with history and both banks fits in about 480 B per sample.
- But the same branch fits block RAM cheaply: at R = 16–32, 1–2k taps reach 0.68–1.4 s (0.7–1.5 Hz) for 3.3–6.7 tiles and about 1–2 DSPs. The SRAM adds nothing; keep option (c) block-RAM-only, for F13 if F6 ever shows a need.

### 6.6 Preset cache

- Bank images copied from the SRAM into the inactive bank take about a millisecond, against 0.645 s per FIR bank over the UART at 1 Mbaud.
- A switch with a new FIR drops from 1.15–2.81 s to about 0.50–2.17 s (fir-plan §8.1). The floor is the IIR warm-up of 0.41–2.07 s, which the cache cannot touch.
- The SRAM is volatile, so boot presets still need the flash (fir-plan open question 19) or the host.
- Copies are bit-identical to uploads: no quality effect.

### 6.7 Bigger ASRC table

- Today: 2 RAMB36, polyphase N52/L96. The images at 48 kHz in (computed with `model/asrc_design.image_power_db`, float prototype) are −112.9 / −102.1 / −92.0 dB at 1 / 10 / 19 kHz. N80/L384 would give −150.3 / −127.2 / −116.1 dB. Reads of about 104 coefficients × 3 B per sample would fit the bus.
- But at 48 kHz in and out, every image folds to a few Hz to a few hundred Hz from its tone, inside the tone's critical band, where it is masked.
- The 1 kHz THD+N (−107.6 dB) is set by the coefficient arithmetic, not the table, so a bigger table moves it by about 1 dB.
- Quadratic or cubic coefficient interpolation on the existing table, with spare DSPs, reaches about −115 dB HF images. That removes the only reason to use the SRAM.
- Any ASRC upgrade belongs in block RAM and DSPs.

### 6.8 Lip-sync delay line

- Easy to build: 12 B per sample (write and read 2 × 24-bit), about 25 of 1,888 clocks, 1.82 s capacity. A block RAM delay would cost 6.25 tiles per 100 ms.
- A delay is bit-exact: no quality effect. Its job is already covered by:
  - the AVR's Audio Delay;
  - the C1's slider, or its Bypass-off compensation (fir-plan §4.3a);
  - for up to about 170 ms, the FIR history's D_c and dry tap, which use no extra memory.
- It would keep lip sync inside the box (surviving an AVR swap or reset) and keep the FIR's full post-peak length when the TV's lead is large. Worth adding only on top of an SRAM interface already built for another use.

### 6.9 Capture and playback buffer

Not in the audio path and no quality effect, but these diagnostic uses have no substitute:

1. **Check the TV's PCM path in the living room.** The Apple TV plays a known file; the box captures the receiver's raw samples (before the ASRC) for up to 1.82 s; the capture is read back and compared bit for bit.
   - That shows whether the TV's optical path is bit-transparent, at which level and with what processing (fir-plan §6.3 lists it as unverified), without the test bed.
   - A cheaper partial alternative needs no SRAM: a running CRC over a window, compared with the file's expected CRC (about 100 LUTs).
2. **Board-only regression tests.** Capture the chain output before the transmitter, read it over USB in 1.8 s chunks aligned with G6's `out_count`, compare with the model's `Chain`. This doesn't test the transmitter, the OSERDES or the coax path, and soaks still need the Juli@.
3. **Flight recorder.** A ring of 0.9–1.8 s frozen after an unlock, error, mute or saturation event.
4. **SRAM bring-up.** Write a pattern and read it back: the first step of any SRAM use.

Arbitrary playback (fir-plan G10) stays rejected: the planned 42 s G2 sequence needs 12.1 MB, and G2 is already a bit-exactly modelled stimulus. Latency capture adds nothing: the box's latency is deterministic and the Juli@ already measures it.

### 6.10 Moving block RAM users to the SRAM

- The current 9.5 tiles (the build's `cmoda7/build/util_hier.txt` and `build.log`, 2026-12-12; git-ignored):

  | Memory | Tiles | Access | Could move? |
  |---|---|---|---|
  | ASRC coefficient ROM | 2 | 208 reads per output in a burst | yes, about 312 B per sample, loaded at boot |
  | ASRC sample buffer, decimator delay line | 1 | bursts of about 100 reads | no gain |
  | IIR coefficient RAM | 1.5 | one read every clock for 640 clocks | no: bandwidth-bound |
  | IIR node RAM | 3 | about 8.8 KB per sample | no: bandwidth-bound |
  | Generator sine and EXP2 tables | 1.5 | a few reads per frame | yes |
  | Status FIFO | 0.5 | ≤ 2 B per sample | yes |

- Moving the ROM and the tables frees about 3.5–4 tiles: about +1k taps per channel (6.7 → 5.9 Hz).
- That buys only the 8k → 10k step the plan already defers to F6.
- The SRAM is volatile and the bitstream cannot initialise it, so the tables would need a boot loader from the QSPI flash (the bitstream takes about 2.1 MB of the 4 MB) or from the host.

### 6.11 IIR warm-up fast-forward

- Keep the IIR's node-0 input in an SRAM ring. On an IIR change with a clear, start the new bank W samples in the past and run it faster than real time in the IIR's idle clocks until it catches up.
- With the IIR using about 669 of 1,888 clocks, the speed-up is about 4.7×. A 2.07 s warm-up would shrink to about 0.56 s (unverified).
- Storage: node 0 is 48 bits unrounded, so exact replay holds only about 0.9 s; 24-bit storage holds 1.82 s but needs the model to copy that rounding.
- It helps only changes that keep the FIR source (IIR-only edits).
- It is the only SRAM use that shortens switching below the warm-up floor, but it is a deep change to the `eq_iir` scheduler for a user-experience gain. Probably not worth it.

### Combining uses

The heavy uses cannot share the bus: the batched FIR tail (about 490 B per sample), the FFT tail (400–840 B), the ASRC table (384–624 B). The light ones fit beside any one of them: the delay line (12 B), capture (6–18 B), preset copies (any rate).

## 7. If the SRAM is ever used

1. Board memory test first (6.9 item 4): the SRAM has never been exercised on this board, and its BGA soldering is untested.
2. A controller in `rtl/common` (portable VHDL-2008):
   - 2-clock reads;
   - 2-clock writes with WE through an ODDR, or 3-clock writes without it (an ODDR is a Xilinx primitive, so the 3-clock form keeps the core portable);
   - OE high during writes, 1 idle clock on read → write;
   - all I/O flip-flops in the IOBs;
   - a simple behavioural SRAM model for VUnit that checks the datasheet timing.
3. XDC: the 30 pins as LVCMOS33, SLOW slew, 8 mA, with `set_input_delay` / `set_output_delay` from §3 so that Vivado signs off the margins instead of the estimates.
4. Vivado `report_ssn` and `report_power`; a J-test on the coax output with the bus busy.

## 8. Open points

- **Audibility of more than 8k taps** is a judgement from the plan's own reasoning and the literature (partly from memory, unverified), not a measurement. The plan's F6 data and F12 listening test are where it gets checked. If they ever showed a need beyond 10k taps, the order of preference would be: multirate option (c) in block RAM, then the batched SRAM tail of 6.1.
- **Digilent's 8 ns claim** at 3.3 V ± 5 % is quoted from the reference manual by one reading and could not be reproduced by another. No verdict depends on it: everything here uses the 10 ns figures.
- **Load, trace and jitter allowances** in §3, and every LUT, DSP and line count in §6, are estimates.
- **Switching noise and power** (§4.2) are unverified until measured.
- **ISSI datasheet revision:** Rev. I (2009) was read; a newer revision was not looked for.

## 9. Sources

- ISSI, "IS61WV5128ALL/ALS, IS61WV5128BLL/BLS, IS64WV5128BLL/BLS", Rev. I, 08/10/09: https://www.farnell.com/datasheets/2622039.pdf
- AMD/Xilinx DS181, Artix-7 data sheet, v1.27.1: Tables 17, 18, 20 (IOB delays), the DC table, IDELAYCTRL (the user's download, 2026-12-06).
- Digilent Cmod A7 schematics rev B.1 and C.0, sheets 2, 3 and 6; Cmod A7 reference manual §3 and Table 1.1 (the user's downloads, 2026-12-06).
- Digilent `Cmod-A7-Master.xdc`: https://github.com/Digilent/digilent-xdc
- Vivado 2026.2: `BITSTREAM.CONFIG.UNUSEDPIN` default "Pulldown" (`data/parts/xilinx/templates/vivado/xdc.xml`).
- This repo: [fir-plan.md](fir-plan.md) §2.1, §3.1–3.5, §5.1–5.7, §6.3, §8.1, §11; [eq-iir-design.md](eq-iir-design.md) §7; [asrc-numerics.md](asrc-numerics.md); [rx-asrc-design.md](rx-asrc-design.md); [cmoda7-board.md](cmoda7-board.md); [cmoda7/README.md](../cmoda7/README.md); the build reports `cmoda7/build/util_hier.txt` and `build.log` (git-ignored, 2026-12-12); `model/asrc_design.py`.
- Computed for this study (numpy, 2026-12-13): resolution and coefficient-error tables, the stepped-morph simulation, ASRC image sums, a fixed-point FFT round trip.
