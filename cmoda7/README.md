# Cmod A7-35T build: S/PDIF in (optical on DIP pin 36, coax on DIP pin 21, or the test generator) → ASRC → EQ → S/PDIF out

**Status 2026-12-11: runs on the board** (loaded into SRAM): the status-only self-test
passes at every rate, and the board sensors (supplies, temperature, the 3.3 V rail, the
50 MHz oscillator X501 wired on DIP pin 18, the lock of a PLL it drives) read correctly
([Results](#on-the-board)).
**Since 2026-12-12 the design runs on X501: clock plan D** of
[docs/cmoda7-board.md](../docs/cmoda7-board.md#clock) (a PLL on X501 makes 90.625 MHz
for the core and 362.5 MHz for the output serializers; [Clock](#clock)), not on the
board's 12 MHz; without X501 nothing runs, and LD2 stays dark. The same day the full
self-test with audio passed (coax output into the test bed's Juli@), and the design was
written to the flash; the board starts it at power-up.

Board: Digilent Cmod A7-35T, AMD Artix-7 **xc7a35tcpg236-1**, Vivado 2026.2 (free tier,
see CLAUDE.md). One bitstream: the board core
[`rtl/system/eq_board_core.vhd`](../rtl/system/eq_board_core.vhd) (input selector,
internal source and test generator, `eq_rx_asrc` with the FIR and the IIR EQ, two UART command
ports, status records with the board sensors) inside this directory's top level.
Commands, record formats, the test generator and the self-test host are documented in
[docs/uart-link.md](../docs/uart-link.md). The EQ: [`rtl/eq/`](../rtl/eq/),
[docs/eq-fir-design.md](../docs/eq-fir-design.md) (the FIR, 2 banks of 8,192 taps per channel, and
the path) and [docs/eq-iir-design.md](../docs/eq-iir-design.md) (32 biquads per channel, 48-bit
coefficients, crossfaded changes, 1024-word uploads).

Related documents: [docs/cmoda7-board.md](../docs/cmoda7-board.md) (board facts, pin
plan, clock plan, resources), [docs/cmoda7-wiring.md](../docs/cmoda7-wiring.md) (how the
external parts are wired: DIP header, Pmod JA, X501, the coax circuit, the XIAO),
[docs/test-rig.md](../docs/test-rig.md) (the test bed PC and its Juli@ for the audio
checks).

## Files

| File | What |
|---|---|
| [`rtl/cmoda7_top.vhd`](rtl/cmoda7_top.vhd) | Top level: `cmoda7_clock`, `eq_board_core` (with `G_OUT_DIV` 1888, `G_LANES` 4), one OSERDESE2 per S/PDIF output, the UART output registers (in the IOB), LED mapping (LD2 = the PLL's LOCKED), the 12 MHz's BUFG |
| [`rtl/cmoda7_clock.vhd`](rtl/cmoda7_clock.vhd) | Clock plan D: the PLL on X501 (90.625 and 362.5 MHz), the reset from its lock ([`lock_sync.vhd`](../rtl/common/lock_sync.vhd)), and on CFGMCLK (STARTUPE2) the lock monitor ([`lock_monitor.vhd`](../rtl/common/lock_monitor.vhd)): lock losses and their length, the watchdog that resets the PLL while it stays unlocked, the `B` command's test |
| [`rtl/cmoda7_sensors.vhd`](rtl/cmoda7_sensors.vhd) | Board sensors for the status record: the XADC (temperature, VCCINT, VCCAUX, VCCBRAM, DIP pins 15 and 16; continuous sequencer, the XADC Wizard's settings; the supplies as lowest, highest and sum per record, [`stat_window.vhd`](../rtl/common/stat_window.vhd)), a frequency count of the board's 12 MHz and of CFGMCLK against the X501-derived clock ([`gray_cross.vhd`](../rtl/common/gray_cross.vhd), 2^26-clock gate), the PLL's lock counters and times, the build identifier from USR_ACCESS, and the uptime ([`uptime.vhd`](../rtl/common/uptime.vhd): seconds since configuration and since the last reset) |
| [`cmoda7.xdc`](cmoda7.xdc) | Pins, I/O standards, drive, slew, pull-ups, the 50 MHz, 12 MHz and CFGMCLK clocks, the clock crossings (the two clock counts, the lock monitor's counters and times, LOCKED), the synchronisers' ASYNC_REG marks, false paths on the asynchronous I/O, configuration properties |
| [`build.sh`](build.sh), [`build.tcl`](build.tcl) | Non-project Vivado build: bitstream and flash image, with checks |
| [`program.sh`](program.sh), [`program.tcl`](program.tcl) | Load the FPGA (SRAM) or write the Quad-SPI flash over USB-JTAG (both done on the board) |

## Pins

| Port | FPGA pin | Board | Direction | Settings | Note |
|---|---|---|---|---|---|
| `clk12m` | L17 | on-board | in | LVCMOS33 | 12 MHz from the FT2232HQ; only counted (sensors) |
| `uart_rxd` | J17 | on-board | in | LVCMOS33 | USB UART, PC → FPGA (Digilent's `uart_txd_in`) |
| `uart_txd` | J18 | on-board | out | LVCMOS33, 8 mA, slow, IOB | FPGA → PC (Digilent's `uart_rxd_out`) |
| `spdif_in1` | W5 | DIP 36 (`pio36`) | in | LVCMOS33, pull-up | input 1: the optical input (U201); on JA-1 (G17) until 2026-12-29 |
| `spdif_out1` | V5 | DIP 39 (`pio39`) | out | LVCMOS33, 8 mA, slow, OSERDESE2 | output 1: the optical output (U202); on JA-3 (N18) until 2026-12-29 |
| `spdif_in2` | N1 | DIP 21 (`pio21`) | in | LVCMOS33, pull-up | input 2: the coax input (U301 through R308), not connected yet; on JA-7 until 2026-12-12 |
| `spdif_out2` | W6 | DIP 43 (`pio43`) | out | LVCMOS33, 8 mA, slow, OSERDESE2 | output 2: the coax output (R301); on DIP 22 (N2) until 2026-12-23, on JA-9 until 2026-12-12 |
| `ctl_txd` | K3 | DIP 4 (`pio4`) | out | LVCMOS33, 4 mA, slow, IOB | to the XIAO's D10 (R402 at the XIAO); on DIP 26 (R3) until 2026-12-14 |
| `ctl_rxd` | C15 | DIP 5 (`pio5`) | in | LVCMOS33, pull-up | from the XIAO's D9 (R401 at the XIAO); on DIP 27 (T3) until 2026-12-14 |
| `pll_lock_o` | H1 | DIP 6 (`pio6`) | out | LVCMOS33, 4 mA, slow, no register | the PLL's LOCKED to the XIAO's D8 (R407 at the XIAO) |
| `btn` | A18 | BTN0 | in | LVCMOS33 | high when pressed; cycles the input ([below](#leds-and-button)) |
| `led1`, `led2` | A17, C16 | LD1, LD2 | out | LVCMOS33 | on when high; LD2 straight from the PLL's LOCKED |
| `led_r`, `led_g`, `led_b` | C17, B16, B17 | LD0 (RGB) | out | LVCMOS33 | on when low |
| `clk50m` | N3 | DIP 18 (`pio18`, MRCC P) | in | LVCMOS33, pull-down | oscillator X501 (50 MHz), wired 2026-12-11: the design's clock through the PLL |
| `vauxp4`, `vauxn4` | G3, G2 | DIP 15 (AIN15) | analog | LVCMOS33 | XADC VAUX4 through the board's 2.32 k / 1 k divider; the 3.3 V rail on the breadboard |
| `vauxp12`, `vauxn12` | H2, J2 | DIP 16 (AIN16) | analog | LVCMOS33 | XADC VAUX12, the same divider; open |

JA's signal pins have 200 Ω series resistors on the board; the DIP pins have none.
Through JA's resistors the coax output would be too low (about 0.3 Vpp; see
[docs/coax-board.md](../docs/coax-board.md#coax-output-isolated)), so the coax circuit
uses DIP pins; since 2026-12-23 it sits on the Cmod's breadboard, its output on pin 43
([docs/cmoda7-wiring.md](../docs/cmoda7-wiring.md#4-the-coax-circuit-on-the-breadboard)).
The optical modules are on DIP pins too since 2026-12-29 (user). JA's signal pins are not
in the design and stay undriven (the bitstream's default weak pull-down). JA-12 is the
3.3 V tap for the breadboard: X501, the optical modules and the coax input. What the resistors
change for each interface: [docs/cmoda7-board.md](../docs/cmoda7-board.md) and the
interfaces' own documents ([optical](../docs/optical-board.md),
[coax](../docs/coax-board.md)).

## LEDs and button

What the board shows ([`rtl/cmoda7_top.vhd`](rtl/cmoda7_top.vhd)):

- **LD1** = the tracker is locked and the output is not muted, neither for want of an input nor by `M` or
  a reset (since 2026-12-28).
- **LD2** = the PLL on X501 is locked: its LOCKED pin, no register, so it works with no
  clock; DONE lit and LD2 dark means X501 is missing or stopped.
- **RGB LED LD0** = the selected input: green = input 1 (DIP pin 36, optical), blue = input 2
  (DIP pin 21, coax), red = the generator. It blinks (about 1.35 Hz: bit 25 of a
  90.625 MHz counter) while the receiver is not locked and is steady when it is, so it
  also shows that the design runs. Driven at 1/8 duty (Digilent: no more than 50 %;
  steady on is glaring).
- The board's own LEDs: yellow DONE (LD3, near the FPGA) and red power (LD5, by the USB
  connector), as identified on 2026-12-12.

Until 2026-12-12, LD1 showed the receiver's lock (the RGB's blinking shows it too) and
LD2 the tracker's lock and unmute.

**Button:** BTN0 (debounced, sampled every 2^20 clocks = 11.6 ms) cycles the input
1 → 2 → 3 → 1 when it is released, with the same switch gap as the `I` command
([docs/uart-link.md](../docs/uart-link.md#design)). Held for a second it selects the dry tap
instead (the bypass of FIR and IIR EQ, faded; since 2026-12-27). The source rate is changed with `R`
over the UART.

Checked on the board 2026-12-12: input 1 with no signal blinks the RGB green;
`host/selftest.py --select 3` (the generator) turns it steady red and lights LD1 and LD2.
Not checked: the RGB's blue, LD2 with X501 unplugged, the button (not used, user decision 2026-12-27).

## Clock

Clock plan D ([docs/cmoda7-board.md](../docs/cmoda7-board.md#clock),
`cmoda7_clock`): a `PLLE2_BASE` on X501, D = 1, M = 29 (VCO 1450 MHz), CLKOUT0 / 4 =
**362.5 MHz** for the two OSERDESE2 (4:1 SDR), CLKOUT1 / 16 = **90.625 MHz** for
everything else (`G_CLK_HZ` = 90_625_000). The output rate is 90.625 MHz / 1888 =
48.0005 kHz (+11 ppm, plus X501's own error): a frame is 1888 core clocks = 7552
serializer bits = 128 UI of 59 bits, so every UI edge lands exactly on a 362.5 MHz bit.
Vivado's jitter estimate for these settings: 0.032 / 0.041 ns (the 12 MHz MMCM before:
0.511 ns).

The reset is held until the PLL locks, plus 256 clocks. Nothing depends on the board's
12 MHz (user decision, 2026-12-12), so without X501 nothing runs: no UART, no status; LD2 (LOCKED, no
register) is then dark. A watchdog on CFGMCLK, the FPGA's configuration oscillator
(65 MHz ± 50 %, through STARTUPE2), resets the PLL whenever it has stayed unlocked for
2^20 of its cycles (10.7–32 ms), so the design starts by itself when X501 starts or comes
back. The status record reports the lock losses and how long they lasted, the watchdog
resets, the uptime and the time since the last reset, and the 12 MHz measured against X501
(`host/selftest.py --sensors`; `--lock-test` drops the lock on purpose). LOCKED also goes to
DIP pin 6 for the XIAO. How the lock is watched:
[docs/cmoda7-board.md](../docs/cmoda7-board.md#watching-the-plls-lock).

Until 2026-12-12 (clock step 1): an MMCM made 98.3077 MHz from the 12 MHz (12 × 53.25 /
6.5), with 2048 clocks per output sample; step 2 (plan D's frequencies from the 12 MHz)
was skipped.

## Build and program

    cmoda7/build.sh                       # about 3.5 minutes
    cmoda7/program.sh                     # FPGA SRAM over USB-JTAG
    cmoda7/program.sh --flash macronix    # or micron: the part printed on IC3

`build.sh` prints the pins as placed, the resources, the PLL settings, the clocks and
the timing summary, and fails if Vivado fails, DRC reports an error, a pin is not where
`cmoda7.xdc` puts it, `cmoda7.xdc` names a cell or pin the design does not have, an output register or serializer is not in its IOB, or any setup or hold slack
is negative. Products in `cmoda7/build/` (git-ignored): `cmoda7_top.bit`,
`cmoda7_top.mcs` (4 MB, SPI x4) and the reports.

**Build identifier:** `build.sh` writes the git commit into the bitstream, in the FPGA's
USR_ACCESS register: the hash's first 7 digits, marked dirty if a tracked file differs
from the commit (as in the XIAO's firmware version) or if `rtl/` or `cmoda7/` has an
untracked file. The design reads it back (`cmoda7_sensors`), so
`host/selftest.py --sensors` prints it and the XIAO's page shows it next to its own
firmware version. It is a bitstream property, not logic: a new commit changes neither the
netlist nor the timing. For a clean identifier commit first, then build.

`program.sh --flash` lets Vivado load its own SPI-programming design, writes and
verifies the flash, then reboots the FPGA from it (up to 4–5 minutes, mostly the erase).
**Write this project's image to the flash before connecting anything to the pins**: the
flash image is what drives the pins at power-up.

Test host: `uv run python host/selftest.py ...`
([docs/uart-link.md](../docs/uart-link.md#self-test)). It finds the Cmod's USB UART by
its FTDI serial number, 210328BF9F3DB (port B of the FT2232HQ; port A, 210328BF9F3DA,
is the JTAG); `--port COMx` overrides.

## Results

Vivado 2026.2, `cmoda7/build.sh`, 2026-12-12, **clock plan D** (`cmoda7_clock`, the
serializers, the sensors' format 2): **4,681 LUTs** (22.5 %), 5,771 registers, 9.5 block
RAM tiles, 16 DSP48E1, 20 bonded IOB, 4 OLOGIC (2 OSERDESE2, 2 UART registers), 4
BUFGCTRL (90.625 MHz, 362.5 MHz, the 12 MHz, CFGMCLK), 1 PLLE2_ADV, no MMCM. Timing met
at 90.625 / 362.5 MHz: **setup +2.791 ns**, hold +0.006 ns; the two clock crossings (the
12 MHz count, the watchdog count) meet their 10 ns bounds. Earlier builds on the 12 MHz
follow.

Vivado 2026.2, `cmoda7/build.sh`, 2026-12-12, with the board sensors (`cmoda7_sensors`,
`G_SENSORS`) and the trial PLL on X501: **4,650 LUTs** (22 %), 5,725 registers, 9.5
block RAM tiles, 16 DSP48E1, 20 bonded IOB, 2 BUFGCTRL (the 98.3 MHz clock and X501's
50 MHz), 1 MMCME2_ADV, 1 PLLE2_ADV. Timing met: **setup +2.347 ns**, hold +0.015 ns.
(The build of 2026-12-11 without the PLL had +1.456 ns, its worst path in the receiver
and resampler, 84 % of its delay routing: placement varies between builds.) The
oscillator counter's crossing into the system clock meets its 10 ns bound. The figures
below are the build before the sensors.

Vivado 2026.2, `cmoda7/build.sh`, 2026-12-06, with the Cmod A7's IIR EQ
(`eq_block`: 32 biquads, crossfades):

| Resource | Used | Available | |
|---|---|---|---|
| Slice LUTs | 4,462 | 20,800 | 21 % (122 as LUT RAM); the EQ 756 |
| Slice registers | 5,167 | 41,600 | 12 %; the EQ 978 |
| Block RAM tiles (36 Kb) | 9.5 | 50 | 19 %; the EQ 4.5 |
| DSP48E1 | 16 | 90 | 18 %; the EQ 12 |
| Bonded IOB | 15 | 106 | |
| MMCME2_ADV, BUFGCTRL | 1, 1 | 5, 32 | |

Timing at 98.3077 MHz: **setup slack +2.287 ns**, hold +0.021 ns, all constraints met;
the build takes about 4 minutes. (The same day's first build, before this EQ, carried
the retired MAX1000's smaller EQ, in git history up to commit 59794ce: 4,753 LUTs, 647
of them LUT RAM for that EQ's memories, 4,525 registers, 5 block RAM tiles, 8 DSP48E1,
setup +2.157 ns.) The reset register is replicated (`max_fanout` 128 in the top): with
one register driving several thousand flip-flops the worst path was its 8 ns of routing
and the setup slack only +0.87 ns.

Note from the build: the EQ has both memories in block RAM, and no attribute in the RTL
is needed for Vivado ([docs/cmoda7-board.md](../docs/cmoda7-board.md), RTL attributes).

### On the board

2026-12-11, first power-up, nothing connected to the board but USB: Vivado's hardware
manager sees the xc7a35t (IDCODE 0362D093) on the Digilent JTAG target
`210328BF9F3DA`; the USB UART is COM5 on this PC. The 2026-12-11 build (the same
figures as above) loaded into SRAM in 22 s with `cmoda7/program.sh`, and
`host/selftest.py --no-audio --rates off,32k,44.1k,48k,88.2k,96k` passed: on
the generator (input 3) the receiver and tracker lock at every rate within 0.12 s, the
tracker period is within 0.01 ppm of the NCO's, no link, parity or coding errors,
glitches concealed, non-audio mutes and unmutes, the EQ reports itself as the A7's
(32 biquads, 1024-word uploads), rejects an incomplete upload and commits, with
crossfade, and returns to flat; source off unlocks and mutes. Inputs 1 and 2 (then JA-1
and JA-7, both open) show no activity and stay muted. Not checked yet at that point: the
audio (needs the coax output wired to the test bed's Juli@), the LEDs and the button,
the flash image.

The flash (IC3) is a **Macronix MX25L3233F** (rev. C board; `program.sh --flash macronix`):
Vivado prints its JEDEC ID, `Mfg ID : c2   Memory Type : 20   Memory Capacity : 16`, on any
flash operation, here a `readback_hw_cfgmem` of the whole 4 MB (2026-12-11). That readback,
Digilent's factory image (a bitstream of about 1.1 MB at offset 0), is kept on the
development PC as `cmoda7/build/factory_flash.mcs` (git-ignored).

Board sensors, 2026-12-11 (X501 wired on the breadboard: output straight to DIP pin 18,
3.3 V from JA-12 through DIP pin 15's row, 100 nF; [docs/cmoda7-wiring.md](../docs/cmoda7-wiring.md#3-the-50-mhz-oscillator-x501)):
`host/selftest.py --sensors` passes: die 42.1 °C, VCCINT 1.000 V, VCCAUX
1.794 V, VCCBRAM 1.000 V, **3.3 V rail 3.279 V** (DIP pin 15), DIP pin 16 0.012 V (open),
**X501 50.000128 MHz** (+2.6 ppm against the system clock from the board's 12 MHz).
2026-12-12, with the trial PLL: **the PLL on X501 locks** (plan D's settings, VCO
1450 MHz), 0 lock losses; X501 50.000103 MHz, the rail 3.280 V, 41.1 °C.
Vivado's hardware manager read the same XADC over JTAG (41.5 °C, VCCAUX 1.795 V, VAUX4
0.988 V = 3.280 V at the pin), which confirms the conversions. With this build the
status-only self-test (`--no-audio --rates off,32k,44.1k,48k,88.2k,96k`) passes again.

2026-12-12, **clock plan D on the board** (SRAM; X501 on DIP pin 18): `host/selftest.py
--sensors` passes: the PLL locked, 0 lock losses, 0 watchdog resets; the 12 MHz
counts 11.999971 MHz by the X501 clock, so **X501 = 50.000119 MHz** (+2.4 ppm; it read
50.000128 and 50.000103 MHz in the 12 MHz build); 42.6 °C, the rail 3.281 V. The
status-only self-test (`--no-audio --rates off,32k,44.1k,48k,88.2k,96k`) passes at every
rate: the tracker period at 48 kHz is 1887.7377 clocks, the NCO's to 0.003 ppm (1888
less the source's +150 ppm). Not checked yet: the audio on the coax output (the
serializers' output), LD2 with X501 unplugged.

2026-12-12: this design (with LD1 and LD2 swapped) **written to the flash**:
`program.sh --flash macronix` erased, wrote and verified it in 27 s (Vivado's part
`mx25l3273f-spi-x1_x2_x4`), and the FPGA booted it: `--sensors` passes right after
(X501 50.000080 MHz, PLL locked). The board now starts this design at power-up; the
factory image is in `cmoda7/build/factory_flash.mcs`.

2026-12-12, **the coax board on DIP pins 21 and 22** (SRAM first, then written to the
flash the same day and booted from it: `--sensors` and the tone checks pass again): the
build met timing (+2.889 ns setup), `--sensors` passes (the 3.3 V rail 3.279 V with the
coax board on it). **First audio through the serializers:** the full self-test with
audio on the generator (`host/selftest.py`, output on DIP pin 22 → coax board → Juli@
coax in) passes: tones within 0.001 ppm of the exact value, THD+N −107.7 / −107.9 dB,
glitch concealment, non-audio mute, the EQ upload, crossfade, bypass and edit, the
generator's sine, channel routing, silence, white and pink noise and the sweep (48001
output samples per sweep, as 1888 clocks per output gives). The first run failed the
dual-sine tone (+6.17 ppm, so the sine fit's THD+N −29 dB) once, the first recording
after the test bed came back up; five reruns, two of them right after a fresh lock, gave
0.000 ppm (cause not found). Input 2 (DIP pin 21) is not tested: only the coax output is
plugged in (the pin shows no activity, as expected).

2026-12-12, **one-hour soak** of the flash build (20:52–21:55): 28 rounds, each
`--sensors` and then the full self-test with audio at every rate (`--rates
off,32k,44.1k,48k,88.2k,96k`, about 2 min 13 s), all passed. Over all rounds: 280 tone
checks at 0.000 ppm from the exact value, THD+N −107.5 to −108.1 dB, 1,260 link checks
with no CRC error, FPGA drop or FIFO overflow; X501 50.000103–50.000119 MHz (+2.1 to
+2.4 ppm), die temperature 41.8–43.3 °C, the PLL locked throughout (no lock loss, no
watchdog reset). The +6.17 ppm tone error of the first run that day did not recur, which
points at the Juli@'s first recording after the test bed started rather than at the
FPGA (not confirmed).

2026-12-14: the XIAO ESP32C6 on the control port (DIP pins 4 and 5, through R401/R402
1 kΩ): `esp32/host/check_api.py --host eq.local` passed over the real UART link (a
whole 1,024-word bank committed), and a `host/selftest.py --sensors` run on USB in the
same session passed, the status record counting frames per port (USB 1, XIAO 43)
([docs/control-board.md](../docs/control-board.md#checks-and-tests)). The coax board was
disconnected the same day (until 2026-12-23).

2026-12-23, **the coax output on DIP pin 43** (W6, bank 34), the coax circuit now on the
same breadboard as the Cmod, wired straight to the pin
([docs/cmoda7-wiring.md](../docs/cmoda7-wiring.md#4-the-coax-circuit-on-the-breadboard)).
The build met timing: setup +2.485 ns, hold +0.020 ns, 4,681 LUTs. As a control, with the
old image still loaded (output on pin 22, nothing connected there) the Juli@ got no signal.
With the new one in SRAM, `--sensors` passes (the rail 3.282 V, X501 50.000103 MHz, 41.1 °C)
and the full self-test with audio (`--rates off,32k,44.1k,48k,88.2k,96k`, DIP pin 43 →
T301 → J304 → Juli@ coax in) passes: tones at 0.000 ppm from the exact value, THD+N −107.5
to −108.1 dB, no link errors, glitch concealment, non-audio mute, the EQ upload,
crossfade, bypass and edit, and the generator's waveforms. Then written to the flash (`program.sh --flash macronix`) and booted
from it: `--sensors` (the rail 3.284 V) and the tone, glitch and mute checks at 44.1 and
48 kHz pass again. Not done: the level at
J304 on a scope, a soak on the new pin, input 2 (DIP pin 21, not connected).

2026-12-24, **the build identifier** (sensor format 3), a build with uncommitted changes
on commit 2c70782: setup +2.889 ns, hold +0.024 ns. Loaded into SRAM, not written to the
flash: `--sensors` passes and reports the build `2c70782-dirty`, the same value as
USR_ACCESS over JTAG (0xD2C70782), and `--no-audio` passes at every rate. The same day a
clean build of commit 7f94441 (same slacks) was written to the flash, after the XIAO's
firmware from the same commit: `--sensors`, `esp32/host/check_api.py` and the XIAO's page
all show the build `7f94441`, and the full `host/selftest.py` with audio passes at every
rate.

2026-12-24, **status format 6** (one 100-byte record with the board sensors, the uptime and
32-bit lock counters; no FIFO, no `V`), a build with uncommitted changes on commit 68b7ba3:
setup +2.344 ns, hold +0.009 ns, 4,851 LUTs, 9 block RAM tiles, 16 DSPs. Written to the flash
after the XIAO's firmware from the same sources and booted from it: `--sensors`, the full
`host/selftest.py` with audio at every rate (no record lost) and `esp32/host/check_api.py`
pass. **Two-hour soak** of this format (build `84b04f0`, `host/soak.py`): 7,175 s of audio
checked, error at most -98.6 dBFS, 84,934 records, 179 EQ uploads; it **failed** on two PLL lock
losses within a second, 1 h 51 min in, with both rails normal
([control-board.md](../docs/control-board.md#rail-results)).

2026-12-24, **status format 7** (minimum, average and maximum of the supplies, the lock monitor
on CFGMCLK, the lock on DIP pin 6, the `B` test), a build with uncommitted changes on commit
2d1794f: setup +1.905 ns, hold +0.015 ns, 5,425 LUTs (26.1 %), 7,896 registers, 9 block RAM
tiles, 16 DSPs. Written to the flash after the XIAO's firmware and booted from it: `--sensors`,
the full `host/selftest.py` with audio at every rate, `esp32/host/check_api.py`, and the lock test
from both sides pass. In the lock test the PLL locked again 12 to 14 µs after its reset ended;
100 ms set off the watchdog 6 times, as calculated. CFGMCLK runs at 65.9 MHz, the USB chip's
12 MHz reads 1.7 to 2.2 ppm low against X501. The wire from DIP pin 6 was fitted and tested later the same day ([control-board.md](../docs/control-board.md#the-lock-wire)).

2026-12-24, **status format 8** (the error, unlock, frame, command and EQ commit counters in 32
bits, a 164-byte record), a clean build of commit 4cfdf89: setup +1.923 ns, hold +0.005 ns,
5,519 LUTs (26.5 %), 8,273 registers, 9 block RAM tiles, 16 DSPs. Written to the flash after the
XIAO's firmware from the same commit and booted from it: `esp32/host/check_api.py` and the full
`host/selftest.py` with audio at every rate pass, no record lost, THD+N -101.9 to -110.5 dB over
all its tones.

2026-12-24, **on a USB power supply, no PC on the USB port:** the USB chip's 12 MHz runs
(11.999978 MHz), and `host/selftest.py --wifi` with audio passes at every rate, THD+N -107.5 to
-108.1 dB, no record lost.

2026-12-26, **a record every 21.3 ms** (`G_STATUS_LOG2` 10, before 12: 85 ms) **and the mute** (`M`,
`rtl/common/soft_mute.vhd`), a build with uncommitted changes on commit e3d9e33: setup +1.528 ns,
hold +0.017 ns, 5,606 LUTs (27.0 %), 8,421 registers, 9 block RAM tiles, 17 DSPs (the mute: 80
LUTs, 1 DSP). Written to the flash and booted from it: the full `host/selftest.py` with audio at
every rate (THD+N of the dual sine -107.5 to -108.1 dB, no record lost; the mute's fades straight to
82 LSB of 24 bits, exact zeros between them), `esp32/host/check_api.py --lock-test` and `--sensors`
pass, and the mute stays on through each of six lock losses.

2026-12-26, **the resampler bypass** (`I` 0x13, [docs/uart-link.md](../docs/uart-link.md#resampler-bypass)),
a build with uncommitted changes on commit 838edb7: setup +0.951 ns, hold +0.012 ns, 5,660 LUTs
(27.2 %), 8,469 registers, 9 block RAM tiles, 17 DSPs. Loaded into SRAM, not written to the flash.
`host/selftest.py` with audio passes at every rate, and its new bit-exact checks too: white noise,
pink noise and a sweep with the EQ bypassed, and white noise through an EQ using all 32 biquads of both
channels, 96,000 samples each, equal the models in every bit. Also exact after each of six switches
into the bypass. As a control, one of the EQ's coefficients was made wrong by 2^-22: 22,471 of
24,000 samples differed, by at most 23 LSB of 24 bits.
The clean build of commit d626e6c has the same slacks. It was written to the flash and booted from it,
and the full `host/selftest.py` with audio passed again at every rate, the bit-exact checks included.

2026-12-26, **status format 9: the last 32 lock losses** ([docs/uart-link.md](../docs/uart-link.md#stored-lock-losses)),
a build with uncommitted changes on commit bbecf60: setup +2.573 ns, hold +0.030 ns, 5,964 LUTs
(28.7 %), 8,741 registers, 9 block RAM tiles, 17 DSPs. The slots are LUT RAM (98 LUTs). Loaded into
SRAM, not written to the flash, with the XIAO's firmware of the same day. Lock tests from the PC and the
XIAO, 1.5 µs to 100 ms: each loss is in the first record after it, with its length and watchdog
resets. 75 losses within about 10 ms, with no record between them: the last 32 were complete after
0.73 s, the same on the PC and the XIAO, each 140 µs after the one before. The XIAO, restarted, had the
same 32 again; an FPGA configured again was logged with its counters from before.
`esp32/host/check_api.py --lock-test` and the full `host/selftest.py` with audio at every rate pass, the
bit-exact checks included, THD+N -101.9 to -110.5 dB, no record lost.
2026-12-27: the clean build of commit 03927ef has the same slacks. It was written to the flash and booted
from it, with the XIAO's firmware from the same commit; `esp32/host/check_api.py --lock-test` and
`host/selftest.py` with audio at 44.1 kHz pass again.

2026-12-27, **the FIR ahead of the IIR EQ** (step F9 of [docs/fir-plan.md](../docs/fir-plan.md): two banks of
8,192 taps per channel, the path and tap commands, status format 10, [docs/eq-fir-design.md](../docs/eq-fir-design.md)),
a build with uncommitted changes on commit 5d6c645: setup +1.558 ns (a counter's enable in the EQ's
command layer), hold +0.025 ns, 7,765 LUTs (37.3 %), 10,856 registers, 36 block RAM tiles, 49 DSPs.
Vivado's power estimate is 0.23 W for the FPGA (0.16 W dynamic, low confidence). The clean build of commit
0b11a7b has the same slacks. The same day it was loaded into SRAM, not written to the flash, with the
XIAO's firmware from the same commit (over Wi-Fi). The full `host/selftest.py` with audio passes at every
rate, the bit-exact checks included, THD+N at worst -101.9 dB, no late sample;
`esp32/host/check_api.py --lock-test` passes. **The FIR itself**, with a throw-away script: 8,192 random
taps per channel loaded into each bank over USB (0.69 s), white noise past the resampler through F0, through
F1, and through F0 and all 32 biquads: 48,000 samples each, equal to the model in every bit. Then
written to the flash and booted from it; `--sensors` and `check_api.py --lock-test` pass again.

2026-12-27, **the generator's impulses and measurement sequence** (step F2,
[docs/uart-link.md](../docs/uart-link.md#test-signals)), a build with uncommitted changes on commit 5517d82:
setup +0.445 ns (the enable of the status record's shift register, a net with 1,824 loads and one level
of logic: routing), hold +0.015 ns, 7,989 LUTs (38.4 %), 10,981 registers, 36 block RAM tiles, 49 DSPs.
Loaded into SRAM first. The full `host/selftest.py` with audio passes at every rate,
the bit-exact checks with impulses and a short sequence included. With a throw-away script: the default
measurement sequence (42 s, 15 Hz to 22 kHz), all 2,017,028 samples equal to the model on both channels;
the time limit: a sine goes silent 2^24 samples (349.6 s) after the last command, to within one record.
`esp32/host/check_api.py` passes with the XIAO's firmware unchanged. The clean build of commit 69aca4a has the
same slacks; it was written to the flash and booted from it, and `--sensors`, `host/selftest.py` with audio at
44.1 kHz and `check_api.py` pass again.

2026-12-27, **the measurement tool** (step F3, [`host/measure_bench.py`](../host/measure_bench.py)) finds the
filters loaded into the box, build 69aca4a, within 0.0000 dB and 0.03 µs; results in
[docs/measurement.md](../docs/measurement.md#test-results).

2026-12-27, **the FIR's bench test** (step F10, [`host/fir_bench.py`](../host/fir_bench.py)) with build
69aca4a from the flash: the 16,384 taps of each bank read back through impulses, with small random taps
and with the largest ones; white noise through every kind of path change, equal to the model in every
sample; 11 damaged or impossible uploads and commands refused, the sound unchanged; an EQ through the XIAO in
the middle of a FIR upload over USB. **An hour of random changes** (`--soak 1 --seed 2`): 172,582,811
samples and 1,715 changes equal to the model, no lock loss, the saturation counters as the model's
(9,102,715 samples at the output, 11,801,923 at a node). The hour before it (seed 1: 171,895,097 samples and
1,755 changes equal) ended in a fault of the test itself: after a timeout of the XIAO's Wi-Fi it set itself
up again and cleared the board's counters while the old noise still ran out of the FIR, so the board had
counted 591 saturated samples more. Not measured: the time from the box's input to its output (input 2 is
not wired).

2026-12-28, **muted after every reset, and the XIAO restores the settings** ([docs/control-design.md](../docs/control-design.md#apply-save-restore-and-mute);
status format 11), a build with uncommitted changes on commit ee0745b: setup +1.203 ns, hold +0.019 ns,
7,962 LUTs (38.3 %), 10,982 registers, 36 block RAM tiles, 49 DSPs. After a reset, with a tone of -1 dBFS
at the input, 96,000 recorded samples are exactly 0 until the first `M`. The settings are back 0.09 s after the
first record without an EQ, 0.66 s with one whose warm-up takes 0.42 s. Written to the flash; with
the XIAO restarted while the FPGA was being written, the EQ saved before played after the boot.
`host/selftest.py` with audio at every rate, `--fir`, `--lock-test` and `esp32/host/check_api.py
--lock-test --flash` pass. Not tested: a real power-up, a damaged settings file.

2026-12-29, **the optical pins moved to the breadboard:** `spdif_out1` on DIP pin 39 (V5) and
`spdif_in1` on DIP pin 36 (W5), a build with uncommitted changes on commit 172df19: setup
+1.135 ns, hold +0.029 ns, 7,963 LUTs (38.3 %), 10,982 registers, 36 block RAM tiles, 49 DSPs.
Written to the flash and verified; the board booted it. **The optical loopback works**
([docs/optical-board.md](../docs/optical-board.md#on-the-breadboard)): `host/selftest.py --input 1
--no-audio` passes, 48 kHz, no receiver errors. `--sensors` and `--no-audio` at every rate pass; the
audio with this build was checked the next day, below. (Earlier builds that day had the optical pins on DIP
10 and 20, then 39 and 29; all carry the same build identifier, `172df19-dirty`.)

2027-01-01, **auto idle** ([docs/optical-board.md](../docs/optical-board.md#switched-off-without-an-input)), a build of commit 8d54c81:
setup +1.495 ns, hold +0.014 ns, 8,110 LUTs (39.0 %), 11,110 registers, 36 block RAM tiles, 49 DSPs. Written to the flash
and verified, together with the XIAO's firmware of the same commit. `esp32/host/check_api.py --lock-test` and the full
`host/selftest.py` with audio at every rate pass, the resampler bypass bit for bit. Kept in `cmoda7/build/` as `cmoda7_top_8d54c81.*`.

2026-12-31, **two slots** ([docs/filter-sets.md](../docs/filter-sets.md#3-fpga); status format 12), a build of commit ba4f5f1:
setup +0.357 ns (the enable of the status record's shift register, 94 %
routing, as on 2026-12-27), hold +0.019 ns, 8,086 LUTs (38.9 %), 11,071 registers, 36 block RAM tiles, 49 DSPs. Written to the
flash and verified, together with the XIAO's firmware of the same commit; all tests pass
([results](../docs/filter-sets.md#on-the-board)). Kept in `cmoda7/build/` as `cmoda7_top_ba4f5f1.*`, the build before it as
`cmoda7_top_172df19-dirty.*`.

2026-12-30, **audio with this build, and the optical input from another clock:** the full self-test with
audio passes at every rate on the generator (THD+N about −108 dB). Input 1 from the test bed's VT1708S
passes at 44.1 and 48 kHz and fails at 88.2 and 96 kHz, in the optical receiver. **Five-hour soak** at
48 kHz (15:58 to 21:00, VT1708S → input 1 → coax output → Juli@): no click, dropout, unlock, receiver
error or PLL lock loss ([docs/optical-board.md](../docs/optical-board.md#on-the-breadboard)).
**Overnight soak with the FIR and the EQ on** (23:24 to 08:00, the same path): the same in 8 h 35 min of
audio; its one problem was a status request that the XIAO did not answer within 8 s.
