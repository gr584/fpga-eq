# Moving to the Digilent Cmod A7-35T: transition plan

Status 2026-12-06: **plan only.** The board is ordered and not in hand yet; nothing
here is built. The MAX1000 stays the working reference until the Cmod A7 passes the
same hardware tests. Digilent's documents and AMD's data sheet were read on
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
| Clock-capable DIP pins | `pio3` A16, `pio18` N3, `pio19` P3, `pio36` W5, `pio40` W4, `pio43` W6, `pio46` W7 (MRCC); `pio5` C15, `pio8` B15, `pio37` V4, `pio38` U4, `pio47` U8, `pio48` V8 (SRCC). **No Pmod JA pin is clock-capable.** | XDC, package file |
| SRAM | ISSI IS61WV5128BLL-10BLI, 512 K × 8, 10 ns part (8 ns access in the manual), 19 address lines; CE has a 1 kΩ pull-up | manual, schematic |
| Configuration flash | 4 MB Quad-SPI on bank 14 (`qspi_cs` K19, `qspi_dq[0..3]`, clock on CCLK and also on the user pin E19): **Micron N25Q032A** (rev. B; Vivado part `n25q32-3.3v`) or **Macronix MX25L3233F** (rev. C; Vivado `mx25l3233f`). Digilent fits either one, so read the part number on IC3. A bitstream is 17,536,096 bits (about 2.1 MB). x1/x2/x4 and up to 50 MHz for configuration. | manual, schematic |
| Configuration pins | mode pins M[2:0] = 001 (Master SPI) by resistors; CFGBVS pulled to 3.3 V (4.7 kΩ); DONE LED LD3. With no valid image in the flash the FPGA stays unconfigured until programmed over JTAG. | schematic, manual |
| I/O banks | 14, 16, 34, 35, all HR banks at 3.3 V; every pin LVCMOS33 in the XDC | package file, schematic, XDC |
| Price | $99 list | record, Part 2 |

## 3. What carries over unchanged

