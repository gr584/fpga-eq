# Test generator and UART link

How the board design talks to its hosts, and the test signals it can make itself: the
internal S/PDIF source with its test-signal generator, the two UART command ports, the
commands and the status records (with the board sensors), and the self-test host that
uses them. The design is the board core
[`rtl/system/eq_board_core.vhd`](../rtl/system/eq_board_core.vhd), which the Cmod A7's
top level wraps ([cmoda7/README.md](../cmoda7/README.md): pins, clock, build, LEDs and
button, results on the board). The byte layouts below were checked against the RTL
(`eq_board_core.vhd`, [`selftest_pkg.vhd`](../rtl/system/selftest_pkg.vhd),
[`cmoda7_sensors.vhd`](../cmoda7/rtl/cmoda7_sensors.vhd)) and the host's parser
([`host/selftest_proto.py`](../host/selftest_proto.py)) on 2026-12-31 (format 12); where they
disagree with this page, the RTL wins.

Times in clocks are given for the Cmod A7's 90.625 MHz core clock (clock plan D,
[cmoda7-board.md](cmoda7-board.md#clock)).

## Contents

- [Self-test](#self-test)
- [Design](#design)
- [Test signals](#test-signals)
- [Link](#link)
- [Commands](#commands)
- [Record format](#record-format)
- [Simulation](#simulation)

## Self-test

Select **input 3** and the internal S/PDIF source feeds `eq_rx_asrc` on-chip; no
external source is needed. The PC talks to the FPGA over the Cmod A7's USB UART (port B
of its FT2232HQ, FTDI serial number `210328BF9F3DB`, COM5 on the development PC):
commands one way, status records the other. The UART carries no audio (since
2026-12-04): [`host/selftest.py`](../host/selftest.py) records the 48 kHz
output on the test bed's Juli@ (output 2 on DIP pin 43 → T301 → panel RCA J304 →
Juli@ coax in), streamed live over SSH by [`host/juli.py`](../host/juli.py), which also
switches the Juli@ to `IEC958 In` and back ([test-rig.md](test-rig.md#juli-clock-mode)).
On the recording and the status records it checks lock, rate, channel status, THD+N,
frequency and level, injects glitches (each must be concealed: no unlock, no mute),
switches the source to non-audio channel status (the output must mute, and unmute when
it is cleared) and checks the mute, the generator's waveforms and the EQ commands. With input 1 or
2 it checks an external source on that input instead (input 1: DIP pin 36, the optical input;
input 2: DIP pin 21, the coax input). The host sends `I` 3 itself. `--no-audio` runs
only the status checks (no test bed needed).

```sh
cmoda7/build.sh && cmoda7/program.sh                          # the one bitstream (SRAM)
uv run python host/selftest.py --rates 44.1k,96k              # input 3; exit 0 = all checks pass
uv run python host/selftest.py --rates 32k,48k,88.2k,off,44.1k --seconds 2
uv run python host/selftest.py --rates 48k --ppm -1000        # any source offset
uv run python host/selftest.py --no-gen --no-robust --no-eq   # dual sine checks only
uv run python host/selftest.py --no-audio                     # status checks only, no Juli@
uv run python host/selftest.py --input 1                      # external source on input 1 (DIP pin 36)
uv run python host/selftest.py --input 2 --seconds 5          # external source on input 2 (DIP 21)
uv run python host/selftest.py --rates 48k --fir              # the FIR's bench too
uv run python host/selftest.py --sensors                      # only the board sensors
uv run python host/selftest.py --lock-test                    # drop the PLL's lock on purpose
uv run python host/selftest.py --wifi --rates 48k             # the board without USB, through the XIAO
uv run python host/selftest.py --monitor 10                   # status lines only
uv run python host/selftest.py --select 2                     # only select input 2, no checks
uv run python host/selftest.py --select 3 --wave 2 --monitor 30   # generator sweep, watch
```

The host finds the Cmod's USB UART by its FTDI serial number; `--port COMx` overrides
it. With `--wifi [HOST]` it needs no USB: the XIAO passes the commands on and hands out its
latest record (its debug API), which shows some of the records instead of all; the XIAO's own
counters tell whether any was lost. `--juli-host` and `--juli-user` override the test bed's address and login
([test-rig.md](test-rig.md)).

`--select N` only sends `I` N, asks for a status record (`T`) and checks that it shows
input N, and leaves the input selected: no lock needed, no checks, no recording. It is
the "select input N" action of the
[bring-up checklist](cmoda7-wiring.md#7-bring-up-and-test-checklist) and of recordings. With `--wave`,
`--level` and `--route` it also sets the generator (which is silent otherwise), with `--rates` (one rate) and
`--ppm` the internal source; then it exits, or prints status lines for `--monitor`
seconds first. The board's button does the same without the host
([cmoda7/README.md](../cmoda7/README.md#leds-and-button)).

With `--input 3` (default) the host first sends `I` 3, `W` 0, `L` 0, `K` 3 (known
generator state) and loads a flat EQ (identity filters, unity gain, the delayed input as
source, D = 0) with bypass on, then
per rate: lock, capture (the recording between two marks, each at least 0.3 s after the
last command, plus every status record that arrived meanwhile and one requested right
after), the dual-sine checks, `--robust` (glitches, non-audio), `--eq` and `--gen`
(below); afterwards it restores the dual sine and the `F`, `S`, `E` values it read
before (not `R`, which would also undo a `--ppm` NCO setting). With `--input 1`/`2` it
sends `I` n, waits for lock, captures `--seconds` and checks the link, lock (never
muted, no unlocks) and receiver errors, and prints the rate, channel status, tracker
period and per-channel tone figures (information only); `--rates`, `--ppm`, `--robust`,
`--gen` and `--eq` do not apply there.

EQ checks (`--eq`, `eq_checks()`): the host takes the EQ's kind and size from status
byte 75 and refuses an EQ it does not know. An incomplete upload (`A`, 3 `D`, `X`) is
rejected and changes nothing; `Y` 0 and an EQ designed at the two dual-sine tones (A:
peak −6 dB, Q 2 at its tone, gain −2 dB; B: low shelf +4 dB at 300 Hz and peak +3 dB,
Q 1 at its tone, gain −4 dB; another dry gain) committed with clear and a crossfade over 2^6 samples: once
the change is over (byte 88 b3 clear), the requested record shows its CRC, the other
bank, one more commit, bypass off; each tone's level = the quantized EQ's response at
its exact frequency times the gain word, within `--level-tol`, with frequency and THD+N
as for the dual sine; `Y` 1: the dry gain word alone; a small edit (A's peak −5 dB)
committed without clear (a handoff from the active bank's history); then the flat EQ
with bypass on again. With `--no-audio` the levels come from the record's peaks after the EQ.

In every run the records must also show the path as set, the FIR's size, the latency, no late
sample, nothing saturated, and with the dual sine peaks of −1 dBFS at the EQ's input and the
right ones at its output.

Generator checks (`--gen`; limits are our estimates, to be adjusted with a reason if
hardware disagrees): sine `W` 1 at 1 kHz with `L` 20 (level −21.00 ± 0.1 dB re full
scale, exact frequency ± 2 ppm, THD+N ≤ −80 dB); routing `K` 1 / `K` 2 (the off channel
exactly 0, the other unchanged); silence `W` 5 (all samples 0, not muted); white noise
`W` 3 (RMS −16 … −10 dBFS, octave densities 125 Hz–8 kHz flat within ± 1 dB,
|corr(A, B)| < 0.05); pink noise `W` 4 (octave-band powers 63 Hz–8 kHz within ± 1 dB);
a 1 s log sweep (restarts found in the recording, `juli.sweep_starts()`, 1 s ± 32
samples apart; the status sweep counter advancing once per sweep; instantaneous
frequency at 25/50/75 % within ± 5 %). "Never muted" means: no status record during the
capture showed a mute or an unlock, and (for tones and noise) the recording has no run
of more than 2 samples where A and B are both exactly 0 (a mute is at least one ASRC
block of zeros).

Bit-exact checks (`--exact`, on by default, once after the rates): with the
[resampler bypassed](#resampler-bypass) every recorded sample must equal the models. White
noise, pink noise, a sweep, impulses and a whole measurement sequence (its four sweeps shortened)
with the EQ bypassed against `model/testgen_model.py`, then white
noise through an EQ that uses all 32 biquads of both channels, each a different one, against
`model/eq_iir.py`; `--exact-seconds` (2) long each, the sequence 2.6 s. Every run starts from silence, the one
through the EQ with cleared filters, so that model and hardware start in the same state.
`--select 3 --asrc-bypass` only selects this path.

`--fir` adds the FIR's bench ([`host/fir_bench.py`](../host/fir_bench.py), about a minute, also on its
own): the taps read back through impulses, white noise followed through every kind of path change, and
refused uploads, all bit for bit ([eq-fir-design.md](eq-fir-design.md#10-tests)). `host/fir_bench.py
--soak 1` does an hour of random changes. [`host/fir_load.py`](../host/fir_load.py) loads
filters from WAV, `.npy` or text files over USB for tests, with an EQ behind them if wanted, and plays them; for use,
[`host/sets.py`](../host/sets.py) stores them on the XIAO ([filter-sets.md](filter-sets.md#8-pc-script)).

`--sensors` only checks the board sensors in the status record ([below](#record-format)):
supplies (the lowest and highest reading of the window must be within the limits),
temperature, the 3.3 V rail on DIP pin 15, the USB chip's 12 MHz measured against X501, and
the watchdog's clock; it prints the PLL's losses and how long they lasted.

`--lock-test` drops the PLL's lock on purpose with `B` ([Commands](#commands)), by default
for 1 µs, 1 ms and 100 ms (`--lock-test 5,2000` for other times), and checks after each: one
loss and one test more, the time unlocked = the reset plus less than 1 ms for the PLL to lock
again, the right number of watchdog resets (none below about 16 ms), the settings back at
their defaults, the uptime going on. The sound stops for a moment and the FPGA loses its EQ
and settings; the script only selects the old input again. `esp32/host/check_api.py
--lock-test` does the same from the XIAO's side, with its lock wire and its event list.

Results on the board, with dates: [cmoda7/README.md](../cmoda7/README.md#on-the-board).

## Design

[`rtl/system/eq_board_core.vhd`](../rtl/system/eq_board_core.vhd) (clock, reset,
output serializers and the board sensors from
[`cmoda7_top`](../cmoda7/rtl/cmoda7_top.vhd)):

![The board core: spdif_in1 (DIP 36) and spdif_in2 (DIP 21) through two flip-flops each, and the internal source (test generator, spdif_tx, NCO), to the input selector; from there eq_rx_asrc with the EQ inside, and through the output serializers to spdif_out1 (DIP 39) and spdif_out2 (DIP 43); uart_rxd (USB) and ctl_rxd (XIAO) through command ports 1 and 2 and the arbiter to the decoder, which controls the source, the selector and the EQ (commands A, D, X, Y); status records through one transmitter to uart_txd and ctl_txd](img/system/board-core.svg)

The drawing is generated by [make_svgs.py](img/system/make_svgs.py)
(`uv run python docs/img/system/make_svgs.py`).

- **Internal source:** `spdif_tx` with its `ui_tick` from a 32-bit NCO, so the source
  runs at 128 × fs × (1 + ppm) from the system clock (single UIs jitter by one clock,
  about 11 ns). Rate after configuration: 44.1 kHz, +150 ppm (generics `G_FS_CODE`,
  `G_PPM` of the top). Samples from the test-signal generator ([below](#test-signals)).
  Channel status: consumer PCM, the source's fs code, 24-bit. The source runs all the
  time, whatever input is selected.
- **Input selector:** input 1 = DIP pin 36 (the optical input), 2 = DIP pin 21 (the coax
  input), 3 = the internal source; input 1 after configuration and reset (generic
  `G_INPUT`). Each external input goes through a 2-FF synchronizer; the selected line
  is registered once more (`rx_line`, glitch free) into `eq_rx_asrc`.
- **Input switching:** every accepted `I` command and every button press (even to the
  same input) holds the receiver's line low for 4096 clocks (45.2 µs). The receiver's
  silence timeout unlocks it, `eq_rx_asrc` mutes (sends zeros) and resets the tracker,
  then acquires the new input from scratch and unmutes once locked: no mixed or
  half-decoded frames of two sources reach the ASRC. The S/PDIF outputs keep running from
  the local clock (zeros while muted), so a switch interrupts neither; only with
  [auto idle](optical-board.md#switched-off-without-an-input) the optical one (DIP pin 39) goes
  dark after a minute without lock. A switch made while locked counts one rx unlock; the host
  clears the counters (`C`) after a switch.
- **Activity bits:** per external input, "at least one edge in the last 2^16 clocks
  (0.72 ms)", whichever input is selected: shows whether a board is sending on that input
  (an idle optical receiver, an open coax input or an unplugged cable shows 0).
- `N` (non-audio) and `G` (glitch) act on the internal source line, so they matter only
  with input 3.
- `eq_rx_asrc`'s monitoring outputs (`rx_parity_err`, `rx_frame_err`, `rx_cs_valid`,
  `rx_cs_bits`, `track_period`) feed the status record.
- **EQ control:** the EQ block inside `eq_rx_asrc`
  ([`rtl/eq/eq_block.vhd`](../rtl/eq/eq_block.vhd): `eq_ctl`, `eq_fir` and `eq_iir`) takes the
  `A`, `D`, `X`, `Y`, `H`, `J`, `Z` strobes from the decoder; `eq_ctl` checks uploads and commits
  and asks the engine for crossfaded switches of the path and tap changes
  ([eq-fir-design.md](eq-fir-design.md#6-path-changes)). A long press of the button is a `Y` of
  its own: the dry tap, faded over 1,024 samples; it counts as no command.
- **Output:** the core gives 4 output bits per clock (`G_LANES` 4, 1888 clocks per
  output sample: 128 UI of 59 bits); the top sends them through one OSERDESE2 (4:1, at
  362.5 MHz) per output pin ([cmoda7/README.md](../cmoda7/README.md#clock)).

Source and output run from the same clock, so with the internal source the output tone
is known exactly: cycles per output sample = inc × ui_inc × 1888 / 2^71 for a sine phase
increment inc (k × ui_inc × 1888 / 2^51 for the dual sine's step k, whose phase
increment is k × 2^20), independent of the oscillator's error
(`Status.inc_cycles_per_output()` takes the 1888 from the record's clock). Likewise the
tracker's input period must equal 128 × 2^32 / ui_inc clocks (× 2 at 88.2 / 96 kHz,
after the half-band decimator).

### Resampler bypass

For tests that need to know the EQ's input bit for bit (`I` 0x13, input 3 only; since
2026-12-26): the generator's samples go through the internal S/PDIF transmitter and the
receiver, which pass all 24 bits on unchanged, and then past the resampler into the EQ.

- **The source runs in step with the output:** its UI tick is the output's own, not the
  NCO's, so its rate is exactly 48 kHz whatever `R` and `U` are set to (`R` 0 still switches
  it off). Its channel status says 48 kHz.
- **It starts silent,** like every selection of input 3; the generator's other settings (level,
  routing, frequencies, sweep) stay. `R` 3 loads the defaults that belong to 48 kHz.
- **Its phase is fixed:** the transmitter is held in reset during the input switch's gap and
  starts on an output tick, so each frame always reaches the EQ's input the same number of
  clocks before it is taken there, at T_IN (399 in simulation, both clock settings).
- Receiver, tracker and automatic mute work as always; the record shows the bypass in byte 3
  b2.
- **Inputs 1 and 2 are refused:** their sources have clocks of their own, so without the
  resampler samples would be lost or repeated. The next `I`, the button and a reset end the
  bypass.
- The reasons and the use for the FIR:
  [eq-fir-design.md](eq-fir-design.md#8-test-generator-and-resampler-bypass).

## Test signals

[`rtl/testgen/testgen.vhd`](../rtl/testgen/testgen.vhd), checked bit-exactly against
[`model/testgen_model.py`](../model/testgen_model.py). One stereo 24-bit sample pair per
source frame, at the source's rate and ppm, so every signal passes through the real
`spdif_tx`, receiver and ASRC. After reset: dual sine, 0 dB, both channels, the defaults
of the source rate. Levels and properties below are our estimates from the model.

| `W` | Waveform | Level at `L` 0 | Properties |
|---|---|---|---|
| 0 | **Dual sine** (default) | −1 dBFS | A and B on integer table steps k_a, k_b of a 4096-point period (tone = k × fs / 4096, exactly periodic, no phase-truncation spurs); k = the odd number nearest 997 Hz (A) and 1503 Hz (B); B starts 90° later |
| 1 | **Sine** at `F` | −1 dBFS | f = F / 2^32 × fs (resolution ≈ 10 µHz at 44.1 kHz), the same on A and B; linear interpolation between the 4096 table points: error ≤ 3.1 LSB peak, worst spur −134 dBc; phase continuous when `F` changes |
| 2 | **Log sweep** between the `E` edges, step `S` | −1 dBFS | exponential (to better than 0.001 %), phase continuous, repeating: at the top edge it starts again at the bottom; each start counts in the status (byte 55). Default 20 Hz → 20 kHz in 5 s (table below) |
| 3 | **White noise** | RMS −10.79 dBFS, peak −6.02 dBFS | uniform; 32-bit LFSR (x^32 + x^22 + x^2 + x + 1), period ≈ 23 min at 48 kHz; A and B take consecutive draws (correlation ≈ 0.001) |
| 4 | **Pink noise** | RMS ≈ −19.3 dBFS | Paul Kellet's refined filter on the white noise; −3 dB/octave within ± 0.035 dB over 20 Hz–20 kHz at every rate; own filter and noise per channel |
| 5 | **Silence** | 0 | a valid stream of zero samples (not a mute: the receiver stays locked) |
| 6 | **Impulses** | −6.02 dBFS | one sample of 2^22 on both channels at the start and after every 64 × `P` samples, zeros between. Through a FIR alone with unity gain each tap m comes out as exactly 32 · m |
| 7 | **Measurement sequence** | −1 dBFS (needs `L` ≥ 6) | [below](#measurement-sequence) |

**Selecting input 3 silences the generator** (it goes to `W` 5), with and without the resampler
bypass, also when it is selected already: its waveform after a reset is a loud tone. So select
the input first, then set `L` and `W`.

**Every waveform stops after 2^24 samples** (5.8 minutes at 48 kHz, 2.9 at 96 kHz) without an
accepted generator command (`W`, `F`, `L`, `S`, `E`, `K`, `P`, `O`, `R`): it goes to silence, so that a lost
connection leaves nothing loud playing. A longer test sends `L` with the same value now and then
(`host/soak.py` does, once a minute), which changes nothing in the signal.

`L` attenuates every waveform in 1 dB steps (0–127 dB, gain error ≤ 0.0002 dB, exact at
0 dB); `K` switches channels A and B on or off (an off channel sends exact zeros). `W`
restarts the waveform (phases, sweep position, noise sequence) also when it is
unchanged, so a `W` gives a reproducible start.

Default sweep per source rate (`R` loads these, with k_a, k_b and `F` = 1 kHz; `E` and
`S` values for other sweeps: `sweep_q11()`, `edges()`, `sweep_step()` in
`host/selftest_proto.py`):

| Rate | Edges (Hz) | `E` lo / hi (Q5.11) | `S` | Frames per sweep | Duration |
|---|---|---|---|---|---|
| 32 kHz | 20 → 15,000 (below its 16 kHz Nyquist) | 43737 / 63297 | 2051015 | 160,000 | 5.000 s |
| 44.1 kHz | 20 → 20,000 | 42790 / 63200 | 1552939 | 220,500 | 5.000 s |
| 48 kHz | 20 → 20,000 | 42539 / 62949 | 1426762 | 240,001 | 5.000 s |
| 88.2 kHz | 20 → 20,000 | 40742 / 61152 | 776469 | 441,001 | 5.000 s |
| 96 kHz | 20 → 20,000 | 40491 / 60901 | 713381 | 480,001 | 5.000 s |

Frames per sweep = ceil((hi − lo) × 2^24 / S); the shortest 20 Hz–20 kHz sweep
(`S` = 2^24 − 1) lasts 0.46 s at 44.1 kHz.

### Measurement sequence

`W` 7 plays single sweeps with silence around them, for measurements with a microphone: a gap,
then for each segment of `O` a sweep and another gap, then it goes to silence (`W` 5). It never
repeats. The reasons: [eq-fir-design.md](eq-fir-design.md#8-test-generator-and-resampler-bypass). The
tool that plays, records and evaluates it: [measurement.md](measurement.md).

- **Segments:** 2 bits each in `O`, the first in b1..0: 1 = A, 2 = B, 3 = both channels, 0 = the
  end; up to 8 (`seq_options()`). After a reset 0x79: A, B, both, A. `K` applies on top.
- **Gaps:** 64 × `P` samples (`gap_units()`), after a reset 1500: 2 s at 48 kHz.
- **Sweeps:** from the lower to the upper `E` edge with step `S`, each from phase 0, so all are
  alike. A straight line fades each in over its first 8,192 samples; past the upper edge the tone
  goes on for 256 samples and fades out. Each counts in byte 55.
- **While it runs,** `E`, `S`, `K`, `P` and `O` are rejected, and so is `L` below 6 dB. An accepted
  `W` ends it, and so do `R` and selecting input 3, which leave silence.
- **Level:** it starts only with `L` ≥ 6, unless bit 16 of `O` ("loud") allows less.
- It runs at the source's rate; with the resampler bypass that is exactly 48 kHz. For 15 Hz to
  22 kHz in 8 s: `E` 41689 / 63231, `S` 941184; with the default `P` and `O` 42.0 s in all.

## Link

Two command ports with equal rights: **port 1**, the USB UART (the FT2232HQ's port B;
PC → FPGA on `uart_rxd`, J17; FPGA → PC on `uart_txd`, J18), and **port 2**, the control
port for the XIAO ESP32C6 (XIAO D9 → R401 1 kΩ → `ctl_rxd`, DIP pin 5, C15; `ctl_txd`,
DIP pin 4, K3 → R402 1 kΩ → XIAO D10; [control-board.md](control-board.md#on-the-cmod-a7),
[control-design.md](control-design.md)). Both can be used at the same time, for example
the PC on USB for debugging while the XIAO runs (done 2026-12-14).

- UART 8N1 at **1 Mbaud** on both ports (generic `G_BAUD` of the top; the FT2232HQ makes
  1 Mbaud exactly, 3 MHz / 3). One tick at 16 × baud (a 16-bit fractional accumulator,
  [`selftest_uart.vhd`](../rtl/system/selftest_uart.vhd)) times everything: at
  90.625 MHz its increment rounds to 11570 / 2^16, so the average bit rate is 43 ppm
  below 1 Mbaud (our arithmetic), with single ticks moving by one clock. Each receiver
  samples a bit 8 ticks after its start edge, then every 16 ticks. 16 × `G_BAUD` must
  stay at or below half the clock (an assertion), so at most about 2.8 Mbaud.
- **One transmitter drives both TX pins**, each through its own output register in the
  IOB: both hosts receive the same packets, at the same baud rate. That is all the FPGA
  sends: a 239-byte status record every 21.3 ms (2.39 ms, 11.2 % of the link), plus one
  when a `T` asks for it.
- Each port has its own receiver and frame assembler. A frame with a good checksum waits
  in its port until the decoder is free (no frame being decoded, no command waiting for
  the generator, up to ~400 clocks, and no upload word in work, its CRC taking 32 clocks),
  port 1 first; the next frame of a port is at least two byte times (20 µs) away, so
  nothing is lost when both ports send at once. Frames with a good checksum are counted
  per port (status bytes 32..39).
- **No FIFO:** a record's whole payload is copied in one clock into a shift register that
  feeds the transmitter, so all its fields are from the same instant. A trigger or `T`
  that comes while a record is being sent is answered by one more record, taken as soon
  as that one is out; several such requests share it. So no record is ever dropped in
  the FPGA, and a `T` is answered within 4.8 ms at most, from its frame's end to the
  record's (our arithmetic).

## Commands

Host → FPGA on either port, 7 bytes: `5A cmd d0 d1 d2 d3 chk`, chk = ~(cmd + d0 + … +
d3) & 0xFF, d = d0 + d1 × 2^8 + d2 × 2^16 + d3 × 2^24 (`selftest_proto.command()`).
Accepted and rejected commands (checksum errors included) are counted in the status
record. Generator settings apply from the next source frame.

| Letter | Data | Accepted when | Effect |
|---|---|---|---|
| `I` 0x49 | input | d ∈ {1, 2, 3, 0x13} | select input 1 (DIP pin 36, the optical input), 2 (DIP pin 21, the coax input) or 3 (generator, which it [silences](#test-signals)); switch gap as above. 0x13 = input 3 with the [resampler bypassed](#resampler-bypass); every other `I` ends that |
| `R` 0x52 | rate code | d ≤ 5 | internal source rate: 0 off (line low), 1..5 = 32 / 44.1 / 48 / 88.2 / 96 kHz with the bitstream's ppm offset; also loads that rate's generator defaults (k_a, k_b, `F`, `E`, `S`); ends a measurement sequence |
| `U` 0x55 | NCO increment | always | any source rate / offset (UI rate = inc / 2^32 × clk); generator defaults unchanged |
| `T` 0x54 | – | always | send a status record now, flagged as requested (byte 1 b4); to both ports |
| `C` 0x43 | – | always | clear the error and unlock counters, the saturation counters and the late-sample flag |
| `i` 0x69 (lower case) | auto idle | d ≤ 1 | 1: the optical output goes dark once the selected input has had no lock for a minute, counted from this command at the earliest, and comes back with the lock ([optical-board.md](optical-board.md#switched-off-without-an-input)); 0, as after every reset: it always runs |
| `M` 0x4D | bit 0 = mute, bits 7..4 = fade code (over 2^code samples; the XIAO and the tests send 10: 1024, 21.3 ms) | always | mutes the output, or lets it sound again: the gain moves in a straight line to 0 or 1, also from the middle of a fade. The S/PDIF output keeps running. **After every reset (configuration, a lock loss, `B`) the output is muted** until the first `M`, and the records say so (byte 3 b3): the EQ and its preamp are gone then, and the box stays silent until a host has restored them (the XIAO does, [control-design.md](control-design.md#apply-save-restore-and-mute); until 2026-12-28 the mute was off after configuration and kept through a reset). [`soft_mute.vhd`](../rtl/common/soft_mute.vhd), after the EQ; at full gain it passes the samples bit for bit, and it adds no delay to the output |
| `N` 0x4E | d0 bit 0 | always | the internal source sends channel-status bit 1 (non-audio) |
| `G` 0x47 | – | always | one glitch: the internal source line is inverted for 2 clocks (22 ns) in the middle of a UI (always one coding violation) |
| `W` 0x57 | waveform | d ≤ 7; 7 only with `L` ≥ 6 or `O` b16 | 0 dual sine, 1 sine, 2 log sweep, 3 white noise, 4 pink noise, 5 silence, 6 impulses, 7 [measurement sequence](#measurement-sequence); restarts the waveform |
| `F` 0x46 | sine increment | d < 2^31 | sine frequency f = d / 2^32 × fs (`sine_inc()`) |
| `L` 0x4C | dB | d ≤ 127; ≥ 6 while a sequence runs without `O` b16 | attenuation (0 = native level) |
| `S` 0x53 | sweep step | 1 ≤ d < 2^24, no sequence runs | sweep speed, in 2^−35 octave of phase increment per frame (`sweep_step()`) |
| `E` 0x45 | lo + hi × 2^16 | 28672 ≤ lo < hi ≤ 63487, no sequence runs | sweep edges, Q5.11 log2 of the phase increment (`sweep_q11()`, `edges()`); no restart |
| `K` 0x4B | routing | d ≤ 3, no sequence runs | bit 0 channel A on, bit 1 channel B on |
| `P` 0x50 | gap | 1 ≤ d ≤ 65535, no sequence runs | the sequence's gaps and the impulses' period, in units of 64 samples (`gap_units()`); a new period starts with the next impulse |
| `O` 0x4F | b15..0 segments, b16 loud | b1..0 ≠ 0, b31..17 = 0, no sequence runs | the measurement sequence (`seq_options()`) |
| `B` 0x42 | cycles | 1 ≤ d < 2^24 | a test: holds the PLL in reset for d cycles of the watchdog's clock (CFGMCLK, about 65 MHz: 15 ns to 0.26 s), so the design loses its clock, counts a lock loss and starts again **muted, with all settings and the EQ at their defaults**: the dry tap at unity gain, D = 0, both slots empty, both FIR banks invalid. No answer: a `T` right after it is lost with the rest. More than 2^20 cycles (about 16 ms) set off the watchdog too |
| `A` 0x41 | bit 0 = clear, bit 1 = load only, bits 7..4 = fade code (crossfade over 2^code samples), bits 31..16 = warm-up (× 16 samples) | no change is pending or running (byte 88 b3 clear); otherwise rejected and any open upload closed | start an EQ upload into the spare slot, the bank not in use, which it empties (word pointer 0, CRC restarted); with bit 1 the `X` loads the slot and starts its filters, but the other one plays on; the parameters are kept for the commit; with bit 0 the new bank's filters restart from silence, otherwise they take over the active bank's history |
| `D` 0x44 | coefficient word | an upload is open and not full | write the word at the pointer, pointer + 1; otherwise rejected and the upload closed |
| `X` 0x58 | CRC-32 | the upload is complete (2^(n + 5) words for 2^n biquads per channel: 1024 for 32) and d = its CRC, no change is pending or running, its path is possible (the source is not an invalid FIR bank, D < 8,192), and without clear the current bank has been committed and source and D stay as they are | the engine switches to the uploaded bank, with the source and delays in its path words and the parameters of `A`: warm-up, then crossfade; otherwise rejected, nothing changes; the upload is closed either way |
| `V` 0x56 | bit 0 = the slot to play, bits 7..4 = fade code | no change is pending or running, that slot is loaded and not the active one | switches to a loaded slot with no upload; the tap stays. After a load only, the crossfade waits until the slot's filters have run for the warm-up of its `A` |
| `Y` 0x59 | bits 1..0 = tap: 0 chain (FIR and IIR), 1 dry (the bypass), 2 FIR only; bits 7..4 = fade code | no change is pending or running; tap ≠ 3; until the first `X` after a reset only tap 1 | the tap, crossfaded. Dry is the input, D samples later, times the dry gain word (on after configuration and reset, then at unity) |
| `H` 0x48 | FIR bank: 0 = F0, 1 = F1 | d ≤ 1 and that bank is not in use, nor needed by a change that waits or runs | open an upload into the bank, which becomes invalid; closes an open EQ upload and empties the spare slot if that uses the bank. Rejected or not, an open FIR upload ends |
| `J` 0x4A | 32 bits of the tap stream | a FIR upload is open and not full | the next word (18 bits per tap, LSB first, channel A's 8,192 taps, then B's: 9,216 words); otherwise rejected and the upload closed |
| `Z` 0x5A | CRC-32 | the FIR upload is complete, d = the CRC of the `H` word and the `J` words, and Σ\|m\| < 2^21 in each channel | the bank is valid; a later `X` can name it as its source. The upload is closed either way |

The FIR's commands and the path words in full:
[eq-fir-design.md](eq-fir-design.md#7-commands).

Any other letter is rejected. (`M` was the stream mode of status format 2; the mute has it since
2026-12-26.) Letters the
decoder does not handle itself go to the generator, which rejects the unknown ones; the
generator takes a command between two frame computations (it waits at most ~400
clocks).

An EQ upload is always a whole bank: `A`, then the bank's words in address order
(channel, stage, word: [`model.eq_iir.bank_image()`](../model/eq_iir.py); two words per
48-bit coefficient, low word first; 5 coefficients per stage; in stage 0 the gain as word 5,
the path as word 6 (0: keep the source and the delays) and the dry tap's gain as word 7; the
other unused words 0), then `X` with zlib's CRC-32 over the words as
little-endian bytes (`selftest_proto.eq_upload()` builds the frames: 1026 for the
build's 32 biquads, 72 ms at 1 Mbaud). `model.eq_iir.start_data()` and `bypass_data()`
make the data of `A` and `Y` (`fir_coef.tap_data()` for all taps), `selftest_proto.fir_upload()`
the frames of a FIR bank (9,218, 0.645 s). A host sends a change, then `T`, and waits for a record
without the change flag (byte 88 b3) before the next change. Formats and the reasons:
[eq-iir-design.md](eq-iir-design.md#4-commands).

## Record format

FPGA → hosts (both ports), parsed by [`host/selftest_proto.py`](../host/selftest_proto.py)
(`Parser`) and, on the XIAO, by its twin in `esp32/components/fpga_proto`:

    A5 5A 54 seq 232 payload[232] crc_hi crc_lo     CRC-16/CCITT-FALSE over type..payload

The status record (type `T` 0x54, 239 bytes) is the only packet: one every 1024 outputs
(21.3 ms; `G_STATUS_LOG2` = 10, every 85 ms until 2026-12-26) and one for a `T` command. `seq` counts the records sent, so a gap means records
lost on the way to the host.

**Format 12** (since 2026-12-31; new in it: a checksum for each slot, bytes 76 to 83, which
moved everything behind them by 4 bytes; until step S5 of [filter-sets.md](filter-sets.md#10-order-of-work)
the board has format 11, so its host tools are those of commit 51dd544). Byte 0 is the format version, in every later format too.
The hosts decode only their own format; a record with a good CRC but another length or
version is counted (`Parser.wrong_format`, the API's `link.wrong_format`, a message on the
page), so a half-done update shows. There is no compatibility with older formats (user
decision, 2026-12-24): the FPGA, `selftest_proto` and the XIAO change together. Fields are
little-endian; 16- and 32-bit ones lie on multiples of their size.

| Byte | Field |
|---|---|
| 0 | format version (12) |
| 1 | b0 rx locked, b1 tracker locked, b2 muted automatically (no valid input), b3 internal source on (rate code ≠ 0), b4 this record answers a `T`, b5 the user's mute is on (`M`), b6 its fade runs, b7 a resampled sample came too late for the EQ since the last `C` (cannot happen by design) |
| 2 | b2..0 rx rate code, b6..4 internal source rate code |
| 3 | b1..0 selected input (1 DIP pin 36, 2 DIP pin 21, 3 generator); b2 the resampler is bypassed (`I` 0x13); b3 the mute is the reset's: no `M` has come since; b4 activity on DIP pin 36; b5 activity on DIP pin 21; b6 the optical output is idle (dark); b7 auto idle is on (`i`) |
| 4..7 | nominal clock in Hz (90,625,000) |
| 8..11 | output sample counter |
| 12..15 | tracker period (clocks per input sample, UQ16.16) |
| 16..19 / 20..23 | parity errors / coding errors |
| 24..27 / 28..31 | rx unlocks / tracker unlocks |
| 32..35 / 36..39 | command frames with a good checksum from port 1 (USB) / port 2 (XIAO), since the design's last reset |
| 40..43 / 44..47 | commands accepted / rejected (a frame with a bad checksum counts as rejected), since the design's last reset |
| 48..52 | received channel status bits 0..39 (0 while unlocked) |
| 53 | generator: b3..0 waveform; b4 channel A on; b5 channel B on |
| 54 | generator attenuation, dB |
| 55 | sweeps started (mod 256), a sequence's included |
| 56..59 | internal source NCO increment |
| 60..63 | generator sine increment `F` |
| 64..65 / 66..67 | generator k_a / k_b (dual-sine steps; tone = k × fs / 4096) |
| 68..69 / 70..71 | sweep lo / hi (Q5.11) |
| 72..74 | sweep step `S` (24 bits) |
| 75 | EQ: b2..0 log2 of the biquads per channel (5: 32 biquads); b3 kind, always 1 = the Cmod A7's EQ |
| 76..79 / 80..83 | EQ: CRC-32 of slot 0's / slot 1's upload (0: empty) |
| 84..87 | EQ commits accepted |
| 88 | path: b1..0 tap (0 chain, 1 dry = bypass, 2 FIR only); b2 the active slot; b3 a change is pending or running; b5..4 source (1 F0, 2 F1, 3 the delayed input); b6 an EQ upload is open; b7 a FIR upload is open |
| 89 | FIR: b0 F0 valid, b1 F1 valid, b2 bank of the open (or last) upload; b7..4 latency of the processing in output periods (2), without D |
| 90..91 | FIR taps per channel (8,192) |
| 92..93 / 94..95 | D_A / D_B of the current path, samples |
| 96..99 / 100..103 | the CRC-32 that sealed F0 / F1; 0 while invalid |
| 104..107 | FIR seals accepted |
| 108..111 / 112..115 | peak \|sample\| of channel A / B at the EQ's input since the last record, 0 .. 2^23 |
| 116..119 / 120..123 | the same after the EQ, before the mute |
| 124..127 / 128..131 | output samples that saturated / that had a saturated node in an IIR bank in use, since the last `C` |
| 132..133 | generator `P` |
| 134 | measurement sequence: b2..0 segment, from 0 (in a gap the next one; after the last sweep it stays); b3 running, to the end of the last gap; b4 loud (`O` b16) |
| 135 | sequences started (mod 256) |
| 136..137 | generator `O`, b15..0 |
| 138..231 | the board sensors, below |

During a change byte 88 (tap, bank, source) and D still show the old path until the change is
over. The peaks' window is the same as the sensors' (below), so the largest value of a second
is the largest of its records.

**Board sensors,** the last 94 bytes, filled by
[`cmoda7_sensors.vhd`](../cmoda7/rtl/cmoda7_sensors.vhd) (byte 138 + i = its byte i); all
zeros in a core without sensors:

| Byte | Field |
|---|---|
| 138 | b0 XADC results read since the last reset, b1 the two clock counts are valid (a gate done), b7 the board has sensors |
| 139 | the counts' gate: 2^n system clock cycles (26: 0.74 s at 90.625 MHz) |
| 140..141 / 142..143 | die temperature / VAUX12 (DIP pin 16): the latest reading |
| 144..145 | lock tests (`B` commands) since configuration, mod 65536 |
| 146..147 | readings of each of the four rails in this record's window (about 105); 0: none, and bytes 148..179 mean nothing |
| 148..163 | the lowest and the highest reading in the window (2 × 16 bits each): VAUX4 (DIP pin 15, the 3.3 V rail), VCCINT, VCCAUX, VCCBRAM |
| 164..179 | the sum of the window's readings, 32 bits each, in the same order: sum / readings = the average |
| 180..183 | cycles of the board's 12 MHz (the USB chip's) in the last gate; 0: it does not run |
| 184..187 | cycles of CFGMCLK, the clock of the watchdog and the lock monitor, in the last gate |
| 188..191 | build identifier: the git commit the bitstream was built from. Bits 27..0 = the hash's first 7 hex digits; bits 31..28 = 0xC clean, 0xD built with uncommitted changes, anything else unknown. From the FPGA's USR_ACCESS register, which [`cmoda7/build.sh`](../cmoda7/README.md#build-and-program) sets |
| 192..195 | uptime: seconds since configuration; the design's reset does not clear it. It counts the system clock, so it stands still while the PLL is unlocked |
| 196..199 | seconds since the design's last reset, to within 1 s: since the last PLL lock loss, or equal to the uptime if there was none |
| 200..203 | PLL lock losses since configuration |
| 204..207 | watchdog resets of the PLL since configuration |
| 208..211 | how long the PLL was unlocked at the longest loss, in CFGMCLK cycles (0: no loss yet). 1 to 3 cycles too long, by the synchroniser |
| 212..231 | one of the last 32 lock losses ([below](#stored-lock-losses)): |
| 212..215 | its number, counted from 1 since configuration (the latest one's = bytes 200..203); 0: an empty slot, and the rest is 0 |
| 216..219 | the uptime (bytes 192..195) when the lock went |
| 220..223 | CFGMCLK cycles since configuration when the lock went, mod 2^32 (it wraps after about 65 s): the exact time between losses close together |
| 224..227 | how long the PLL was unlocked, in CFGMCLK cycles, 1 to 3 too long; it stops at 2^32 − 1, about 65 s |
| 228..229 | watchdog resets during it (65535: that many or more) |
| 230..231 | b0: a lock test (`B`) made it; the rest 0 |

- **Readings** are XADC result registers (the 12-bit result in bits 15..4, full scale
  65536), each the XADC's average of 16 samples. The **window** runs from one record to the
  next, also when a `T` asks for one, so together the records cover every reading: whoever
  wants the lowest value of a second takes the lowest of its records
  ([`stat_window.vhd`](../rtl/common/stat_window.vhd)). A reset does not clear it, so the first
  record after a lock loss still holds the readings from just before the loss. The exception:
  a record cut off by the loss itself (it is being sent 2.39 of every 21.3 ms) takes its
  readings with it.
- **The clock counts** take X501 as the reference, because it clocks the design through the
  PLL: frequency = count × clock / gate. So the 12 MHz is what is measured, not X501, and its
  deviation holds both crystals' errors.
- **There is no "locked" bit:** a record only comes when the PLL is locked. How the lock is
  watched while the design stands still: [cmoda7-board.md](cmoda7-board.md#watching-the-plls-lock).

### Stored lock losses

The FPGA keeps the last 32 losses of its PLL's lock, each with its time and length
([`lock_monitor.vhd`](../rtl/common/lock_monitor.vhd)), because no record can be sent during a
loss, and several can come between two records. Number n is in slot n mod 32. The first record
after a reset carries the latest loss, the next one the loss before it, and so on, round and
round through all 32 slots. So:

- A new loss is always in the first record after it, and no command is needed to get the others:
  a host that misses some, or that has just started, has them all after 32 records (0.7 s).
- A host takes a loss if `1 ≤ number ≤ last` and `last − number < 32` (last = bytes 200..203), and
  keeps it in slot number mod 32, unless it is there already. If the same number comes with other
  contents, or a lower one than the slot holds, the FPGA was configured again: its numbers start
  at 1 again, and the host clears its copy. Usually the uptime or the count of losses shows that
  first.
- They are lost when the FPGA is configured or loses its power. After more than 32 losses the
  oldest are overwritten; the counter still has the total.

`selftest_proto.LossLog` does this, and `fpga_loss_log_add()` on the XIAO.

### Reading the sensors

`selftest_proto.Sensors` converts them (temperature = reading × 503.975 / 65536 − 273.15 °C,
supplies = reading / 65536 × 3 V, DIP pins = reading / 65536 × 3.32 V through the board's
divider) and writes the build identifier as
`git describe` does (`0ec0e0e`, `0ec0e0e-dirty`); `host/selftest.py --sensors` checks
them.

## Simulation

[`sim/tb/selftest/tb_selftest.vhd`](../sim/tb/selftest/tb_selftest.vhd) runs
`eq_board_core` (no PLL, no serializers), drives both command ports and receives the
UART output with ideal timing (1 Mbaud); the core's 48 kHz output, with its mute, lock,
input and sweep-start state, is read inside the core through VHDL-2008 external names
and written to `audio.txt`. The post_check
([`vunit_cfg.py`](../sim/tb/selftest/vunit_cfg.py)) parses the packets with
`host/selftest_proto.py` and checks CRCs, sequence numbers, status, the sensor bytes (the
testbench's pattern on the `sens` port, and a count of the `snap` strobes: one per record), commands and the audio. Two `spdif_tx`
in the testbench act as external sources on inputs 1 and 2 (−1 dBFS sines on integer
steps, so each output tone is known exactly). The configurations and their checks are
listed in `vunit_cfg.py`'s docstring; in short:

| Test | What |
|---|---|
| `default` | `I` 3, which silences the generator, `W` 0, the dual sine at 44.1 kHz +150 ppm: lock, rate, channel status, period, exact tones, level, residual; a second configuration as on the board: clock plan D's output (1888 clocks per output sample, 4 bits per clock) and the full FIR (the others have 2 × 32 taps, D = 16) |
| `commands` | a bad checksum, `R` 5 (96 kHz with its generator defaults), commands that must be rejected and change nothing (`Q` 0, `L` 128, `W` 8, `I` 0, `I` 4, `R` 6, `V` 0, a command of older formats; `B` 0 and `B` 2^24), and `B` 12345678, which must reach the lock test's outputs once |
| `robust` | 3 glitches concealed, non-audio mutes and unmutes |
| `inputs` | input 1 (48 kHz −200 ppm) from reset, `I` 2 (96 kHz +300 ppm) at 9 ms, `I` 3 at 18 ms, the button back to input 1 at 27 ms: per-input lock, rate and exact tone, activity bits, unlocks, the core's LED outputs |
| `generator` | `W` 1 + `F` + `L` 6, `K` 1, `W` 5, a fast sweep (`E`, `S` 2^24 − 1, `W` 2: one every 65 frames), `W` 3: exact sine frequency and level, B exactly 0, silence, sweep-start flags and counter, white-noise level, final settings |
| `mute` | after the reset exact zeros, and the records' two bits, although the input is locked, until `M` 0 at 9 ms (every other test begins with it); `M` on at 12 ms and off at 17 ms, both with a fade over 128 samples: each sample of both fades against the tone times a straight line, exact zeros between, the two status bits, never the automatic mute (the block alone: `tb_soft_mute`) |
| `bypass` | `I` 0x13 (0x10, 0x11, 0x12 and 0x33 rejected): white noise, bypassing the EQ and through 2 biquads per channel, equal to the models bit for bit; when the source's frames arrive; then `I` 3: the resampler's tones again. Also with clock plan D's output |
| `fir` | over the UART a FIR, an EQ behind it and `Y` 0; white noise past the resampler through both, bit for bit; then, during an upload into the other FIR bank, a long press of the button (the dry tap), in one configuration in the middle of a fade to the FIR alone, in the other while an upload word is in work: still bit for bit, the upload is valid, the press counts as no command; the peaks before and after the EQ |
| `measure` | `I` 0x13 silences the dual sine; a measurement sequence of four short sweeps and impulses, equal to the model bit for bit; the commands refused during a sequence; its fields in the records; a loud one, ended by `I` 0x13 |
| `saturate` | an EQ whose output saturates, then one with a saturated node: both counters equal the model's; a late sample, forced into the core, sets its flag; `C` clears all three |
| `optical` | with the limit at 2 ms instead of a minute: without auto idle the optical output stays on; `i` 2 rejected; after `i` 1 a 1 ms outage leaves it on, a long one switches it off 2 ms after the unlock, the next lock brings it back, and so does `i` 0; `i` 1 without a lock starts the time afresh; the record's bits; the coax output never stops. Also with clock plan D's output |
| `records` | two `T` commands while a periodic record is being sent: one flagged record right after it answers both; a `T` on an idle line: answered at once |
| `ports` | both command ports: `L` 6 (port 1) and `K` 1 (port 2) with identical timing (both frames complete on the same clock, both go to the generator), `W` 1 and `F` half a byte apart, `N` 0 against a bad checksum on port 2, `T` on each port: all applied, the two requested records flagged and sent at once, or right after the record in progress, no other flagged |
| `eq` | the Cmod A7's EQ with 8 biquads (`G_EQ_STAGE_LOG2` 3, so a 256-word upload) and a crossfade over 2^8 samples: `Y` 0, rejected before the first commit; an upload with clear (`A`, 256 `D`, `X` at 3 ms), `T`, an incomplete upload that is rejected from its `A` on (the crossfade still runs), `Y` 0, `Y` 1 at 37 ms: the requested record's EQ fields (the CRC, 1 commit, still bank 0 with the change flag), the EQ kind and size in every record, counters; each tone's level = the quantized EQ's response times the gain word, then the dry gain word alone with bypass |

```sh
VUNIT_SIMULATOR=nvc EQ_PARTS=selftest,testgen uv run python sim/run.py   # also the generator's own tests
uv run pytest host                                                       # the host's protocol and recording tools
```

Only NVC is used (see CLAUDE.md). Wall-clock times per test on NVC, five in parallel
(2026-12-27): 33 to 125 s.
