# Optical input and output

**Changed 2026-12-29 (user decision): U201 and U202 go straight onto the Cmod A7's
breadboard, with no daughter board, no header J201 and no cable W201.** The optical input
`spdif_in1` is on **DIP pin 36** (`pio36`, ball W5), the optical output `spdif_out1` on
**DIP pin 39** (`pio39`, ball V5). [On the breadboard](#on-the-breadboard) is what holds now.
The rest of this document describes the daughter board on Pmod JA planned until then: its
module data (pins, ratings, supply, capacitors) still hold, its layout, connector, JA pins
and resistor choices do not.

## On the breadboard

**Fitted 2026-12-29 (user):** both modules in breadboard rows of their own, none of their pins
in a Cmod row; Vcc and GND from the breadboard's rails, 100 nF close to each module, the signal
pins to DIP 36 and 39 by short jumper wires. **Since 2026-12-30** U201 is glued down, R202 (220 Ω)
is fitted between its Vout and DIP 36, and C204 is 22 pF. R201 is not fitted.

**Good for 44.1 and 48 kHz, not for 88.2 and 96 kHz** (2026-12-30, below). The user keeps this
circuit and goes on with 48 kHz, which is what the TV sends; the Pmod and a soldered board may be
tried again later.

**Loopback** (TOSLINK from U202 to U201, 48 kHz, silence), 2026-12-29: the receiver locks. At
first it counted 31 coding errors a second, later 1.5, always in pairs; after the user reseated
the capacitors and wires, none, and `host/selftest.py --input 1 --no-audio --seconds 60` passes. So a
slow trickle of coding errors here means a loose supply wire or capacitor before anything else.

**Sources with their own clock, 2026-12-30** (the test bed's outputs into U201, tones; with the VT1708S
the coax output recorded on the Juli@):

| Rate | VT1708S optical out | Juli@ optical out |
|---|---|---|
| 44.1 kHz | no errors, THD+N about −108 dB | not tried |
| 48 kHz | no errors, −108 to −109 dB (16 bit: −93 dB); the soak below | no errors in 60 s with C204 = 22 pF; before that about 95 errors/s, then no lock |
| 88.2 kHz | **fails:** no lock with a tone; with silence it locks, about 450 errors/s | **fails** |
| 96 kHz | **fails** the same way, about 510 errors/s | **fails**, no lock |
| 192 kHz | silent output (not proof that the mute did it) | not tried |

- The VT1708S's figures were taken with C204 = 10 pF, and were the same with and without R202.
- Both sources fail at the high rates, so the cause is probably U201's side or the cable, not the
  sources: the shortest pulses there are 80 to 90 ns. **Cause not found.**
- After U201 was glued it did not lock at first, or only while its output was touched with a
  multimeter or a wire. With C204 changed from 30 to 10 pF it was stable on the VT1708S; on the Juli@
  it still failed at times while the user tried 10 to 100 pF, and was clean with 22 pF. Why is not
  proven.

**Soak, 2026-12-30, 15:58 to 21:00** (VT1708S at 48 kHz, 997 and 1,499 Hz at −3 dBFS → U201 → resampler,
bypass → coax output → Juli@; R202 220 Ω, C204 22 pF): 5 h 1 min of audio with no click, dropout or
lost sample; no S/PDIF unlock, coding or parity error; no loss of the PLL's lock; 848,514 status
records, none lost. Ten seconds went over the soak's noise limit, by up to 3.2 dB. In all ten both
channels moved together by 4 to 7 ns: the timing between the two clocks, which the limit (made for the
box's own generator) didn't allow for, not a fault in the sound.

**Overnight soak with FIR and EQ on, 2026-12-30 23:24 to 2026-12-31 08:00** (`host/soak.py --optical`; the
same path and tones, now through an 8,192-tap FIR stored in the XIAO and 32 biquads per channel; an hour
steady and an hour of Wi-Fi load in turn; FPGA build 172df19-dirty, XIAO firmware f87c15f):

- **Audio:** 30,930 s (8 h 35 min) checked, no click, dropout or lost sample. The level stayed within
  0.0001 dB, and what was left after taking out the tones was at most −111.7 dBFS (median about −120 dBFS).
- **FPGA:** no S/PDIF unlock, coding or parity error, no saturation, no loss of the PLL's lock and no dip on
  the lock wire; none of 1,450,382 status records lost.
- **The run still ended with FAIL**, for one thing: at 23:35:51, in a quiet hour, the XIAO did not answer
  one status request within 8 s, and the next one took 2.7 s. The XIAO had not restarted (its uptime ran
  on), it lost no FPGA record, and the sound was not affected. Cause not found (Wi-Fi or the XIAO's web
  server). The other 46,659 polls were answered, half of them within 59 ms, the slowest in 7 s. In the hours of load
  2 requests failed, over 1,034 MB fetched.

### Switched off without an input

**Auto idle** (2027-01-01) spares U202's LED. When it is on, the FPGA holds DIP pin 39 low once the
selected input's receiver has been unlocked for one minute without a break, and sends again as soon
as it locks (`rtl/common/idle_off.vhd`, in `eq_board_core`; `G_OPT_OFF_MS`). Silence on a locked
input changes nothing, so pauses never switch it off. Switched on without an input, the minute starts
then; switched off, the output comes back at once. The coax output always runs.

It is **off by default**, in the FPGA after every reset (command `i`, [uart-link.md](uart-link.md#commands))
and on the XIAO until somebody switches it on and saves it: it is a setting like the input
([control-design.md](control-design.md#apply-save-restore-and-mute)). The page has the switch and shows
the output as "on" or "idle"; the status record has both in byte 3, and `host/selftest.py --monitor`
prints `auto idle` and `optical out IDLE`.

Tested on the board 2027-01-01, before it could be switched off: dark 59.99 s after the input's
signal stopped (the VT1708S on input 1), on again with the lock, and the user saw the light go out.

With auto idle on, in a loopback (U202 to U201, input 1) the box locks to its own output, so once that is off it
cannot come back by itself: select input 3, which locks, then input 1 within a minute, with the
cable plugged in.

### Pins, supply and parts

The resistor figures below are our estimates.

| Module pin (looking into the port, pins down) | U201, FCR684205R (receiver, black shutter) | U202, FCR684205T (transmitter, grey shutter) |
|---|---|---|
| Left (3) | Vcc → 3.3 V rail (through L201, optional) | **Vin** ← DIP pin 39 |
| Middle (2) | **GND** | **Vcc** → 3.3 V rail |
| Right (1) | **Vout** → DIP pin 36 | GND |

- **Supply:** the breadboard's 3.3 V rail (row 15, from JA-12), never VU (5 V). GND: the
  breadboard's GND rail. Both modules together ≤ 20 mA.
- **R202 (220 Ω) is fitted since 2026-12-30, R201 is not.** Both are protection only; R202 made no
  difference to the reception. The DIP pins have no series resistor of their own. Never load a
  build that drives DIP pin 36 while U201 is connected: with R202 that would be about 14 mA. U202's low level is
  at most about (15 + 220) Ω × 1.6 mA ≈ 0.38 V (VIL 0.8 V) even if its input is TTL-type; with
  a direct connection about 0.02 V.
- **Capacitors at the module pins, as in the datasheets:** C201 and C202 (100 nF, Vcc to GND)
  and C204 (U201's Vout to GND; 30 pF in the datasheet, 22 pF fitted since 2026-12-30). In each case the two pins are neighbours. C203 is not
  needed: the rail has 10 µF and 100 nF (C503, C504).
- **Mechanics (to check):** each module has three 2 mm pegs made to go through a 1.6 mm board;
  a breadboard has no holes for them, so they have to be cut off flush. Check that the pins
  reach the breadboard's contacts, and support the body: without pegs the pins alone take the
  force of the TOSLINK plug.

Checks and tests: steps 5 and 8–11 of the
[checklist](cmoda7-wiring.md#7-bring-up-and-test-checklist).

## The daughter board planned until 2026-12-29

The TOSLINK input and output of the EQ box: U201 (Cliff FCR684205R receiver) and U202
(Cliff FCR684205T transmitter) on a small perfboard with J201, a 6-way Molex KK header.
U201's output goes to J201-1 (S/PDIF into the FPGA), U202's input comes from J201-3
(S/PDIF out of the FPGA). It connects to Pmod JA's upper row on the Cmod A7 through the
cable W201 ([daughter-board-port.md](daughter-board-port.md)), as input 1.

Status: **dropped 2026-12-29, never built; both modules are in hand** (2026-12-23). They replace the
Everlight PLR135/T9 and PLT133/T10W planned until then. The left-to-right pin order stays
as it was drawn, but the pin rows, bodies and peg holes sit elsewhere, so an older copy
of the layout doesn't fit.

> **The two modules look alike and fit each other's holes, but their pins differ:** the
> middle pin is GND on the FCR684205R and Vcc on the FCR684205T. Tell them apart by the
> part number or the shutter (**R black, T grey**), and mark the board before soldering.
> [What a swap does](#same-body-different-pins).

**Host.** The board needs only the [daughter-board port](daughter-board-port.md#the-port).
Its host is the Digilent Cmod A7-35T, on Pmod JA's upper row
([cmoda7-wiring.md](cmoda7-wiring.md#2-pmod-ja)): JA-1 `spdif_in1` (FPGA ball G17), JA-3
`spdif_out1` (N18), JA-5 GND, JA-6 3.3 V. **Every JA signal pin passes a 200 Ω series
resistor on the Cmod** (schematic R14–R22), and DS181 specifies no hysteresis for
the FPGA's LVCMOS33 inputs (that there is none is **unverified**,
[cmoda7-board.md](cmoda7-board.md)). The figures below (levels, edges,
fault currents) are for this host; the misplug and crosstalk analysis for JA is in
[cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk).

Designators: 2xx for this board and its cable W201 (W201, J201, U201, U202, R201, R202,
L201, C201–C204). The drawings are generated by
[make_svgs.py](img/daughter-boards/make_svgs.py)
(`uv run python docs/img/daughter-boards/make_svgs.py`), with the coax circuit's.

Marks, as in the other wiring docs:

- **Unverified**: no primary source found, or the value is our own design or
  calculation. Check it before relying on it.
- **Our estimate**: our own calculation or model; the assumptions are stated.
- **Corrected**: the conversation record or a user guide says something else; the
  source named says this.
- **Planned**: not built.

## Contents

0. [On the breadboard](#on-the-breadboard) (what holds now)
1. [Layout](#layout)
2. [Schematic](#schematic)
   - [Shared supply](#shared-supply)
   - [Same body, different pins](#same-body-different-pins)
   - [Optical input: FCR684205R](#optical-input-fcr684205r)
   - [Optical output: FCR684205T](#optical-output-fcr684205t)
   - [R201 on the Cmod A7](#r201-on-the-cmod-a7)
3. [Power](#power)
4. [Checks before connecting](#checks-before-connecting)
5. [Tests on the host](#tests-on-the-host)
6. [Sources](#sources)

## Layout

![Optical daughter board: the 6-way cable W201 from Pmod JA's upper row to J201, both cable ends seen end-on, the board layout to scale, and the position-to-pin mapping table](img/daughter-boards/optical-board.svg)

The drawing shows a suggested layout, to scale, seen from the component side, with the
wires on the solder side; positions are in millimetres from the bottom-left corner,
cable edge at the bottom (our layout).

- **Board:** perfboard about 36 × 30 mm (14 × 12 holes at 2.54 mm / 0.1 inch), 1.6 mm
  (0.063 inch) thick for the modules' pegs, FR4, with a separate pad per hole (no
  stripboard). J201 sits at one edge, the two ports on the opposite edge, facing out
  (towards the rear panel later). U201 is on the pin-1 side of J201, U202 on the other.
- **J201:** 1 × 6 Molex KK 254 header (22-23-2061) at the cable edge, pins at y
  6.35 mm, pin 1 at x 24.13 (right) … pin 6 at x 11.43 (left); the friction-lock wall
  towards the board edge; body about 15.2 × 6 mm (check
  the part).
- **Mounting:** three M3 holes (3.2 mm): two in the corners beside J201, one between the
  two modules near the port edge, where plugging in a TOSLINK cable pushes (its centre
  is 3.1 mm from both bodies: a 5.5 mm cap head fits, a 7 mm washer doesn't, and a nut
  only with its flats towards them). On the bench: standoffs as feet. Later: standoffs
  to the enclosure, the ports through the rear panel.
- **U201 and U202, one footprint** (Cliff's datasheets, pp.3 and 7; all from the middle
  pin): three 0.8 mm pin holes in a row at 2.54 mm; three **2.0 mm peg holes**, one
  3.90 mm in front of the middle pin (towards the port) and two 2.10 mm behind the pin
  row, 9.20 mm apart. The body is 11.5 mm wide and 12.0 mm deep, its front 8.50 mm in
  front of the pins; the snout (9.5 × 10.0 mm) sticks out 2.30 mm more. Made for a
  1.6 mm board.
- **Where they sit:** pin rows at y 24.13 mm, middle pins at x 26.67 (U201) and 8.89 mm
  (U202). The body fronts are then 2.15 mm past the board edge and the snouts 4.45 mm,
  so a panel can lie flat against the bodies without touching the board.
- **Drilling:** the modules' pins fall on the 0.1-inch grid; no drilled hole does (the
  offsets are from this layout, "row" and "column" are the board's):

  | Holes | Position on the grid | Drill | Imperial bit |
  |---|---|---|---|
  | 2 corner M3 | centred between four holes | 3.2 mm | 1/8" (3.18 mm) |
  | Middle M3 | midway between two neighbouring holes of a row | 3.2 mm | 1/8" (3.18 mm) |
  | 2 front pegs | in the middle pin's column, almost midway between two holes (1.36 and 1.18 mm) | 2.0 mm | 5/64" (1.98 mm); #46 (2.06 mm) if the peg is tight |
  | **4 rear pegs** | **0.65 mm off an existing hole**: 0.48 mm towards the module's centre line, 0.44 mm towards its pins | 3.5 mm on the existing hole, or 2.0 mm (below) | 9/64" (3.57 mm) on the existing hole, or 5/64" |

  At a rear peg a 2.0 mm bit slips into the existing hole, which is two columns to the
  side of the module's middle pin and one row behind it (away from the port). Either
  drill that hole itself out to **3.5 mm or 9/64"** (recommended; 1/8" is just too
  small): it covers the peg's real position, the rear pegs then sit loose, and the front peg and the soldered pins hold the
  module. About 0.75 mm is left to the nearest wire: check that no copper from the cut
  pads touches it. Or, for a snug fit, fill the hole with epoxy, mark the position from
  the module and drill 2.0 mm.

  Start the front pegs and the M3 holes with a small bit (1/16" or less). Clamp the board
  on scrap wood, and step up to 9/64" through 1/8" at low speed: a large bit grabs in an
  existing hole. Try one module on a scrap corner first, and trust
  the real part over these numbers (the pegs have tolerances of a few tenths of a
  millimetre). Drill before cutting the board to size: the front pegs are 2.45 mm from
  its edge.
- **Panel:** both optical axes are 6.0 mm above the board and 17.78 mm apart. The snout
  starts 1.9 mm above the board. Each module has a 2.5 mm hole in its top ear, 10.0 mm
  above the axis, for a screw through the panel (our reading).
- **Supply parts:** L201 between the 3.3 V pin and U201's Vcc; C201 and C202 straight
  across each module's Vcc and GND pins and C204 across U201's Vout and GND pins, on the
  solder side, well within the datasheets' 7 mm and clear of the pegs, which come
  through the board. **C201 and C204 must be 0805:** they sit end to end on U201's pins,
  and two 1206 parts would overlap. C202 can be 0805 or 1206.
- **Wiring:** J201-5 GND, J201-6 3.3 V. J201-1 → R202 → U201 Vout; J201-3 → R201 →
  U202 Vin. Pins 2 and 4 stay unconnected. C203 (10 µF, suggested) next to J201, + to
  J201-6.
- **Routing:** U201's supply runs from J201-6 (11.43, 6.35) down to the board edge (y
  1.27 mm), along it under J201 (solder side) to x 27.94 mm and up to L201, then
  straight up to U201's Vcc. U202's supply runs from J201-6 to (8.89, 8.89) and up to
  U202's Vcc. GND runs from J201-5 up to the GND rail at y 11.43 mm. C203 sits left of
  J201: + at (6.35, 6.35), wired along y 6.35 to J201-6; − at (6.35, 8.89), straight up
  to the left end of the GND rail; its 5 mm body clears J201 and the corner M3 hole. See
  the drawing. Any equivalent route is fine if no wires cross without a hop, no wire
  passes over the unused J201 pads 2 and 4, R201 sits at U202's Vin and C201, C202
  and C204 stay within 7 mm of their modules.
- **Never mount J201 on the solder side:** the KK housing would then fit only with
  position n on pin 7 − n: the cable's S/PDIF input would meet the board's 3.3 V, its
  GND pin 2 (open), its 3.3 V U201's output through R202, and its S/PDIF output pin 4 (open). No
  damage in our model (the board stays unpowered), but nothing works.

## Schematic

![Optical board schematic: J201-6 (3.3 V) and J201-5 (GND) feed both modules, with C203 (10 µF) across them at J201; the FCR684205R (U201) gets its 3.3 V through L201 (47 µH) with C201 (100 nF), the FCR684205T (U202) straight from J201-6 with C202 (100 nF); U201's Vout has C204 (30 pF) to GND and goes through R202 to J201-1, J201-3 goes through R201 to U202's Vin; JA-1 and JA-3 each pass the Cmod's 200 Ω](img/daughter-boards/optical-io.svg)

| Ref | Part / value | Package suggestion | Purpose |
|---|---|---|---|
| U201 | Cliff FCR684205R (TOSLINK receiver, ORJ-5; black shutter) | through-hole, right-angle | light → 3.3 V logic S/PDIF |
| R202 | 47 Ω (our suggestion; a wire link up to 220 Ω works: [below](#optical-input-fcr684205r)) | 0.25 W through-hole | limits U201's output current if the cable or J201-1 is shorted |
| C204 | 30 pF (27 or 33 pF is as good), C0G | 0805 on the solder side | Vout to GND, asked for by U201's datasheet, within 7 mm of U201 |
| L201 | 47 µH, ≥ 30 mA | radial or axial through-hole (1210 SMD also fine) | supply filter for U201 only; our choice, not in Cliff's datasheet: a wire link also works |
| C201 | 100 nF X7R | 0805 on the solder side, or through-hole MLCC | supply filter / decoupling, within 7 mm of U201 |
| U202 | Cliff FCR684205T (TOSLINK transmitter, OTJ-5; grey shutter) | through-hole, right-angle | 3.3 V logic S/PDIF → light |
| R201 | 220 Ω (our suggestion; its value on the Cmod A7 depends on U202's input current: [R201 on the Cmod A7](#r201-on-the-cmod-a7)) | 0.25 W through-hole, right at Vin | fault current limit for U202's input clamp; damps the cable's ringing behind a driver with no series resistor |
| C202 | 100 nF X7R | 0805/1206 on the solder side, or through-hole MLCC | decoupling, within 7 mm of U202 |
| C203 | 10 µF, 16 V or more, radial aluminium electrolytic (5 mm, 2.0–2.5 mm leads) (**suggested**) | radial, at J201 | shared by both modules; damps the cable's supply loop, as C306 does in the coax input ([coax circuit: power and grounds](coax-board.md#power-and-grounds)) |

Connections:

- **Input:** U201 Vout → R202 → J201-1 → W201 → JA-1 → the Cmod's 200 Ω → G17
  (`spdif_in1`, input 1).
- **Output:** N18 (`spdif_out1`, `DRIVE 8`, `SLEW SLOW`) → the Cmod's 200 Ω → JA-3 →
  W201 → J201-3 → R201 → U202 Vin.
- **3.3 V:** JA-6 → J201-6, with C203 to GND there; from J201-6 through L201 to U201's
  Vcc (C201), and straight to U202's Vcc (C202).
- **GND:** JA-5 → J201-5 → both modules and C201 to C204.

### Shared supply

- **C203 is shared:** it sits at J201, before L201, across the supply of both modules.
- **L201 filters U201 only.** Cliff's datasheet asks just for the 0.1 µF (C201). L201 is
  kept from the circuit of the earlier receiver, Everlight's PLR135 (47 µH and 0.1 µF at
  3 V), because the FCR684205R is the same kind of part: a photodiode with a sensitive
  amplifier. It keeps noise on the 3.3 V rail, the FPGA's and U202's, out of it. The
  corner is 1 / (2π √(47 µH × 100 nF)) ≈ 73 kHz, so ideally it cuts 1 MHz, the lowest
  pulse rate of the 48 kHz output (3-cell preamble pulses), about 190 times (our
  estimate).
- **Don't feed U202 through L201 too.** That saves no part, and it puts U202's switching
  current on U201's supply: if the LED switches U202's whole 10 mA (assumed, the worst
  case) with only C201 and C202 behind L201, up to about 5 mA × 3 cells (0.49 µs) /
  200 nF ≈ 12 mV of ripple (our estimate).
- **C201 and C202 stay separate:** each module needs its own 100 nF within 7 mm.

### Same body, different pins

Looking into the port with the pins down, both modules are numbered 3, 2, 1 from the
left (datasheets, p.3):

| | Left (3) | Middle (2) | Right (1) | Shutter |
|---|---|---|---|---|
| **U201, FCR684205R** (receiver) | Vcc | **GND** | Vout | black |
| **U202, FCR684205T** (transmitter) | Vin | **Vcc** | GND | grey |

Body, pins and pegs are identical, so nothing stops a swap. Then (our estimate):

- **The receiver in U202's place** has 3.3 V on its GND pin and GND on its Vout: the rail
  drives current through the chip's own diodes, limited only by the regulator.
- **The transmitter in U201's place** has 3.3 V on Vin and GND on Vcc: current flows
  through its input clamp, limited only by L201's resistance.

Either is likely to destroy the module. The shutter colours are from the 2023 datasheets
(the 2016 ones don't give them), so go by the part number first if it is printed on the
part.

### Optical input: FCR684205R

Why it works:

- **Supply:** 2.7–5.5 V, so 3.3 V is fine.
- **Into the FPGA through JA:** VOH ≥ 2.4 V and VOL ≤ 0.4 V. The datasheet doesn't say at
  which supply voltage, so that they hold at 3.3 V is **unverified**. The FPGA's LVCMOS33
  input needs VIL ≤ 0.8 V and VIH ≥ 2.0 V (AMD DS181), with no hysteresis specified. R202
  and the 200 Ω carry only the input's leakage and its pull-up's current (`PULLUP` in
  [cmoda7.xdc](../cmoda7/cmoda7.xdc); 90–330 µA at 3.3 V, DS181 Table 3), which raises
  the low level by at most about 330 µA × 247 Ω ≈ 0.08 V. In the datasheets' worst case
  that leaves **0.4 V of margin on the high level and 0.32 V on the low level**, more
  than the crosstalk we expect
  ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)); scope it as in
  [Tests on the host](#tests-on-the-host).
- **Power it from 3.3 V (JA-6), never 5 V:** a 5 V receiver could put about 5 V on JA-1
  (VU on DIP pin 24 is 5 V). From 3.3 V its output can't rise much above its own supply,
  which is also the FPGA's I/O supply. The datasheet gives no rating for the output pin.
- **C204** is the datasheet's "by-pass capacitor (30pF) between GND and Vout", there to
  "avoid loading effect" (p.7, drawn for 5 V). It sits before R202, right at the pins.
- **The edge into the FPGA** (our estimate): the 200 Ω and the pin's capacitance,
  about 5.8 pF (5.2 pF on the die plus 0.5 pF of package in AMD's IBIS model,
  [Sources](#sources)), form a low-pass of 200 Ω × 5.8 pF ≈ 1.2 ns, a little more with
  the Cmod's trace: nothing against U201's edges (up to 25 ns) or the 163 ns cell
  at 48 kHz. It also damps spikes of a nanosecond or so picked up in JA and the cable,
  a rectangular 1 ns spike to 1 − e^(−1/1.2) ≈ 57 % of its height.

**R202 is optional on the Cmod A7.** The Cmod's 200 Ω already protects the FPGA pin, and
the cable is too short to need a termination. R202 only protects U201 if J201-1 or the
cable is shorted. Our estimates, ignoring U201's own output resistance:

| R202 | U201 shorted to GND or 3.3 V | U201 against an FPGA output | Low-level margin | High-level margin |
|---|---|---|---|---|
| wire link | its own limit (not given) | ≈ 15 mA | 0.33 V | 0.4 V |
| 47 Ω (as drawn) | ≤ 70 mA | ≈ 12 mA | 0.32 V | 0.4 V |
| 220 Ω | ≤ 15 mA | ≈ 7 mA | 0.26 V | 0.4 V |

220 Ω protects best and uses the same value as R201; its cost is a slightly weaker hold
on the line against crosstalk, and about 2 ns more delay at the pin.

Limits:

- Rated 0.1–16 Mb/s. S/PDIF runs at 128 × fs cells per second: 96 kHz is 12.3 Mbaud
  (fine), **192 kHz is 24.6 Mbaud, outside the rating**. A 192 kHz test from the
  VT1708S may not be received cleanly (**unverified**); the design mutes 192 kHz
  anyway.
- Pulse-width distortion up to ±20 ns and jitter up to 10 ns (15 ns in the 2016
  datasheet). The receiver core is tested with more, ±25 ns and 15 ns, at 96 kHz
  ([sim/tb/spdif/vunit_cfg.py](../sim/tb/spdif/vunit_cfg.py)).
- Light at the input: −24 to −14.5 dBm. U202 sends −21 to −15 dBm, so the loopback fits.
  Fibre length 0.2 to 20 m: **use a TOSLINK cable of at least 0.2 m.**
- Supply current 2.5 mA typical, 10 mA max. (6 mA typical in the 2016 datasheet).
- Soldering: 260 °C for at most 5 s, twice. Both modules are sensitive to static.

### Optical output: FCR684205T

Why it works at 3.3 V:

- Its supply range is **2.7–5.5 V**, and the datasheet draws 2.7–3.5 V as one of its two
  standard ranges (p.7).
- Its input is TTL-compatible: VIH ≥ 2.0 V, VIL ≤ 0.8 V, with no supply voltage stated.
  The FPGA's LVCMOS33 output drives it through the Cmod's 200 Ω and R201: the high level
  is close to the 3.3 V rail (a TTL input's high-level current is small), the low
  level is the input's own current times about 435 Ω. The datasheet gives no input
  current: [R201 on the Cmod A7](#r201-on-the-cmod-a7).
- Rated DC–16 Mb/s; the output is always 48 kHz (6.1 Mbaud).
- Supply current 4 mA typical, 10 mA max. (5 mA typical in the 2016 datasheet).
- Pulse-width distortion up to ±15 ns (±25 ns in the 2016 datasheet), jitter up to
  15 ns. In the loopback it can add to U201's: ±35 to ±45 ns, against the 163 ns cell at
  48 kHz.

Watch out for:

- **Vin absolute maximum: −0.5 V to Vcc + 0.5 V** (3.8 V at Vcc = 3.3 V; p.3, specified
  as DC). On JA-3 the cable does not overshoot (our estimate): the Cmod's 200 Ω
  terminates it at the source ([below](#r201-on-the-cmod-a7)), and the FPGA's high is at
  most its own I/O supply, the same 3.3 V rail as U202's Vcc. With U202's Vcc off or its
  wire open, the same rating allows only 0.5 V at Vin, and a high Vin would feed U202
  through its input: if U202's Vcc reads low, check W201's 3.3 V contact first.
- **A high Vin turns the LED on** (the datasheet's light measurement ties Vin to Vcc).
  What a floating Vin does is not given. It floats only before configuration (about
  0.1 s while the FPGA loads its flash image: 1.15 MB over 4-bit SPI at 33 MHz, our
  estimate) or under an image that leaves its pin undriven; harmless either way. In
  normal operation the port glows red at about half brightness, because the output
  sends frames (with [auto idle](#switched-off-without-an-input) until a minute without an input).
- **Unverified:** the datasheet's table names no supply voltage, so the light output at
  3.3 V is not known separately. The optical loopback
  ([Tests on the host](#tests-on-the-host)) checks it in practice.

#### R201 on the Cmod A7

Our estimate, **not decided.** R201 (220 Ω) was chosen for a host pin with no series
resistor: to damp the ringing of the unterminated cable at Vin, and to limit the
current through U202's input clamp in a misplug. On JA-3 the Cmod's 200 Ω changes
both, and R201 gains a cost:

- **Ringing: done by the 200 Ω.** The cable sees the FPGA pin (about 14 Ω pulling down
  and 24 Ω pulling up, from AMD's IBIS model;
  [coax-board.md](coax-board.md#coax-output-isolated)) plus 200 Ω, about 220 Ω: twice
  the ≈ 108 Ω of pair B (position 3 with 3.3 V; our earlier cable model). The step
  launched into the cable is 3.3 V × 108 / (220 + 108) ≈ 1.1 V. At the far end, where
  Vin's few picofarads behind R201 look like an open line, it doubles to about 2.2 V,
  and each round trip (about 1 ns for 100 mm) adds a smaller step of the same sign,
  because the source end reflects with +(220 − 108) / (220 + 108) ≈ +0.34: about 2.2,
  2.9, 3.2, 3.25 V, on to 3.3 V. Vin climbs to the rail without overshoot, with or
  without R201. The edge at Vin takes a few nanoseconds: an Elmore time constant of
  224 Ω × (about 7 pF of cable and JA + 5 pF of Vin) + R201 × 5 pF ≈ 2.7 + 1.1 =
  3.8 ns with 220 Ω, 2.7 ns without, nothing against the 163 ns cell (Vin's 5 pF is
  our earlier model's assumption).
- **Clamp current in a misplug: shared with the 200 Ω.** When W201's housing is turned
  round and shifted one or two positions towards JA-6, the board's GND or 3.3 V lands on
  JA-3 and R201's far end on JA-5 or JA-6, and the output pin drives U202's input clamp
  through the 200 Ω and R201
  ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)). With the clamp at
  0.7 V that is (3.3 − 0.7) V / (24 + 200 + R201) Ω: about 5.9 mA with 220 Ω, 11.6 mA
  with a wire link. The datasheet gives no clamp current, so any is outside its rating.
- **The cost: the low level, if Vin draws current.** The datasheet calls the input "TTL
  compatible" and gives no current. If it is a real TTL-type input, or has a pull-up, it
  sources current while it is low; that current flows through R201, the 200 Ω and the
  pin and lifts the low level at Vin. A standard-TTL input draws up to 1.6 mA (our worst
  case; LS-TTL 0.4 mA):

| R201 | Series resistance (pin ≈ 15 Ω + 200 Ω + R201) | Low level at Vin, 1.6 mA | Margin to VIL (0.8 V) | Clamp current in the misplug above |
|---|---|---|---|---|
| 220 Ω (as drawn) | ≈ 435 Ω | ≈ 0.70 V | 0.10 V | ≈ 5.9 mA |
| 100 Ω | ≈ 315 Ω | ≈ 0.50 V | 0.30 V | ≈ 8.0 mA |
| 47 Ω | ≈ 262 Ω | ≈ 0.42 V | 0.38 V | ≈ 9.6 mA |
| wire link | ≈ 215 Ω | ≈ 0.34 V | 0.46 V | ≈ 11.6 mA |

The pin's 15 Ω is the IBIS pull-down near 0 V (typical; at the slow corner the low
level is about 0.02 V higher). **Recommended:** measure U202's input current before
fitting R201 ([Checks before connecting](#checks-before-connecting), item 3). Up to
about 1 mA, fit 220 Ω as drawn (low level at most about 1 mA × 435 Ω ≈ 0.44 V); above
that, a wire link or 47 Ω, which keeps the low level under about 0.42 V even at 1.6 mA,
at the cost of about twice the clamp current in those misplugs.

## Power

All from position 6 (J201-6, the Cmod's JA-6) and back through position 5 (J201-5,
JA-5), except U202's input current, which returns through position 3.

| Load | Current | Source |
|---|---|---|
| U201 FCR684205R | ≤ 10 mA (2.5 typical) | datasheet v2.0, p.4 |
| U202 FCR684205T | ≤ 10 mA (4 typical) | datasheet v2.1, p.4 |
| U202 Vin while low: out of U202, through R201 and the Cmod's 200 Ω into `spdif_out1` | not given; ≤ 1.6 mA if TTL-type (**unverified**); part of U202's 10 mA, not added | [above](#r201-on-the-cmod-a7) |
| **Total** | **≤ 20 mA** from JA-6 | |

JA-6 is the Cmod's own 3.3 V rail (its 0.6 A regulator, which also feeds the FPGA's
I/O; budget in [cmoda7-wiring.md](cmoda7-wiring.md#6-33-v-power-budget)). C203 (10 µF)
and the modules' decoupling charge from that rail at power-up: connect the board only
with the Cmod unpowered ([Connecting the board](daughter-board-port.md#connecting-the-board)).

## Checks before connecting

1. **Parts, before soldering:** U201 is the **R** (black shutter) and U202 the **T**
   (grey shutter); U201 is on J201's pin-1 side. Dry-fit both and check the pegs and the
   pin order from the port ([table](#same-body-different-pins)). J201 mounted on the
   component side, with the friction-lock wall towards the board edge. C203: polarity
   (+ to 3.3 V).
2. **KK test fit:** try a KK housing reversed on J201, and offset by one position, and
   record whether either can be mated; if so, the KK end needs the same care as the
   host end ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)).
3. **While building, before fitting R201: U202's input current.** With U202 on 3.3 V
   (J201-6 and J201-5, from a bench supply, or from the Cmod through W201) and R201 not
   yet fitted, a multimeter on its mA range from U202's Vin to J201-5 reads the current
   Vin sources when it is low. It sets R201 ([R201 on the Cmod A7](#r201-on-the-cmod-a7)).
   Note the value here once measured.
4. **Meter, finished board alone:** J201-5 to U201's **middle** pin and U202's **right**
   pin (seen from the port), J201-6 to U202's **middle** pin and, through L201, U201's
   **left** pin: about 0 Ω each. J201-6 to J201-5 not shorted (the reading climbs as
   C203 charges); J201-1 → R202 → U201 Vout; J201-3 → R201 → U202 Vin; no short (near
   0 Ω) from J201-1 or J201-3 to any other J201 pin, GND or 3.3 V (a diode drop or a few
   kilohms through R202 or R201 is the modules' own inputs and outputs); J201-2 and -4
   open to everything. A bridge from J201-3 to GND or 3.3 V sits before R201 and would
   short the FPGA's output through the Cmod's 200 Ω: about 3.3 V / (200 + 24) Ω ≈ 15 mA
   (our estimate).

These checks are part of the Cmod A7's
[bring-up checklist](cmoda7-wiring.md#7-bring-up-and-test-checklist).

## Tests on the host

Planned, with the board built (the steps are in the Cmod A7's
[checklist](cmoda7-wiring.md#7-bring-up-and-test-checklist)):

1. **First power-up with the board:** USB unplugged, W201's housing in JA's upper row
   with position 1 on JA-1 and all six positions inside the row, the board on its KK
   end ([Connecting the board](daughter-board-port.md#connecting-the-board)). Plug in USB.
   3.3 V at U201's Vcc (after L201) and at U202's Vcc. `uv run python
   host/selftest.py --no-audio` passes (it tests input 3, the generator); U202 then
   carries the 48 kHz output.
2. **U202 Vin** on the scope, ground spring on J201-5 or C202: the edge climbs to about
   3.3 V in a few nanoseconds with no overshoot; the low level as the measured input
   current predicts, well under 0.8 V. Outside −0.5 … 3.8 V, or a low level above about
   0.5 V: change R201 ([above](#r201-on-the-cmod-a7)).
3. **Optical loopback, input 1:** a TOSLINK cable (0.2 m or longer) from U202 to U201;
   `uv run python host/selftest.py --input 1 --no-audio` selects input 1 and checks lock
   and receiver errors. The transmitter sends frames (zeros while muted; with
   [auto idle](#switched-off-without-an-input) select input 3 first), so the
   receiver locks to the design's own 48 kHz output: LD1 lights and the RGB LED turns
   steady green ([cmoda7/README.md](../cmoda7/README.md#leds-and-button)). This proves
   U202, the fibre, U201 and W201 in one go.
4. **Input 1 from the test rig** ([test-rig.md](test-rig.md)): the Juli@'s optical out
   (48 kHz) and the VT1708S (44.1, 48, 88.2 and 96 kHz) into U201, `uv run python
   host/selftest.py --input 1 --no-audio` each time: it must lock, with no lock loss and
   no receiver errors. (Without `--no-audio` it also records the coax output, which
   needs J304 connected to the Juli@.) 192 kHz must mute, so there the
   script's `FAIL: no lock` is the expected result; it is outside U201's rating anyway.
   With the VT1708S the input runs asynchronously to the output, so any crosstalk from
   the output lands at random points of the received signal: watch the error counts over
   a few minutes (`--select 1`, then `--monitor 300`).
5. **Crosstalk at the input:** scope J201-1 (pair A at the board end; the FPGA pin sits
   behind the Cmod's 200 Ω) for spikes at the output's edges. With no hysteresis at
   the FPGA input the datasheets' margins are 0.4 V (high) and 0.32 V (low)
   ([above](#optical-input-fcr684205r));
   model and limits in [cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk).

Scope points:

| Point | Expect |
|---|---|
| J201-1 / U201 Vout | 3.3 V logic from U201 (VOH ≥ 2.4 V, VOL ≤ 0.4 V), clean edges ≤ 25 ns |
| U202 Vin | the output stream, rising to about 3.3 V in a few nanoseconds without overshoot (the Cmod's 200 Ω), within −0.5 … 3.8 V; low level well under 0.8 V |

## Sources

- Cliff FCR684205R datasheet v2.0 (2023-06-29,
  <https://www.cliffuk.co.uk/products/optical/FCR684205R.pdf>): p.3 package, pins,
  ratings and materials, p.4 electrical, p.7 hole layout and capacitors.
- Cliff FCR684205T datasheet v2.1 (2023-07-11,
  <https://www.cliffuk.co.uk/products/optical/FCR684205T.pdf>): the same pages.
- Their v1.0 (2016-07-28), from a distributor: the same dimensions and pin functions;
  differences are named above.
- Everlight PLR135/T9 datasheet DPL-0000025 Rev.8, p.4: the 47 µH and 0.1 µF supply
  filter. (The planned PLR135/T9 and PLT133/T10W were dropped 2026-12-23 for the parts in
  hand; their notes are in git history.)
- Molex KK 254 parts: [daughter-board-port.md](daughter-board-port.md#sources).
- The host: Digilent's Cmod A7 reference manual and schematic (JA's 200 Ω resistors
  R14–R22) and AMD's Artix-7 data sheet DS181 v1.27.1
  (LVCMOS33 levels, Table 3's pull-up current), read 2026-12-06 and listed in
  [cmoda7-board.md](cmoda7-board.md); [cmoda7.xdc](../cmoda7/cmoda7.xdc) (`PULLUP` on
  `spdif_in1`; `DRIVE 8`, `SLEW SLOW` on `spdif_out1`).
- AMD's IBIS model `LVCMOS33_S_8_HR` for the xc7a35tcpg236-1, written by Vivado 2026.2
  (`write_ibis`) on 2026-12-22 (details in [coax-board.md](coax-board.md#sources)): the
  pin's output resistance and capacitance used above.