- **The portable cores** in `rtl/` (`spdif`, `asrc`, `track`, `system`, `eq`, `testgen`,
  `common`): plain VHDL-2008 with inferred RAM, ROM and multipliers. Only three
  Quartus-specific attributes are in them, which Vivado ignores
  ([4.3](#43-rtl-attributes)).
- **The Python models and tests** (`model/`) and the **VUnit testbenches** (`sim/`):
  they do not depend on the board.
- **The command protocol, status records and host tools** (`selftest.py`, `juli.py`):
  `selftest.py` already takes `--port`; only its default (the MAX1000's FTDI serial
  `AR1PA6Y0B`) and the LED expectations are board-specific.
- **Both daughter boards and the cables W201/W301**: they plug into any 12-pin Pmod
  socket with the same pinout ([daughter-board-port.md](daughter-board-port.md)), but
  some values must be rechecked ([7](#daughter-boards-on-the-cmod-a7)).
- **The HIL rig** (test bed PC, Juli@ on `IEC958 In` while recording) and the XIAO
  control design ([control-design.md](control-design.md),
  [control-board.md](control-board.md)): the XIAO moves from MKR
  J2-3/J2-4 to two DIP pins.

## 4. What has to change

### 4.1 Toolchain

- **Vivado**, free edition, on this Windows PC (not installed yet). Record the version
  and path in CLAUDE.md and add it to `tools/env.sh`, as for Quartus. Linux notes are
  in the record, Part 7 (Ubuntu 24.04 supported by both Quartus Lite and Vivado).
- **Batch flow, no GUI project:** `cmoda7/build.sh` runs a non-project Tcl script
  (`read_vhdl -vhdl2008`, `synth_design`, `opt`/`place`/`route`, `write_bitstream`)
  and, like `max1000/build.sh`, fails on a misplaced pin, a wrong I/O standard, an
  output register not packed into the IOB, or negative slack.
- **Programming:** `cmoda7/program.sh` through Vivado's hardware server, or
  `openFPGALoader -b cmoda7_35t` (record, Part 2). Flash: `write_cfgmem` plus the
  Quad-SPI programming step in Vivado's hardware manager (Vivado 2017.2 or newer),
  with the memory part read from IC3 (`n25q32-3.3v` or `mx25l3233f`,
  [2](#2-the-board)). Digilent quotes up to 4–5 minutes for a flash write, mostly
  the erase.
- **RTL check:** `tools/vivado_check.sh <top> <files...>`, the counterpart of
  `tools/quartus_check.sh`: synthesis for `xc7a35tcpg236-1` in a temp directory.
  Vivado's VHDL-2008 support differs from Quartus's; until the MAX1000 build is
  retired, RTL must pass both checks.
- **Simulation of the top level:** NVC can compile AMD's `unisim` library from a
  Vivado installation (`nvc --install vivado`, **unverified** for this NVC version),
  which a top-level testbench with the MMCM needs. The cores' testbenches need nothing
  new.

### 4.2 Top level and board files

A new folder `cmoda7/`, laid out like `max1000/`:

- `rtl/cmoda7_top.vhd`: MMCM (12 MHz → 98.3077 MHz, [Clock](#clock)), reset from the
  MMCM's LOCKED, the board core, one output register per pin with `IOB = TRUE`.
- `cmoda7.xdc`: pins ([5](#5-pin-plan)), `LVCMOS33`, `DRIVE`, `SLEW`, `PULLUP` on the
  inputs from cables, `create_clock` on the 12 MHz pin, false paths on the
  asynchronous I/O, and the configuration properties, which Digilent's master XDC
  does not have: `CONFIG_VOLTAGE 3.3` and `CFGBVS VCCO` (CFGBVS is pulled to 3.3 V on
  the board), `BITSTREAM.CONFIG.SPI_BUSWIDTH 4`, and a `CONFIGRATE` within the
  board's 50 MHz limit (schematic, manual). Optionally
  `BITSTREAM.GENERAL.COMPRESS TRUE` for a faster load.
- `build.sh`, `program.sh`, `README.md` (build results, pins, LEDs).
- **The board core:** `max1000/rtl/max1000_core.vhd` (with `selftest_pkg.vhd` and
  `selftest_uart.vhd`) holds no MAX 10 primitives. Move it to `rtl/system/` under a
  board-neutral name, so both tops use the same file and `sim/tb/selftest` keeps
  testing it. Its 8-bit LED port stays; each top maps what its LEDs can show (the
  Cmod has 2 LEDs and an RGB LED: for example LED 1 = receiver locked, LED 2 = tracker
  locked and unmuted, RGB = input 1 / 2 / 3). LD1/LD2 light when driven high; the RGB
  LED lights when driven low and should be driven by PWM at 50 % duty or less
  ([2](#2-the-board)).

### 4.3 RTL attributes

| File | Quartus attribute | Vivado counterpart |
|---|---|---|
| `rtl/asrc/asrc_dp_core.vhd` | `altera_attribute` "AUTO_SHIFT_REGISTER_RECOGNITION OFF" | `shreg_extract` "no", if the same structure must stay registers (find out why it was needed on the MAX1000 first) |
| `rtl/testgen/testgen.vhd` | `romstyle` / `ramstyle` "M9K" | `rom_style` / `ram_style` "block" |
| `rtl/asrc/asrc_coef_rom.vhd` | `max_depth` 512 | none needed (36 Kb blocks); check that the ROM still lands in block RAM |

Both sets of attributes can sit side by side: each tool ignores the other's. The
MAX1000's `INTERNAL_FLASH_UPDATE_MODE` setting has no Artix-7 counterpart and is not
needed (block RAM contents come with the bitstream).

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
| `spdif_in2` | Pmod JA-7 | H17 | LVCMOS33, PULLUP | input 2, row 2 (coax board by default) |
| `spdif_out2` | Pmod JA-9 | J19 | LVCMOS33, IOB, drive and slew to be set | row 2 |
| (unused) | JA-2, JA-4, JA-8, JA-10 | G19, L18, H19, K18 | inputs, not driven | the misplug analysis needs them undriven |
| `ctl_txd` | DIP `pio26` | R3 | LVCMOS33, IOB | to the XIAO; plain I/O, not clock-capable |
| `ctl_rxd` | DIP `pio27` | T3 | LVCMOS33, PULLUP | from the XIAO |
| `btn` | on-board button 0 | A18 | LVCMOS33 | cycles the input, as on the MAX1000 |
| `led` | 2 LEDs + RGB | A17, C16, C17, B16, B17 | LVCMOS33 | mapping in [4.2](#42-top-level-and-board-files) |
| (reserved) | DIP `pio46` | W7 (MRCC) | LVCMOS33 | an external oscillator, if one is fitted ([Clock](#clock)) |

- JA keeps the MAX1000's port layout, so the cables need no change: in on position 1,
  out on 3, GND on 5, 3.3 V on 6, in both rows (JA's pins 5/11 GND and 6/12 3.3 V:
  manual, schematic). JA is a female socket like the MAX1000's J6, so the cables'
  male 1 × 6 crimp ends plug in the same way. The coax board itself needs a change
  for JA's 200 Ω resistors ([Daughter boards](#daughter-boards-on-the-cmod-a7)).
- The XIAO pins avoid the clock-capable DIP pins and the XADC pair. In the manual's
  DIP pin drawing (top view, JA at the top, USB at the bottom) pins 1–24 run down the
  left side and 25–48 up the right, so `pio26` and `pio27` are the two pins directly
  above GND (pin 25), next to the USB end: the three wires land on three neighbouring
  pins. Check against
  the silkscreen when the board is in hand.

## Clock

- **First step, no new parts:** the MMCM makes the core clock from the 12 MHz:
  12 MHz × 53.25 / 6.5 = **98.3077 MHz** (VCO 639 MHz, fractional M and CLKOUT0
  divide), exactly the MAX1000's 12 × 213 / 26 (+37.6 ppm against 2048 × 48 kHz). So
  every clock-count constant in the RTL stays as it is, and the output runs at
  48.0018 kHz as now. Our calculation over the MMCM ranges for speed grade −1 (DS181:
  VCO 600–1200 MHz, input and phase detector at least 10 MHz, so 12 MHz with D = 1 is
  allowed); the 1/8 steps of the multiply and the CLKOUT0 divide are from memory
  (**unverified**: confirm with Vivado's clocking wizard). With integer settings only,
  the nearest is 0.6 % off. A PLLE2 cannot be used at all: its input must be at least
  19 MHz (DS181, and the manual says the same).
- **Fractional MMCM jitter:** fractional divide adds jitter (**unverified** how much;
  DS181 leaves MMCM output jitter to the clocking wizard). The S/PDIF output is timed
  by this clock, as on the MAX1000 (where the PLL itself is specified at up to about
  0.7 ns peak-to-peak).
- **The final target stays** (user decision 2026-12-01): receive, resample, EQ and
  transmit in the FPGA, timed by a low-jitter fixed oscillator. On the MAX1000 that
  oscillator (X101, 24.576 MHz on MKR D3) was dropped on 2026-12-06; on the Cmod A7
  it is an open choice, decided once the port works:
  - X101 on a clock-capable DIP pin (`pio46`, W7, MRCC, proposed; JA has no clock-
    capable pin). The MMCM makes 24.576 MHz × 40 / 10 = **98.304 MHz** exactly (VCO
    983.04 MHz, integer settings), and the S/PDIF output registers are clocked from
    the X101 pin through a global buffer, 4 X101 cycles per bit cell, so MMCM jitter
    stays out of the output (record, Part 5).
  - Candidate parts (record, Part 5; checked against their datasheets 2026-12-01):
    NDK NSC5083D-24.576M (NZ2520SDA series: 3.3 V ± 10 %, CMOS, 40–60 % duty, ± 50 ppm,
    ≤ 15 mA, 2.5 × 2.0 mm, needs a breakout and a 10 nF bypass) or Crystek
    CCHD-957-25-24.576 (3.3 V ± 0.3 V, HCMOS, 45–55 % duty, ± 25 ppm, ≤ 25 mA,
    14.2 × 9.1 mm). Pins on both: 1 enable (tie high), 2 GND, 3 OUT, 4 Vcc.
  - Supply from the Cmod's 3.3 V (0.6 A regulator shared with the board, ample for
    ≤ 25 mA; taken from JA pin 6/12, since the DIP header has no 3.3 V pin) and a short
    OUT wire to the DIP pin on the carrier. A 24.576 MHz input could also feed a PLLE2
    (≥ 19 MHz).

## Daughter boards on the Cmod A7

What has to be rechecked before a daughter board goes onto JA:

1. **Series resistors on JA: 200 Ω on all eight signal pins** (schematic, R14–R22;
   manual section 9). The MAX1000 has none. Consequences:
   - **Coax output level: too low as the coax board is built.** With 200 Ω in series
     the 220/110 Ω divider sees 35 + 200 + 220 = 455 Ω in the arm: about 0.64 Vpp open
     circuit and an 89 Ω source, so about **0.29 Vpp into 75 Ω**, below the 0.4 Vpp
     minimum (our estimate, with a 35 Ω pin). Two ways out, not decided yet
     ([9](#9-open-questions)):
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

### Phase 0: before the board arrives

1. Install Vivado on the Windows PC; add it to `tools/env.sh` and CLAUDE.md.
2. Write `tools/vivado_check.sh`; run it on each `rtl/` part and fix what Vivado
   rejects, keeping `tools/quartus_check.sh` passing.
3. Move the board core from `max1000/rtl/` to `rtl/system/` under a board-neutral
   name; adjust `max1000/quartus/eq_max1000.qsf` and `sim/tb/selftest/vunit_cfg.py`;
   the MAX1000 build and all tests must still pass.
4. Add the Vivado attributes ([4.3](#43-rtl-attributes)).
5. Create `cmoda7/` (top, MMCM, XDC, `build.sh`, `program.sh`); build until timing is
   met at 98.3077 MHz. Record resources and timing in `cmoda7/README.md`.
6. `selftest.py`: a `--board` option (default serial number and LED expectations per
   board).

### Phase 1: board in hand

7. Check the board against the documents (they were read 2026-12-06): the board
   revision and the flash part printed on IC3 (sets Vivado's memory part), the DIP
   row spacing (for the carrier), JA's pin 1 and orientation, and the DIP pin
   numbering against the silkscreen. Adjust the pin plan if anything differs.
8. Program over JTAG (SRAM); run `selftest.py --no-audio` with input 3.
9. Write the flash; check that the board boots this image.
10. Settle the coax output for JA's 200 Ω resistors (R301, or the coax board on DIP
    pins: [Daughter boards](#daughter-boards-on-the-cmod-a7)) with the Artix-7 pin's
    IBIS resistance, and redo the misplug and crosstalk models for JA.
11. Coax board on JA row 2, output into the Juli@: `selftest.py` with audio, then the
    EQ test (`--eq`). Then the optical board on row 1, loopback, VT1708S input.
12. A carrier for the Cmod (48-pin DIP in sockets on perfboard; the board is
    0.7 × 2.75 inch with 100 mil pitch (manual); the row spacing is measured in step 7)
    and the XIAO on `pio26` and `pio27` when its firmware exists, powered as decided
    in [control-board.md](control-board.md#on-the-cmod-a7).

### Phase 2: FIR

13. A FIR design document (`docs/eq-fir-design.md`) and a bit-exact Python model, as
    for the IIR EQ. Budget (our estimate): at 98.3 MHz there are 2,048 clocks per
    48 kHz sample; 4,096 taps × 2 channels = 8,192 multiply-accumulates per sample, so
    at least 4 DSP48 slices at one MAC per clock, about 8 with margin; block RAM about
    4,096 × 2 × (25–27 bit coefficient + 24 bit sample) ≈ 0.4 Mb of 1.8 Mb.
    Coefficient banks with a CRC-checked commit, as for the IIR
    ([eq-iir-design.md](eq-iir-design.md)); a 4,096-tap stereo upload over the 1 Mbaud
    UART is about 42 KB of commands, about 0.4 s
    ([control-design.md](control-design.md#3-link-to-the-fpga)).
14. The MAX1000 build keeps compiling without the FIR (a generic leaves it out) for as
    long as that costs little; it is retired when the Cmod passes Phase 1.

### Phase 3: clock

15. Decide on the external oscillator ([Clock](#clock)); if yes, the RTL change for a
    second clock domain at the output and the X101 hookup on the Cmod's carrier.

## 9. Open questions

- The coax output with JA's 200 Ω series resistors: (a) R301 ≈ 20 Ω on the coax board,
  staying on the shared port, or (b) the coax board's signals on DIP pins
  ([Daughter boards](#daughter-boards-on-the-cmod-a7)). Our suggestion is (a).
- How the XIAO is powered on the Cmod, given the 0.55 V limit on unpowered pins
  ([control-board.md](control-board.md#on-the-cmod-a7)).
- Vivado or the open toolchain (openXC7 + openFPGALoader) for the batch builds. Vivado
  is the safe choice for timing closure; the open flow suits Linux and CI.
- How long to keep the MAX1000 build alive.
- Whether the external oscillator is needed at all: measure the jitter of the
  MMCM-timed output first (Phase 1).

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
