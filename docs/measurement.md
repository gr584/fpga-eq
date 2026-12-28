# Measuring the speakers and the room

Status: **built (step F3 of [fir-plan.md](fir-plan.md#10-work-plan), 2026-12-27), tested on
synthetic rooms and, with the Juli@ as a perfect microphone, on the board**
([results](#test-results)). Not tested yet, because neither is on this PC: the UMIK-1 itself
(only a simulated one) and the import into a running REW (only against a stand-in that takes the
format of REW's help).

The box plays a sequence of sweeps, a microphone on the PC records it, and the PC computes each
speaker's impulse response. The reasons for this method are in the plan
([section 6](fir-plan.md#6-measurement-and-test-generator-tooling)); the generator's side is in
[uart-link.md](uart-link.md#measurement-sequence).

| File | What it is |
|---|---|
| [host/measure.py](../host/measure.py) | the tool: plays, records, archives, evaluates |
| [model/meas.py](../model/meas.py) | from a recording to impulse responses and quality checks |
| [model/fdw.py](../model/fdw.py) | views of an impulse response: frequency-dependent window, smoothing, group delay, minimum and excess phase |
| [host/measure_bench.py](../host/measure_bench.py) | the bench test on the board |

## Contents

1. [Measuring](#measuring)
2. [The checks](#the-checks)
3. [What is saved](#what-is-saved)
4. [How it works](#how-it-works)
5. [Test results](#test-results)
6. [Limits and open points](#limits-and-open-points)

## Measuring

Before the first run: the settings of [fir-plan.md 4.4](fir-plan.md#44-settings-for-measurement-and-use)
on the TV and the AVR; the UMIK-1 on this PC, on a stand at ear height, pointing up; its 90°
calibration file from miniDSP; REW and other programs that use the microphone closed.

1. **Is the microphone there?**

       uv run python host/measure.py --list

2. **A quiet run,** to set the amplifier's volume and find mistakes. The sweeps are 20 dB below the
   normal level:

       uv run python host/measure.py --cal 7001234_90deg.txt --name quiet --level -40

   The noise check may fail at this level. Look at the recording's peak: 20 dB more must stay below
   −6 dBFS.
3. **The measurement,** 42 s of sound, once per microphone position (the plan asks for nine):

       uv run python host/measure.py --cal 7001234_90deg.txt --name main --note "AVR: direct, vol -20"

4. **The main position once more at the end** shows whether something changed meanwhile:

       uv run python host/measure.py --cal 7001234_90deg.txt --name main_again --against measurements/main_....wav

5. **After a correction is loaded,** the same through the filters: `--path chain`.

**Ctrl+C silences the box at any time.** Without it the sequence ends by itself; it never repeats.

| Option | Meaning |
|---|---|
| `--level` | the sweeps' peak in dBFS, default −20. More than −6 needs `--loud` |
| `--path` | `dry` (default): the bypass, the room without a correction; `chain`: through FIR and EQ; `keep`: as it is |
| `--wifi` | control the box through the XIAO instead of USB; the microphone stays on the PC |
| `--pattern` | the sweeps' channels, default `A,B,AB,A`. One channel must play twice ([why](#how-it-works)) |
| `--table`, `--export` | print the 1/3-octave levels; write the impulse responses as WAV files |
| `--rew` | send the impulse responses to a running REW (start its API first: Preferences, API). REW Pro is needed only for sweeps that REW itself controls; its help says nothing about imports |
| `--evaluate FILE` | evaluate an old recording again; plays nothing |
| `--juli` | record the box's own output on the test bed instead of a microphone |

The tool selects the generator past the resampler, which is silent at first, and afterwards restores
the input and the path; if the link fails, it tries for some seconds and says what it could not
undo. It refuses a muted box. It stops at once when the box loses its lock or clips, when somebody
changes the input or mutes it, or when the path makes the sweeps louder than −6 dBFS (without
`--loud`).

After the checks it prints how much later B's sound arrives than A's, and warns if one speaker is
connected the wrong way round.

| Exit status | Meaning |
|---|---|
| 0 | every check passed |
| 1 | a check failed, or the recording can't be evaluated; it is kept |
| 2 | no measurement |
| 3 | measured, but the export or REW failed |

## The checks

After each run, from [fir-plan.md 6.4](fir-plan.md#64-living-room-procedure), except "sum" and
"range", which are new. The recording is kept either way.

| Check | Limit | If it fails |
|---|---|---|
| clock: the microphone's against the box's | 200 ppm | more than 288 samples were lost, or something resampled the recording |
| sum: the sweep on A+B against A and B added up, 200 Hz to 4 kHz | −20 dB | samples were lost, or something moved. Measure again |
| level: the recording's peak | −6 dBFS | lower the volume |
| noise: signal to noise in each 1/3 octave, 30 Hz to 10 kHz | 35 dB | quieter room, or louder. Reverberation that lasts 1 s and more counts as noise |
| distortion: harmonics 2 and 3, 30 to 100 Hz | 5 % | 6 dB less |
| distortion: harmonic 2, 100 Hz to 10 kHz | 1 % | 6 dB less |
| repeat: first against last sweep, 1/6 octave, 100 Hz to 5 kHz | 0.2 dB | something moved or changed |
| again (`--against`): the same position measured twice | 0.3 dB | the same |
| range: the sweep covers all of 30 Hz to 10 kHz | | a narrower `--sweep` leaves a part unchecked |

**Why "sum" matters:** Windows can lose samples of a USB microphone, and PortAudio, through which the
tool records, never says so for WASAPI. One lost millisecond looks like 33 ppm of clock error, which is
normal, but it shifts B against A by up to 0.67 ms (23 cm). Then A+B no longer fits A and B. So keep
A, B and A+B in `--pattern`; without them the tool says that it can't tell.

The noise's share is taken out of the distortion figures, and the line shows what the noise alone
would read.

## What is saved

In `measurements/` (ignored by git, so **back it up yourself**), per run:

- `<name>_<date>_<time>.wav`: the raw recording, 32-bit integers, as the microphone delivered it;
- the same name with `.json`: the sequence, the microphone and the format it was opened with, the
  calibration file's whole text, the box's build, path and filter checksums, the notes, the
  results of the checks, and the recording's SHA-256.

`meas.load(path)` evaluates the pair again, so better methods can be used on old recordings.

## How it works

- **The stimulus is known bit for bit.** `Sequence.sweep` computes the generator's own samples
  (tested against [testgen_model.py](../model/testgen_model.py)), and behind the resampler bypass
  the box plays exactly these.
- **The microphone has a clock of its own.** Tens of ppm would turn the phase at 1 kHz by a quarter
  of a period, and shift the second speaker by the equivalent of 17 cm. The first and the last sweep
  play on the same channel, so their distance in the recording, against the known 1,440,771 samples,
  gives the clock error. The recording is then resampled to the box's clock.
- **Impulse response** = the recording's spectrum over the sweep's. It is true from 20 Hz to
  20.4 kHz; outside, half a cosine takes it to zero at the sweep's ends, 15 Hz and 22 kHz.
- **One time zero** for all channels, at the first sound that arrives, at sample 24,000 of each
  impulse response. So the time between the speakers is kept.
- **Harmonics** arrive before the impulse response (harmonic 2 by 0.76 s, harmonic 3 by 1.21 s) and
  are measured there.
- **Calibration:** the microphone's response from the file is divided out as a minimum-phase filter;
  beyond the file's ends its last value holds. The "Sens Factor" is saved but not used: for absolute
  levels give `--spl-offset`, the dB SPL of a tone that the microphone delivers at 0 dBFS. REW then
  shows the SPL that the sweep had.
- **The microphone is opened in WASAPI's exclusive mode only,** with 24 bits or more. Before each
  sequence 2 s of silence show whether it delivers real 24-bit samples.

## Test results

**On the board** ([measure_bench.py](../host/measure_bench.py), 2026-12-27, build 69aca4a): known
filters were loaded, measured through the coax output and the Juli@, and compared with the response of
the quantized coefficients. Largest differences on A, B and A+B, 20 Hz to 20 kHz, with the default
sequence at −13 dBFS:

| Run | Level | Group delay | Clock error, true | off by |
|---|---|---|---|---|
| bypass | 0.0000 dB | 0.000 µs | 0 | 0.0000 ppm |
| IIR: modal cuts, high-pass, shelf, different on A and B | 0.0000 dB | 0.033 µs | 0 | 0.0000 ppm |
| the same recording, resampled by ±100 ppm in software | 0.0000 dB | 0.051 µs | ±100 ppm | 0.0000 ppm |
| FIR of 4,096 / 2,048 taps, and IIR | 0.0000 dB | 0.023 µs | 0 | 0.0000 ppm |
| the generator ±100 ppm off the output's clock, through the box's resampler | 0.0066 dB | 0.43 µs | +100.0101 / −99.9904 ppm | 0.0000 ppm |

The limits were 0.01 dB and 1 µs, and 10 µs with a clock error. In the last row the 0.007 dB are the
resampler's own ripple ([asrc-numerics.md](asrc-numerics.md)). The impulse response, which is cut
off at its ends, keeps 0.005 dB (0.010 dB through the resampler), 4 µs from 100 Hz up and 0.3 ms below.
The whole command also ran with the default sequence, over USB and (`--wifi`) through the XIAO. The bench takes a good minute with shorter
sweeps, four minutes with `--full`.

**Synthetic rooms** ([test_meas.py](../model/tests/test_meas.py)): a direct sound, a mode at 42 Hz
and reverberation, recorded with a clock 50 or ±100 ppm off that scipy's resampler makes, not the
tool's own. With noise at −90 dBFS and sweeps at −20 dBFS:

| Figure | Limit | Result |
|---|---|---|
| clock error found | 0.1 ppm | within 0.001 ppm |
| error of the impulse response, default sequence | −60 dB | −75 dB |
| time between the channels | 1 µs | within 0.001 µs |
| group delay of the direct sound at ±100 ppm | 10 µs | within the limit |

Also tested: lost samples, inverted speakers, a subwoofer or silence on one channel, harmonics of a
known size, cut-off recordings, and every check just inside and just outside its limit.

## Limits and open points

- **The UMIK-1 has not been connected.** To check on its first day: which format it opens with
  (the `.json` says), its real clock error, and whether the 2 s of silence pass.
- **REW:** its help does not say in which unit `startTime` is; the tool sends seconds. If the
  impulse response sits at the wrong time in REW, that is why; `--export` writes WAV files, which
  REW can import too.
- **Below 100 Hz the group delay of the impulse response** is off by up to 0.3 ms at 21 Hz (0.6 %
  of a period), because the ringing of the band's lower edge is cut off 0.5 s before time zero; the
  level by 0.005 dB. In `Segment.spectrum` nothing is cut off: use that
  for the bass (F6).
- **The arrival** is measured above 1 kHz. A subwoofer has none; then the other channel sets time zero,
  and there is no time between the two.
- The 1/3-octave analysis bank of the plan's pre-ringing rule is not in `fdw.py`; it comes with the
  filter design (F6).
