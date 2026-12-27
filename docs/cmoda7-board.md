# Cmod A7-35T: board, pins, clock and resources

Status 2026-12-23: **the design runs on the board** and starts from the flash at
power-up: clock plan D on the 50 MHz oscillator X501 (since 2026-12-12), the full
self-test with audio passed on the coax output (2026-12-12 on DIP pin 22, 2026-12-23 on
DIP pin 43, where it is now), and the XIAO control
module works over its UART (2026-12-14). The optical board and input 2 are not tested
yet. Build, pins as built and board results: [cmoda7/README.md](../cmoda7/README.md);
how the external parts are wired: [cmoda7-wiring.md](cmoda7-wiring.md).

History: the design moved to the Cmod A7 from the Arrow MAX1000 (decided 2026-12-06,
the MAX1000 retired 2026-12-12, user decisions); the retired MAX1000 design is in git
history up to commit 59794ce.

Facts about the board are marked by source ([Sources](#sources)):

- **XDC**: Digilent's master constraints file for the Cmod A7 rev. B
  (`Cmod-A7-Master.xdc`) or AMD's package file for the XC7A35T-CPG236.
- **Manual**: Digilent's Cmod A7 reference manual.
- **Schematic**: Digilent's Cmod A7 schematic, rev. B.1 (2016) and rev. C.0 (2019).
  The two differ only in the flash part, as far as the published sheets show; the
  USB-UART sheet is left blank in both.
- **DS181**: AMD's Artix-7 data sheet (DC and AC switching characteristics), v1.27.1.
- **Unverified**: from the conversation record or from memory.
- **Our estimate**: our own calculation; the assumptions are stated.

## Contents

1. [Overview and resources](#1-overview-and-resources)
2. [The board](#2-the-board)
3. [What runs on it](#3-what-runs-on-it)
4. [Toolchain, RTL and I/O](#4-toolchain-rtl-and-io)
5. [Pin plan](#5-pin-plan)
6. [Clock](#clock)
7. [S/PDIF interfaces on the Cmod A7](#spdif-interfaces-on-the-cmod-a7)
8. [Work plan](#8-work-plan)
9. [Open questions](#9-open-questions)
10. [Sources](#sources)

## 1. Overview and resources

The Cmod A7-35T was the "if you outgrow it" board of the conversation record (Parts 2
and 6): an Artix-7 XC7A35T with room for FIR filters next to the receiver, resampler
(ASRC), IIR EQ and test generator.

| | Cmod A7-35T (XC7A35T) | Used (build of 2026-12-12, clock plan D) |
|---|---|---|
| Logic | 20,800 6-input LUTs, 41,600 FFs (manual) | 4,681 LUTs (22.5 %), 5,771 registers |
| Block RAM | 1,800 Kb = 225 KB (manual; 50 × 36 Kb) | 9.5 tiles (the IIR EQ 4.5) |
| Multipliers | 90 DSP48E1 (25 × 18; **unverified**) | 17 (the IIR EQ 12) |
| Clock tiles | 5 clock management tiles (manual), each one MMCM and one PLL (**unverified**) | 1 PLL ([Clock](#clock)) |
| Board clock | 12 MHz (XDC: L17), from the USB chip | only counted by the board sensors |
| Tools | Vivado (free tier); openXC7 / openFPGALoader possible | Vivado 2026.2 ([4.1](#41-toolchain)) |

Figures from [cmoda7/README.md](../cmoda7/README.md#results) (timing met at 90.625 /
362.5 MHz, setup +2.791 ns). The FIR is specified in
[eq-fir-design.md](eq-fir-design.md#resources): 8,192 taps per channel would bring
the design of 2026-12-26 to 36 of 50 block RAM tiles, 49 of 90 DSP48E1 and about 7,500–8,300
LUTs (36–40 %) (estimate).

## 2. The board

| Item | Value | Source |
|---|---|---|
| FPGA | XC7A35T-1CPG236C (speed grade −1, commercial) | manual, XDC |
| Size | 0.7 × 2.75 inch, 48-pin DIP, 100 mil pitch; the spacing between the two pin rows is not stated (to measure; the board sits in the user's breadboard) | manual |
| Clock | 12 MHz on L17 (IO_L12P_T1_MRCC_14), `create_clock -period 83.33`. It comes from the FTDI chip's 12 MHz output (net `USB_12MHZ` through 49.9 Ω). A footprint for a 100 MHz oscillator (IC4, ASEM1-100.000MHZ) on the same net is not fitted. | XDC, manual, schematic |
| USB | one micro-USB port (J3) to an **FTDI FT2232HQ**: one channel is Digilent's USB-JTAG, the other a USB-UART, independent of each other. `uart_txd_in` J17 (PC → FPGA), `uart_rxd_out` J18 (FPGA → PC). An LED next to DIP pin 25 blinks on UART traffic. On this PC: JTAG target `210328BF9F3DA`, USB UART COM5 (FTDI serial 210328BF9F3DB). | manual, XDC, board (2026-12-11) |
| LEDs | LD1 (A17) and LD2 (C16): FPGA pin → 330 Ω → LED → GND, **on when high**. RGB LED LD0 (red C17, green B16, blue B17): common anode on 3.3 V, 182/182/100 Ω, **on when low**; Digilent advises PWM at no more than 50 % duty, because steady on is uncomfortably bright. DONE is LD3 (yellow, near the FPGA), power LD5 (red, by the USB connector). | manual, schematic, board (2026-12-12) |
| Buttons | BTN0 (A18), BTN1 (B18): to 3.3 V when pressed, 10 kΩ pull-down and 10 kΩ in series, so **high when pressed** | manual, schematic |
| Pmod JA | 2 × 6 right-angle female socket, 100 mil. Signals on pins 1–4 (G17, G19, N18, L18) and 7–10 (H17, H19, J19, K18), all bank 14, each through a **200 Ω series resistor** (R14–R22). Pins 5 and 11 GND, 6 and 12 3.3 V. No other ESD part on the signals. | manual, schematic, XDC |
| DIP header | 48 pins; GPIO `pio1`–`pio14`, `pio17`–`pio23`, `pio26`–`pio48` (44 pins), wired **straight to the FPGA, no series resistors**. Pins 15/16 are the XADC inputs (divider 2.32 kΩ / 1 kΩ, 0–3.3 V). Pin 24 is **VU**, pin 25 GND. **No 3.3 V pin** on the DIP header. | manual, schematic, XDC |
| VU | the board's 5 V input: from USB through a Schottky diode (D1), or from an external 3.32–5.5 V supply on DIP pin 24. With USB attached, VU carries the USB voltage (about 5 V) and can feed external parts (the XIAO since 2026-12-14). Never connect an external supply to VU while USB is attached (Digilent's warning). | manual, schematic |
| Power | LTC3569 triple buck regulator from VU: VCC1V0 1.2 A (core, block RAM), VCC1V8 0.6 A (VCCAUX, XADC, USB core), **VCC3V3 0.6 A** for the SRAM, the USB chip, the Pmod, LEDs, buttons and all FPGA I/O banks. The Pmod 3.3 V pins can carry up to 1 A, but only within the regulator's 0.6 A. | manual, schematic |
| Pin voltage limits | powered: −0.2 to 3.4 V operating, −0.4 to 3.75 V absolute maximum; **unpowered: 0.55 V absolute maximum** (DS181: VIN ≤ VCCO + 0.55 V) | manual, DS181 |
| Clock-capable DIP pins | P side, usable for a single-ended clock: `pio3` A16, `pio18` N3, `pio36` W5, `pio46` W7 (MRCC); `pio5` C15, `pio38` U4, `pio47` U8 (SRCC). N side, which Vivado refuses as a single-ended clock input (DRC PLIO-9, tested 2026-12-11): `pio19` P3, `pio40` W4, `pio43` W6 (MRCC); `pio8` B15, `pio37` V4, `pio48` V8 (SRCC). **No Pmod JA pin is clock-capable.** | XDC, package file, Vivado |
| SRAM | ISSI IS61WV5128BLL-10BLI, 512 K × 8, 10 ns part (8 ns access in the manual), 19 address lines; CE has a 1 kΩ pull-up. Not used ([sram-study.md](sram-study.md)). | manual, schematic |
| Configuration flash | 4 MB Quad-SPI on bank 14 (`qspi_cs` K19, `qspi_dq[0..3]`, clock on CCLK and also on the user pin E19): **Micron N25Q032A** (rev. B; Vivado part `n25q32-3.3v`) or **Macronix MX25L3233F** (rev. C; Vivado `mx25l3233f`). Digilent fits either one. **This board: Macronix MX25L3233F** (JEDEC ID C2 20 16, rev. C, read 2026-12-11; `program.sh --flash macronix`). A bitstream is 17,536,096 bits (about 2.1 MB). x1/x2/x4 and up to 50 MHz for configuration. | manual, schematic, board |
| Configuration pins | mode pins M[2:0] = 001 (Master SPI) by resistors; CFGBVS pulled to 3.3 V (4.7 kΩ); DONE LED LD3. With no valid image in the flash the FPGA stays unconfigured until programmed over JTAG. | schematic, manual |
| I/O banks | 14, 16, 34, 35, all HR banks at 3.3 V; every pin LVCMOS33 in the XDC | package file, schematic, XDC |
| Price | $99 list | record, Part 2 |

## 3. What runs on it

- **The portable cores** in `rtl/` (`spdif`, `asrc`, `track`, `system`, `testgen`,
  `common`): plain VHDL-2008 with inferred RAM, ROM and multipliers, no vendor
  attributes ([4.3](#43-rtl-attributes)). The board core
  `rtl/system/eq_board_core.vhd` (with `selftest_pkg.vhd` and `selftest_uart.vhd`)
  holds no vendor primitives; the Cmod's top level wraps it.
- **The IIR EQ** (`rtl/eq/`, [eq-iir-design.md](eq-iir-design.md)): 32 biquads per
  channel, 48-bit coefficients, +24 dB node headroom, crossfaded changes, 1024-word
  uploads. The status record's byte 75 reports it (kind 1, the Cmod A7's EQ, and its
  size).
- **The Python models and tests** (`model/`) and the **VUnit testbenches** (`sim/`).
- **The command protocol, status records and host tools**
  ([uart-link.md](uart-link.md), `host/`): `host/selftest.py` finds the Cmod's USB UART
  by its FTDI serial number (`--port` overrides); `host/juli.py` records the test bed's
  Juli@ ([test-rig.md](test-rig.md)).
- **The S/PDIF interfaces**: the optical board on JA's upper row through W201, the coax
  circuit on the breadboard, on DIP pins 43 and 21
  ([S/PDIF interfaces](#spdif-interfaces-on-the-cmod-a7)).
- **The XIAO control module** ([control-design.md](control-design.md),
  [control-board.md](control-board.md#on-the-cmod-a7)): its UART on DIP pins 4 and 5
  (since 2026-12-14), powered from VU.

## 4. Toolchain, RTL and I/O

### 4.1 Toolchain

- **Vivado 2026.2**, free tier, installed and licensed on this Windows PC on
  2026-12-06 (path and license in CLAUDE.md; on PATH through `tools/env.sh`). Linux
  notes are in the record, Part 7 (Ubuntu 24.04 is supported by Vivado).
- **Batch flow, no GUI project:** `cmoda7/build.sh` runs a non-project Tcl script
  (`read_vhdl -vhdl2008`, `synth_design`, `opt`/`place`/`route`, `write_bitstream`,
  the flash image) and fails on a misplaced pin, a DRC error, an output register or
  serializer not packed into the IOB, or negative setup or hold slack
  ([cmoda7/README.md](../cmoda7/README.md#build-and-program)).
- **Programming:** `cmoda7/program.sh` through Vivado's hardware server (SRAM), and
  `cmoda7/program.sh --flash macronix` for the Quad-SPI flash (`write_cfgmem` and
  Vivado's hardware manager, with the memory part read from IC3; Vivado 2026.2's names:
  `n25q32-3.3v-spi-x1_x2_x4` or `mx25l3273f-spi-x1_x2_x4`, the latter covering the
  MX25L3233F). Digilent quotes up to 4–5 minutes for a flash write, mostly the erase;
  on this board it took 27 s (2026-12-12). `openFPGALoader -b cmoda7_35t` is an
  alternative (record, Part 2; not tried).
- **RTL check:** `tools/vivado_check.sh [-c <MHz>] <top> <files...>`: synthesis for
  `xc7a35tcpg236-1` in a temp directory, out of context; RTL must pass it.
- **Simulation:** the cores' testbenches need no vendor library; `tb_eq_system` and
  `tb_selftest` cover plan D's settings with `_planD` configurations
  ([Clock](#clock)). There is no top-level testbench: the top's PLL, OSERDESE2 and
  STARTUPE2 would need AMD's `unisim` library, which NVC can compile from a Vivado
  installation (`nvc --install vivado`, **unverified** for this NVC version).

### 4.2 Top level and board files

`cmoda7/` holds everything specific to the board
([cmoda7/README.md](../cmoda7/README.md#files)):

- `rtl/cmoda7_top.vhd`: the clock tile (`cmoda7_clock`), the board core with
  `G_OUT_DIV` 1888 and `G_LANES` 4, one OSERDESE2 per S/PDIF output pin, the UART
  output registers in the IOB, the board sensors (`cmoda7_sensors`) and the LED
  mapping. The core's 8-bit LED port is mapped to the board's LEDs: LD1 = tracker
  locked and output unmuted, LD2 = the PLL's LOCKED (no register), RGB = input 1 / 2 / 3
  (green, blue, red), blinking while the receiver is unlocked, driven at 1/8 duty
  ([2](#2-the-board)).
- `cmoda7.xdc`: pins ([5](#5-pin-plan)), `LVCMOS33`, `DRIVE`, `SLEW`, pull-ups on the
  inputs from cables, the clocks, the clock crossings, false paths on the asynchronous
  I/O, and the configuration properties, which Digilent's master XDC does not have:
  `CONFIG_VOLTAGE 3.3` and `CFGBVS VCCO` (CFGBVS is pulled to 3.3 V on the board),
  `BITSTREAM.CONFIG.SPI_BUSWIDTH 4`, `CONFIGRATE 33` (within the board's 50 MHz limit:
  schematic, manual) and `BITSTREAM.GENERAL.COMPRESS TRUE`.
- `build.sh`/`build.tcl`, `program.sh`/`program.tcl`, `README.md` (build results, pins,
  LEDs, results on the board).

### 4.3 RTL attributes

Checked with Vivado 2026.2 (2026-12-06, `tools/vivado_check.sh` on the whole board
core): **no Vivado attributes are needed**, and the RTL carries none. What Vivado makes
of the memories by itself:

| File | Vivado (as synthesized) |
|---|---|
| `rtl/asrc/asrc_dp_core.vhd` | short pipeline delays such as `ch_p` become SRL shift registers in LUTs, never block RAM |
| `rtl/testgen/testgen.vhd` | the sine and exponent ROMs land in block RAM; the 256 × 23 constants ROM and the 16 × 26 pink-noise RAM stay in LUTs, the better choice on the Artix |
| `rtl/asrc/asrc_coef_rom.vhd` | both read ports' 2560 × 18 ROM lands in block RAM |
| `rtl/eq/eq_iir.vhd` | both memories (1024 × 48 and 1024 × 92) land in block RAM (4.5 tiles) |
| `rtl/eq/eq_fir.vhd` | the 1024 × 384 history takes 11 RAMB36, each of the 32 coefficient memories (1024 × 18) one RAMB18; each multiplier with its accumulator is one DSP48E1 (2026-12-27) |

- **Keep a register of the design's own after a block RAM that feeds a DSP slice.**
  Vivado folds a memory's read register into the DSP slices' A/B input registers when it
  can; the memory is then left with an unregistered read, which only LUT RAM has, and a
  `ram_style "block"` attribute is rejected as infeasible (Synth 8-6849). Seen on
  2026-12-06 with the retired MAX1000's EQ (152 RAM64M, about 600 LUTs); the Cmod's EQ
  avoids it with a multiplexer and a register after the RAM's output register.
- The four "ROM address register has an initial value" warnings (Synth 8-6040) only
  mean those address registers stay outside the block RAM.
- Block RAM contents come with the bitstream; no flash-update setting is needed.

### 4.4 I/O behaviour

- **No Schmitt trigger inputs** on 7-series I/O: DS181 specifies no input hysteresis
  (that no hysteresis exists at all is our reading of AMD's SelectIO guide,
  **unverified**: check UG471). LVCMOS33 input thresholds are VIL ≤ 0.8 V, VIH ≥ 2.0 V
  (DS181 Table 8). The optical receiver (FCR684205R: VOL ≤ 0.4 V, VOH ≥ 2.4 V, supply
  voltage not stated, so **unverified** at 3.3 V) leaves 0.32 V and 0.4 V of datasheet
  margin (our estimate), so crosstalk in W201 matters:
  [cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk).
- **Unpowered pins:** absolute maximum VIN is VCCO + 0.55 V (DS181 Table 1), so
  0.55 V while the board is off (manual, Table 8.1). DS181 (Table 2) also allows up to
  10 mA through a pin's clamp diode in a powered or unpowered bank. Anything that can
  drive a Cmod pin while the Cmod is off needs a current limit and is better avoided
  (the XIAO: [control-board.md](control-board.md#on-the-cmod-a7)).
- **Slew-rate control:** `SLEW = SLOW` is available on 7-series HR banks and set on
  both S/PDIF outputs in `cmoda7.xdc`, as the starting point for the crosstalk check.
- **Drive strength:** LVCMOS33 takes 4, 8, 12 or 16 mA; `cmoda7.xdc` uses 8 mA on the
  S/PDIF and USB UART outputs and 4 mA on `ctl_txd`. The S/PDIF outputs come from
  OSERDESE2 serializers (clock plan D), which sit in the I/O block's logic in front of
  the same output driver, so the `DRIVE` setting alone sets the pin's output
  resistance. AMD's IBIS model for it (`LVCMOS33_S_8_HR`, written by Vivado 2026.2 on
  2026-12-22; our reading) gives about 14 Ω pulling down and 24 Ω pulling up at a few
  mA (typical; 12–23 Ω and 16–31 Ω over its corners), a short-circuit current of about
  29–53 mA, 5.8 pF of pin capacitance, and slow-slew edges of about 3.2 ns rising but
  1.1 ns falling (20–80 % into 50 Ω): [coax-board.md](coax-board.md#coax-output-isolated).
  It matters on the DIP pins, which have no series resistor (the coax output); on JA the
  200 Ω series resistor dominates.
- **UART:** the USB-UART pins are named from the PC's side in the XDC: `uart_txd_in`
  is the FPGA's receive pin, `uart_rxd_out` its transmit pin. The FT2232HQ (manual)
  runs our 1 Mbaud link (on the board since 2026-12-11); the FT2232H's 12 Mbaud maximum
  is from memory (**unverified**).

## 5. Pin plan

As built in [cmoda7.xdc](../cmoda7/cmoda7.xdc); checked against the manual, the
schematic and the XDC. Every pin is LVCMOS33.

| Signal | Board pin | FPGA pin | Settings | Note |
|---|---|---|---|---|
| `clk12m` | on-board | L17 | | 12 MHz from the FT2232HQ; only counted by the board sensors |
| `uart_rxd` | on-board (`uart_txd_in`) | J17 | | PC → FPGA |
| `uart_txd` | on-board (`uart_rxd_out`) | J18 | 8 mA, slow, IOB | FPGA → PC |
| `spdif_in1` | Pmod JA-1 | G17 | pull-up | input 1, the optical board (W201 position 1) |
| `spdif_out1` | Pmod JA-3 | N18 | 8 mA, slow, OSERDESE2 | output 1, the optical board (W201 position 3) |
| `spdif_in2` | DIP `pio21` | N1 | pull-up | input 2, the coax input (not connected yet; on JA-7, H17, until 2026-12-12) |
| `spdif_out2` | DIP `pio43` | W6 (bank 34) | 8 mA, slow, OSERDESE2 | output 2, the coax output (on `pio22`, N2, until 2026-12-23; on JA-9, J19, until 2026-12-12) |
| (unused) | JA-2, JA-4, JA-7 to JA-10 | G19, L18, H17, H19, J19, K18 | not in the design (the bitstream's weak pull-down) | undriven, as the misplug analysis needs ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)) |
| `ctl_txd` | DIP `pio4` (pin 4; on `pio26`, R3, until 2026-12-14) | K3 | 4 mA, slow, IOB | to the XIAO's D10 through R402 |
| `ctl_rxd` | DIP `pio5` (pin 5; on `pio27`, T3, until 2026-12-14) | C15 | pull-up | from the XIAO's D9 through R401 |
| `pll_lock_o` | DIP `pio6` (pin 6; since 2026-12-24) | H1 | 4 mA, slow, no register | the PLL's LOCKED, to the XIAO's D8 through R407 |
| `btn` | on-board button 0 | A18 | | cycles the input 1 → 2 → 3 |
| `led` | 2 LEDs + RGB | A17, C16, C17, B16, B17 | | mapping in [4.2](#42-top-level-and-board-files) |
| `clk50m` | DIP `pio18` (wired 2026-12-11; was planned on `pio46`, then `pio3`) | N3 (MRCC P) | pull-down | the 50 MHz oscillator X501, the design's clock ([Clock](#clock), [cmoda7-wiring.md](cmoda7-wiring.md#3-the-50-mhz-oscillator-x501)) |
| `vauxp4`/`vauxn4`, `vauxp12`/`vauxn12` | DIP pins 15, 16 (AIN15, AIN16) | G3/G2, H2/J2 | analog | the XADC's VAUX4 and VAUX12 through the board's dividers; pin 15 carries the 3.3 V rail on the breadboard (2026-12-11), read by the board sensors |

- **JA's upper row** carries the daughter-board port's layout
  ([daughter-board-port.md](daughter-board-port.md)): in on position 1, out on 3, GND
  on 5, 3.3 V on 6 (JA's pins 5/11 GND and 6/12 3.3 V: manual, schematic). JA is a
  female socket, so W201's male 1 × 6 crimp end plugs straight in. **JA's lower row is
  unused**, except JA-12 as the 3.3 V tap for X501 and the coax input.
- **The coax circuit is on DIP pins** (user decision, 2026-12-12), because JA's 200 Ω
  resistors would make its output too low
  ([S/PDIF interfaces](#spdif-interfaces-on-the-cmod-a7)): the output on pin 43, the
  sixth pin from the top on the right (user, 2026-12-23), the input on pin 21.
- **The XIAO pins:** planned on `pio26` and `pio27`, the two pins directly above GND
  (pin 25), avoiding the clock-capable DIP pins and the XADC pair. The user moved them
  to pins 4 and 5 on 2026-12-14, when the XIAO went on the breadboard (powered from VU,
  pin 24); `pio5` is clock-capable (SRCC P), which doesn't matter with X501 on `pio18`
  ([control-board.md](control-board.md#on-the-cmod-a7)).
- In use as numbered, which confirms the DIP numbering for those pins: 4 and 5 (the
  XIAO's UART), 15 (the 3.3 V reading), 18 (X501) and 43 (audio out,
  2026-12-23); pin 22 was confirmed the same way while it carried the output (2026-12-12).

## Clock

**Clock plan D, built and on the board since 2026-12-12:** a PLL on the 50 MHz
oscillator X501, an **Abracon ACHL-50.000MHZ-EK** (3.3 V HCMOS, ±30 ppm; ordered
2026-12-06, wired 2026-12-11;
[cmoda7-wiring.md](cmoda7-wiring.md#3-the-50-mhz-oscillator-x501)), makes a 90.625 MHz
core clock and a 362.5 MHz serializer clock. All numbers here come from
[model/clock_plan.py](../model/clock_plan.py) (`uv run python -m model.clock_plan`;
tests in `model/tests/test_clock_plan.py`). Its limits are DS181's for speed grade −1;
its divider ranges are from memory, but Vivado 2026.2 placed and routed all three
steps' settings on 2026-12-06 (step 1 in the Cmod build, steps 2 and 3 in a test
design), so the fractional values used here are legal.

The board came up on its 12 MHz first (step 1, 2026-12-06 to 2026-12-12; user decision
of 2026-12-06), step 2 (plan D's RTL on the 12 MHz) was skipped (user decision,
2026-12-12), and step 3 is plan D:

| Step | Clock input | Clock tile | Core clock | Serializer clock | `OUT_DIV` | Output rate | RTL |
|---|---|---|---|---|---|---|---|
| 1 (until 2026-12-12) | 12 MHz (L17) | MMCM D=1, M=53.25, CLKOUT0 6.5 (VCO 639 MHz) | 98.3077 MHz | – | 2048 (16 clocks per UI) | 48.0018 kHz, **+37.6 ppm** | one output bit per clock |
| 2 (skipped) | 12 MHz | MMCM D=1, M=60.375 (VCO 724.5 MHz); CLKOUT0 2, CLKOUT1 8 | 90.5625 MHz | 362.25 MHz | 1888 | 47.9674 kHz, **−679 ppm** | plan D's |
| **3 (D), in use** | 50 MHz oscillator on DIP `pio18` | PLL D=1, M=29 (phase detector 50 MHz, VCO 1450 MHz); CLKOUT0 4, CLKOUT1 16 | 90.625 MHz | 362.5 MHz | 1888 | 48.0005 kHz, **+11.0 ppm** | plan D's |

Vivado's jitter estimate for each setting (discrete jitter in the timing report,
peak-to-peak; DS181 leaves MMCM and PLL jitter to the tools):

| Setting | Clock | Jitter |
|---|---|---|
| Step 1: MMCM from 12 MHz, fractional M and CLKOUT0 | 98.31 MHz | 0.511 ns |
| Step 2: MMCM from 12 MHz, fractional M | 362.25 / 90.56 MHz | 0.386 / 0.468 ns |
| **Step 3: PLL from 50 MHz, whole numbers** | **362.5 / 90.625 MHz** | **0.032 / 0.041 ns** |
| (Option A: PLL from 50 MHz, 98.333 MHz) | 98.33 MHz | 0.039 ns |
| (Step 3's frequencies from an MMCM instead: D=2, M=29, VCO 725 MHz) | 362.5 / 90.625 MHz | 0.221 / 0.280 ns |

So step 3 is about 15 times cleaner than the 12 MHz settings, and the PLL beats the
MMCM for the same frequencies.

- **Why the clock must be a whole multiple of the UI rate.** The transmitter puts its
  edges on clock edges, and the S/PDIF UI (128 per frame) is 6.144 MHz at 48 kHz. On a
  clock that is not a whole multiple, an edge would land up to one clock period (about
  10 ns, 0.06 UI) off. The output rate is the core clock / `OUT_DIV`; nothing else in
  the RTL depends on the exact clock (the receiver's windows, the UART divider and the
  test generator scale with `G_CLK_HZ`).
- **Why 50 MHz cannot give 48 kHz exactly.** 98.304 / 50 = 6144 / 3125 = 2¹¹ · 3 / 5⁵,
  and one tile cannot divide by 5⁵ within its divider ranges. Over every multiple
  k × 6.144 MHz up to the 464 MHz clock-buffer limit, the closest whole-number
  settings are **+11.0 ppm at k = 59 (362.5 MHz)**, −186 ppm at k = 25 and 35, and
  +298 ppm at k = 16 (98.333 MHz) and other k; everything else is further off. A
  fractional MMCM also reaches +11 ppm at 98.305 MHz (VCO only 725 MHz), and two
  whole-number tiles in a row reach −0.7 ppm, at the cost of the second tile's jitter
  and a second tile. On the 12 MHz a PLL cannot be used at all (its input must be at
  least 19 MHz; DS181 and the manual), so steps 1 and 2 used the MMCM's fractional
  settings.
- **Plan D.** One PLL drives a core clock and a serializer clock exactly four times
  faster from the same VCO. One UI is 59 serializer bits; a frame of 128 UI is
  7552 bits = 1888 core clocks × 4. The two clocks are related (4:1, same VCO), so the
  core hands data to the serializer synchronously, with no asynchronous crossing.
  That matters for the tracker: it takes the output tick's time from the core clock
  counter, and here every tick falls on exactly every 1888th core clock. A tick
  brought through a synchronizer from an unrelated clock would wobble by a core clock
  (about 10 ns), and the tracker would pass that straight into the resampler's read
  position. The fabric runs at 90.625 MHz; only the I/O block's serializer (OSERDESE2,
  4:1 SDR, CLK = serializer clock, CLKDIV = core clock) runs at 362.5 MHz (DS181
  Table 15: 600 Mb/s for SDR on −1). The pin toggles at most once every 59 bits. With a
  50 MHz phase detector and whole-number dividers this is the cleanest clock 50 MHz can
  give.
- **Accuracy needed.** The transmitter's channel status sends clock-accuracy bits
  28–29 = 00, Level II, ± 1000 ppm (IEC 60958-3, from memory: **unverified**). With an
  oscillator within ± 39 ppm plan D is also inside Level I (± 50 ppm), and X501's
  ± 30 ppm is (−19 to +41 ppm). The rate offset is not audible: the ASRC absorbs it.
- **The RTL for plan D (built 2026-12-12):**
  - `eq_rx_asrc` and `eq_board_core` take `G_OUT_DIV` (default `OUT_DIV` = 2048) and
    `G_LANES` (1, or 4 for a serializer). One counter makes the output tick every
    `G_OUT_DIV` clocks and the UI ticks: a UI is `G_LANES * G_OUT_DIV / 128` serial bits
    (16 with one lane and 2048, 59 with four lanes and 1888), and each UI tick says at
    which of the clock's 4 bits the UI starts. `spdif_tx` is unchanged; a lane packer
    after it builds the 4-bit word (`spdif_o4`, bit 0 first) with the old level before
    the UI start and the new one from it. With one lane the output is one bit per clock,
    as in step 1 (the testbenches' 98.304 MHz default configurations).
  - The Cmod's top level: `cmoda7_clock` (the PLL on X501, BUFGs for 90.625 and
    362.5 MHz, the reset from its lock, lock counters and a watchdog), one OSERDESE2
    (4:1 SDR, D1 first) per S/PDIF output pin, `G_CLK_HZ` = 90_625_000.
  - The host: the status record's clock gives the divider (`Status.out_div` =
    round(clk_hz / 48000): 2048 or 1888); tones use it.
  - Simulation: `tb_eq_system` and `tb_selftest` have `_planD` configurations at
    90.624 MHz (= 1888 × 48 kHz exactly); the system test rebuilds the UIs from the
    4-lane bit stream and checks that every run between edges is 59, 118 or 177 bits.
  - Checked against the RTL: a 96 kHz input is 7.4 clocks per UI at 90.625 MHz (the
    receiver needs at least 6, `C_PAIR_MIN`); the tracker's start-up window of
    512–4095 clocks per input sample covers 944 (96 kHz) to 2832 (32 kHz); 1888 clocks
    per output sample leave room for the datapath and EQ (about 1,000 clocks with the
    IIR EQ, 667 of them the EQ's) and set the FIR budget
    ([fir-plan.md](fir-plan.md#55-timing-inside-the-1888-clock-sample)).
  - Not planned: a 181.25 MHz core (CLKOUT1 = 8, `OUT_DIV` 3776). The output rate is
    the same, but a 32 kHz input would be 5664 clocks per sample, outside the
    tracker's start-up window, and timing closure would be harder.
- **Nothing depends on the 12 MHz (user decision, 2026-12-12).** Whether the board's
  12 MHz (the FT2232HQ's) keeps running without a USB host was not known then (it does on a
  USB power supply: 11.999978 MHz, tested 2026-12-24; not tested with a supply on VU), so there is no 12 MHz fallback clock and no supervisor on
  it, and no "clock source as a build setting": without X501 the design does not run.
  What is left for a missing oscillator:
  - **LD2 = the PLL's LOCKED**, wired to the pin with no register, so it works with no
    clock at all (with DONE lit: configured, but X501 missing or stopped).
  - **A watchdog on CFGMCLK** (the configuration logic's own oscillator, from
    STARTUPE2, 65 MHz ± 50 %): it resets the PLL whenever it has stayed unlocked for
    2^20 of its cycles (10.7–32 ms), so the design starts by itself when X501 starts
    late or comes back.
  - **The status record** reports the PLL's lock losses (how many, the longest, and the last 32
    one by one) and the watchdog's resets since configuration, and the frequency of the 12 MHz measured
    against X501 (X501 clocks the design, so it can't be measured itself). Without the
    12 MHz the count is 0 and nothing else changes.
  - While X501 is missing the UART is silent. The XIAO still sees why, on the lock wire
    (DIP pin 6).
- **Oscillator hookup (wired 2026-12-11):** OUT straight to DIP `pio18` (N3, MRCC P,
  bank 35), a clock-capable P pin on the DIP header's left side, which lines up with the
  user's breadboard (JA has no clock-capable pin). Vivado placed and routed plan D's PLL
  from `pio18`, `pio3` and `pio5`, as from the earlier choice `pio46` (W7, the step 3
  test design, 2026-12-06), and refuses the N pins (2026-12-11). Power from the Cmod's
  3.3 V on JA pin 12, through the breadboard row of DIP pin 15 (the DIP header has no
  3.3 V), so the oscillator is off whenever the Cmod is (unpowered pins: 0.55 V,
  [4.4](#44-io-behaviour)). Measured by the board sensors: 50.000128 MHz on 2026-12-11,
  50.000080–50.000119 MHz since plan D runs (the USB chip's 12 MHz 1.6 to 2.4 ppm low against it,
  [cmoda7/README.md](../cmoda7/README.md#on-the-board)). The part, its pins and the
  hookup (C501, R501) are in
  [cmoda7-wiring.md](cmoda7-wiring.md#3-the-50-mhz-oscillator-x501).
- **Not chosen:** option A, a PLL from 50 MHz at D=2, M=59, CLKOUT0 15 = 98.333 MHz in
  one clock domain (+298 ppm, no RTL change). And the record's X101 plan (24.576 MHz,
  output registers clocked straight from the oscillator), dropped with the 50 MHz
  order: 50 MHz is not a multiple of 6.144 MHz, so the output always goes through a
  clock tile. X101's candidate parts are in git history (up to commit 59794ce).

### Watching the PLL's lock

Three things watch the lock (since 2026-12-24), and none of them needs X501's clock:

- **The LOCKED pin itself,** with no register, on LD2 and on DIP pin 6 (`pll_lock_o`), from
  where a wire goes to the XIAO's D8 ([control-board.md](control-board.md#the-lock-wire)).
- **The lock monitor** ([`lock_monitor.vhd`](../rtl/common/lock_monitor.vhd)) on CFGMCLK, the
  configuration logic's own oscillator: it counts the losses, times each one (in its own
  cycles, 1 to 3 too long), and holds the watchdog. It stores the last 32 losses, each with its number,
  uptime, exact tick, length and watchdog resets, and the status records carry them one by one, the
  latest first ([uart-link.md](uart-link.md#stored-lock-losses), since 2026-12-26). The slots are
  LUT RAM on purpose: a block RAM's contents can be damaged by a read clock that misbehaves. The time
  before the first lock after configuration does not count. Until 2026-12-24 the losses were counted on the PLL's
  own clock, which stops or runs wild in a loss: a dip too short to stop it could be missed.
- **The core's reset** ([`lock_sync.vhd`](../rtl/common/lock_sync.vhd)): a dip of LOCKED
  clears two flip-flops asynchronously, so one of any length resets the design, also while the
  clock stands still. The monitor takes the lock the same way.

The counts and times get into the status record's clock domain without a mixture of old and
new bits: the counters cross Gray coded ([`gray_cross.vhd`](../rtl/common/gray_cross.vhd)), the
times and the stored losses while the design is held in reset after the relock.

**What still goes unseen from the FPGA's side:** nothing is reported *during* a loss, only
afterwards; and CFGMCLK is only known to ±50 % by its data sheet, so its real frequency
is measured against X501 and is in the record too. **A test** of all this is built in: the
command `B` holds the PLL in reset for a set time
([uart-link.md](uart-link.md#commands)).

## S/PDIF interfaces on the Cmod A7

The optical board and the coax circuit connect differently, because JA's signal pins have **200 Ω
series resistors** (schematic, R14–R22; manual section 9) and the DIP pins have none.

- **Optical board** ([optical-board.md](optical-board.md)): on JA's upper row through
  W201 (JA-1 `spdif_in1`, JA-3 `spdif_out1`, JA-5 GND, JA-6 3.3 V). The 200 Ω adds
  source resistance on the input (with the pin's 5.8 pF about 1.2 ns, harmless at
  3 Mb/s; our estimate), slows the output edge into the cable and removes U202's
  input overshoot (the source, about 224 Ω, is above the cable's 108 Ω). U202's
  input current (≤ 1.6 mA if TTL-type, **unverified**) drops at most about 0.3 V across
  it, which with R201 (220 Ω) puts U202's low level at about 0.70 V against its 0.8 V
  VIL: measure that current before fitting R201
  ([optical-board.md](optical-board.md#r201-on-the-cmod-a7); our estimate). Not tested
  on the Cmod yet.
- **Coax circuit** ([coax-board.md](coax-board.md)): on the same breadboard as the Cmod,
  wired straight to its DIP pins since 2026-12-23 (before that a daughter board on a
  cable): the output on pin 43 (`spdif_out2`), the input, not connected yet, on pin 21
  (`spdif_in2`). With no series resistors the output network works as built (R301 220 Ω,
  R302 110 Ω): about 0.52 Vpp into 75 Ω (0.48–0.55 Vpp over the IBIS corners) from a 75 Ω
  source, with the pin's mean 19 Ω, inside 0.4–0.6 Vpp (our estimate,
  [coax-board.md](coax-board.md#coax-output-isolated)). Through JA's 200 Ω the same
  network would give only about 0.30 Vpp (our estimate: 3.3 V × 110 / (19 + 200 + 220 +
  110) = 0.66 Vpp open circuit, from about 88 Ω, into 75 Ω), below the 0.4 Vpp minimum. The
  input's R308 (47 Ω as designed) is recommended at 150 Ω on the DIP pin, not decided
  ([coax-board.md](coax-board.md#r308-on-the-cmod-a7)); its 3.3 V will come from JA-12
  through the breadboard row of DIP pin 15. GND from DIP pin 25. The output is verified
  with audio on DIP 43 (2026-12-23) and, as a daughter board, on DIP 22 (2026-12-12);
  input 2 is not tested.
- **Misplugging and crosstalk:** on JA every signal pin's current is limited by its
  200 Ω; the DIP pins have no such limit, so check the breadboard rows before power-up
  (keep pin 23's row, next to VU, empty). The inputs have no hysteresis
  ([4.4](#44-io-behaviour)). The analysis for both layouts:
  [cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk).
- **3.3 V budget:** the optical board, the coax input and X501 draw from the 0.6 A VCC3V3 regulator that also
  feeds the SRAM, the FTDI chip and the FPGA's I/O (manual):
  [cmoda7-wiring.md](cmoda7-wiring.md#6-33-v-power-budget).
- **Unpowered pins:** both circuits are powered from the Cmod's 3.3 V, so they are off
  whenever the Cmod is off and cannot drive its unpowered pins (0.55 V limit,
  [4.4](#44-io-behaviour)). The coax input's far side (the Juli@) is behind T302.
- **Flash image first:** the image in the configuration flash is what first drives the
  pins at power-up. This project's image is in the flash since 2026-12-12 (with the coax
  output on DIP 43 since 2026-12-23); after any pin change, write the new image.

## 8. Work plan

### Done

- 2026-12-06: Vivado 2026.2 installed and licensed; `tools/vivado_check.sh`; the board
  core moved to `rtl/system/eq_board_core.vhd`; `cmoda7/` built with timing met on the
  12 MHz (clock step 1); the Cmod's own IIR EQ (`rtl/eq/`); clock settings of steps 1–3
  checked in Vivado.
- 2026-12-11: board in hand: programmed over JTAG (SRAM), the status-only self-test
  passes at every rate; flash part read (Macronix, rev. C board) and the factory image
  backed up (`cmoda7/build/factory_flash.mcs`, git-ignored); X501 wired on `pio18`; the
  board sensors (`V`, `host/selftest.py --sensors`) pass.
- 2026-12-12: clock plan D built and run on the board (step 2 skipped); written to the
  flash, the board boots it; LEDs checked; the coax board on DIP pins 21 and 22, the
  full self-test with audio passes; a one-hour soak passes
  ([cmoda7/README.md](../cmoda7/README.md#on-the-board)).
- 2026-12-14: the XIAO on the breadboard, powered from VU, its UART on DIP pins 4 and 5;
  `esp32/host/check_api.py` passes over the real link
  ([control-board.md](control-board.md#on-the-cmod-a7)).
- 2026-12-23: the coax circuit moved onto the Cmod's breadboard and its output to DIP
  pin 43 (W6); the full self-test with audio passes
  ([cmoda7/README.md](../cmoda7/README.md#on-the-board)).

### Open

- Input 2 (DIP pin 21): build and connect the coax input, J305 included; the optical board
  on JA (loopback, the VT1708S optical input): [test-rig.md](test-rig.md).
- Not checked on the board yet: the RGB's blue, the button, LD2 with X501 unplugged.
- The misplug and crosstalk figures for JA and for the DIP pins are hand
  estimates ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)); the
  models behind them are not in the repo (to rebuild under `model/` if a figure becomes
  decisive). The Artix-7 pin's IBIS values were read on 2026-12-22
  ([coax-board.md](coax-board.md#coax-output-isolated)).
- Two resistor decisions for the S/PDIF interfaces (recommendations, not decided): R201
  on the optical board ([optical-board.md](optical-board.md#r201-on-the-cmod-a7):
  measure U202's input current first) and R308 in the coax input
  ([coax-board.md](coax-board.md#r308-on-the-cmod-a7): 150 Ω recommended).
- JA mechanics: whether W201's 1 × 6 Pololu housing sits in JA's upper row beside the
  wire on JA-12, and pin 1's position on the real board (only the 3.3 V corner, pin 12, is checked).
- A carrier for the Cmod (48-pin DIP in sockets on perfboard; 0.7 × 2.75 inch, 100 mil
  pitch, manual); the DIP row spacing is still to be measured.
- The FIR: [eq-fir-design.md](eq-fir-design.md) (specification) and
  [fir-plan.md](fir-plan.md#10-work-plan) (steps F0–F13), which replaces the
  rough FIR budget this document had before 2026-12-13.

## 9. Open questions

- Vivado or the open toolchain (openXC7 + openFPGALoader) for the batch builds. Vivado
  is the safe choice for timing closure; the open flow suits Linux and CI.
- Whether 7-series LVCMOS33 inputs have any hysteresis (UG471, **unverified**).

## Sources

- Digilent, `Cmod-A7-Master.xdc` (rev. B), in the `digilent-xdc` repository on GitHub
  (<https://github.com/Digilent/digilent-xdc>), read 2026-12-06: every pin name and
  package pin above; the file has no configuration properties.
- AMD, package pinout file `xc7a35tcpg236pkg.txt` (dated 2013-10-25), read 2026-12-06:
  pin functions (MRCC/SRCC, XADC, VREF) and banks.
- Digilent, Cmod A7 reference manual
  (<https://digilent.com/reference/programmable-logic/cmod-a7/reference-manual>),
  printed from the web page on 2026-12-06 (10 pages; the site refuses automated
  reads, so the user downloaded it): power, configuration, SRAM, flash parts, clock,
  USB-UART chip, LEDs and buttons, DIP pin numbering and voltage limits, Pmod JA.
- Digilent, Cmod A7 schematic, rev. B.1 (2016-02-09) and rev. C.0 (2019-04-25), from
  the Cmod A7 Resource Center, read 2026-12-06: JA's 200 Ω resistors and power pins,
  DIP pins 24/25, LED and button circuits, flash and SRAM parts, configuration pins,
  power regulator. Sheet 5 (USB) is blank in both. The FPGA symbol is labelled
  XC7A15T; the 15T and 35T share the board.
- AMD, *Artix 7 FPGAs Data Sheet: DC and AC Switching Characteristics* (DS181) v1.27.1,
  2024-07-03, read 2026-12-06: absolute maximum VIN (VCCO + 0.55 V, Table 1), clamp
  diode current (10 mA, Table 2), LVCMOS33 levels (Table 8), MMCM and PLL frequency
  ranges.
- AMD, 7 Series FPGAs overview (DS180), SelectIO (UG471) and clocking (UG472) user
  guides: not read; the DSP count, the CMT contents, the absence of input hysteresis
  and the MMCM's 1/8 steps are quoted from memory, marked **unverified**.
- [fpga-room-eq-conversation.md](../fpga-room-eq-conversation.md): Part 2 (board
  comparison), Part 5 (clock options), Part 6 (FIR taps per board), Part 7 (Vivado on
  Ubuntu).
- [cmoda7/README.md](../cmoda7/README.md): build results and results on the board.
- [model/clock_plan.py](../model/clock_plan.py): the clock-setting searches and the
  checked settings of clock steps 1–3 (2026-12-06).
