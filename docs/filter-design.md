# Designing the filters

Status: **built (step F6 of [fir-plan.md](fir-plan.md#10-work-plan), 2026-12-30), tested on synthetic
rooms, and one design measured on the board** ([results](#test-results)). It has not seen a real room yet:
that needs step F5, the measurements in the living room. The limits below are the plan's or our own
choice; none has been judged by ear.

From the recordings of [measure.py](measurement.md) at several microphone positions, the tool computes a
FIR and an EQ for each speaker, checks them, and writes files that go into the box.

| File | What it is |
|---|---|
| [host/design.py](../host/design.py) | the tool: reads recordings, writes the filters and a report |
| [model/fir_design.py](../model/fir_design.py) | the design |
| [model/fir_verify.py](../model/fir_verify.py) | the checks, with the filters as the box will have them |
| [model/sim_room.py](../model/sim_room.py) | a synthetic room and speakers, for the tests and `--demo` |

## Contents

1. [Using it](#using-it)
2. [What it does](#what-it-does)
3. [The variants](#the-variants)
4. [The checks](#the-checks)
5. [Differences from the plan](#differences-from-the-plan)
6. [Test results](#test-results)
7. [Open points](#open-points)

## Using it

1. **Measure** ([measurement.md](measurement.md#measuring)): the main seat first, then others around it (the
   plan asks for nine in all), each with the bypass on.
2. **Design.** The main seat's file comes first; it counts twice, and the speakers' arrival times are taken
   there:

       uv run python host/design.py measurements/main_X.wav measurements/p1_X.wav ... --name room-1 --port 37

   Look at `measurements/designs/room-1/report.html`. `--demo` instead of files shows a report for a
   synthetic room.
3. **Load** one of the variants; the tool prints the command:

       uv run python host/sets.py add room-1-B measurements/designs/room-1/B.npy --eq measurements/designs/room-1/B.json \
           --peak 1024.00,1026.60

   The XIAO keeps it as a filter set ([filter-sets.md](filter-sets.md#8-pc-script)). `--play` plays it at once, `--save` also keeps
   it for the next power-up; or choose it on the page. `host/sets.py flat room-1-flat --like room-1-B` makes an uncorrected
   set of the same level to compare with.
4. **Measure again** with `--path chain` and compare with the report.

| Option | Meaning |
|---|---|
| `--port HZ` | tuning of the speakers' bass ports, from their data sheet. **Give it:** below its port a woofer has no load. Nothing is boosted below it, the high-pass goes there, and variant A needs it. Without it nothing is boosted below 50 Hz (plus a third of an octave) |
| `--crossover HZ` | the speakers' crossover, instead of the one the tool finds |
| `--room-below HZ` | where the room's own resonances end; default 200 |
| `--max-boost DB` | 0 to 6, default 6. Every dB of boost costs a dB of loudness |
| `--delay N` | latency of the filter in samples, default 1,024 (21.3 ms) |

## What it does

1. **Average** the positions' power, the main seat twice.
2. **Target:** flat up to 200 Hz, above it the room's own slope (a straight line fitted up to 10 kHz), the
   same for both speakers. The louder speaker is turned down.
   A speaker connected the wrong way round is refused.
3. **Room peaks** below 200 Hz are cut with up to ten peaking filters per channel in the EQ, never
   boosted. A peak under 3 dB stays.
4. **The FIR** does the rest, with these limits:
   - up to +6 dB of boost, at most 3 dB more than the average of the octave around it (so narrow dips are not
     filled), and down to −15 dB;
   - nothing below the port (or 50 Hz) plus a third of an octave, nor above 12 to 16 kHz. The measured low
     end can't replace the port's frequency: a resonance of the room at 27 Hz looks like deep bass;
   - above 1 kHz only the speaker counts: the direct sound's deviations from a straight line, at most
     3 dB, and only where the positions agree (all of it up to 1 dB of spread, nothing from 2.5 dB on). With fewer than three positions
     nothing is corrected there;
   - no measured position may get worse by more than 0.7 dB anywhere.
5. **High-pass** (4th order) at the port, if it is given and the correction boosts within an octave above it.
6. **Time:** the nearer speaker's sound waits for the other's, also by parts of a sample.
7. **Preamp:** 1 dB below what a full-scale sine, clipped pink noise or a square wave reaches, at most
   −3 dB with a corrected phase. All variants get the same loudness, so that they can be compared by ear.

## The variants

All with the same magnitude and latency:

| Name | Phase |
|---|---|
| `min` | minimum phase: magnitude only |
| `B` | also takes out the crossover's phase turn (4th-order Linkwitz-Riley), if one frequency explains both speakers' measurements |
| `A` | also takes out the phase of the speaker's low end and of the high-pass, from 100 Hz up. Only with `--port`: a room's own bass hides the speaker's in the measurement |
| `align` | level and time only: "without correction" for comparisons by ear |

Which one sounds best is for the blind test in step F12.

## The checks

| Check | Limit |
|---|---|
| measurement | the recordings' own checks passed and they were made with the microphone's calibration. Recordings with lost samples, clipping or a wrong clock are refused |
| quantization | error ≤ −70 dB rms; level within 0.1 dB wherever the filter is above −20 dB |
| pre-ringing | −28 dB, [below](#pre-ringing) |
| limits | the FIR's boosts and cuts as above |
| bass | FIR and EQ together add nothing below the port (or 50 Hz): at most 0.3 dB |
| target | within 1 dB (1.5 above 200 Hz) in 1/3 octaves, where no limit held the correction back; the report says in how many bands one did |
| positions | no 1/3 octave gets worse by more than 1 dB at any position; at least three positions |
| left/right | the direct sounds agree within 0.5 dB, 1.5 to 10 kHz |
| time | both speakers arrive within 5 µs at the main seat (computed from the measured arrival) |
| headroom | ≤ 18 dB inside the EQ |
| leave one out | designed without a position, the filters still improve that position; at all of them |

### Pre-ringing

A corrected phase can put sound before the main one, which is heard as a soft pre-echo. The plan's rule
failed even filters without any ([eq-fir-design.md](eq-fir-design.md#12-open-points)). The new one compares a
filter with its minimum-phase twin of the same magnitude, which by definition has nothing before its peak: in
bands of an octave, the energy earlier than 2.5 periods (at least 1 ms) before the peak, minus the twin's,
must be 28 dB below the band's. The figures were set on filters known to be good or bad:

| Filter | Reads | |
|---|---|---|
| crossover at 1.8 kHz undone | −34 dB | passes |
| crossover at 300 Hz undone | −30 dB | passes |
| echo of −26 dB, 5 ms early | −26 dB | fails |
| resonance undone (200 Hz or 1 kHz, Q 8) | −9, −7 dB | fails |
| linear-phase low-pass at 100 Hz, 4,095 taps | −3 dB | fails |

In bands where 2.5 periods are longer than the filter's delay (below 117 Hz for 1,024 samples) there is
no check.

## Differences from the plan

- **Above 1 kHz** the direct sound is compared with a line of its own, not with the target: in a
  reverberant room its slope differs from the whole response's.
- **Quantization** is judged by its rms. The plan's limit of −60 dB for the largest error depends on how
  finely one looks; −74 dB rms is what 18 bits give.
- **Left/right** is checked from 1.5 kHz instead of 500 Hz: below that the window holds reflections too.
- **The low end** comes from the port's frequency, not from the measured response, and the high-pass sits
  at the port, not at 0.7 times the lowest measured frequency.
- **Positions:** the limit is built into the design instead of only being checked.
- **Not built:** `fir_import.py` (`fir_load.py` already takes foreign FIR files, but does not move their
  peak), listening to a design on headphones, the cross-check against DRC-FIR, bass management (there is no
  subwoofer).

## Test results

- **Synthetic room, nine positions:** all checks pass for all variants. The rms distance from the target falls
  from 6.3 to 4.2 dB (A) and from 5.3 to 3.2 dB (B). The rest is a broad hole at 60 to 120 Hz, up to 18 dB
  deep, which the 6 dB limit leaves. A design that doesn't know a position improves it by 1.9 to 2.2 dB rms.
- **Known speaker faults without a room** are taken back to within 1 dB; a time difference of 20 samples
  exactly. The crossover is found 6 % too low (1,698 instead of 1,800 Hz), in the synthetic room 11 % (1,612).
  If the data sheet gives it, use `--crossover`.
- **On the board** (2026-12-30): two designs (`B` and `A` of the synthetic room) were stored in the XIAO, played, and measured with sweeps
  through the coax output. Against the computed response: level within 0.0001 dB, group delay within
  0.4 µs.

The synthetic room has no furniture, no noise, and speakers that radiate alike in all directions. It
shows that the tool does what it should, not how good a real room will be.

## Open points

- The whole thing on real measurements (F5), and the choice of the limits by ear (F12).
- The preamp costs a lot when 6 dB are boosted (−11.4 dB in the synthetic room). Try `--max-boost 3`.
- **No house curve yet:** the target is flat in the bass; the plan's default is a shelf of +4 dB below
  100 Hz in the EQ. For now add it to the `.json` by hand.
