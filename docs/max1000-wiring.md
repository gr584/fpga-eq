# MAX1000 wiring: external parts

How to connect the Arrow MAX1000 board to everything outside it: the two daughter boards
on the Pmod socket J6 (the optical board and the coax board), each on its own short
cable and both connected at once, the perfboard carrier under the board, the planned
XIAO ESP32C6 control module, and the hardware-in-the-loop (HIL) test bed.

**The MAX1000 is for exploration only (user decision, 2026-12-06).** It proved the
receiver, resampler, IIR EQ and test rig, but at 97 % of its logic it has no room for
the FIR correction filters, so it will never be the final box. Nothing more is planned
for it: no external oscillator, no rear-panel or enclosure layout, no final build. The
next board is the Digilent Cmod A7-35T
([cmod-a7-transition.md](cmod-a7-transition.md)). The daughter boards are independent
of the host and have their own documents:

- [daughter-board-port.md](daughter-board-port.md): the 6-position port both boards
  use, the cables W201 and W301, connecting and swapping boards;
- [optical-board.md](optical-board.md): TOSLINK in and out (U201 PLR135, U202 PLT133);
- [coax-board.md](coax-board.md): isolated coax in and out (T301, T302, U301).

This document keeps what is specific to the MAX1000: its pins, the carrier, J6 with
the misplug and crosstalk analysis for the MAX 10's pins, the 3.3 V budget, the
bring-up checklist and the control module's hookup.

