# Moving to the Digilent Cmod A7-35T: transition plan

Status 2026-12-06: **plan only.** The board is ordered and not in hand yet; nothing
here is built. The MAX1000 stays the working reference until the Cmod A7 passes the
same hardware tests.

Facts about the board are marked:

- **XDC**: Digilent's master constraints file for the Cmod A7 rev. B
  (`Cmod-A7-Master.xdc`) or AMD's package file for the XC7A35T-CPG236; both read
  2026-12-06 ([Sources](#sources)).
- **Unverified**: from the conversation record or from memory. Digilent's reference
  manual and schematic could not be read on 2026-12-06 (the site refuses automated
  reads); read them when the board arrives ([step 7](#phase-1-board-in-hand)).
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
| Logic | 8,064 LEs (4-input LUT + FF) | 20,800 6-input LUTs, 41,600 FFs (**unverified**, AMD 7-series overview) |
| Block RAM | 378 Kb (42 M9K) | 1,800 Kb (50 × 36 Kb) |
| Multipliers | 24 × 18×18 (48 nine-bit) | 90 DSP48E1 (25 × 18) |
| Clock tiles | 1 PLL | 5 MMCM + 5 PLL (**unverified**) |
| Board clock | 12 MHz | 12 MHz (XDC: L17) |
| Tools | Quartus Prime Lite | Vivado (free edition), or openXC7 / openFPGALoader |

The design uses about 7.8k LEs now; on the Artix-7 that is probably 4–6k LUTs (our
estimate: 6-input LUTs absorb more logic each), so about three quarters of the
device stays free for the FIR.

## 2. The board

| Item | Value | Source |
|---|---|---|
| FPGA | XC7A35T in the CPG236 package; part number XC7A35T-1CPG236C | package: XDC; speed grade **unverified** |
| Clock | 12 MHz on L17 (IO_L12P_T1_MRCC_14), `create_clock -period 83.33` | XDC |
| USB | one USB port for JTAG and a USB-UART: `uart_txd_in` J17 (PC → FPGA), `uart_rxd_out` J18 (FPGA → PC) | XDC; the FTDI chip and its baud limit **unverified** |
| LEDs | 2 single LEDs (A17, C16) and one RGB LED (red C17, green B16, blue B17); active level **unverified** | XDC |
| Buttons | 2 (A18, B18); active level **unverified** | XDC |
| Pmod JA | 12-pin; signals on pins 1–4 (G17, G19, N18, L18) and 7–10 (H17, H19, J19, K18), all bank 14; series resistors, ESD and connector type **unverified** | XDC |
| DIP header | 48 pins; GPIO `pio1`–`pio14`, `pio17`–`pio23`, `pio26`–`pio48` (44 pins); pins 15/16 the XADC analog pair; pins 24/25 have no XDC entry (power and ground, **unverified**); a 3.3 V output pin and its current limit **unverified** | XDC |
| Clock-capable DIP pins | `pio3` A16, `pio18` N3, `pio19` P3, `pio36` W5, `pio40` W4, `pio43` W6, `pio46` W7 (MRCC); `pio5` C15, `pio8` B15, `pio37` V4, `pio38` U4, `pio47` U8, `pio48` V8 (SRCC). **No Pmod JA pin is clock-capable.** | XDC, package file |
| SRAM | 512 KB, 8 bit wide (19 address lines in the XDC) | XDC; part **unverified** |
| Configuration flash | Quad-SPI on bank 14 (`qspi_cs` K19, `qspi_dq[0..3]`); part and size **unverified** | XDC |
| I/O banks | 14, 16, 34, 35, all HR banks; every pin LVCMOS33 in the XDC | package file, XDC |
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
  Quad-SPI programming step; the flash part decides the settings.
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
  asynchronous I/O, and the configuration properties (`CONFIG_VOLTAGE`, `CFGBVS`,
  `BITSTREAM.CONFIG.SPI_BUSWIDTH`; values from Digilent's documentation: Digilent's
  master XDC has none).
- `build.sh`, `program.sh`, `README.md` (build results, pins, LEDs).
- **The board core:** `max1000/rtl/max1000_core.vhd` (with `selftest_pkg.vhd` and
  `selftest_uart.vhd`) holds no MAX 10 primitives. Move it to `rtl/system/` under a
  board-neutral name, so both tops use the same file and `sim/tb/selftest` keeps
  testing it. Its 8-bit LED port stays; each top maps what its LEDs can show (the
  Cmod has 2 LEDs and an RGB LED: for example LED 1 = receiver locked, LED 2 = tracker
  locked and unmuted, RGB = input 1 / 2 / 3).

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

- **No Schmitt trigger inputs** on 7-series I/O (our reading of AMD's SelectIO guide,
  **unverified**: check UG471). LVCMOS33 input thresholds are VIL ≤ 0.8 V, VIH ≥ 2.0 V
  (MAX 10: 1.7 V, plus ≥ 180 mV hysteresis). The MAX1000's crosstalk margin rests on
  the Schmitt input; with the PLR135's worst-case VOH of 2.1 V and a −0.15 V spike the
  datasheet margin to VIH is gone (our estimate). Redo the crosstalk model for the
  Cmod ([7](#daughter-boards-on-the-cmod-a7)).
- **Slew-rate control exists:** `SLEW = SLOW` on the S/PDIF outputs is available on
  7-series HR banks; it was only the MAX1000's unverified fallback. In the MAX1000
  model a 3 ns edge cut the crosstalk spike to about 0.10–0.16 V.
- **Drive strength:** LVCMOS33 takes 4, 8, 12 or 16 mA. The coax board's output level
  depends on the pin's output resistance: get it from AMD's Artix-7 IBIS model, as the
  MAX1000 value came from the MAX 10 IBIS model.
- **UART:** the USB-UART pins are named from the PC's side in the XDC: `uart_txd_in`
  is the FPGA's receive pin, `uart_rxd_out` its transmit pin. Whether the FTDI chip
  takes 1 Mbaud like the MAX1000's FT2232H is **unverified** (likely, if it is an
  FT2232H).

## 5. Pin plan

Proposed; to be checked against the board's silkscreen and the reference manual.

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

- JA keeps the MAX1000's port layout, so the daughter boards and cables need no
  change: in on position 1, out on 3, GND on 5, 3.3 V on 6, in both rows. That JA's
  pins 5/11 are GND and 6/12 are 3.3 V, as the Pmod specification says, is
  **unverified** for this board.
- The XIAO pins avoid the clock-capable DIP pins and the XADC pair. Their physical
  place on the DIP row, and therefore the cable routing, is unknown until the board is
  in hand.

## Clock

- **First step, no new parts:** the MMCM makes the core clock from the 12 MHz:
  12 MHz × 53.25 / 6.5 = **98.3077 MHz** (VCO 639 MHz, fractional M and CLKOUT0
  divide), exactly the MAX1000's 12 × 213 / 26 (+37.6 ppm against 2048 × 48 kHz). So
  every clock-count constant in the RTL stays as it is, and the output runs at
  48.0018 kHz as now. Our calculation over the 7-series MMCM ranges (VCO 600–1200 MHz
  for speed grade −1, multiply and CLKOUT0 divide in 1/8 steps; from memory,
  **unverified**: confirm with Vivado's clocking wizard). With integer settings only,
  the nearest is 0.6 % off; a single PLLE2 cannot reach its VCO range from 12 MHz
  with these values.
- **Fractional MMCM jitter:** fractional divide adds jitter (**unverified** how much).
  The S/PDIF output is timed by this clock, as on the MAX1000 (where the PLL itself
  is specified at up to about 0.7 ns peak-to-peak).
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
  - Supply from the Cmod's 3.3 V (current limit **unverified**) and a short OUT wire to
    the DIP pin on the carrier.

## Daughter boards on the Cmod A7

What has to be rechecked before a daughter board goes onto JA:

1. **Series resistors on JA.** The Pmod specification recommends 200 Ω series
   resistors and ESD protection on host pins; the MAX1000 has neither. If the Cmod
   has them (**unverified**):
   - **Coax output level:** with 200 Ω in series the 220/110 Ω divider gives only about
     0.3 Vpp into 75 Ω, below the 0.4 Vpp minimum (our estimate). R301 has to drop
     so that pin + series resistor + R301 ≈ 255 Ω (about 20 Ω with a 35 Ω pin), or the
     coax board goes on DIP pins, if those have no series resistors
     ([coax output](coax-board.md#coax-output-isolated)).
   - **Misplug currents:** lower (each FPGA pin current flows through 200 Ω).
   - **Crosstalk:** the output edge into the cable becomes slower (200 Ω with the
     cable and the far-end load), which lowers the spike; the input sees 200 Ω more
     source resistance.
   - **U202 Vin overshoot:** lower.
2. **No Schmitt input** ([4.4](#44-io-behaviour-that-differs)): redo the crosstalk
   margin with the Cmod's thresholds, with `SLEW = SLOW` on both outputs as the
   starting point.
3. **The pin's output resistance** at the chosen `DRIVE`, from the Artix-7 IBIS
   model, for the coax level and the misplug model.
4. **JA mechanics:** whether two 1 × 6 Pololu housings sit side by side in JA,
   pin 1's position, and where the cables leave the board.
5. **3.3 V budget:** about 32 mA for both boards ([max1000-wiring.md](max1000-wiring.md#4-33-v-power-budget));
   the Cmod's 3.3 V current limit is **unverified**.
6. **Flash image first:** as on the MAX1000, the image in the configuration flash is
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

7. Read Digilent's reference manual and schematic; fill in every **unverified** item
   above (series resistors on JA and the DIP pins, power pins, 3.3 V current, flash
   part, LED and button levels, JA's pin 1). Adjust the pin plan.
8. Program over JTAG (SRAM); run `selftest.py --no-audio` with input 3.
9. Write the flash; check that the board boots this image.
10. Recompute the coax output network and redo the misplug and crosstalk models for
    JA; change R301/R302 on the coax board if needed.
11. Coax board on JA row 2, output into the Juli@: `selftest.py` with audio, then the
    EQ test (`--eq`). Then the optical board on row 1, loopback, VT1708S input.
12. A carrier for the Cmod (48-pin DIP in sockets on perfboard; the board is about
    0.7 × 2.75 inch, rows 0.6 inch apart, **unverified**) and the XIAO on `pio26` and
    `pio27` when its firmware exists.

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

- Series resistors and ESD on JA and on the DIP pins (decides the coax network and
  possibly which header the coax board uses).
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
- Digilent, Cmod A7 reference manual and schematic: not read (HTTP 403 for automated
  reads, 2026-12-06). To read in [step 7](#phase-1-board-in-hand).
- AMD, 7 Series FPGAs overview (DS180), SelectIO (UG471) and clocking (UG472)
  resources: device resources, I/O standards and MMCM ranges quoted from memory,
  marked **unverified**.
- [fpga-room-eq-conversation.md](../fpga-room-eq-conversation.md): Part 2 (board
  comparison), Part 5 (clock options, oscillator candidates), Part 6 (FIR taps per
  board), Part 7 (Vivado and Quartus on Ubuntu).
- NDK NZ2520SDA and Crystek CCHD-957 datasheets, as listed in the MAX1000 wiring
  document until 2026-12-06 (git history): NDK sheets 2012E_NZ2520SDA_e and
  1703A_NZ2520SDA_e (<https://www.doveonline.com/media/pdfs/c_NZ2520SDA_e.pdf>);
  Crystek CCHD-957 Rev J (2017-09-19).
- [max1000/README.md](../max1000/README.md#results): the MAX1000's resource use.
