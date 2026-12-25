# Power supply

Where the power comes from, and the plan to feed the breadboard's 3.3 V rail from an
AMS1117-3.3 module (U501) on the Cmod A7's VU instead of from Pmod JA. **Started
2026-12-24. Status: planned, not built**; today the rail comes from JA-12.

**Why a dedicated supply** (user, 2026-12-24): to free JA-12 for a possible **display**.
Displays often come with a Pmod connector, and with the rail's wire in JA-12 there is no
easy way to plug one in ([the display](#the-reason-a-display-on-ja)).

**Result of the check:** it works once everything is running, but not wired straight in.

1. **Power-up order.** U501 comes up about 3–4 ms before the FPGA's own 3.3 V. The
   oscillator X501 drives its FPGA pin with no resistor, so it could push current into
   an unpowered pin at every power-up. It needs **R501, 330 Ω**, between X501's output
   and DIP pin 18 ([3](#3-power-up-order)).
2. **Input voltage.** The AMS1117 needs about 4.6 V at its input to be sure of 3.3 V.
   VU is about 4.65 V from a good 5.0 V USB port and less from a weak one, so there is
   almost no margin. **Measure VU first** ([2](#2-is-vu-high-enough)).
3. **The load is no reason to change**, the connector is. The rail needs at most about
   46 mA, and the Cmod's regulator gives 600 mA. Until there is a display, JA-12 is the
   simpler and safer source.
4. **This module has a poor record.** Its Amazon review summary says some units pass the
   input voltage straight through, and that one buyer found 7 of 10 defective. That would
   put about 4.65 V on X501 and the FPGA's pins ([5](#the-module-u501)).

Marks: **unverified** (no primary source found), **our estimate** (our own calculation).
Designators: U501 the module, C502 its output capacitor, R501 X501's output resistor.

## Contents

1. [The supplies](#1-the-supplies)
2. [Is VU high enough?](#2-is-vu-high-enough)
3. [Power-up order](#3-power-up-order)
4. [Other checks](#4-other-checks)
5. [Wiring](#5-wiring)
6. [Bring-up](#6-bring-up)
7. [Open points](#7-open-points)
8. [Sources](#8-sources)

## 1. The supplies

    PC USB 5 V ── D1 (Schottky, on the Cmod) ── VU ──┬── LTC3569 ── 1.0 V, 1.8 V, 3.3 V (VCC3V3)
                                                     │                             ├── FPGA I/O, SRAM, USB chip
                                                     │                             └── JA-6, JA-12
                                                     └── DIP pin 24 ──┬── XIAO 5V pad
                                                                      └── U501 (planned) ── breadboard 3.3 V, row 15

| Rail | Source | Loads |
|---|---|---|
| VU, DIP pin 24 | USB through D1 (PMEG2020EJ) | the Cmod's regulator, the XIAO; planned: U501 |
| VCC3V3 | the Cmod's LTC3569, 0.6 A | FPGA I/O, SRAM, USB chip; the optical board on JA-6 (planned) |
| Breadboard 3.3 V, the row of DIP pin 15 | **today JA-12 (VCC3V3); planned U501** | X501 ≤ 40 mA, the coax input (planned) ≤ 5.2 mA, pin 15's divider 1 mA: **≤ 46 mA** |

The load figures are from
[cmoda7-wiring.md, section 6](cmoda7-wiring.md#6-33-v-power-budget). The **optical board
stays on JA-6**: its 3.3 V comes through its own cable, and its receiver then powers up
and down with the FPGA pin it drives.

**Rail capacitors** (user, 2026-12-24): 10 µF and 100 nF, all ceramic, on each of the
breadboard's two rails: C503 (10 µF) and C504 (100 nF) on 3.3 V, C505 (10 µF) and C506
(100 nF) on the 5 V rail (VU). The wire from JA-12 to the 3.3 V rail was made shorter at
the same time. This was done while looking for the cause of the PLL's lock losses
([control-board.md](control-board.md#rail-results)). With U501, C503 would sit in
parallel with C502 ([4](#4-other-checks)).

### The reason: a display on JA

JA's lower row (JA-7 to JA-12) has four free signal pins (7–10), GND on 11 and 3.3 V on
12: the layout of a 6-pin Pmod. The only thing in it is the rail's wire on JA-12, and
that blocks the connector.

- **Fits once JA-12 is free:** a display with a 6-pin (1 × 6) Pmod connector, plugged into
  the lower row, or on a cable if the optical board's cable in the upper row leaves no
  room (not tried).
- **Does not fit:** a display with a 12-pin (2 × 6) connector. It needs both rows, and
  the upper row is the optical board's.
- **To check when choosing one:** its current (from JA-12, out of the Cmod's 0.6 A), and
  its signal speed through JA's 200 Ω series resistors.
- **Then nothing else may use JA-12:** the enable wire and the reading on DIP pin 16
  suggested below would have to come from JA-6 (the same VCC3V3). The optical board's
  cable W201 plugs in there, so that takes a second wire spliced into W201's position 6;
  a plain jumper in JA-6 works only until the optical board is connected.

## 2. Is VU high enough?

The datasheet gives a dropout of 1.1 V typical and **1.3 V maximum** at 0.8 A, "decreasing
at lower load currents", with no figure for 46 mA ("operates down to 1 V dropout"). So:

- VU ≥ **4.6 V** (3.3 + 1.3): in regulation, by the dropout limit.
- VU ≥ **4.8 V** (3.3 + 1.5): the range in which the datasheet specifies the output.
- Below about 4.3–4.4 V: the output follows VU, about 1.0–1.1 V lower (our estimate).

VU is the USB voltage less D1's drop: 0.26 V typical at 0.1 A, 0.37 V at 1 A (0.43 V
maximum). With about 0.35 V for the Cmod and the XIAO together (our estimate):

| USB voltage at the Cmod | VU | Left for U501 | Expected rail |
|---|---|---|---|
| 5.0 V | ≈ 4.65 V | 1.35 V | 3.3 V, just inside the 1.3 V limit |
| 4.75 V | ≈ 4.4 V | 1.1 V | about 3.3 V, at the typical limit |
| 4.5 V (the manual's minimum) | ≈ 4.15 V | 0.85 V | ≈ 3.05–3.15 V; 2.85 V in the worst case, below X501's 2.97 V minimum |

The XIAO's Wi-Fi bursts (a few hundred mA, **unverified**) pull VU down for a moment.
While U501 is out of regulation those dips go straight to X501's supply. The Cmod's own
regulator is a buck converter that holds 3.3 V down to a VU of about 3.4 V (manual), so
in this respect JA-12 is the better source.

If VU turns out too low, use a regulator with a lower dropout (a few tenths of a volt)
instead of the AMS1117.

## 3. Power-up order

The Cmod starts its rails one after another: 1.0 V first, then 1.8 V, then **3.3 V last**
(schematic sheet 7: 1.0 V enables 1.8 V, which enables 3.3 V). Each step takes about
0.8–1.3 ms, from the LTC3569's 0.75 V/ms soft-start ramp and its 125–240 µs enable
delay. VCC3V3 is therefore up about **3–4 ms after VU** (our estimate). U501 has no
enable pin and follows VU at once.

In between, X501 has power and the FPGA's I/O bank does not. At power-off the order is
not known either: U501's output capacitor can hold the rail up after VCC3V3 has gone.
With JA-12 none of this can happen, because X501 and the bank share one supply.

- **The limit** (AMD DS181): a pin may be at most 0.55 V above its bank's supply, and at
  most 10 mA may flow through its clamp diode, powered or not.
- **X501** sits directly on DIP pin 18. It may take up to 10 ms to start, and the
  datasheet doesn't say what its output does until then. If it goes high, only its own
  output stage limits the current.
- **R501 = 330 Ω** limits it to about (3.3 − 0.5) V / 330 Ω ≈ **8.5 mA**, which puts the
  pin about 0.5 V above its supply: within both limits, but only just (our estimate, from
  the clamp curve in AMD's IBIS model).
- **Its cost:** with 10–15 pF at the pin, R501 slows the 50 MHz edges to a time constant
  of about 3–5 ns, so the clock no longer swings fully in its 10 ns half period: about
  90 % of 3.3 V at 10 pF, 77 % at 15 pF (roughly 0.4 to 2.9 V). At X501's 40 % symmetry
  limit the low level is then about 0.6 V, against the input's 0.8 V limit (our
  estimate). The margin becomes small and slower edges pick up more jitter, which works
  against the usual reason for a separate linear supply. Don't go above 330 Ω.
- **The coax input** (planned), U301 into DIP pin 21, has the same problem: R308 at 47 Ω
  or 150 Ω lets more than 10 mA through. On this rail R308 must be **330 Ω** too.
- **DIP pin 15** is safe: its divider's 2.32 kΩ limits the current to about 1.4 mA.

**Alternative without R501:** a regulator with an **enable pin**, enabled from VCC3V3
(JA-6, as JA-12 is to stay free), so that it starts after it. A low-dropout type would
solve [section 2](#2-is-vu-high-enough) as well, so this is the better choice if the
supply is built for a display. The power-off order would still need checking.

## 4. Other checks

| Check | Result |
|---|---|
| Output voltage | 3.251–3.349 V at 25 °C, 3.201–3.399 V over temperature. X501 takes 2.97–3.63 V: **fine** |
| Against the FPGA's 3.3 V | An input may be up to 0.20 V above its bank's supply in operation (DS181). VCC3V3 reads 3.28 V (±0.05 V), so U501 is at most about 0.12 V above it, 0.17 V with the reading's error: **fine** |
| Current | 46 mA of 1 A: **fine** |
| Minimum load | None: the fixed 3.3 V part is specified from 0 mA (the datasheet's 10 mA minimum is for the adjustable version): **fine** |
| Heat | (4.7 − 3.3) V × 46 mA + 4.7 V × 11 mA ≈ 0.12 W, about 11 °C at 90 °C/W: **fine** |
| USB current | About 15–20 mA more than today, because a linear regulator draws its full load current from VU (our estimate): **fine** |
| Output capacitor | The regulator needs one to be stable. The datasheet guarantees **22 µF solid tantalum** in all conditions, allows smaller ones on a fixed part like this, and says nothing about ceramic. C502 (22 µF tantalum) is the safe choice whatever the module carries. C503 (10 µF ceramic, fitted) in parallel lowers the total series resistance; whether the regulator stays stable with it is not in the datasheet: **check on a scope**, or remove C503 |
| Noise | 0.003 % of the output, about 0.1 mV RMS (10 Hz–10 kHz); at least 60 dB ripple rejection at 120 Hz with 1.5 V across it. Not specified at the frequencies of switching noise, nor near dropout |

**The rail reading changes meaning.** DIP pin 15 would then show U501's output, and
nothing would watch VCC3V3 any more (the XADC can't read it internally). A wire from JA-6
to **DIP pin 16**, which is free and has the same divider, keeps it visible:
`host/selftest.py --sensors` already prints that pin.

**The reading stops at 3.32 V.** Anything above shows as 3.32 V "at the end of the range" and **passes**
the self-test, even 4.7 V. Check this rail with a multimeter.

## 5. Wiring

| From | To |
|---|---|
| DIP pin 24 (VU) | U501 input (VIN) |
| the GND rail (DIP pin 25) | U501 GND |
| U501 output (VOUT) | the row of DIP pin 15 |
| C502, 22 µF tantalum, 10 V or more | U501 output (+) to GND, close to the module |
| X501 pin 8 (VDD) | the 3.3 V rail, C501 (100 nF) beside it; C503 and C504 are on that rail already |
| X501 pins 4 and 1 | the GND rail, as now |
| X501 pin 5 (output) → **R501 330 Ω** → | DIP pin 18, with R501 close to X501 |
| JA-6, by a second wire in W201's position 6 | DIP pin 16, for the VCC3V3 reading (optional) |
| JA-12 | nothing: free for the display |

- **Remove the JA-12 wire from row 15 before connecting U501.** Two regulators must never
  drive the same rail: the one set slightly higher would feed the other's loads,
  including the whole Cmod.
- **X501 has to move.** Its output pin now sits in DIP pin 18's row, where no resistor
  fits. **Neither its output (pin 5) nor its VDD (pin 8), three rows above it, may share a
  row with a Cmod pin.** The Cmod fills rows 1–24, so in today's orientation VDD goes in
  row 25 or later and the output in row 28 or later. With the output in rows 25–27, VDD
  would put 3.3 V straight on DIP pin 22 or 23, or join the rail to VU on pin 24.
- **Mistakes that put too much on the rail** (our estimates): input and output swapped
  gives about 4 V (VU less the chip's internal output-to-input diode), a loose GND wire
  about 3.7 V (VU less the dropout), VU straight on the rail about 4.7 V. X501's limit is
  3.63 V and the FPGA pin's is 3.75 V, so connect GND first and test the module alone.
- Keep row 23, next to VU, empty.

### The module, U501

**HiLetgo AMS1117-3.3 module**, pack of 10, Amazon B01HXU1NQY (the user's; read from the
listing, 2026-12-24, not from the part):

| Item | Listing | Meaning here |
|---|---|---|
| Pins | 3-pin header, printed **GND, OUT, VIN**, OUT in the middle | OUT is next to VIN: a bridge between them puts VU on the rail. Follow the print on the real board |
| Input | "DC 4.2 V–10 V" | 4.2 V is not enough for 3.3 V out: the chip needs up to 1.3 V more than its output ([2](#2-is-vu-high-enough)) |
| Output | 3.3 V, 800 mA | ample |
| Capacitors | C1–C4, by the photo all small ceramics, values not given | no tantalum: **fit C502** |
| LED | D1 with R1 | shows that the module has power, not that its output is right |
| Size | about 8.6 × 12.33 mm | – |

**Failures reported:** Amazon's summary of the reviews (166 ratings, 4.3 stars) says that
some modules "send whatever voltage is plugged in straight through, risking damage to
connected devices", and that one customer "found 7 out of 10 were defective". Here that
means about 4.65 V, above X501's 3.63 V and the FPGA pin's 3.75 V. So test every module
under load before use (step 2 below). That finds the bad ones, but doesn't rule out a
good one failing later, and the self-test would not show it.

## 6. Bring-up

Change wires only with the Cmod's USB unplugged.

1. **Measure VU now**, before changing anything: DIP pin 24 to pin 25, with the audio
   running and the XIAO's web page in use. A multimeter doesn't show Wi-Fi dips; a scope
   does. Go on with the AMS1117 only if VU stays at 4.6 V or more.
2. **The module alone:** VU and GND to U501, C502 fitted, nothing connected to row 15, and
   68 Ω (½ W) from its output to GND as a load of about 49 mA, and a 10 µF ceramic beside
   C502 in place of C503. On a scope, check that the output doesn't oscillate; without a
   scope, leave it out and remove C503 in step 3. Expect 3.25–3.35 V.
   **Above 3.4 V, stop:** recheck the module's pins and its GND; if they are right, the
   module is bad. Leave it running for an hour and measure again, also after a few
   power-ups.
3. **Unplug.** Remove the 68 Ω and the JA-12 wire, move X501 and fit R501. With a meter,
   check that the new rail has no connection to JA-6, JA-12 or DIP pins 22 and 23, and no
   short to GND or VU, and that X501's output reaches DIP pin 18 only through 330 Ω.
4. **Plug in.** Measure the rail with a multimeter, then run
   `uv run python host/selftest.py --sensors`: it passes (the 12 MHz within its limit against
   X501), no lock losses.
5. **On a scope, if possible:** the rail and JA-12 at power-up and power-off, and the
   clock on X501's side of R501. At DIP pin 18 a 10x probe's own 10 pF or so cuts the
   swing to about half and may cost the PLL its lock.
6. **The full self-test** (`uv run python host/selftest.py`), then `--sensors` again after
   an hour with the web page in use, looking for lock losses.

**Going back:** disconnect U501's output from row 15 first, then return the JA-12 wire.
R501 can stay.

## 7. Open points

- Whether to do it at all: only for the display. JA-12 covers today's loads
  ([section 2](#2-is-vu-high-enough) and [3](#3-power-up-order) are the price).
- VU: **4.756 V** on 2026-12-24 (twice the multimeter's reading at the XIAO's divider, so
  ±1 %), about 0.15 V above the 4.6 V needed and better than the estimate in
  [section 2](#2-is-vu-high-enough). The XIAO now shows it all the time
  ([control-board.md](control-board.md#measuring-the-rails)), but not the short Wi-Fi dips,
  which still need a scope.
- The module in hand: its printed pin order against the listing's photo, and the chip's
  marking (the figures here are Advanced Monolithic Systems'; other makers' 1117s may
  differ).
- X501's output before it starts, and the power-off order.
- The final box's 5 V supply. A regulated 5 V supply on VU without D1's drop would leave
  1.7 V for U501. Never connect one while USB is attached (Digilent's warning).

## 8. Sources

- Advanced Monolithic Systems, *AMS1117* data sheet
  (<https://datasheet.octopart.com/AMS1117-3.3-ams-datasheet-31830847.pdf>, read
  2026-12-24): output voltage, dropout, load regulation, quiescent current, ripple rejection,
  noise, output capacitor, thermal resistance, pinout.
- Amazon listing B01HXU1NQY, HiLetgo, the user's printout of 2026-12-24: the module's
  photo, ratings, size and the summary of its reviews.
- Digilent, Cmod A7 schematic rev. C.0, sheet 7 (D1, IC10, the enable chain), and
  reference manual, section 1 (USB 4.5–5.5 V, VU 3.32–5.5 V, VU's use), read again
  2026-12-24. The schematic's own note asks for 4.5–5.5 V on VU, unlike the manual.
- Nexperia, *PMEG2020EH; PMEG2020EJ* data sheet, rev. 04, table 8 (read 2026-12-24): D1's
  forward voltage.
- Analog Devices, LTC3569 data sheet: soft-start ramp and enable delay, from search
  excerpts only (2026-12-24; the PDF would not download), so **unverified**.
- AMD DS181 v1.27.1, tables 1 and 2: input voltage limits and clamp current.
- X501, the 3.3 V loads, the rail reading and the clamp curve:
  [cmoda7-wiring.md](cmoda7-wiring.md); the coax input's R308:
  [coax-board.md](coax-board.md#r308-on-the-cmod-a7).