Status 2026-12-06. Pin numbers and part data were checked against the Trenz MAX1000
schematics (REV03 2017 and REV04 2023), the Trenz TEI0001 dimension drawing and 3D
renders, the Arrow MAX1000 user guide, the MAX 10 datasheet and clocking guide, the
Quartus 25.1 device data, test fits and an IBIS model, and the part datasheets listed
under [Sources](#sources). Built and measured so far: the coax board's output into the
Juli@ (2026-12-04, checklist step 13); the rest is not built yet.

Marks used below:

- **Unverified**: no primary source found, or the value is our own design or
  calculation. Check it before relying on it.
- **Our estimate**: our own calculation or model; the assumptions are stated.
- **Corrected**: the conversation record or the user guide says something else; the
  source named says this.
- **Planned**: not built.

**One design (2026-12-03).** Pmod J6 carries two identical daughter-board ports, one per
row: S/PDIF in on position 1, S/PDIF out on position 3, GND on 5, 3.3 V on 6 (row 1:
J6-1, -3, -5, -6; row 2: J6-7, -9, -11, -12). Each board has its own 6-way cable, so both
are connected at the same time: the **optical board** (TOSLINK in and out) on row 1 and
the **coax board** (isolated coax in and out, on screw terminals wired to panel RCAs) on
row 2 by default; they can swap rows. Both outputs always carry the same stream; a
command over the USB serial port selects input 1 (row 1), input 2 (row 2) or input 3
(the internal test-signal generator). The MKR headers J1/J2 (male pins pointing down) sit
in sockets on a perfboard **carrier**, which holds no parts. There is one Quartus build
and one pin set (`pins.tcl`). **Planned:** a Seeed XIAO ESP32C6 (U401) serves the EQ
settings as a web page over Wi-Fi and talks to the FPGA over a UART on MKR J2-3 and
J2-4 ([section 6](#6-planned-control-module-xiao-esp32c6); the design is in
[control-design.md](control-design.md)).

Designators: the optical board and its row-1 cable are 2xx (W201, J201, U201, …); the
coax board and its row-2 cable 3xx (W301, J301, T301, U301, …); the control module and
its cable 4xx (U401, R401, R402, W401). None can be mistaken for the MAX1000's own parts,
which keep their schematic names (MKR headers J1 and J2, J3, JTAG header J4, Pmod socket
J6, R24, R25, LED1). The 1xx numbers belonged to parts on the carrier: until 2026-12-01
the coax parts, until 2026-12-06 the planned oscillator X101 and its bypass C101 (both
dropped with the exploration-only decision). Until 2026-12-02 both boards shared one
12-way ribbon. Earlier commits and notes use the old numbers:

| Group | Old | New |
|---|---|---|
| Coax output | R101, C102, R102, T101, J101, J103 (carrier, up to 2026-12-01) | R301, C301, R302, T301, J302, J304 (coax board) |
| Coax input | J104, J102, T102, R103, C104, R104–R107, C105, C106, C107, U103 (carrier, up to 2026-12-01) | J305, J303, T302, R303, C302, R304–R307, C303, C304, C305, U301 (coax board) |
| Oscillator | X101 and its bypass C108, later C101 (carrier, up to 2026-12-06) | dropped; an external oscillator is now a question for the Cmod A7 ([cmod-a7-transition.md](cmod-a7-transition.md#clock)) |
| Cable | A201 + W201 (12-way ribbon, shared by both boards, up to 2026-12-02) | W201 (row 1) and W301 (row 2): two identical 4-wire cables with 1 × 6 ends; A201 removed (kept only as the fallback adapter, see [The cables W201 and W301](daughter-board-port.md#the-cables-w201-and-w301)) |
| Board headers | J201, J301: 2 × 6 shrouded | J201, J301: 1 × 6 Molex KK 254 |
| New parts | – | J301, R308, C306 (coax board); C203 (optical board, suggested) |
| Removed | TP101, TP102, the A201 key and the blocked IDC contact | also the ribbon, and A201 (kept only as the fallback adapter, see [The cables W201 and W301](daughter-board-port.md#the-cables-w201-and-w301)) |

The diagrams are SVG files in [img/max1000-wiring/](img/max1000-wiring/), generated by
[make_svgs.py](img/max1000-wiring/make_svgs.py)
(`uv run python docs/img/max1000-wiring/make_svgs.py`), together with the daughter
boards' drawings. Edit the script, not the SVGs.

## Contents

1. [Overview](#1-overview)
2. [MKR headers J1/J2 and the carrier](#2-mkr-headers-j1j2-and-the-carrier)
3. [Pmod header J6: misplugging and crosstalk](#3-pmod-header-j6-misplugging-and-crosstalk)
4. [3.3 V power budget](#4-33-v-power-budget)
5. [Bring-up and test checklist](#5-bring-up-and-test-checklist)
6. [Planned: control module (XIAO ESP32C6)](#6-planned-control-module-xiao-esp32c6)
7. [Sources](#sources)

## 1. Overview

### Test setup now

![Test setup: test bed PC with Juli@ and VT1708S; the optical board on J6 row 1 (W201) and the coax board on J6 row 2 (W301), both connected; the FPGA's input selector and test-signal generator; carrier with sockets only; Windows PC on USB](img/max1000-wiring/overview-test.svg)

- **Daughter boards, both connected:** the optical board (U201 PLR135 receiver, U202
  PLT133 transmitter; [optical board](optical-board.md)) on W201 in J6 row 1 =
  input 1; the coax board (the coax input U301 behind T302, the coax output network and
  T301; [coax board](coax-board.md)) on W301 in J6 row 2 = input 2. Both boards
  receive the output stream. Connect or swap boards only with USB unplugged, at the KK
  end ([Connecting and swapping boards](daughter-board-port.md#connecting-and-swapping-boards)).
- **Carrier:** the MAX1000 plugs into two sockets on a perfboard carrier by its MKR
  header pins. It holds nothing but the sockets
  ([section 2](#2-mkr-headers-j1j2-and-the-carrier)).
- **Juli@ ports** (ESI product page, read 2026-12-02): coaxial S/PDIF in, coaxial
  S/PDIF out (max. 192 kHz), optical S/PDIF out (max. 96 kHz), **no optical input**.
  The connector form (RCA on its breakout cable, per the earlier notes) is
  **unverified**. The Juli@ (ICE1724 chip) runs playback and recording at **one shared
  rate**.
- **Connections (all at once):** Juli@ coax out → J305 (input 2); J304 → Juli@ coax in
  (records the MAX1000's output, whatever input is selected); one TOSLINK cable into
  U201 (input 1) from either the Juli@ optical out or the VT1708S optical out, or from
  U202 as a loopback; U202 otherwise into a soundbar or AVR, or unused.
- **What this allows:**
  - **Asynchronous ASRC test with recording:** the VT1708S optical out (own crystal;
    44.1, 48, 88.2 and 96 kHz; 192 kHz must mute) → input 1, while the Juli@ records
    J304 at 48 kHz. No TOSLINK-to-coax converter is needed (this closes the 2026-12-02
    open question).
  - **Coax loop:** Juli@ coax out → input 2, J304 → Juli@ coax in, 48 kHz.
  - **Optical from the Juli@:** Juli@ optical out → input 1 (48 kHz while it also
    records).
  - **Optical loopback:** U202 → U201, input 1, no PC audio needed.
  - **Test generator:** input 3; the signals are checked on the Juli@ recording through
    J304 (`selftest.py`; since 2026-12-04 the UART carries only commands and status).
- **Juli@ clock (untested):** the MAX1000 sends 48 kHz from its own crystal (the 12 MHz
  through the PLL, 48.0018 kHz now). On its internal clock the Juli@ records that
  asynchronous stream with no resampler: it probably drops or repeats samples (about
  1–2 per second at 35 ppm; our estimate). On `IEC958 In` (`Multi Track Internal
  Clock`) it follows its coax input, i.e. the MAX1000's output: recordings are
  sample-clean. Its own outputs then run at the MAX1000's rate too, so with input 1
  from the Juli@ optical out or input 2 from the Juli@ coax out the MAX1000's input is
  synchronous to its output (ratio exactly 1). That is not a harmful clock loop: the
  MAX1000's output clock comes from its crystal, never from its input. With input 1
  from the VT1708S, or input 3, the Juli@ only records, so `IEC958 In` costs nothing
  there and the input stays truly asynchronous. The conversation record's "keep the
  Juli@ on its internal clock" dates from the earlier designs, where the FPGA output
  followed its input. Settle it with step 13 of the
  [checklist](#5-bring-up-and-test-checklist).
  **Result 2026-12-04 (input 3 only): use `IEC958 In`.** On its internal clock the
  Juli@ cannot record its S/PDIF input at all: the AK4114 measures the input rate
  against the card's own master clock, so with the internal clock at 48000 it reads
  192 kHz (96000 → 96 kHz; 44100 and 32000 → 192 kHz), and the Linux `ak4114` driver
  stops any capture whose rate differs from that reading (`arecord` fails at once with
  "File descriptor in bad state"). On `IEC958 In` it reads 48 kHz and records cleanly.
  Set `IEC958 In` only for the recording and set 48000 again afterwards.
- The MAX1000's USB goes to the Windows PC for JTAG programming and the UART
  (commands and status records). The two PCs talk over the LAN (ssh); `selftest.py`
  streams the Juli@ recording from the test bed over it.
- **Grounds:** the MAX1000's ground is tied to the Windows PC through USB. The Juli@
  sits in the other PC (the test bed). The optical links carry no ground; on the coax
  board T301 and T302 (2000 Vrms isolation) keep both coax grounds off the board, so our
  signal path does not join the two PCs' grounds. They are still joined through mains
  earth; the LAN between them is transformer-isolated
  ([coax board isolation](coax-board.md#screw-terminals-panel-rcas-and-isolation)).

### Input selection and test signals

- Three inputs: **1 = J6-1** (row 1, the default after configuration and reset),
  **2 = J6-7** (row 2), **3 = the internal test-signal generator**. Only the selected
  one reaches the receiver; the others are ignored (their pins stay inputs).
- Selected by a command over the USB serial port (FT2232H channel B, on the same USB
  cable as JTAG), with `max1000/host/selftest.py`; commands, status format and test
  signals are in
  [max1000/README.md](../max1000/README.md#test-generator-and-uart-link).
- Test signals (planned set; the README is authoritative on what was built): the exact
  dual sine 997/1503 Hz at −1 dBFS (the default), a sine at a commanded frequency and
  level, a repeating exponential sweep 20 Hz–20 kHz, white noise, pink noise and digital
  silence; per-channel routing. All are sent through the internal S/PDIF source at a
  selectable rate, so they pass through the real receiver and ASRC.
- Both outputs (J6-3, J6-9) always carry the system's 48 kHz output, whatever input is
  selected.
- Hardware consequence: there is no second bitstream; the flash image (step 7 of the
  [checklist](#5-bring-up-and-test-checklist)) is the one build.

### Pin table

The Quartus project keeps its on-board pins in its .qsf and the external pin locations
in `pins.tcl`, which the .qsf sources (see [max1000/README.md](../max1000/README.md#pins)).

One build (`max1000_top`, [eq_max1000.qsf](../max1000/quartus/eq_max1000.qsf)):

| Signal | Pin | Dir | I/O standard | Drive | Connects to |
|---|---|---|---|---|---|
| `clk12m` | PIN_H6, on-board | in | 3.3-V LVTTL | – | 12 MHz oscillator |
| `uart_rxd` | PIN_A4, on-board | in | 3.3-V LVTTL | – | FT2232H channel B TxD (BDBUS0) |
| `uart_txd` | PIN_B4, on-board | out | 3.3-V LVTTL | 8 mA, fast output register | FT2232H channel B RxD (BDBUS1) |
| `btn_n` | PIN_E6, on-board | in | 3.3-V LVTTL | – | USER_BTN (function: README) |
| `spdif_in1` | PIN_M3, Pmod J6-1 (PIO_01) | in | 3.3 V Schmitt Trigger, weak pull-up | – | input 1: W201 position 1 → J201-1 → R202 47 Ω → U201 PLR135/T9 Vout (optical board, default), or J301-1 → R308 → U301 (coax board) |
| `spdif_in2` | PIN_N3, Pmod J6-7 (PIO_05) | in | 3.3 V Schmitt Trigger, weak pull-up | – | input 2: W301 position 1 → J301-1 → R308 47 Ω → U301 TLV3501 OUT (coax board, default), or J201-1 → R202 → U201 (optical board) |
| `spdif_out1` | PIN_M2, Pmod J6-3 (PIO_03) | out | 3.3-V LVTTL | 8 mA, fast output register | W201 position 3 → J201-3 → R201 220 Ω → U202 PLT133/T10W Vin (optical board, default), or J301-3 → R301 → C301 → R302 ‖ T301 (coax board) |
| `spdif_out2` | PIN_K2, Pmod J6-9 (PIO_07) | out | 3.3-V LVTTL | 8 mA, fast output register | W301 position 3 → J301-3 → R301 220 Ω → C301 100 nF → R302 110 Ω ‖ T301 → J302 → J304 (coax board, default), or J201-3 → R201 → U202 (optical board) |
| `led[0..7]` | A8, A9, A11, A10, B10, C9, C10, D8 | out | 3.3-V LVTTL | 8 mA | on-board LED1..8, status (README; LED1 = receiver locked, as in the old self-test image) |
| `ctl_txd` | PIN_J13, MKR J2-3 (D8) | out | 3.3-V LVTTL | 4 mA, fast output register | W401 → R402 1 kΩ → U401 XIAO D5 (GPIO23, UART1 RX) (cable and XIAO planned; [section 6](#6-planned-control-module-xiao-esp32c6)); the same bytes as `uart_txd` |
| `ctl_rxd` | PIN_K11, MKR J2-4 (D9) | in | 3.3 V Schmitt Trigger, weak pull-up | – | W401 ← R401 1 kΩ ← U401 XIAO D4 (GPIO22, UART1 TX) (planned) |
| GND | J6-5 (row 1), J6-11 (row 2); J2-11 | – | – | – | one board per row; U401 (planned) |
| 3.3 V | J6-6 (row 1), J6-12 (row 2) | – | – | – | one board per row |

Both outputs always carry the same stream. J2-3 / J2-4 carry the control port (`ctl_txd`, `ctl_rxd`) since
2026-12-04, with nothing wired to them yet: `ctl_txd` idles high, `ctl_rxd` sits on its
pull-up. All other pins are tri-stated inputs
(`RESERVE_ALL_UNUSED_PINS_WEAK_PULLUP "AS INPUT TRI-STATED"`): J6-2, J6-4, J6-8, J6-10
and every other MKR pin. Inputs not selected stay inputs, so a board on an unselected row may
drive its input pin harmlessly. The weak pull-ups on `spdif_in1` and `spdif_in2` keep an
input with no cable from floating; they are tens of kilohms (**unverified**) against
the boards' 47 Ω drive, so they change neither the signal nor the
[misplug analysis](#misplugging-at-j6) (microamps; our estimate).

### MAX 10 pin limits that matter here

| Item | Value | Source |
|---|---|---|
| VCCIO (banks 2 and 5) | 3.3 V (3.135–3.465 V); both banks are on the board's 3.3 V rail | MAX 10 datasheet Table 20; schematic REV04 p.3 |
| 3.3-V LVTTL input | VIL ≤ 0.8 V, VIH ≥ 1.7 V | Table 20 |
| 3.3 V Schmitt input | same thresholds, hysteresis ≥ 180 mV | Tables 19, 20 |
| 3.3-V LVTTL output | VOL ≤ 0.45 V, VOH ≥ 2.4 V (at 4 mA) | Table 20 |
| Drive setting | 8 mA is the strongest Quartus accepts for 3.3-V LVTTL; no series termination | Quartus 25.1 (errors 169055, 169058) |
| Output resistance at 8 mA | ≈ 35 Ω typical (29–45 Ω over corners) | IBIS model from Quartus |
| Input capacitance, left/right/top I/O | 7 pF (bank 2 is a left bank) | Table 16 |
| Absolute maximum | VI −0.5 to 4.12 V DC; ±25 mA DC per pin | Table 4 |
| Transient overshoot | 4.17 V for 11.7 %, 4.32 V for 2.6 % of high time, undershoot to −2.0 V for < 20 ns, < 100 mA | Table 5 |

The Pmod (bank 2) and MKR (bank 5) pins have neither series resistors nor ESD
protection on the board. Treat them gently.

## 2. MKR headers J1/J2 and the carrier

### MKR pin map

![MKR headers J1 and J2 seen from above, USB end up, with the use of every pin](img/max1000-wiring/mkr-header.svg)

J1 and J2 are two 14-pin rows at 2.54 mm pitch along the long edges, in the Arduino
MKR order. Seen from above with the USB connector at the top, J1 is the left row and
J2 the right row. J1 runs AREF (pin 1, square pad, USB end) to D5 (Pmod end); J2 runs
D6 (pin 1, square pad, Pmod end) to 5V (USB end).

- **Source of the orientation:** the silkscreen in Trenz's REV04 3D render, the
  square pads in REV03 photos and the Arduino MKR pin order agree. **Unverified** on
  this board: check the silkscreen (it reads AREF, A0 … D5 down the left and 5V, VIN,
  3.3V, GND, RST, D14 … D6 down the right).
- **Geometry** (Trenz dimension drawing): board 61.5 × 25 mm, rows **20.32 mm**
  (8 × 2.54 mm) apart, mounting holes 57.33 × 20.32 mm apart. The Pmod-end pin pair
  is 4.10 mm from the mounting-hole centre, about 6.2 mm from the board edge; the
  USB-end pair is then about 22.3 mm from the USB edge.
- The optional headers **J3** (3 pins: AIN, GND, A7) and **J4** (6-pin JTAG) sit
  2.54 mm **inboard** of J1 and J2 at the USB end: J3 beside J1-1..3, J4 beside
  J2-14..9. Whether they are fitted on this board is not known.
- REV03 and REV04 boards are identical at the MKR headers (pin-to-ball map, the
  resistors on AREF, D11, D12 and RESET).

Only three MKR contacts are ever wired: **J2-3**, **J2-4** and **J2-11** (GND), once
the control module U401 is connected
([section 6](#6-planned-control-module-xiao-esp32c6)). (Until 2026-12-06 J1-12, J2-11
and J2-12 were also reserved for an external 24.576 MHz oscillator, X101; dropped with
the exploration-only decision.) The S/PDIF ports are on Pmod J6
([section 3](#3-pmod-header-j6-misplugging-and-crosstalk)).

J2:

| Pin | Name | FPGA pin | Use | Why / note |
|---|---|---|---|---|
| J2-1 | D6 | PIN_L12 | – | unused |
| J2-2 | D7 | PIN_J12 | – | unused |
| J2-3 | D8 | PIN_J13 | `ctl_txd` → U401 (U401 planned) | control UART, FPGA → XIAO ([section 6](#6-planned-control-module-xiao-esp32c6)) |
| J2-4 | D9 | PIN_K11 | `ctl_rxd` ← U401 (U401 planned) | control UART, XIAO → FPGA |
| J2-5 | D10 | PIN_K12 | – | unused |
| J2-6 | D11 | PIN_J10 | **do not connect** | 4.7 kΩ link to PIN_B11 (R25) |
| J2-7 | D12 | PIN_H10 | **do not connect** | 4.7 kΩ link to PIN_G13 (R24) |
| J2-8 | D13 | PIN_H13 | – | unused |
| J2-9 | D14 | PIN_G12 | – | unused |
| J2-10 | RESET | (E7, nCONFIG) | **do not connect** | see below |
| J2-11 | GND | – | W401's GND wire (planned) | the only ground pin on J1/J2 |
| J2-12 | 3.3V | – | – | board 3.3 V rail, no fuse; unused |
| J2-13 | VIN | – | **do not connect** | power *input* to the board |
| J2-14 | 5V | – | **do not use** | board 5 V rail |

J1 (nothing wired):

| Pin | Name | FPGA pin | Note |
|---|---|---|---|
| J1-1 | AREF | ADC_VREF (ball D3, not the MKR pin D3) | **do not connect**: the ADC reference input, not a GPIO |
| J1-2..8 | A0..A6 | E1, C2, C1, D1, E3, F1, E4 | bank 1A ADC inputs; usable as GPIO only while the ADC is unused |
| J1-9 | D0 | PIN_H8 | unused |
| J1-10 | D1 | PIN_K10 | unused |
| J1-11 | D2 | PIN_H5 | CLK1n; unused |
| J1-12 | D3 | PIN_H4 | CLK1p, a dedicated clock input; unused |
| J1-13 | D4 | PIN_J1 | unused |
| J1-14 | D5 | PIN_J2 | unused |

Every unused pin is a tri-stated input in the build.

Why these pins:

- **D11 and D12:** each header pin goes to one FPGA pin directly and to a second FPGA
  pin through a 4.7 kΩ resistor (R25: D11 to B11; R24: D12 to G13). **Corrected:**
  the user guide draws these as pull-ups to 3.3 V; both schematics show a resistor
  link between two FPGA pins. Avoided either way.
- **AREF** goes through R18 1 Ω to the FPGA's dedicated ADC_VREF ball (ball D3;
  unrelated to the MKR pin D3 on J1-12), with C15 100 nF to GND. It is not a GPIO.
  **Corrected:** an earlier note in this project listed it as usable.
- **A0..A6** are bank 1A. They work as ordinary GPIO only while the on-chip ADC is
  not used (user guide p.16; a Quartus test fit placed Schmitt inputs and an
  8 mA output there). Kept free for the ADC.
- **D2 / D3** are the CLK1n/CLK1p global clock input pair, the only header pins that
  can feed the PLL. **Pad functions** (Quartus 25.1 device data): J2-1..9 (D6..D14) are
  all ordinary bank 5 I/O (DIFFIO_RX pins), none a clock input or PLL clock output. The
  package's clock pins are CLK0p H6 (the board's 12 MHz), CLK0n G5 (CLK_X, the unfitted
  oscillator footprint U6), CLK1p H4 (J1-12, D3), CLK1n H5 (J1-11, D2), and CLK2/CLK3
  (G9, G10, F13, E13), which on this board are SDRAM data lines (DQ6, DQ1, DQ8, DQ10;
  TEI0001 REV03 schematic p.3; REV04 **unverified**) and reach no header. A test fit on
  2026-12-01 confirmed it: a PLL fed from J2-4, J2-1, J2-3 or J2-5 fails (Error 176554),
  one fed from H4 fits.
- **RESET (J2-10)** goes to the on-board button S1 and through R26 330 Ω to the
  FPGA's nCONFIG pin (E7: R20 12 kΩ to 3.3 V, C25 100 nF). Low holds the FPGA
  unconfigured; on release it reloads from its flash, and a design loaded into SRAM
  over JTAG is lost. It sits next to GND (J2-11), which carries W401's ground wire: a
  solder bridge to GND stops the FPGA from configuring.
- **VIN (J2-13)** is a power input that takes precedence over USB; never feed it.
- **5V (J2-14)** is not USB VBUS but the board's 5 V rail after the power-path
  switches (two ideal-diode pairs, REV04 schematic p.7): USB VBUS, or VIN when VIN is
  fed in. **Corrected:** the record calls it USB VBUS. Nothing here uses it.

### The carrier

![Perfboard carrier, top view: two sockets, the MAX1000 outline, keep-out areas under J3 and J4, the J2 contacts W401 lands on](img/max1000-wiring/mkr-carrier.svg)

The MAX1000 plugs into the carrier component side up, so its LEDs, buttons, USB
connector and Pmod socket stay visible and reachable. The carrier holds no parts; the
control module's cable W401 (planned) only lands on three J2 socket pins
([section 6](#6-planned-control-module-xiao-esp32c6)).

- **Board:** plain 0.1-inch perfboard, about **66 × 29 mm** (our layout): along the
  MAX1000 from about 2.5 mm before its USB edge to about 2 mm past its Pmod-end edge;
  across from about 4 mm outside the J1 row to about 4 mm outside the J2 row. The two
  cable housings stick out about 14 mm beyond J6, about 12–17 mm above the carrier (our
  estimate), so nothing on the carrier may rise there.
- **Sockets:** two 1 × 14 female headers, 2.54 mm pitch, **8 grid pitches
  (20.32 mm) apart**. Plug them onto the MAX1000's pins before soldering, so they
  line up. A standard 8.5 mm socket plus the 2.5 mm plastic of the male header puts
  the MAX1000's underside about 11 mm above the carrier. The underside carries only
  solder joints (USB, J6 and the headers) and a label in Trenz's REV04 render, so
  nothing should touch (**unverified**: measure your parts).
- **Orientation:** the sockets are not keyed. Mark the carrier's USB end: the
  MAX1000's USB end goes where J1-1 (AREF) and J2-14 (5V) are. Turned round, carrier
  contact J1-n meets the MAX1000's J2-n and the other way round. Without W401 the
  carrier has no wiring, so turning it round does nothing. With W401, its contacts
  (carrier J2-3, J2-4, J2-11) meet J1-3, J1-4 (A1, A2) and J1-11 (D2), all tri-stated
  inputs: no link, and through R401/R402 no harm (our reading). A 14-way socket on a
  14-pin header cannot be shifted without one pin visibly missing its contact: check
  every pin is in.
- **Keep-out under J3 and J4:** if J3/J4 are fitted pins-down, their tips end about
  2.5 mm above the carrier (**unverified**: pin lengths vary). J4's JTAG pins sit
  beside J2-14..9, J3's beside J1-1..3. Keep the carrier's top surface under them bare:
  no wires, no solder blobs, no parts; or cover it with Kapton tape. A wire there could
  short JTAG to a supply.
- **Wire only** J2-3, J2-4 and J2-11, for W401 once the control module is connected;
  until then both sockets are mechanical only. **Leave the RESET contact (J2-10) unwired**, or pull
  that contact out of the socket. Leave 5V, VIN and every other contact unwired.
- The layout drawn is a suggestion, roughly to scale, seen from the component side.
  From the solder side everything is mirrored (USB end on the right).
- **Flash image:** the FPGA loads its configuration flash within milliseconds of
  every power-up and after RESET, so that image, not the one `program.sh` loads into
  SRAM, is the first to meet the carrier and the daughter boards. Write this project's
  build to the flash first ([section 5](#5-bring-up-and-test-checklist), step 7).
- **Meter checks before the MAX1000 goes in:** no socket contact bridged to another;
  once W401 is wired, the checks of step 15 in [section 5](#5-bring-up-and-test-checklist).

## 3. Pmod header J6: misplugging and crosstalk

### J6 pin map

![Pmod header J6 seen from above: row 1 and row 2 are two identical daughter-board ports](img/max1000-wiring/pmod-header.svg)

J6 is a 2×6 right-angle female socket with the standard 12-pin Pmod layout. Each row is
one daughter-board port:

| Pin | Signal | Use | Pin | Signal | Use |
|---|---|---|---|---|---|
| 1 | PIO_01 (PIN_M3) | `spdif_in1` ← row-1 board (optical by default) | 7 | PIO_05 (PIN_N3) | `spdif_in2` ← row-2 board (coax by default) |
| 2 | PIO_02 (PIN_L3) | unused | 8 | PIO_06 (PIN_N2) | unused |
| 3 | PIO_03 (PIN_M2) | `spdif_out1` → row-1 board | 9 | PIO_07 (PIN_K2) | `spdif_out2` → row-2 board |
| 4 | PIO_04 (PIN_M1) | unused | 10 | PIO_08 (PIN_K1) | unused |
| 5 | GND | row-1 board | 11 | GND | row-2 board |
| 6 | 3.3 V | row-1 board | 12 | 3.3 V | row-2 board |

- **Rows are interchangeable:** each row is one port with the same pinout (1 in, 3 out,
  5 GND, 6 3.3 V; 7, 9, 11, 12 on row 2). The image drives both outputs and listens to
  both inputs, so a board works on either row; only the input number changes.
- **Corrected:** the user guide's pin *table* lists PIO_05..08 as "PMOD Pin 5..8".
  That is wrong. The guide's own Figure 13 and both schematics put them on pins
  7–10, with GND on 5/11 and 3.3 V on 6/12.
- **Pin 1** is the square pad at the right-hand end of the inner row, seen from above
  with the USB connector away from you. The silkscreen reads "6 … 1" on the inner
  row and "12 … 7" on the edge row (schematic board drawing and Trenz's REV04 render).
  The inner PCB row is the upper row of the socket opening (Trenz render, the generic
  Sullins socket drawing and the Pmod spec agree). Looking into the opening from
  outside, component side up: upper row 6, 5, 4, 3, 2, 1 and lower row 12 … 7, left
  to right. **Unverified** on the real board: meter GND to the upper-row contact
  second from the left (J6-5).
- **Is J6 fitted?** The schematic marks J6 (and J1–J4) as a not-fitted option in
  that assembly variant (**unverified**). Check that the socket is soldered on.
- **Geometry** (Trenz render and dimension drawing, scaled; **unverified**): the socket
  body lies entirely beyond the Pmod-end board edge, from about 0.3 mm to about
  8.9 mm past it, about 15.8 mm wide, centred on the board. The edge row (7–12) is
  about 1.1 mm and the inner row (1–6) about 3.6 mm from the edge. That matches a
  generic 8.5 mm-deep right-angle socket with 6.5 mm contact depth (Sullins drawing
  10494). Its part number is not given ("PMod 2x6 Pins", TRM).
- All eight PIO pins are in **bank 2 at 3.3 V**. They run straight from the FPGA to
  J6: no series resistors and no ESD protection on the board, unlike most Digilent
  hosts (Pmod spec: "200-ohm series resistors" and ESD diodes). Treat them gently.
- **Pad functions** (Quartus device data): `spdif_in1` (M3) is also PLL_L_CLKOUTn,
  PLL1's dedicated clock-output pin; as an input it is an ordinary pin and that
  function goes unused. `spdif_in2` (N3) is DPCLK1, a dual-purpose clock pin, an
  ordinary input here (it cannot feed the PLL). `spdif_out1` (M2, DIFFIO_RX_L21p) and
  `spdif_out2` (K2, DIFFIO_RX_L28p) are plain I/O, with no clock, PLL or configuration
  function.
- The 3.3 V pins connect directly to the board's 3.3 V rail (the FPGA's own supply),
  with no fuse. A short there takes down the whole board. The Pmod spec says a module
  should not expect more than about 100 mA; the two boards together need at most about
  27 mA from J6-6 and J6-12 (optical ≤ 22 mA on its row, coax about 5 mA on its row).
- The Pmod and bank 2 wiring is identical on REV03 and REV04 boards. REV04 changed
  the 3.3 V regulator, the SPI flash, the 12 MHz MEMS oscillator and the ferrite
  beads (schematic revision table). The oscillator change matters for later jitter
  measurements: note which revision was measured.

### Cables, pin mapping, connecting

The two cables W201 (row 1) and W301 (row 2), how the positions map through them, and
how boards are connected and swapped are in
[daughter-board-port.md](daughter-board-port.md): the cables are the same for any host.
What follows is specific to J6 and the MAX 10's pins.

### Misplugging at J6

Our estimate, **unverified**.

- Nothing keys J6: each J6-end housing can go into either row (both correct by design),
  turned round (180° about its mating axis), or shifted along the row with positions
  hanging past either end of J6.
- **The KK end has the same failure set.** A 6-way KK housing can be pushed onto its
  header offset by one or more positions (the ramp then misses the wall, but contacts
  still mate), and reversed if the ramp and wall do not really block it (step 2). The
  cable is 1:1 with positions 2 and 4 empty, so a KK offset or reversal gives the same
  net mapping as the matching J6 shift or turn in the table below (minus the clamped
  J6-2/4/8/10 pins), including the 10.6 mA U202 clamp cases and the rail reversal.
  The polarization only blocks the reversed cases, and only if the parts really do.
  Check the KK end as carefully as J6.
- **Model:** a nonlinear DC nodal solve (Shockley diodes, 0.70 V at 10 mA) of every
  placement of **one 1 × 6 housing** in J6: either row (2), straight or turned round
  (2), shifted along the row by −5 … +5 positions (11): **44 placements per board**, for
  the optical and the coax board. The FPGA outputs J6-3 and J6-9 both toggle in phase
  (25 Ω, the low end of the IBIS 29–45 Ω, so the currents are upper bounds); J6-1, J6-7
  and J6-2/4/8/10 are tri-stated inputs, each with clamp diodes to GND and 3.3 V; the
  modules' clamp and substrate diodes and supply load are included; a powered receiver
  output drives 50 Ω both ways; the decoupling capacitors are taken in periodic steady
  state for the toggling outputs, plus the first edge with the capacitors discharged.
  Limits: ±25 mA per FPGA pin (datasheet Table 4); any current through U202's Vin clamp
  is outside the PLT133's rating (−0.5 V to Vcc + 0.5 V, DPL-0000049 Rev.5 p.2; no
  clamp current given), and so is an FPGA input below −0.5 V (Table 4). The model
  assumes clamp diodes on the FPGA pins; whether Quartus enables the MAX 10's
  optional PCI clamp diode on these pins is **unverified** (check the fitter's I/O
  report); without it only the pin's own diode to GND clamps the negative side.
- **Naming:** "shifted by k towards the J6-6 end" means the housing's position p lands
  on column p + k (straight), with positions beyond column 6 hanging off past J6-6 (or
  J6-12). "Turned round" means position p lands on column 7 − p (plus the shift).

Results (both boards, either row; the rows behave identically):

| Placement | Optical board | Coax board |
|---|---|---|
| Correct, row 1 or row 2 | normal (0 mA fault current) | normal (the output network's own 4.6 mA, 9.3 mA on the first edge) |
| **The other row** | correct by design | correct by design |
| Turned round, no shift | 0 mA: board unpowered (its 3.3 V on the input pin, its GND on an unused pin) | 0 mA, same |
| Shifted 1–5 either way, straight | 0 mA, except shifted 2 towards J6-6 (position 1, R202, on the output pin): **4.3 mA (6.6 mA first edge) through U202's Vin clamp** | at most 1.8 mA steady (6.5 mA first edge) |
| Turned round, shifted 1 towards J6-1 | **4.3 mA (6.6 mA first edge) through U202's Vin clamp** | FPGA pin ≤ 2.7 mA steady (6.5 mA first edge), input clamp 2.4 mA with the input pin at about −0.7 V in every low half-cycle (the board's GND lands on the input and C301 pulls it negative): **outside the input rating** (−0.5 V DC; Table 5's undershoot allowance is under 20 ns, this lasts 163 ns or more), probably survivable; U301 output clamp 6.5 mA |
| **Turned round, shifted 1 or 2 towards J6-6** | **10.6 mA through U202's Vin clamp** (the output pin drives the board's GND; R201's end sits on GND or 3.3 V) | 4.6 mA (9.3 mA first edge), same as normal use (C301 blocks DC) |
| Turned round, any other shift (2–5 towards J6-1, 3 or 5 towards J6-6) | 0 mA | 0 mA |
| **Turned round, shifted 4 towards J6-6** (only positions 5 and 6 engaged) | **rail reversal:** the board's GND on 3.3 V (J6-6/J6-12) and its 3.3 V on GND (J6-5/J6-11); C203 reverse-biased too | same; C306 reverse-biased too |

- **No FPGA pin goes above the 25 mA absolute maximum in any of the 88 placements**
  (largest: 10.6 mA at an output pin, 2.4 mA into an input clamp). One coax placement
  (turned round, shifted 1 towards J6-1 or J6-7) takes an input pin to about −0.7 V,
  outside the −0.5 V DC rating: like the PLT133 clamp cases, probably survivable.
- **PLT133 clamp cases:** 10.6 mA in four placements (turned round, shifted 1 or 2
  towards the GND/3.3 V end, either row), 4.3 mA (6.6 mA first edge) in four more
  (straight and shifted 2 towards that end; turned round and shifted 1 towards J6-1 or
  J6-7): marginal, probably survivable. R201 = 330 Ω would cut 10.6 mA to about 7 mA
  (an option only; R201 stays 220 Ω).
- **Rail reversal still exists:** turned round and shifted four positions towards the
  J6-6 (J6-12) end, with four of six positions hanging past the end of J6, or the
  same at the KK end. The modules' substrate diodes and the reversed 10 µF electrolytic
  (C306 or C203) then sit directly across the MAX1000's 3.3 V rail through one crimp
  pin and 26 AWG wire, limited only by the regulator (1 A on REV03, 3 A on REV04,
  [section 4](#4-33-v-power-budget)): probably hundreds of milliamps or more through
  the board's diodes and its reversed electrolytic (heat, possibly venting), and the
  MAX1000's rail collapses. Expect a damaged daughter board. Prevention: mark position
  1; plug only with USB unplugged; before power, check that all six positions are
  inside J6 and on the KK header (step 4,
  [Connecting and swapping boards](daughter-board-port.md#connecting-and-swapping-boards)). Optional
  protection (not planned; open question): a P-MOSFET reverse-polarity switch in each
  board's 3.3 V input after the KK header (source to the board's rail, drain to KK
  pin 6, gate to board GND; a logic-level part with |VGS(th)| well under 2 V and
  RDS(on) below 1 Ω). It drops only millivolts. A series Schottky diode also blocks
  the reverse current but costs about 0.3 V: the board then runs at about 3.0 V,
  U202's Vin rating (Vcc + 0.5 V) drops to about 3.5 V against the FPGA's 3.3 V highs
  (3.4–3.7 V peaks at 150 mm in our model), and the PLR135's VOH at 3.0 V is not
  specified; with a Schottky, keep W201 at 100 mm or less.
- **Both boards at once:** two housings never share a J6 pin, and the only nodes they
  share are GND and 3.3 V, which the regulator holds, so each board's currents are
  independent: the worst combination is the two single worst cases at once (two rail
  reversals at once only if both housings are misplugged that way). Checked
  numerically: 376 combinations (every placement pair with a flagged placement, or with
  both housings in one row, end to end) gave no element current above the
  single-board first-edge maxima. In steady state two combinations rose by 1.5 mA
  (optical board straight and shifted 2 towards J6-6 with the coax board straight and
  shifted 3 towards J6-12, or optical turned round and shifted 1 towards J6-1 with the
  coax board turned round in row 2): FPGA output 4.3 to 5.8 mA, still under the 6.6 mA
  first-edge value. The solver reported poor convergence there, so this may be a
  solver artefact.
- **Both outputs always driven:** included in every case above. The analysis assumes
  that every image keeps J6-1 and J6-7 inputs, drives J6-3 and J6-9, and leaves J6-2,
  J6-4, J6-8 and J6-10 tri-stated (older images: step 7 of the
  [checklist](#5-bring-up-and-test-checklist)). Driven guard pins on J6-2/4/8/10 would
  void it.
- **Why in on position 1 and out on 3** (the 2026-12-02 choice, still valid per row):
  with the output on position 4 instead (the 2026-12-01 pins), a one-position shift
  towards J6-1 puts a board's GND on the output pin and its 3.3 V on board GND: about
  55–100 mA out of the FPGA pin (2–4 × the ±25 mA limit).
- **Board end:** offsets and (if the parts allow it) reversals of the KK housing behave
  like the J6 rows of the table above (first bullet); a header mounted on the solder
  side is the one error of its own ([optical board layout](optical-board.md#layout)).
- Compared with 2026-12-02 (the 2 × 6 ribbon on A201): the same 10.6 mA case and the
  same rail-reversal case; no new hazard from the second output or from the 1 × 6
  housings.

### Signal integrity and crosstalk

Our estimate, **unverified**.

**Model:** per-unit-length loop inductance from thin-wire partial inductances, one
return group per cable (its GND and 3.3 V conductors, joined for AC by the decoupling at
both ends), the two cables' returns joined only at the MAX1000; C = L⁻¹/v²
(homogeneous dielectric, 5 ns/m); lossless; the four signal lines (`spdif_in1`,
`spdif_out1`, `spdif_in2`, `spdif_out2`) simulated together in the time domain (FDTD)
with lumped ends. Sections: J6 plus the two housings and the fan-in to the pairs,
modelled as 20, 28 and 33 mm of pins and wire on the 2.54 mm grid (both rows), then
each cable. From the mechanics, 28–33 mm is the realistic value: J6 is about 8.6 mm
deep plus its right-angle contacts, the housing sticks out about 14 mm, and up to
5 mm of fan-in follows, where the yellow wire from position 1 has to pass position 3
to reach position 5. FPGA outputs 29–45 Ω with 0.7 ns edges,
**both switching together**; FPGA inputs 7 pF (datasheet Table 16) plus about 1 pF;
PLT133 Vin about 5 pF behind R201; the coax output network as R301 + R302 = 330 Ω at the
edge (C301 a short); PLR135 output about 50 Ω (**unverified**) plus R202; TLV3501 output
20–40 Ω (from its 30–50 mV swing at 1 mA) plus R308. In the twisted pairs, the mutual
inductance between the two pairs (and between the cables) is taken as 5 % of the
untwisted value (our assumption).

**Geometry:** in each row the output (position 3) is only 5.08 mm from the input
(position 1) and lies inside the input's return loop (positions 5, 6): the inductive
coupling between the two loops is about 0.5 inside J6 and in a flat cable (the
2026-12-02 ribbon: 0.45). Inside J6 the other row's output is 5.7 mm from the input
(coupling about 0.28).

Crosstalk spike at the FPGA input pin (J6-1; J6-7 is the same within 0.01 V) per output
edge, both outputs switching, FPGA output 29–45 Ω (mirrored on the other edge):

| Cable (4 wires used; 20 mm at J6 unless stated) | 50 mm | 100 mm | 150 mm |
|---|---|---|---|
| Flat 6-way ribbon, 1.27 mm, positions 1, 3, 5, 6 | 0.50–0.55 V | **0.76–0.85 V** | 0.96–1.08 V |
| Discrete wires side by side, position order, 2.54 mm | 0.44–0.48 V | 0.66–0.71 V | 0.84–0.90 V |
| 4 wires side by side, reordered: in, GND, 3.3 V, out | 0.26–0.32 V | 0.31–0.41 V | 0.36–0.48 V |
| Two twisted pairs (in + GND, out + 3.3 V), 20 mm at J6 | 0.24–0.27 V | 0.27–0.29 V | 0.27–0.29 V |
| **Two twisted pairs, 28 mm at J6** | **0.32–0.35 V** | **0.35–0.38 V** | **0.35–0.38 V** |
| **Two twisted pairs, 33 mm at J6** | **0.36–0.40 V** | **0.39–0.43 V** | **0.39–0.43 V** |

- With twisted pairs almost all of the remaining spike comes from J6, the housings
  and the fan-in: about 0.19 / 0.29 / 0.38 / 0.43 V for 12 / 20 / 28 / 33 mm of
  untwisted pins and wire (100 mm cable). The twist itself matters little: with the
  pairing kept (in + GND, out + 3.3 V), raising the residual coupling between the
  pairs from 5 % to 35 % moves the spike only from 0.29 to 0.33 V, and the receiver's
  output resistance (97 Ω to 1 kΩ, i.e. the unverified PLR135 value) changes it by
  0.01 V or less. Hence: keep the J6-end housing short and take the wires out of it
  straight; pair position 1 with 5 and 3 with 6 at once; route yellow behind the
  housing, away from blue, before it joins black. Shortening the cable barely helps
  (the spike is flat from 100 to 150 mm).
- The other row's output adds about 0.05 V (flat ribbon) to 0.08 V (twisted pairs) at
  100 mm, almost all inside J6. Running the two cables together or apart makes little
  difference (≤ 0.04 V).
- **Margin:** the Schmitt input guarantees VIL 0.8 V, VIH 1.7 V and ≥ 180 mV
  hysteresis, so its rising threshold is ≥ 0.98 V and its falling threshold ≤ 1.52 V.
  Optical board, worst-case PLR135 levels (VOL ≤ 0.4 V, VOH ≥ 2.1 V): a spike up to
  0.58 V passes. Coax board (U301 within 50 mV of the rails): up to about 0.9 V. So
  **flat ribbon fails at 100 mm and is marginal at 50 mm; discrete wires in position
  order fail at 100 mm; twisted pairs pass at every length with about 0.15–0.3 V to
  spare** (0.29–0.43 V of spike, depending on the untwisted length at J6).
  In normal use the streams are asynchronous, so the spikes land at random points of
  the received signal; a spike that is caught shows as a coding violation (the receiver
  conceals the frame): watch the error counts.
- Loop impedances: J6 section ≈ 236 Ω (in) / 186 Ω (out); flat ribbon ≈ 233 / 184 Ω;
  discrete wires ≈ 275 / 226 Ω; reordered ≈ 180 Ω; twisted pairs ≈ 119 Ω (in + GND) /
  108 Ω (out + 3.3 V).

Other results (twisted pairs; FPGA output 29–45 Ω):

| Quantity | 50 mm | 100 mm | 150 mm |
|---|---|---|---|
| U202 Vin peak (R201 220 Ω) | 3.30 V | 3.30 V | 3.44–3.66 V |
| FPGA output pin peak | ≤ 3.30 V | ≤ 3.33 V | ≤ 3.42 V |
| Coax board: peak at R301's input | 3.27–3.53 V | 3.47–3.84 V | 3.58–3.98 V |
| FPGA input pin from U301, R308 47 Ω (1.5 ns edges) | 3.56 V | 3.72 V | 3.84 V (edge ≈ 1.7 ns) |
| same, R308 150 Ω | 3.30 V | 3.30 V | 3.30 V (edge 4–5 ns) |
| FPGA input pin from U201, R202 47 Ω (10 ns edges; 3 ns in brackets) | 3.31 V (3.33) | 3.32 V (3.38) | 3.34 V (3.43) |
| Receiver edges onto the output wire, at the board end (U301 / U201) | ±0.1 V / ±0.01 V | ±0.1 V / ±0.01 V | ±0.1 V / ±0.02 V |

For comparison, flat ribbon at 100 mm: U202 Vin 3.43–3.47 V, U301's edges 4.09 V at the
FPGA pin (47 Ω), U301's edges onto the output wire +0.49 V.

Decision:

- **The cable is two twisted pairs**: position 1 (S/PDIF in) with position 5 (GND),
  position 3 (S/PDIF out) with position 6 (3.3 V); 100 mm (50–100 mm recommended,
  150 mm at most); the pairs formed right at each housing, with the J6 end kept short;
  the two pairs with different lay lengths. It works in our model with 0.15–0.3 V of
  margin at every length, and it also settles the 2026-12-02 R308 flag (3.6–3.8 V
  instead of 4.05–4.3 V).
- **R308 stays 47 Ω, R201 220 Ω, R202 47 Ω**; nothing on the boards changes.
- The cables may run together or apart.

What each end sees:

- **Output into the optical board:** the FPGA's sub-nanosecond edges, from about 35 Ω,
  meet an unterminated line, so the line rings at U202's TTL input. With **R201 220 Ω**
  right at Vin the peak stays at about 3.3 V at 100 mm (3.4–3.7 V at 150 mm), inside
  the PLT133's −0.5…3.8 V rating (datasheet, specified as DC). 220 Ω with about 5 pF is
  about 1.1 ns, nothing against the 163 ns cell at 48 kHz. R201 also limits the clamp
  current in a [misplug](#misplugging-at-j6).
- **Output into the coax board:** the cable ends in R301, which sees about 3.5–3.8 V
  peak at 100 mm (a resistor, no rating issue); C301, R302 and T301's leakage filter
  the ringing ([coax output](coax-board.md#coax-output-isolated)).
- **Input from U201:** the PLR135's edges (up to 20 ns; 10 ns in the model) are far
  longer than the line, so it acts almost as a lumped load: about 3.3 V at the FPGA pin.
  **R202 47 Ω** at U201's Vout costs nothing and source-terminates any faster edge; it
  also limits the current in a misplug.
- **Input from U301:** the TLV3501's 1.5 ns edges (datasheet, 10–90 %) reach about
  3.6–3.8 V at the FPGA pin through **R308 47 Ω** (50–150 mm), below the 4.12 V DC
  absolute maximum. Scope it in step 12 of the
  [checklist](#5-bring-up-and-test-checklist); fit 150 Ω (about 3.3 V, 4–5 ns edge,
  nothing against the 163 ns cell) if it goes above about 4.1 V.

If a problem shows, in this order:

1. Check the J6 end: housing short, wires out of it straight, pairs formed right
   there, yellow behind the housing away from blue. Shortening the cable barely helps.
2. The main fallback: slow both outputs' slew rate (Quartus SLEW_RATE assignment;
   whether it is available for 3.3-V LVTTL on MAX 10 is **unverified**; a build change
   in the RTL or the .qsf that affects both boards): in our model a 1.5 ns edge gives
   0.20 V and a 3 ns edge 0.10 V of spike (twisted pairs, 100 mm, 20 mm at J6; 0.28 V
   and 0.14 V with 28 mm, 0.32 V and 0.16 V with 33 mm); flat ribbon at 100 mm 0.67 V
   and 0.37 V. Never lower the
   drive below 8 mA: the coax level assumes the pin's ≈ 35 Ω, and at 4 mA it would be
   about 0.41–0.44 Vpp, at the spec limit.
3. R201 = 330 Ω if U202 Vin overshoots.
4. Not advised: driving unused pins as guards (it would add driven FPGA pins to J6 and
   void the misplug analysis); positions 2 and 4 stay empty.

Not modelled:

- The MAX1000's traces from the FPGA to J6 (inner layers over a ground plane; short).
- Package and bond-wire coupling: on the die `spdif_out2` (K2, pad 59) sits next to
  `spdif_in1` (M3, pad 56). It cannot be seen at J6. If input 1 shows coding errors
  that input 2 does not, this is a suspect; an RTL option to switch one output off
  would test it (not planned; open question).
- The coax board's input edges reaching its own output (through R301/C301 and T301's
  leakage): about 0.1 V on the output wire at the board, divided by the output network,
  so a few tens of millivolts at J304 (our estimate); check at J304 in step 12.

Also:

- **Unused positions** (2 and 4) stay empty at both ends: no wire, no contact.
- **R201 and U202's input current:** the datasheet gives none. If Vin is a TTL-type
  input with a pull-up (a floating Vin turns the LED on, which suggests one), R201
  carries that current while the pin is low: even a standard-TTL 1.6 mA makes 0.35 V
  across 220 Ω, plus well under 0.1 V at the FPGA pin, so the low level stays under the
  0.8 V VIL (our estimate, **unverified**). J201-3 carries it; check the low level at
  Vin in step 10.
- **Ground shift between the boards:** each board's return current runs on its own
  cable's GND wire. U202's LED current returns through pair A's GND wire (about 60 nH);
  with C202 supplying the current spikes locally, our rough estimate is tens of
  millivolts, small against the Schmitt input's 0.8 / 1.7 V thresholds and 180 mV
  hysteresis.

## 4. 3.3 V power budget

Each board runs from its row's 3.3 V pin (J6-6 or J6-12) and returns through its GND
pin (J6-5 or J6-11), straight on the board's 3.3 V rail (the regulator's C28, 4.7 µF,
sits on the rail near J2).

| Load | Supply pins | Current | Source |
|---|---|---|---|
| Optical board: U201 PLR135 | J6-6 (row 1) | ≤ 12 mA (4 typical) | PLR135/T9 datasheet |
| Optical board: U202 PLT133 | J6-6 (row 1) | ≤ 10 mA (3–10) | PLT133/T10W datasheet |
| Coax board: U301 TLV3501 + R305–R307 | J6-12 (row 2) | ≤ 5 mA (3.2 typical) + 0.16 mA | TLV3501 datasheet SBOS321E |
| `spdif_out2` into the coax output network | FPGA VCCIO (bank 2), through J6-9 | ≈ 2.8 mA average (±5.6 mA peak) | [coax output](coax-board.md#coax-output-isolated) |
| `spdif_out1` into U202 Vin | FPGA VCCIO, through J6-3 | not given; ≤ 1.6 mA if TTL-type (**unverified**) | [optical output](optical-board.md#optical-output-plt133) |
| **Worst case** | | **both boards: 22 + 5.2 + 2.8 + 1.6 ≈ 32 mA, all through J6 (27 mA on its 3.3 V pins, the rest through the two output pins)** | |

- Regulator: Enpirion EP53A7HQI, 1 A (REV03 boards) or MPS MPM3834C, 3 A (REV04).
  Which revision this board is: **unverified** (REV03 or REV04).
- There is no documented limit on the Pmod 3.3 V pins, and the board's own
  3.3 V draw is not documented. The Digilent Pmod spec says a module should not
  expect more than about 100 mA; both boards together need about 27 mA from J6's
  3.3 V pins. On USB power the host port (500 mA for USB 2.0) limits the whole board.
- Each 3.3 V and GND wire carries only its own board's current (at most 22 mA in
  26 AWG: about 0.5 mV drop over 100 mm).
- The coax output network draws from the rail only while the pin is high: the pin
  sources about 5.6 mA then and sinks it to GND while low, so the rail sees about half.
- C306, C203 (10 µF each) and the modules' decoupling charge from the rail at
  power-up: harmless, but one more reason not to connect a board live
  ([Connecting and swapping boards](daughter-board-port.md#connecting-and-swapping-boards)).
- 32 mA is far inside all of these. Never take any supply from J2-14 (5V), and never
  feed J2-13 (VIN).
- The control module U401 (planned) is **not** on this rail: it runs from its own USB-C
  supply ([section 6](#6-planned-control-module-xiao-esp32c6)). Only its UART lines
  cross, at most about 3 mA through R401/R402.

## 5. Bring-up and test checklist

Scope checks at J6 are done with the MAX1000 out of the carrier, on an insulating
surface, probing J6's through-hole solder joints on its underside (pin 1 is the square
pad; seen from below the rows are mirrored), with the probe's ground spring on the
row's GND joint (J6-5 or J6-11). From step 8 on the board sits in the carrier, so
each J6 probe needs this **probing sub-procedure**:

- Unplug USB. Lift the MAX1000 out of the carrier with both housings left in J6, and
  lay it upside down on an insulating surface, the cables supported so that nothing
  pulls on the housings.
- Repeat step 3 of [Connecting and swapping boards](daughter-board-port.md#connecting-and-swapping-boards)
  (all six positions of each housing inside J6, each KK housing fully on its header).
- Put Kapton tape over the J6-6/J6-12 and J6-4/J6-10 joints, or use a ground spring
  with an insulated sleeve: the spring on J6-5 or J6-11 is 2.54 mm from the 3.3 V
  joint, and the MAX1000's GND is earthed through the USB host PC, as is the scope's,
  so a slipped spring shorts the 3.3 V rail. Place the probe before power and never
  move it while powered.
- Plug in USB and measure. Afterwards unplug USB, put the board back in the carrier
  the same way, and check the seating of both housings again.

For the input alone, probing at the board end (J201-1 or J301-1) needs none of this,
but does not show the value at the J6 pin itself.

**Before power**

1. On the MAX1000: read the silkscreen and confirm that J2 runs D6 (Pmod end) to 5V
   (USB end) and J1 runs AREF (USB end) to D5; note whether J3/J4 are fitted and
   which way. Check that J6 is fitted and find its pin 1 (square pad).
2. Parts and KK test fit: the checks before connecting of the
   [optical board](optical-board.md#checks-before-connecting) (items 1–2) and the
   [coax board](coax-board.md#checks-before-connecting) (items 1–2). If a KK housing can
   be mated reversed or offset, the KK end needs the same care as J6
   ([Misplugging at J6](#misplugging-at-j6)).
3. Carrier: check that no socket contact is bridged to another
   ([section 2](#the-carrier)).
4. **Each cable, unplugged:** J6-end position n reaches KK position n for n = 1, 3, 5, 6
   (about 0 Ω, and steady while each wire is flexed at its crimps); positions 2 and 4
   empty at both ends; no two wires connected; pairs A
   (1 with 5) and B (3 with 6) twisted; position 1 marked on the J6-end housing; KK end
   labelled IN 1 (W201) or IN 2 (W301). Try both J6-end housings side by side in J6
   (USB unplugged, nothing on the KK ends): they must sit flush in both rows without
   force; if not, use the fallback ([The cables W201 and W301](daughter-board-port.md#the-cables-w201-and-w301)).
5. Optical board, without the MAX1000: the meter checks of
   [optical-board.md](optical-board.md#checks-before-connecting) (item 3). A bridge
   from J201-3 to GND or 3.3 V would short the output pin (about 3.3 V / 35 Ω ≈ 94 mA).
6. Coax board, without the MAX1000: the meter and isolation checks of
   [coax-board.md](coax-board.md#checks-before-connecting) (items 3–4).

**Power, flash and the first board (USB only)**

7. **Known flash image first.** With the MAX1000 *out of* the carrier and nothing in
   J6, plug in USB and write this project's one build to its configuration flash. The
   FPGA loads that image at every power-up and after RESET, before `program.sh` can
   load SRAM, and nobody has checked what the factory image does with J6 or the MKR
   pins. Driving J6-1 or J6-7 as an output would fight U201's Vout (through R202) or
   U301's OUT (through R308). The current build keeps J6-1 and J6-7 inputs, drives
   J6-3 and J6-9, and leaves every other pin a tri-stated input, which is exactly what
   the [misplug analysis](#misplugging-at-j6) assumes. Older images of this project
   (git history) are harmless too, and none drove J6-1 or J6-7: the images up to
   2026-12-02 drove J6-2 (PIN_L3), J6-3 (PIN_M2, `test_out` in the 2026-11-30 and
   2026-12-01 Pmod pin sets) and/or J6-4 (PIN_M1), positions 2, 3 and 4 of row 1, and
   positions 2 and 4 have no contact in W201 and W301; the 2026-12-01 and 2026-12-02
   MKR images also drove J2-9 (PIN_G12) and J2-4 or J2-5 (PIN_K11, PIN_K12), which the
   carrier leaves unwired; the 2026-12-02 working-tree images drove J6-3 only. Build
   it with `max1000/build.sh`; the build writes `eq_max1000.pof` next to the .sof
   (checked 2026-12-03; [max1000/README.md](../max1000/README.md#build-and-program)).
   From the repo root:
   `quartus_pgm -c "Arrow-USB-Blaster [AR1PA6Y0]" -m JTAG -o "p;max1000/quartus/output_files/eq_max1000.pof"`
   (the flash command is **unverified**: not yet run on this board).
8. Unplug USB. Press the MAX1000 into the carrier, USB end over the marked end. Plug
   **only W201** into J6 row 1 (position 1 on J6-1, all six positions in the row), with
   the optical board on its KK end (the KK housing covers all six header pins and its
   ramp sits on the header's wall); W301 not yet in J6. Tie W201 down
   ([strain relief](daughter-board-port.md#the-cables-w201-and-w301)). Plug in USB. Measure 3.3 V at
   U201 Vcc (after L201) and at U202 Vcc; LED status as in the
   [README](../max1000/README.md#test-generator-and-uart-link).
9. Run `uv run python max1000/host/selftest.py --no-audio` (it selects input 3 first;
   see [max1000/README.md](../max1000/README.md#test-generator-and-uart-link)). All
   checks must pass with the carrier and the optical board in place. U202 carries the
   system's 48 kHz output. (The audio checks need the coax board's output on the Juli@,
   step 13; without `--no-audio` `selftest.py` records it there.)
10. Scope **U202 Vin** (after R201), ground spring on J201-5 or C202, and **J6-3** (its
    underside joint, with the probing sub-procedure at the top of this section): expect about 3.3 V peak at Vin (our model, 100 mm twisted pair;
    ≤ 3.7 V at 150 mm; [Signal integrity and crosstalk](#signal-integrity-and-crosstalk)).
    Note the peak and the low level. Above 3.8 V or below −0.5 V at Vin (the PLT133's
    rating), or a low level above 0.8 V: shorten W201, consider R201 = 330 Ω, or slow
    the outputs (a build change, to be built and checked).
11. **Optical loopback and input 1:** select input 1 (see
    [max1000/README.md](../max1000/README.md#test-generator-and-uart-link)); a TOSLINK
    cable from U202 to U201. The transmitter always sends frames (zeros while muted),
    so the receiver should lock to its own 48 kHz output and **LED1 lights**. This
    proves U202, the cable, U201 and W201 in one go. Scope J6-1 (underside joint,
    ground spring on J6-5; probing sub-procedure at the top of this section) for spikes
    at output edges: our model says about +0.3 to +0.45 V (depending on the untwisted
    length at J6) and about −0.15 V, about 1 ns (twisted pairs, 100 mm). Above about
    0.5 V: check the J6 end (housing short, wires out straight, pairs formed right
    there); the main fallback is slower output edges (a build change,
    [Signal integrity and crosstalk](#signal-integrity-and-crosstalk)), since a shorter
    cable barely helps. Then the Juli@ optical out (48 kHz) and
    the VT1708S (44.1, 48, 88.2 and 96 kHz must lock; 192 kHz must mute, and is outside
    the PLR135's rating anyway) into U201: LED1 lit, no lock loss, no receiver errors
    in the status. With the VT1708S the output runs asynchronously to the input, so the
    crosstalk lands at random points: watch the error counts. Select input 2 (nothing
    connected there yet): the receiver unlocks; select input 1 again: it relocks.

**Second board**

12. **Coax board on row 2.** Unplug USB; W301 into J6 row 2 (position 1 on J6-7), the
    coax board on its KK end (the KK housing covers all six header pins and its ramp
    sits on the header's wall); tie W301 down next to W201. Plug in USB.
    (a) With nothing on J305: U301 V+ ≈ 3.3 V, VREF ≈ 1.64 V, −IN ≈ 1.66 V, J6-7 low.
    (b) Select input 2; Juli@ coax out → J305 (48 kHz): LED1 lights. Scope J6-7
    (underside joint, ground spring on J6-11; probing sub-procedure): the peak from U301's edges is about
    3.6–3.8 V in our model; fit R308 = 150 Ω if it goes above about 4.1 V
    ([coax input](coax-board.md#coax-input-isolated)).
    (c) Scope J304 with a 75 Ω load (or the cable into the Juli@): about 0.5 Vpp, about
    1 Vpp with no load, edges of several nanoseconds after T301; also look for the coax
    input's edges coupling through (a few tens of millivolts; our estimate). Use the
    probe's ground spring on J304's sleeve, not the long lead; the scope's ground then
    joins the isolated side to the scope's earth, so unclip it after the measurement.
    (d) **Crosstalk with both boards:** repeat the J6-1 spike check of step 11 with both
    outputs running; scope J6-7 the same way; our model says the other row adds under
    0.1 V. With input 1 from the VT1708S (asynchronous), watch the receiver error counts
    over a few minutes.
13. **Juli@ recording loop and clock mode:** J304 → Juli@ coax in, 48 kHz (the Juli@
    runs all its streams at one shared rate). Record (i) input 2 from the Juli@ coax
    out, (ii) input 1 from the VT1708S optical out at 44.1 and 96 kHz, (iii) input 3
    (the test generator). Do each once with the Juli@ on its internal clock and once
    with `Multi Track Internal Clock` = `IEC958 In`; look for dropped or repeated
    samples; keep whichever records cleanly ([section 1](#test-setup-now)). The
    recording is the played signal **resampled**, not a sample-identical copy: check
    tone frequency, level and THD+N (as `selftest.py` does), not bit equality.
    2026-12-04, (iii) done with only the coax board's output wired (J302/J304 → Juli@
    coax in): 1 kHz sine `W` 1 at `L` 20, source 44.1 kHz +150 ppm. Internal clock:
    no recording possible (section 1). `IEC958 In`: AK4114 locked, channel status
    consumer PCM 48 kHz 24-bit, no parity, V-bit or CRC errors; 3 s at 48 kHz
    recorded: 1000.113 Hz (expected 1000.150 Hz × (1 − 37.6 ppm) = 1000.112 Hz),
    −20.99 dBFS, L = R exactly, no dropped or repeated samples. Then a 48 min soak
    (noise, sines 20 Hz–21 kHz at 0 to −120 dB, sweeps, source rate changes): the
    recording equals the FPGA's output stream bit for bit, 138 million stereo samples,
    no receiver error ([max1000/README.md](../max1000/README.md#hardware-results-2026-11-30),
    "Coax output soak test"). (i) and (ii) still open.
14. **Swap rows:** unplug USB; swap the boards at the KK ends (optical board on W301,
    coax board on W201), holding header and housing, not the wires; check that each KK
    housing covers all six header pins with its ramp on the header's wall, and that
    both J6-end housings are still fully seated; plug in USB. Repeat step 11 with input 2 and step 12(b) with
    input 1: both rows behave the same. Swap back.

**Later: control module U401** (the build has the control port since 2026-12-04)

15. First the XIAO alone on its USB-C: the mock-FPGA firmware runs and its web page is
    reachable ([control-design.md](control-design.md#11-testing)). Then, with both boards
    unpowered: W401 from the J2-3, J2-4 and J2-11 socket pins to U401; J2-3 and J2-4 not
    shorted to each other or to J2-2, J2-5, J2-11; about 1 kΩ from J2-3 to XIAO D5 and from
    J2-4 to XIAO D4; J2-11 to the XIAO's GND ≈ 0 Ω; nothing to the XIAO's 3V3 or 5V pads.
    Powered (either order): idle high on J2-3 and J2-4; the XIAO receives status records;
    the commands it sends show in the accepted counter of the USB status record; on the
    scope, 3.3 V UART frames at 1 Mbaud.

**Scope points**

| Point | Expect |
|---|---|
| J201-1 / U201 Vout ([optical board](optical-board.md#tests-on-the-host)) | 3.3 V logic from U201 (VOH ≥ 2.1 V), clean edges ≤ 20 ns |
| J301-1 / U301 OUT ([coax board](coax-board.md#tests-on-the-host)) | rail-to-rail 3.3 V logic, edges ≈ 1.5 ns at U301; about 3.6–3.8 V peak at the FPGA pin, see step 12 |
| J6-1 and J6-7 at the underside joints (`spdif_in1`, `spdif_in2`) | the inputs as above, plus crosstalk spikes of about +0.3 to +0.45 V / −0.15 V, 1 ns, at output edges |
| J6-3 and J6-9 at the underside joints (`spdif_out1`, `spdif_out2`) | both outputs, the same 3.3 V square wave straight from the pins |
| U202 Vin (optical board) | the output stream; ringing from the cable, damped by R201 to within −0.5 … 3.8 V (about 3.3 V peak in our model) |
| J304 tip to sleeve (coax board) | ≈ 0.49 Vpp into 75 Ω, centred on 0 V |
| J2-3, J2-4 (control UART, later) | idle 3.3 V; 1 Mbaud 8N1 frames, edges a few tens of ns (R401/R402) |

## 6. Planned: control module (XIAO ESP32C6)

Status: **planned, not built.** The board is in hand (not connected). Why and how it
controls the EQ: [control-design.md](control-design.md). The pin data of the XIAO are
from the Seeed wiki (read 2026-12-03); the hookup is our own design (**unverified**).
The FPGA side (the second command port on J2-3/J2-4) is in the build since 2026-12-04
and tested in simulation only; nothing is wired to it yet.

### XIAO top view

![XIAO ESP32C6 seen from above, USB-C up: pads D0 to D6 down the left edge, 5V, GND, 3V3 and D10 to D7 down the right; the UART to the FPGA on D4 (TX) and D5 (RX), GND to J2-11, D6/D7 (UART0) not used, 5V and 3V3 unwired](img/max1000-wiring/xiao-top.svg)

Seen from above with the USB-C connector at the top, the left edge runs D0 (USB end)
to D6 and the right edge 5V, GND, 3V3, D10, D9, D8, D7. The link to the FPGA is on the
**left edge, the 5th and 6th pads from the USB end: D4 (UART1 TX) and D5 (UART1 RX)**;
its ground is the **2nd pad on the right (GND)**. Source: Seeed's front and back pinout
drawing (in `XIAO_ESP32C6_Pinout.xlsx`, read 2026-12-03); pad pitch and row spacing from
Seeed's KiCad footprint `XIAO-ESP32-C6-SMD`. The buttons, LEDs, U.FL connector and
antenna are placed roughly from the same drawing.

### Parts and hookup

| Ref | Part / value | Purpose |
|---|---|---|
| U401 | Seeed Studio XIAO ESP32C6 | web server for the EQ settings, on Wi-Fi; UART to the FPGA |
| R401 | 1 kΩ, at U401 | series, XIAO D4 (GPIO22, UART1 TX) → `ctl_rxd` |
| R402 | 1 kΩ, at U401 | series, `ctl_txd` → XIAO D5 (GPIO23, UART1 RX) |
| W401 | 3-wire cable, short (≤ 200 mm, our choice) | carrier socket pins J2-3, J2-11, J2-4 ↔ U401 |

| W401 wire | MAX1000 | FPGA pin | Signal | At U401 |
|---|---|---|---|---|
| 1 | J2-3 (D8) | PIN_J13 | `ctl_txd`, FPGA → XIAO | R402 → D5 (GPIO23) |
| 2 (middle) | J2-11 | – | GND | GND pad |
| 3 | J2-4 (D9) | PIN_K11 | `ctl_rxd`, XIAO → FPGA | R401 ← D4 (GPIO22) |

- **Why J2-3 and J2-4:** ordinary bank 5 I/O (pad functions in
  [section 2](#mkr-pin-map)), and their neighbours J2-2 and J2-5 are unused,
  so a solder bridge links nothing that matters. Not D11/D12 (resistor links to other
  FPGA pins), not D13/D14 (J2-9 sits next to RESET, J2-10: a bridge from a driven line
  could hold the FPGA unconfigured). J1 stays free for the ADC.
- **Why not the XIAO's D6/D7 (labelled TX/RX):** they are the ESP32-C6's UART0, which
  carries the boot ROM's log after every reset (**unverified**; see
  [control-design.md](control-design.md#2-the-xiao-esp32c6)). UART1 is routed to D4/D5.
- **FPGA pin settings (in the build since 2026-12-04):** `ctl_rxd` 3.3 V Schmitt
  Trigger (hysteresis on a cable input, as the J6 inputs) with the weak pull-up, so the
  line idles high while U401 is missing, unpowered or resetting (the parser also needs
  the `5A` header and the checksum, so noise is rejected and counted). `ctl_txd` 3.3-V
  LVTTL at 4 mA, from a register in the I/O cell: the UART needs no fast edges. Both at
  1 Mbaud, the same rate as the USB port (one transmitter drives both TX pins).
- **R401 / R402** (our estimate): with one board powered and the other not, the powered
  side's output feeds the other side's input clamp; 1 kΩ limits that to about
  (3.3 − 0.6) V / 1 kΩ ≈ 3 mA. They also limit a fight if a pin is ever misassigned, and
  slow the edges (with about 10–20 pF of pin and cable, τ ≈ 10–20 ns, 1–2 % of a 1 Mbaud
  bit), which keeps crosstalk into the S/PDIF lines low. They sit at U401, so
  the carrier gets only wires.
- **Levels:** the ESP32-C6's output high (about 0.8 × 3.3 V = 2.6 V) is far above the
  FPGA's VIH of 1.7 V; the FPGA's output into a CMOS input with no DC load is close to
  3.3 V, above the ESP32-C6's VIH of about 0.75 × 3.3 V = 2.5 V (ESP32-C6 figures
  **unverified**). Both are 3.3 V parts; the ESP32-C6 is not 5 V tolerant.
- **Ground:** J2-11 is the only ground on the MKR headers. W401's GND gets its own wire
  to the J2-11 socket pin. Only the UART's
  return currents flow in it (≤ 3 mA).
- **Power:** U401 runs from its own USB-C (5 V), **never** from the MAX1000: its Wi-Fi
  transmit peaks (a few hundred mA, **unverified**) are not in the
  [budget](#4-33-v-power-budget), and its 3V3 pad is a regulator output that must not
  meet the MAX1000's 3.3 V rail. Leave its 5V and 3V3 pads unwired. During development
  both boards hang on USB ports of the same PC, so their grounds also meet there
  (harmless).
- **Routing and placement:** W401 leaves the carrier sideways on the J2 side, away from
  W201/W301 (Pmod end); the GND wire between the two signals. The XIAO's antenna end
  points away from the MAX1000 and the daughter boards.
- **Connect and disconnect only with both boards unpowered**, as for J6.
- Checklist: [step 15](#5-bring-up-and-test-checklist).

## Sources

Board and FPGA:

- Trenz Electronic, MAX1000 (TEI0001) schematics REV03 (2017-09-07) and REV04
  (2023-01-12): J1/J2/J3/J4/J6, S1 and R24/R25 p.2, banks 2 and 5, the unfitted
  oscillator U6 (CLK_X, C24) and the SDRAM data lines on CLK2/CLK3 p.3, AREF and the
  RESET/nCONFIG network p.4, power p.7, revision table p.8.
  <https://www.trenz-electronic.de/en/>; REV03:
  <https://www.trenz-electronic.de/trenzdownloads/Trenz_Electronic/Modules_and_Module_Carriers/2.5x6.15/TEI0001/REV03/Documents/SCH-TEI0001-03-08-C8.PDF>
- Trenz Electronic, TEI0001 TRM (wiki, v.45, 2025-07-31): dimensions, header
  assembly option, Pmod "2x6 Pins", 1.2 mm PCB, power.
  <https://wiki.trenz-electronic.de/display/PD/TEI0001+TRM>
- Trenz Electronic, TEI0001 dimension drawing (board outline, row spacing 20.32 mm,
  J3/J4 2.54 mm inboard, mounting holes 57.33 mm, J6 position):
  <https://wiki.trenz-electronic.de/download/attachments/3925620/TEI0001-04_OV_PD_DIM.jpg>
- Trenz Electronic, TEI0001 REV04 3D renders, top (silkscreen, header order, J6) and
  bottom (underside):
  <https://shop.trenz-electronic.de/trenzdownloads/Trenz_Electronic/Modules_and_Module_Carriers/2.5x6.15/TEI0001/REV04/Documents/3DT-TEI0001-04.PDF>,
  <https://shop.trenz-electronic.de/trenzdownloads/Trenz_Electronic/Modules_and_Module_Carriers/2.5x6.15/TEI0001/REV04/Documents/3DB-TEI0001-04.PDF>
- Arrow, MAX1000 User Guide (July 2017): MKR headers Figure 12 p.16 and table p.17,
  §3.3.8 Pmod and Figure 13 p.18, LEDs / button / UART pp.13–19, power §3.3.10.
- Arduino MKR pin order (row 1: AREF, A0–A6, D0–D5; row 2: D6–D14, RESET, GND,
  3.3 V, VIN, 5V): MKR Proto Shield V2.0 schematic
  <https://content.arduino.cc/assets/MKRProtoShield_V2.0_sch.pdf>, and the MKR Zero
  CAD files (rows 20.32 mm apart).
- Intel (Altera), MAX 10 FPGA Device Datasheet (2016.05.02; 2018.06.29 copy read for
  Tables 27–28): Table 4 absolute maximum ratings; Table 5 maximum allowed overshoot
  and undershoot; Table 16 pin capacitance; Tables 19–20 I/O levels and
  Schmitt-trigger hysteresis; Tables 27–28 PLL specifications (input duty cycle
  40–60 %; regular I/O period jitter ≤ 650 ps at ≥ 100 MHz, ≤ 75 mUI below;
  single-supply devices: dedicated clock output period jitter ≤ 660 ps at ≥ 100 MHz,
  ≤ 66 mUI below; note 29 on input jitter).
  <https://faculty-web.msoe.edu/johnsontimoj/ELE3510/files3510/m10_datasheet.pdf>
- Intel, MAX 10 Clocking and PLL User Guide UG-M10CLKPLL (2018.06.15): p.11 (normal
  I/O pins cannot drive the PLL input; GCLK inputs), Figure 9 p.16 PLL locations for
  the 10M08, Table 5 p.17 dedicated clock pin to PLL connections, §2.3.7 p.22 clock
  feedback modes (compensated inputs).
  <https://faculty-web.msoe.edu/johnsontimoj/ELE3510/files3510/ug_m10_clkpll.pdf>
- Quartus Prime Lite 25.1std device data for the 10M08SAU169C8G (pad functions,
  including M3's PLL_L_CLKOUTn, N3's DPCLK1, M2's DIFFIO_RX_L21p and K2's
  DIFFIO_RX_L28p, and the pad order on the die; banks, clock pins, I/O standards per
  pin) and test fits: the earlier MKR and Pmod pin sets, and on 2026-12-01 a
  24.576 MHz × 4 PLL fed from H4 (fits, dedicated pin) and from K11, L12, J13, K12
  (Error 176554).
- IBIS model generated by `quartus_eda` (Quartus Prime Lite 25.1std) for the
  10M08SAU169C8G, model `lvttl_rio_d8s2` (3.3-V LVTTL, 8 mA).
- Digilent, Pmod Interface Specification 1.3.1 (2020-10-28): 12-pin layout, pins
  1–6 the upper row, host series resistors and ESD, ~100 mA module current, power pins.
- Sullins drawing 10494 rev D, generic 2-row right-angle female socket, 2.54 mm
  (8.5 mm body, 6.5 mm contact depth).

Daughter boards, cables and connectors: the Sources sections of
[daughter-board-port.md](daughter-board-port.md#sources),
[optical-board.md](optical-board.md#sources) and
[coax-board.md](coax-board.md#sources). The misplug and crosstalk analysis above uses
their PLR135, PLT133 and TLV3501 data.

Control module:

- Seeed Studio, "Getting Started with Seeed Studio XIAO ESP32C6" (wiki, page dated
  2024-08-05, read 2026-12-03): pin map (D0–D10 to GPIO), RF switch GPIO3/GPIO14, power
  and battery notes, size. <https://wiki.seeedstudio.com/xiao_esp32c6_getting_started/>.
  The XIAO schematic and the ESP32-C6 datasheet were not read; the items taken from the
  latter are marked **unverified**.
- Seeed Studio, XIAO ESP32C6 pinout drawing, front and back (image in
  <https://files.seeedstudio.com/wiki/SeeedStudio-XIAO-ESP32C6/res/XIAO_ESP32C6_Pinout.xlsx>,
  read 2026-12-03): physical pad order, buttons, LEDs, U.FL, antenna, back pads.
- Seeed Studio, OPL KiCad library, footprint `XIAO-ESP32-C6-SMD.kicad_mod` (read
  2026-12-03): pad pitch 2.54 mm, rows 16.165 mm apart, first pad 2.88 mm from the
  USB edge. <https://github.com/Seeed-Studio/OPL_Kicad_Library>

Test bed:

- ESI Juli@ manual, specifications page; ESI Juli@ product page (read 2026-12-02):
  coaxial in, coaxial out (max. 192 kHz), optical out (max. 96 kHz)
  <https://www.esi-audio.com/products/julia/>.
- [fpga-room-eq-conversation.md](../fpga-room-eq-conversation.md) Parts 3 and 4 (the
  original wiring plan this document checks and replaces).
