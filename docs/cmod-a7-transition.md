# Moving to the Digilent Cmod A7-35T: transition plan

Status 2026-12-11: **Phase 0 done, board in hand.** The Cmod build
([cmoda7/README.md](../cmoda7/README.md), clock step 1) compiles with timing met and,
loaded into SRAM with nothing connected, passes the status-only self-test at every rate
(2026-12-11); X501 is wired on DIP `pio18` and measured by the board sensors (50.000128
MHz; the 3.3 V rail 3.279 V). Audio, flash and daughter boards are not tested yet. The MAX1000
design is retired since 2026-12-12 (user decision): kept in the repo as a frozen
reference, no longer built or tested. Digilent's documents and AMD's data sheet were read on
2026-12-06; what still needs the board itself is in [step 7](#phase-1-board-in-hand).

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

1. [Why the move](#1-why-the-move)
2. [The board](#2-the-board)
3. [What carries over unchanged](#3-what-carries-over-unchanged)
4. [What has to change](#4-what-has-to-change)
5. [Pin plan](#5-pin-plan)
6. [Clock](#clock)
7. [Daughter boards on the Cmod A7](#daughter-boards-on-the-cmod-a7)
8. [Work plan](#8-work-plan)
9. [Open questions](#9-open-questions)
10. [Sources](#sources)

## 1. Why the move

- **The MAX1000 is full.** The 2026-12-05 build uses 7,809 of 8,064 logic elements
  (97 %, 255 free), 19 of 42 M9K blocks and 18 of 48 nine-bit multipliers
  ([max1000/README.md](../max1000/README.md#results)). A FIR engine needs its address
  and accumulator logic plus a second coefficient-upload path, so the **FIR filters
  will not fit** next to the receiver, ASRC, IIR EQ and test generator (user's
  conclusion, 2026-12-06). Dropping the test generator would free about 1,100 LEs,
  but it is the main test source.
- **Decision (2026-12-06): the MAX1000 is for exploration only.** It proved the
  receiver, ASRC, IIR EQ, command protocol and HIL rig. No external oscillator and no
  final-box layout will be built for it
  ([max1000-wiring.md](max1000-wiring.md)).
- **Why the Cmod A7-35T:** it was the "if you outgrow it" board of the conversation
  record (Parts 2 and 6): Artix-7 XC7A35T, about 1,800 Kb of block RAM and 90 DSP48
  slices, room for about 16k FIR taps per channel after the resampler (record, Part 6;
  lip sync limits a linear-phase FIR to about 4k taps anyway).

| | MAX1000 (10M08) | Cmod A7-35T (XC7A35T) |
|---|---|---|
| Logic | 8,064 LEs (4-input LUT + FF) | 20,800 6-input LUTs, 41,600 FFs (manual) |
| Block RAM | 378 Kb (42 M9K) | 1,800 Kb = 225 KB (manual; 50 × 36 Kb) |
| Multipliers | 24 × 18×18 (48 nine-bit) | 90 DSP48E1 (25 × 18; **unverified**) |
| Clock tiles | 1 PLL | 5 clock management tiles (manual), each one MMCM and one PLL (**unverified**) |
| Board clock | 12 MHz | 12 MHz (XDC: L17) |
| Tools | Quartus Prime Lite | Vivado (free edition), or openXC7 / openFPGALoader |

The design uses about 7.8k LEs now; on the Artix-7 that is probably 4–6k LUTs (our
estimate: 6-input LUTs absorb more logic each), so about three quarters of the
device stays free for the FIR.

## 2. The board

| Item | Value | Source |
|---|---|---|
| FPGA | XC7A35T-1CPG236C (speed grade −1, commercial) | manual, XDC |
| Size | 0.7 × 2.75 inch, 48-pin DIP, 100 mil pitch; the spacing between the two pin rows is not stated (measure it, [step 7](#phase-1-board-in-hand)) | manual |
| Clock | 12 MHz on L17 (IO_L12P_T1_MRCC_14), `create_clock -period 83.33`. It comes from the FTDI chip's 12 MHz output (net `USB_12MHZ` through 49.9 Ω). A footprint for a 100 MHz oscillator (IC4, ASEM1-100.000MHZ) on the same net is not fitted. | XDC, manual, schematic |
| USB | one micro-USB port (J3) to an **FTDI FT2232HQ**: one channel is Digilent's USB-JTAG, the other a USB-UART, independent of each other. `uart_txd_in` J17 (PC → FPGA), `uart_rxd_out` J18 (FPGA → PC). An LED next to DIP pin 25 blinks on UART traffic. | manual, XDC |
| LEDs | LD1 (A17) and LD2 (C16): FPGA pin → 330 Ω → LED → GND, **on when high**. RGB LED LD0 (red C17, green B16, blue B17): common anode on 3.3 V, 182/182/100 Ω, **on when low**; Digilent advises PWM at no more than 50 % duty, because steady on is uncomfortably bright. | manual, schematic |
| Buttons | BTN0 (A18), BTN1 (B18): to 3.3 V when pressed, 10 kΩ pull-down and 10 kΩ in series, so **high when pressed** | manual, schematic |
| Pmod JA | 2 × 6 right-angle female socket, 100 mil. Signals on pins 1–4 (G17, G19, N18, L18) and 7–10 (H17, H19, J19, K18), all bank 14, each through a **200 Ω series resistor** (R14–R22). Pins 5 and 11 GND, 6 and 12 3.3 V. No other ESD part on the signals. | manual, schematic, XDC |
| DIP header | 48 pins; GPIO `pio1`–`pio14`, `pio17`–`pio23`, `pio26`–`pio48` (44 pins), wired **straight to the FPGA, no series resistors**. Pins 15/16 are the XADC inputs (divider 2.32 kΩ / 1 kΩ, 0–3.3 V). Pin 24 is **VU**, pin 25 GND. **No 3.3 V pin** on the DIP header. | manual, schematic, XDC |
| VU | the board's 5 V input: from USB through a Schottky diode (D1), or from an external 3.32–5.5 V supply on DIP pin 24. With USB attached, VU carries the USB voltage (about 5 V) and can feed external parts. Never connect an external supply to VU while USB is attached (Digilent's warning). | manual, schematic |
| Power | LTC3569 triple buck regulator from VU: VCC1V0 1.2 A (core, block RAM), VCC1V8 0.6 A (VCCAUX, XADC, USB core), **VCC3V3 0.6 A** for the SRAM, the USB chip, the Pmod, LEDs, buttons and all FPGA I/O banks. The Pmod 3.3 V pins can carry up to 1 A, but only within the regulator's 0.6 A. | manual, schematic |
| Pin voltage limits | powered: −0.2 to 3.4 V operating, −0.4 to 3.75 V absolute maximum; **unpowered: 0.55 V absolute maximum** (DS181: VIN ≤ VCCO + 0.55 V) | manual, DS181 |
| Clock-capable DIP pins | P side, usable for a single-ended clock: `pio3` A16, `pio18` N3, `pio36` W5, `pio46` W7 (MRCC); `pio5` C15, `pio38` U4, `pio47` U8 (SRCC). N side, which Vivado refuses as a single-ended clock input (DRC PLIO-9, tested 2026-12-11): `pio19` P3, `pio40` W4, `pio43` W6 (MRCC); `pio8` B15, `pio37` V4, `pio48` V8 (SRCC). **No Pmod JA pin is clock-capable.** | XDC, package file, Vivado |
| SRAM | ISSI IS61WV5128BLL-10BLI, 512 K × 8, 10 ns part (8 ns access in the manual), 19 address lines; CE has a 1 kΩ pull-up | manual, schematic |
| Configuration flash | 4 MB Quad-SPI on bank 14 (`qspi_cs` K19, `qspi_dq[0..3]`, clock on CCLK and also on the user pin E19): **Micron N25Q032A** (rev. B; Vivado part `n25q32-3.3v`) or **Macronix MX25L3233F** (rev. C; Vivado `mx25l3233f`). Digilent fits either one, so read the part number on IC3. A bitstream is 17,536,096 bits (about 2.1 MB). x1/x2/x4 and up to 50 MHz for configuration. | manual, schematic |
| Configuration pins | mode pins M[2:0] = 001 (Master SPI) by resistors; CFGBVS pulled to 3.3 V (4.7 kΩ); DONE LED LD3. With no valid image in the flash the FPGA stays unconfigured until programmed over JTAG. | schematic, manual |
| I/O banks | 14, 16, 34, 35, all HR banks at 3.3 V; every pin LVCMOS33 in the XDC | package file, schematic, XDC |
| Price | $99 list | record, Part 2 |

## 3. What carries over unchanged

- **The portable cores** in `rtl/` (`spdif`, `asrc`, `track`, `system`, `testgen`,
  `common`): plain VHDL-2008 with inferred RAM, ROM and multipliers. Only three
  Quartus-specific attributes are in them, which Vivado ignores
  ([4.3](#43-rtl-attributes)).
- **Except the IIR EQ (2026-12-06, user decision):** the Cmod A7 gets its own, redesigned
  for quality with the A7's fabric (`rtl/eq/`, [eq-iir-design.md](eq-iir-design.md):
  crossfaded changes, 48-bit coefficients, +24 dB headroom, 32 biquads). The MAX1000's
  stays on the MAX1000 (`max1000/rtl/eq/`, [max1000-eq-iir.md](max1000-eq-iir.md)).
  Both have the same command letters and block ports; `eq_board_core`'s `G_EQ_M10`
  picks one, and status byte 62 tells the host which.
- **The Python models and tests** (`model/`) and the **VUnit testbenches** (`sim/`):
  they do not depend on the board.
- **The command protocol, status records and host tools** (`selftest.py`, `juli.py`):
  `selftest.py` already takes `--port`; only its default (the MAX1000's FTDI serial
  `AR1PA6Y0B`) and the LED expectations are board-specific.
- **Both daughter boards and the cables W201/W301**: they plug into any 12-pin Pmod
  socket with the same pinout ([daughter-board-port.md](daughter-board-port.md)), but
  some values must be rechecked ([7](#daughter-boards-on-the-cmod-a7)). Since
  2026-12-12 only the optical board goes on JA; the coax board goes on DIP pins 21
  and 22, unchanged, with W301's host end re-pinned for the breadboard.
- **The HIL rig** (test bed PC, Juli@ on `IEC958 In` while recording) and the XIAO
  control design ([control-design.md](control-design.md),
  [control-board.md](control-board.md)): the XIAO moves from MKR
  J2-3/J2-4 to two DIP pins (4 and 5, since 2026-12-14).

## 4. What has to change

### 4.1 Toolchain

- **Vivado 2026.2**, free tier, installed and licensed on this Windows PC on
  2026-12-06 (path and license in CLAUDE.md; on PATH through `tools/env.sh`). Linux
  notes are in the record, Part 7 (Ubuntu 24.04 supported by both Quartus Lite and
  Vivado).
- **Batch flow, no GUI project:** `cmoda7/build.sh` runs a non-project Tcl script
  (`read_vhdl -vhdl2008`, `synth_design`, `opt`/`place`/`route`, `write_bitstream`)
  and, like `max1000/build.sh`, fails on a misplaced pin, a wrong I/O standard, an
  output register not packed into the IOB, or negative slack.
- **Programming:** `cmoda7/program.sh` through Vivado's hardware server, or
  `openFPGALoader -b cmoda7_35t` (record, Part 2). Flash: `write_cfgmem` plus the
  Quad-SPI programming step in Vivado's hardware manager (Vivado 2017.2 or newer),
  with the memory part read from IC3 (Vivado 2026.2's names:
  `n25q32-3.3v-spi-x1_x2_x4` or `mx25l3273f-spi-x1_x2_x4`, the latter covering the
  MX25L3233F; [2](#2-the-board)). Digilent quotes up to 4–5 minutes for a flash write, mostly
  the erase.
- **RTL check:** `tools/vivado_check.sh <top> <files...>`, the counterpart of
  `tools/quartus_check.sh`: synthesis for `xc7a35tcpg236-1` in a temp directory. Since
  the MAX1000 was retired (2026-12-12) only Vivado's check is required.
- **Simulation of the top level:** NVC can compile AMD's `unisim` library from a
  Vivado installation (`nvc --install vivado`, **unverified** for this NVC version),
  which a top-level testbench with the MMCM needs. The cores' testbenches need nothing
  new.

### 4.2 Top level and board files

A new folder `cmoda7/`, laid out like `max1000/`:

- `rtl/cmoda7_top.vhd`: the clock tile (Step 1: MMCM, 12 MHz → 98.3077 MHz; later
  steps in [Clock](#clock)), reset from the tile's LOCKED, the board core, one output
  register per pin with `IOB = TRUE` (from Step 2 the S/PDIF outputs come from an
  OSERDESE2 instead).
- `cmoda7.xdc`: pins ([5](#5-pin-plan)), `LVCMOS33`, `DRIVE`, `SLEW`, `PULLUP` on the
  inputs from cables, `create_clock` on the clock input in use, false paths on the
  asynchronous I/O, and the configuration properties, which Digilent's master XDC
  does not have: `CONFIG_VOLTAGE 3.3` and `CFGBVS VCCO` (CFGBVS is pulled to 3.3 V on
  the board), `BITSTREAM.CONFIG.SPI_BUSWIDTH 4`, and a `CONFIGRATE` within the
  board's 50 MHz limit (schematic, manual). Optionally
  `BITSTREAM.GENERAL.COMPRESS TRUE` for a faster load.
- `build.sh`, `program.sh`, `README.md` (build results, pins, LEDs).
- **The board core:** `rtl/system/eq_board_core.vhd` (with `selftest_pkg.vhd` and
  `selftest_uart.vhd`), moved there from `max1000/rtl/` (as `max1000_core`) on
  2026-12-06. It holds no MAX 10 primitives, so both tops use the same file and
  `sim/tb/selftest` keeps testing it. Its 8-bit LED port stays; each top maps what its LEDs can show (the
  Cmod has 2 LEDs and an RGB LED: since clock plan D, LD1 = tracker locked and unmuted,
  LD2 = the PLL's lock, RGB = input 1 / 2 / 3, blinking while the receiver is unlocked). LD1/LD2 light when driven high; the RGB
  LED lights when driven low and should be driven by PWM at 50 % duty or less
  ([2](#2-the-board)).

### 4.3 RTL attributes

Checked with Vivado 2026.2 on 2026-12-06 (`tools/vivado_check.sh`, the whole board
core): **no Vivado attributes are needed.**

| File | Quartus attribute | Vivado (as synthesized) |
|---|---|---|
| `rtl/asrc/asrc_dp_core.vhd` | `altera_attribute` "AUTO_SHIFT_REGISTER_RECOGNITION OFF" (it kept short pipeline delays such as `ch_p` out of an M9K) | none: Vivado builds such delays from SRL shift registers in LUTs, never block RAM |
| `rtl/testgen/testgen.vhd` | `romstyle` / `ramstyle` "M9K" | none: the sine and exponent ROMs land in block RAM by themselves; the 256 × 23 constants ROM and the 16 × 26 pink-noise RAM stay in LUTs, which is the better choice on the Artix |
| `rtl/asrc/asrc_coef_rom.vhd` | `max_depth` 512 | none: both read ports' 4096 × 18 ROM lands in block RAM |

- **The MAX1000's IIR EQ's memories** (`cmem` 512 × 32, `nmem` 256 × 47) became LUT
  RAM (152 RAM64M, about 600 LUTs) when that EQ was built for the Cmod: Vivado folds
  both read registers into the DSP slices' A/B input registers, which leaves the
  memories with an unregistered read that only LUT RAM has; a `ram_style "block"`
  attribute is then rejected as infeasible (Synth 8-6849). The Cmod A7's own EQ
  (2026-12-06) does not have this: both its memories (1024 × 48 and 1024 × 92) land in
  block RAM (4.5 tiles), because its operands pass a multiplexer and a register of
  their own after the RAM's output register.
- The four "ROM address register has an initial value" warnings (Synth 8-6040) only
  mean those address registers stay outside the block RAM.
- The MAX1000's `INTERNAL_FLASH_UPDATE_MODE` setting has no Artix-7 counterpart and is
  not needed (block RAM contents come with the bitstream).

**Vivado synthesis of the board core** (`eq_board_core` with every `rtl/` part, out of
context, 2026-12-06, still with the MAX1000's EQ): 4,813 LUTs (23 %), 4,489 flip-flops
(11 %), 5 block RAM tiles (10 %), 8 DSP48E1 (9 %); worst setup slack at 98.3077 MHz
**+3.3 ns** (post-synthesis estimate, no placement). No errors, no critical warnings, no
RTL changes needed. With the Cmod A7's own EQ the placed and routed build uses 4,462
LUTs, 9.5 block RAM tiles and 16 DSP48E1, setup slack +2.29 ns
([cmoda7/README.md](../cmoda7/README.md#results)).

### 4.4 I/O behaviour that differs

- **No Schmitt trigger inputs** on 7-series I/O: DS181 specifies no input hysteresis
  (that no hysteresis exists at all is our reading of AMD's SelectIO guide,
  **unverified**: check UG471). LVCMOS33 input thresholds are VIL ≤ 0.8 V, VIH ≥ 2.0 V
  (DS181 Table 8; MAX 10: 1.7 V, plus ≥ 180 mV hysteresis). The MAX1000's crosstalk
  margin rests on the Schmitt input; with the PLR135's worst-case VOH of 2.1 V and a
  −0.15 V spike the datasheet margin to VIH is gone (our estimate). Redo the crosstalk
  model for the Cmod ([7](#daughter-boards-on-the-cmod-a7)).
- **Unpowered pins:** absolute maximum VIN is VCCO + 0.55 V (DS181 Table 1), so
  0.55 V while the board is off (manual, Table 8.1). DS181 (Table 2) also allows up to
  10 mA through a pin's clamp diode in a powered or unpowered bank. Anything that can
  drive a Cmod pin while the Cmod is off needs a current limit and is better avoided
  (the XIAO: [control-board.md](control-board.md#on-the-cmod-a7)).
- **Slew-rate control exists:** `SLEW = SLOW` on the S/PDIF outputs is available on
  7-series HR banks; it was only the MAX1000's unverified fallback. In the MAX1000
  model a 3 ns edge cut the crosstalk spike to about 0.10–0.16 V.
- **Drive strength:** LVCMOS33 takes 4, 8, 12 or 16 mA. The coax board's output level
  depends on the pin's output resistance: get it from AMD's Artix-7 IBIS model, as the
  MAX1000 value came from the MAX 10 IBIS model. On JA the 200 Ω series resistor
  dominates, so the pin's own resistance matters less there than on the MAX1000.
- **UART:** the USB-UART pins are named from the PC's side in the XDC: `uart_txd_in`
  is the FPGA's receive pin, `uart_rxd_out` its transmit pin. The chip is an FT2232HQ
  (manual), the same as the MAX1000's FT2232H family, which runs our 1 Mbaud link
  there; the FT2232H's 12 Mbaud maximum is from memory (**unverified**).

## 5. Pin plan

Proposed; checked against the manual, the schematic and the XDC, still to be checked
against the board's silkscreen.

| Signal | Board pin | FPGA pin | I/O standard | Note |
|---|---|---|---|---|
| `clk12m` | on-board | L17 | LVCMOS33 | 12 MHz |
| `uart_rxd` | on-board (`uart_txd_in`) | J17 | LVCMOS33 | PC → FPGA |
| `uart_txd` | on-board (`uart_rxd_out`) | J18 | LVCMOS33, IOB | FPGA → PC |
| `spdif_in1` | Pmod JA-1 | G17 | LVCMOS33, PULLUP | input 1, row 1 (optical board by default) |
| `spdif_out1` | Pmod JA-3 | N18 | LVCMOS33, IOB, drive and slew to be set | row 1 |
| `spdif_in2` | DIP `pio21` | N1 | LVCMOS33, PULLUP | input 2, the coax board (on JA-7, H17, until 2026-12-12) |
| `spdif_out2` | DIP `pio22` | N2 | LVCMOS33, IOB, drive and slew to be set | the coax board (on JA-9, J19, until 2026-12-12) |
| (unused) | JA-2, JA-4, JA-7 to JA-10 | G19, L18, H17, H19, J19, K18 | inputs, not driven | the misplug analysis needs them undriven |
| `ctl_txd` | DIP `pio4` (pin 4; on `pio26`, R3, until 2026-12-14) | K3 | LVCMOS33, IOB | to the XIAO's D10; plain I/O |
| `ctl_rxd` | DIP `pio5` (pin 5; on `pio27`, T3, until 2026-12-14) | C15 | LVCMOS33, PULLUP | from the XIAO's D9 |
| `btn` | on-board button 0 | A18 | LVCMOS33 | cycles the input, as on the MAX1000 |
| `led` | 2 LEDs + RGB | A17, C16, C17, B16, B17 | LVCMOS33 | mapping in [4.2](#42-top-level-and-board-files) |
| `clk50m` | DIP `pio18` (wired 2026-12-11; was planned on `pio46`, then `pio3`) | N3 (MRCC P) | LVCMOS33, PULLDOWN | the 50 MHz oscillator X501, clock step 3 ([Clock](#clock)); until then only counted (board sensors). [cmoda7-wiring.md](cmoda7-wiring.md#3-the-50-mhz-oscillator-x501) |
| `vauxp4`/`vauxn4`, `vauxp12`/`vauxn12` | DIP pins 15, 16 (AIN15, AIN16) | G3/G2, H2/J2 | LVCMOS33 (analog) | the XADC's VAUX4 and VAUX12 through the board's dividers; pin 15 carries the 3.3 V rail on the breadboard (2026-12-11), read by the board sensors |

- JA keeps the MAX1000's port layout, so the cables need no change: in on position 1,
  out on 3, GND on 5, 3.3 V on 6, in both rows (JA's pins 5/11 GND and 6/12 3.3 V:
  manual, schematic). JA is a female socket like the MAX1000's J6, so the cables'
  male 1 × 6 crimp ends plug in the same way. The coax board's output is too low
  through JA's 200 Ω resistors, so it goes on DIP pins 21 and 22 instead (user
  decision, 2026-12-12; [Daughter boards](#daughter-boards-on-the-cmod-a7)); JA's
  lower row is unused.
- The XIAO pins: planned on `pio26` and `pio27`, the two pins directly above GND
  (pin 25), avoiding the clock-capable DIP pins and the XADC pair. The user moved them
  to pins 4 and 5 on 2026-12-14, when the XIAO went on the breadboard (powered from VU,
  pin 24); `pio5` is clock-capable (SRCC P), which no longer matters with X501 on
  `pio18` ([control-board.md](control-board.md#on-the-cmod-a7)).

## Clock

**Plan (user decision, 2026-12-06):** bring the board up on its 12 MHz with no
oscillator connected, verify the basics, then move to plan D below. The external
oscillator is a **50 MHz** part the user ordered on 2026-12-06, a deviation from the
24.576 MHz X101 of the conversation record: X501, an **Abracon ACHL-50.000MHZ-EK**
(3.3 V HCMOS, ±30 ppm; [cmoda7-wiring.md](cmoda7-wiring.md#3-the-50-mhz-oscillator-x501)). All numbers
here come from [model/clock_plan.py](../model/clock_plan.py)
(`uv run python -m model.clock_plan`; tests in `model/tests/test_clock_plan.py`). Its
limits are DS181's for speed grade −1; its divider ranges are from memory, but Vivado
2026.2 placed and routed all three steps' settings on 2026-12-06 (step 1 in the Cmod
build, steps 2 and 3 in a test design), so the fractional values used here are legal.

Vivado's jitter estimate for each setting (discrete jitter in the timing report,
peak-to-peak; DS181 leaves MMCM and PLL jitter to the tools):

| Setting | Clock | Jitter |
|---|---|---|
| Step 1: MMCM from 12 MHz, fractional M and CLKOUT0 | 98.31 MHz | 0.511 ns |
| Step 2: MMCM from 12 MHz, fractional M | 362.25 / 90.56 MHz | 0.386 / 0.468 ns |
| **Step 3: PLL from 50 MHz, whole numbers** | **362.5 / 90.625 MHz** | **0.032 / 0.041 ns** |
| (Option A: PLL from 50 MHz, 98.333 MHz) | 98.33 MHz | 0.039 ns |
| (Step 3's frequencies from an MMCM instead: D=2, M=29, VCO 725 MHz) | 362.5 / 90.625 MHz | 0.221 / 0.280 ns |

So step 3 is about 15 times cleaner than the bring-up clocks, and the PLL beats the
MMCM for the same frequencies. The MAX1000's PLL is specified at up to about 0.7 ns.

| Step | Clock input | Clock tile | Core clock | Serializer clock | `OUT_DIV` | Output rate | RTL |
|---|---|---|---|---|---|---|---|
| 1 | 12 MHz (L17) | MMCM D=1, M=53.25, CLKOUT0 6.5 (VCO 639 MHz) | 98.3077 MHz | – | 2048 (16 clocks per UI) | 48.0018 kHz, **+37.6 ppm** | as on the MAX1000 |
| 2 | 12 MHz | MMCM D=1, M=60.375 (VCO 724.5 MHz); CLKOUT0 2, CLKOUT1 8 | 90.5625 MHz | 362.25 MHz | 1888 | 47.9674 kHz, **−679 ppm** | plan D's |
| 3 (D) | 50 MHz oscillator on DIP `pio18` | PLL D=1, M=29 (phase detector 50 MHz, VCO 1450 MHz); CLKOUT0 4, CLKOUT1 16 | 90.625 MHz | 362.5 MHz | 1888 | 48.0005 kHz, **+11.0 ppm** | as in step 2; only the tile and `G_CLK_HZ` change |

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
  least 19 MHz; DS181 and the manual), so steps 1 and 2 use the MMCM's fractional
  settings; they are for bring-up only.
- **Plan D.** One PLL drives a core clock and a serializer clock exactly four times
  faster from the same VCO. One UI is 59 serializer bits; a frame of 128 UI is
  7552 bits = 1888 core clocks × 4. The two clocks are related (4:1, same VCO), so the
  core hands data to the serializer synchronously, with no asynchronous crossing.
  That matters for the tracker: it takes the output tick's time from the core clock
  counter, and here every tick falls on exactly every 1888th core clock. A tick
  brought through a synchronizer from an unrelated clock would wobble by a core clock
  (about 10 ns), and the tracker would pass that straight into the resampler's read
  position. The fabric runs at 90.6 MHz, below today's 98.3 MHz; only the I/O block's
  serializer (OSERDESE2, 4:1 SDR, CLK = serializer clock, CLKDIV = core clock) runs at
  362.5 MHz (DS181 Table 15: 600 Mb/s for SDR on −1). The pin toggles at most once
  every 59 bits. With a 50 MHz phase detector and whole-number dividers this is the
  cleanest clock 50 MHz can give.
- **Accuracy needed.** The transmitter's channel status sends clock-accuracy bits
  28–29 = 00, Level II, ± 1000 ppm (IEC 60958-3, from memory: **unverified**). Every
  step is inside that; with an oscillator within ± 39 ppm step 3 is also inside
  Level I (± 50 ppm), and X501's ± 30 ppm is (−19 to +41 ppm). The rate offset is not audible: the ASRC absorbs it.
- **The RTL for plan D (built 2026-12-12, step 3 directly; user decision: step 2 on
  the 12 MHz skipped):**
  - `eq_rx_asrc` and `eq_board_core` take `G_OUT_DIV` (default `OUT_DIV` = 2048) and
    `G_LANES` (1, or 4 for a serializer). One counter makes the output tick every
    `G_OUT_DIV` clocks and the UI ticks: a UI is `G_LANES * G_OUT_DIV / 128` serial bits
    (16 with one lane and 2048, 59 with four lanes and 1888), and each UI tick says at
    which of the clock's 4 bits the UI starts. `spdif_tx` is unchanged; a lane packer
    after it builds the 4-bit word (`spdif_o4`, bit 0 first) with the old level before
    the UI start and the new one from it. With one lane the output is bit for bit the
    old one (the 98.3 MHz tests run unchanged).
  - The Cmod's top level: `cmoda7_clock` (the PLL on X501, BUFGs for 90.625 and
    362.5 MHz, the reset from its lock, lock counters and a watchdog), one OSERDESE2
    (4:1 SDR, D1 first) per S/PDIF output pin, `G_CLK_HZ` = 90_625_000.
  - The host: the status record's clock gives the divider (`Status.out_div` =
    round(clk_hz / 48000): 2048 or 1888); tones use it.
  - Simulation: `tb_eq_system` and `tb_selftest` have `G_PLAN_D` configurations at
    90.624 MHz (= 1888 × 48 kHz exactly); the system test rebuilds the UIs from the
    4-lane bit stream and checks that every run between edges is 59, 118 or 177 bits.
  - Checked against the RTL: a 96 kHz input is 7.4 clocks per UI at 90.6 MHz
    (8 at 98.3 MHz; the receiver needs at least 6, `C_PAIR_MIN`); the tracker's
    start-up window of 512–4095 clocks per input sample covers 944 (96 kHz) to 2832
    (32 kHz); 1888 clocks per output sample leave room for the datapath and EQ (about
    1,000 clocks with the Cmod A7's EQ, 667 of them the EQ's) and set the FIR budget.
  - Not planned: a 181.25 MHz core (CLKOUT1 = 8, `OUT_DIV` 3776). The output rate is
    the same, but a 32 kHz input would be 5664 clocks per sample, outside the
    tracker's start-up window, and timing closure would be harder.
- **Nothing depends on the 12 MHz (user decision, 2026-12-12).** Whether the board's
  12 MHz (the FT2232HQ's) keeps running when the board is powered on VU without a USB
  host can't be tested here, so there is no 12 MHz fallback clock and no supervisor on
  it, and the planned "clock source as a build setting" is dropped: without X501 the
  design does not run. What is left for a missing oscillator:
  - **LD2 = the PLL's LOCKED**, wired to the pin with no register, so it works with no
    clock at all (with DONE lit: configured, but X501 missing or stopped).
  - **A watchdog on CFGMCLK** (the configuration logic's own oscillator, from
    STARTUPE2, 65 MHz ± 50 %): it resets the PLL whenever it has stayed unlocked for
    2^20 of its cycles (10.7–32 ms), so the design starts by itself when X501 starts
    late or comes back.
  - **The sensor packet** (format 2) reports the PLL's lock losses and the watchdog's
    resets since configuration (not cleared by the design's reset, which each loss
    causes), and counts the 12 MHz against the X501-derived clock: X501 can't be
    counted against a clock made from itself, so the host turns the 12 MHz count into
    X501's frequency with the 12 MHz as the reference. Without the 12 MHz the count is
    0 and nothing else changes.
  - A host sees nothing while X501 is missing: no clock, no UART.
- **Oscillator hookup (wired 2026-12-11):** OUT straight to DIP `pio18` (N3, MRCC P,
  bank 35), a clock-capable P pin on the DIP header's left side, which lines up with the
  user's breadboard (JA has no clock-capable pin). Vivado placed and routed plan D's PLL
  from `pio18`, `pio3` and `pio5`, as from the earlier choice `pio46` (W7, the step 3
  test design, 2026-12-06), and refuses the N pins (2026-12-11). Power from the Cmod's
  3.3 V on JA pin 12, through the breadboard row of DIP pin 15 (the DIP header has no
  3.3 V; the 0.6 A regulator has ample room), so the oscillator is off whenever the Cmod
  is (unpowered pins: 0.55 V, [4.4](#44-io-behaviour-that-differs)). Measured by the
  board sensors: 50.000128 MHz (+2.6 ppm against the 12 MHz). Step 3's PLL setting runs
  on the board already (2026-12-12): a trial PLL on `pio18` (D = 1, M = 29, CLKOUT0 4,
  CLKOUT1 16; outputs unused) locks, reported in the sensor packet. The part, its pins and the hookup (C501,
  R501) are in [cmoda7-wiring.md](cmoda7-wiring.md#3-the-50-mhz-oscillator-x501).
- **Not chosen:** option A, a PLL from 50 MHz at D=2, M=59, CLKOUT0 15 = 98.333 MHz in
  one clock domain (+298 ppm, no RTL change). And the record's X101 plan (24.576 MHz,
  output registers clocked straight from the oscillator), dropped with the 50 MHz
  order: 50 MHz is not a multiple of 6.144 MHz, so the output always goes through a
  clock tile. X101's candidate parts are in the git history of this file and of
  [max1000-wiring.md](max1000-wiring.md).

## Daughter boards on the Cmod A7

What has to be rechecked before a daughter board goes onto JA:

1. **Series resistors on JA: 200 Ω on all eight signal pins** (schematic, R14–R22;
   manual section 9). The MAX1000 has none. Consequences:
   - **Coax output level: too low as the coax board is built.** With 200 Ω in series
     the 220/110 Ω divider sees 35 + 200 + 220 = 455 Ω in the arm: about 0.64 Vpp open
     circuit and an 89 Ω source, so about **0.29 Vpp into 75 Ω**, below the 0.4 Vpp
     minimum (our estimate, with a 35 Ω pin). Two ways out; **(b) chosen** (user
     decision, 2026-12-12: DIP pins 21 and 22,
     [cmoda7-wiring.md](cmoda7-wiring.md#4-the-coax-board-on-dip-pins-21-and-22)):
     - **(a) Smaller R301 on the coax board,** so that pin + 200 Ω + R301 ≈ 255 Ω:
       about 20 Ω with a 35 Ω pin (the Artix-7 pin's resistance comes from its IBIS
       model; item 3). The level is then 0.49 Vpp again, and a ± 10 Ω spread in the
       series resistor moves it by only about ± 3.5 %. The board stays on the shared
       port. R301 then becomes host-specific: the same board back on the MAX1000
       (no series resistor) would give about 1.5 Vpp into 75 Ω with a 37 Ω source,
       far above the 0.6 Vpp maximum (our estimate), so mark the board, or fit R301
       so it can be changed.
     - **(b) The coax board's signals on DIP pins,** which have no series resistors;
       the board stays as built. But it leaves the shared port: GND from DIP pin 25 and
       3.3 V from JA (the DIP header has no 3.3 V), so its own cable, and the two boards
       no longer swap.
   - **Misplug currents:** lower (each FPGA pin current flows through 200 Ω).
   - **Crosstalk:** the output edge into the cable becomes slower (200 Ω with the
     cable and the far-end load), which lowers the spike; the input sees 200 Ω more
     source resistance (with about 5–10 pF of pin and cable, 1–2 ns, harmless at
     3 Mb/s; our estimate).
   - **U202 Vin overshoot:** lower.
2. **No Schmitt input** ([4.4](#44-io-behaviour-that-differs)): redo the crosstalk
   margin with the Cmod's thresholds (VIL 0.8 V, VIH 2.0 V, DS181), with
   `SLEW = SLOW` on both outputs as the starting point.
3. **The pin's output resistance** at the chosen `DRIVE`, from the Artix-7 IBIS
   model, for the coax level and the misplug model.
4. **JA mechanics:** whether two 1 × 6 Pololu housings sit side by side in JA,
   pin 1's position on the real board, and where the cables leave it. The manual's
   Pmod drawing shows the generic layout (pins 1–6 in one row, 7–12 in the other,
   VCC at pins 6/12 and pin 1 at the far end); check it on the board.
5. **3.3 V budget:** about 32 mA for both boards ([max1000-wiring.md](max1000-wiring.md#4-33-v-power-budget)),
   from the 0.6 A VCC3V3 regulator that also feeds the SRAM, the FTDI chip and the
   FPGA's I/O (manual). Fine.
6. **Unpowered pins:** both daughter boards are powered from JA's 3.3 V, so they are
   off whenever the Cmod is off and cannot drive its unpowered pins (0.55 V limit,
   [4.4](#44-io-behaviour-that-differs)). The coax input's far side (the Juli@) is
   behind T302, so it cannot either.
7. **Flash image first:** as on the MAX1000, the image in the configuration flash is
   what first drives the pins at power-up. Write this project's image to the flash
   before any daughter board is connected.

The misplug and crosstalk numbers in [max1000-wiring.md](max1000-wiring.md#3-pmod-header-j6-misplugging-and-crosstalk)
came from our own models (DC nodal solve, FDTD), which are not in the repo; they have
to be rebuilt for the Cmod (and kept this time, under `model/`).

## 8. Work plan

### Phase 0: before the board arrives (done 2026-12-06)

1. Done: Vivado 2026.2 installed and licensed; in `tools/env.sh` and CLAUDE.md.
2. Done: `tools/vivado_check.sh`. Vivado synthesizes the whole board core with no
   errors and no RTL change ([4.3](#43-rtl-attributes)).
3. Done: the board core is `rtl/system/eq_board_core.vhd` (was
   `max1000/rtl/max1000_core.vhd`), with `selftest_pkg.vhd` and `selftest_uart.vhd`;
   the MAX1000 build is unchanged (7,809 LEs, timing met) and all tests pass.
   `sim/run.py` adds the RTL that `system` depends on when `EQ_PARTS` selects it.
4. Done: no Vivado attributes are needed ([4.3](#43-rtl-attributes)).
5. Done: `cmoda7/` (top, MMCM, XDC, `build.sh`, `program.sh`); timing met at
   98.3077 MHz with +2.16 ns of setup slack; results in
   [cmoda7/README.md](../cmoda7/README.md). The clock settings of steps 1–3 are
   confirmed and their jitter estimated ([Clock](#clock)). `program.sh` is untested
   until the board is in hand.
6. Done: `selftest.py --board max1000|cmoda7` (default port, bitstream hint). It has no
   LED expectations to adapt. The Cmod's FTDI serial number goes into `BOARDS` once
   the board is in hand.

### Phase 1: board in hand

7. Check the board against the documents (they were read 2026-12-06): the board
   revision and the flash part printed on IC3 (sets Vivado's memory part), the DIP
   row spacing (for the carrier), JA's pin 1 and orientation, and the DIP pin
   numbering against the silkscreen. Adjust the pin plan if anything differs.
8. Done 2026-12-11: programmed over JTAG (SRAM, `cmoda7/program.sh`); `selftest.py
   --board cmoda7 --no-audio` passes with input 3; the FTDI serial number is in
   `selftest.py`. The same day: the flash part (Macronix, rev. C board), X501 wired on
   `pio18`, and the board sensors (`V`, `selftest.py --sensors`: supplies, temperature,
   the 3.3 V rail on DIP pin 15, the oscillator's frequency) pass.
9. Write the flash (`cmoda7/program.sh --flash <part>`); check that the board boots
   this image.
10. Settle the coax output for JA's 200 Ω resistors: **decided 2026-12-12**, the coax
    board on DIP pins 21 and 22, unchanged
    ([cmoda7-wiring.md](cmoda7-wiring.md#4-the-coax-board-on-dip-pins-21-and-22)).
    Still to do: confirm its level with the Artix-7 pin's IBIS resistance, and redo
    the misplug and crosstalk models for JA (optical board) and for pins 21 and 22.
11. Coax board on DIP pins 21 and 22, output into the Juli@: `selftest.py` with audio, then the
    EQ test (`--eq`; the Cmod A7's EQ: 1024-word uploads and crossfades, found from the
    status record). Then the optical board on row 1, loopback, VT1708S input.
12. A carrier for the Cmod (48-pin DIP in sockets on perfboard; the board is
    0.7 × 2.75 inch with 100 mil pitch (manual); the row spacing is measured in step 7)
    and the XIAO: on the breadboard since 2026-12-14, powered from VU, its UART on
    DIP pins 4 and 5, the link working ([control-board.md](control-board.md#on-the-cmod-a7)).

Phase 1 runs on clock step 1 (12 MHz, no oscillator, the current RTL).

### Phase 2: clock plan D

13. The RTL for plan D ([Clock](#clock)): `OUT_DIV` as a generic, the 4-bits-per-clock
    output with a 59-bit UI, the OSERDESE2 in the Cmod's top level; testbenches for the
    Cmod's settings (the MAX1000 is retired: its build need not pass). **Done
    2026-12-12.**
14. Clock step 2 on the 12 MHz: **skipped** (user decision, 2026-12-12): the design
    went straight to step 3.
15. Clock step 3: the 50 MHz oscillator on `pio18` (wired and measured 2026-12-11), the
    PLL; repeat the tests. No 12 MHz build is kept (see [Clock](#clock)).

### Phase 3: FIR

16. A FIR design document (`docs/eq-fir-design.md`) and a bit-exact Python model, as
    for the IIR EQ. Budget (our estimate): with plan D there are 1,888 clocks per
    48 kHz sample at 90.625 MHz; 4,096 taps × 2 channels = 8,192 multiply-accumulates
    per sample, so at least 5 DSP48 slices at one MAC per clock, about 8–10 with
    margin; block RAM about 4,096 × 2 × (25–27 bit coefficient + 24 bit sample)
    ≈ 0.4 Mb of 1.8 Mb. Coefficient banks with a CRC-checked commit, as for the IIR
    ([eq-iir-design.md](eq-iir-design.md)); a 4,096-tap stereo upload over the 1 Mbaud
    UART is about 42 KB of commands, about 0.4 s
    ([control-design.md](control-design.md#3-link-to-the-fpga)).
17. Done early: the MAX1000 was retired on 2026-12-12 (user decision), before the Cmod
    passed Phase 1; its files stay as a frozen reference.

## 9. Open questions

- How the XIAO is powered on the Cmod, given the 0.55 V limit on unpowered pins:
  **settled 2026-12-14**, from the Cmod's VU
  ([control-board.md](control-board.md#on-the-cmod-a7)).
- Vivado or the open toolchain (openXC7 + openFPGALoader) for the batch builds. Vivado
  is the safe choice for timing closure; the open flow suits Linux and CI.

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
  comparison), Part 5 (clock options, oscillator candidates), Part 6 (FIR taps per
  board), Part 7 (Vivado and Quartus on Ubuntu).
- NDK NZ2520SDA and Crystek CCHD-957 datasheets, as listed in the MAX1000 wiring
  document until 2026-12-06 (git history): NDK sheets 2012E_NZ2520SDA_e and
  1703A_NZ2520SDA_e (<https://www.doveonline.com/media/pdfs/c_NZ2520SDA_e.pdf>);
  Crystek CCHD-957 Rev J (2017-09-19).
- [max1000/README.md](../max1000/README.md#results): the MAX1000's resource use.
- [model/clock_plan.py](../model/clock_plan.py): the clock-setting searches and the
  checked settings of clock steps 1–3 (2026-12-06).
