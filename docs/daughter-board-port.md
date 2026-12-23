# Daughter-board port and cables

Both daughter boards, the [optical board](optical-board.md) and the
[coax board](coax-board.md), use one interface: a 6-position port at the board's Molex
KK header, and a 4-wire cable (two twisted pairs) from the host to it. This document
defines the port, the two cables W201 and W301, how they meet the host, the Digilent
Cmod A7-35T, and how boards are connected. Status: **planned, not built**, except the
coax board's output side, built and in use since 2026-12-04 (on the Cmod A7 since
2026-12-12, temporarily disconnected since 2026-12-14; [coax-board.md](coax-board.md)).

**Host: the Cmod A7-35T** ([cmoda7-wiring.md](cmoda7-wiring.md)). The two boards meet it
in different places (user decision, 2026-12-12):

- **The optical board on Pmod JA's upper row,** through W201: position n on JA-n (JA-1
  `spdif_in1`, JA-3 `spdif_out1`, JA-5 GND, JA-6 3.3 V). Each JA signal pin passes a
  **200 Ω series resistor** on the Cmod (schematic R14–R22).
- **The coax board on DIP pins 21 and 22,** through W301, whose host end is four single
  contacts in the breadboard: position 1 in the row of DIP pin 21 (`spdif_in2`), 3 in
  the row of DIP pin 22 (`spdif_out2`), 5 in the GND rail (fed from DIP pin 25), 6 in
  the row of DIP pin 15 (the 3.3 V tap fed from JA-12). The DIP pins have **no series
  resistors**, which the coax board's output network needs: through JA's 200 Ω its
  level would drop to about 0.3 Vpp into 75 Ω, below the 0.4 Vpp minimum
  ([coax-board.md](coax-board.md#coax-output-isolated)).
- JA's lower row is unused (JA-12 carries the 3.3 V tap for the oscillator X501 and
  the coax board), so **the boards no longer swap places**: the optical board is
  always input 1 and the coax board input 2; input 3 is the internal test-signal
  generator.

What depends on the host's pins in detail (the misplug currents, the crosstalk margin,
the 3.3 V budget) is in [cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)
and its [section 6](cmoda7-wiring.md#6-33-v-power-budget).

Marks, as in the other wiring docs:

- **Unverified**: no primary source found, or the value is our own design or
  calculation. Check it before relying on it.
- **Our estimate**: our own calculation or model; the assumptions are stated.
- **Corrected**: the conversation record or a user guide says something else; the
  source named says this.
- **Planned**: not built.

## Contents

1. [The port](#the-port)
2. [The cables W201 and W301](#the-cables-w201-and-w301)
3. [Pin mapping through the cables](#pin-mapping-through-the-cables)
4. [Connecting boards](#connecting-boards)
5. [Sources](#sources)

## The port

Each board's KK header carries the port; where each position lands on the Cmod is in
[Pin mapping through the cables](#pin-mapping-through-the-cables).

| Position | Use | Seen from the host |
|---|---|---|
| 1 | S/PDIF from the board (optical: U201 via R202; coax: U301 via R308) | input |
| 2 | unused: no wire, no contact | – |
| 3 | S/PDIF to the board (optical: R201 → U202; coax: R301 → C301 → R302 ‖ T301) | output |
| 4 | unused: no wire, no contact | – |
| 5 | GND | GND |
| 6 | 3.3 V, from the host | 3.3 V supply |

Both boards have the same port, so W201 and W301 carry the same four wires; only their
host ends differ (W201 a 1 × 6 housing for JA, W301 four single contacts for the
breadboard). Both outputs always carry the same stream.

What the Cmod A7 provides ([cmoda7.xdc](../cmoda7/cmoda7.xdc); board facts in
[cmoda7-board.md](cmoda7-board.md)):

- **3.3 V logic** on positions 1 and 3, and **3.3 V on position 6** (JA-6, or the
  breadboard row of DIP pin 15), never 5 V: a 5 V PLR135 would put about 5 V on the
  input pin. VU on DIP pin 24, two rows from the coax board's output, carries 5 V: keep
  the coax board's contacts away from it.
- **The inputs (position 1):** LVCMOS33 with `PULLUP`, which keeps an unplugged input
  from floating. There is no hysteresis (DS181 specifies none; VIL 0.8 V, VIH 2.0 V), so
  the margin against crosstalk rests on clean levels and short, twisted wiring
  ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)). On JA-1 the 200 Ω
  and the pin's ≈ 5.8 pF (AMD's IBIS model) add a ≈ 1.2 ns low-pass
  ([optical-board.md](optical-board.md#optical-input-plr135)).
- **The outputs (position 3):** LVCMOS33, `DRIVE 8`, `SLEW SLOW`, from an OSERDESE2:
  about 14 Ω pulling down and 24 Ω pulling up (IBIS, typical;
  [coax-board.md](coax-board.md#coax-output-isolated)). On JA-3 the 200 Ω follows,
  which terminates W201 at its source and limits a short to about 15 mA
  ([optical-board.md](optical-board.md#r201-on-the-cmod-a7)); DIP pin 22 drives W301
  directly, as the coax board's output network needs.
- **Positions 2 and 4:** no wire and no contact in either cable. On JA, JA-2 and JA-4
  are not in the design (inputs with the bitstream's default weak pull-down); the
  misplug analysis assumes they stay undriven.
- **Supply:** up to 22 mA for the optical board from JA-6 and about 5 mA for the coax
  board from the 3.3 V tap, plus the output pins' current from the FPGA's I/O supply
  (about ±5.8 mA into the coax output network; up to 1.6 mA into U202's input if it is
  TTL-type), all from the Cmod's 0.6 A 3.3 V regulator
  ([cmoda7-wiring.md](cmoda7-wiring.md#6-33-v-power-budget)).
- **Why S/PDIF in on position 1 and out on 3** (the 2026-12-02 choice): with the
  output on position 4 instead, a one-position shift towards pin 1 would put a board's
  GND on the output pin and its 3.3 V on the host's GND. On a pin with no series
  resistor, such as DIP pin 22, that is the pin's short-circuit current, about
  29–53 mA in the IBIS model (our reading), several times its 8 mA setting; on JA-3 the
  200 Ω would hold it to about 15 mA. A shift can happen at W201's host end and at the
  KK end of either cable.

## The cables W201 and W301

The drawings of the two boards show the cables:
[optical-board.svg](img/daughter-boards/optical-board.svg) in the
[optical board layout](optical-board.md#layout) (W201, JA, J201) and
[coax-board.svg](img/daughter-boards/coax-board.svg) in the
[coax board layout](coax-board.md#layout) (W301, the breadboard, J301).

| Ref | Part | Note |
|---|---|---|
| W201 | **Optical board cable** (JA's upper row to J201). Four stranded wires, 26 AWG (28 AWG also fine), PVC about 1 mm across, as **two twisted pairs**: pair A = position 1 (S/PDIF in, `spdif_in1`, yellow) with position 5 (GND, black); pair B = position 3 (S/PDIF out, `spdif_out1`, blue) with position 6 (3.3 V, red) (colours our choice). Length **100 mm** between the housings (50–100 mm recommended; 150 mm at most). About one full twist per 10–15 mm, the two pairs with different lay lengths; the wires paired (1 with 5, 3 with 6) right where they leave each housing. Positions 2 and 4: no wire, no contact. | Host end: Pololu 1905 (1 × 6, 0.1-inch crimp housing) with Pololu 1931 male crimp pins (22–28 AWG) in positions 1, 3, 5, 6. Board end: Molex KK 254 housing 22-01-3067 (2695 series, polarized, friction lock) with 08-50-0114 female crimp terminals (2759 series, 22–30 AWG, tin) in positions 1, 3, 5, 6. |
| W301 | **Coax board cable** (the breadboard to J301): the same wires, pairs (`spdif_in2`, `spdif_out2`), length and board end as W201. | Host end: four single contacts for the breadboard, one per wire, the pairs twisted up to the breadboard (planned: W301's 1 × 6 housing re-pinned into 1 × 1 housings, or a cable of its own; [cmoda7-wiring.md](cmoda7-wiring.md#4-the-coax-board-on-dip-pins-21-and-22)). Board end as W201. |
| J201 | Molex KK 254 6-way vertical friction-lock header 22-23-2061 (6373 series), 2.54 mm, on the optical board; check that the part ordered has the friction-lock wall | was a 2 × 6 shrouded header |
| J301 | same part as J201, on the coax board | was a 2 × 6 shrouded header |

Why each end:

- **W201's host end, a 1 × 6 crimp housing with male pins:** it sits in JA's upper row,
  beside the wire on JA-12 in the lower row (2.54 mm apart, so the housing may be at
  most 2.54 mm thick); no adapter; male pins of the Pmod size (0.64 mm square) go
  straight into JA's female contacts (check that the pins seat fully). Such housings
  are made for the 0.1-inch grid and sit side by side on 2-row headers in common use
  (our reading); Pololu does not state the width: **unverified**, check that it sits
  beside the JA-12 wire without force (the Cmod A7's
  [checklist](cmoda7-wiring.md#7-bring-up-and-test-checklist)).
- **No key at JA** (the host end is unkeyed by the user's 2026-12-03 decision): a
  1 × 6 housing can go in turned round, shifted along the row, or into the lower row:
  see
  [cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk).
- **W301's host end, single contacts:** a 1 × 6 housing would not go into the
  breadboard as one piece: its six positions would land in six neighbouring rows,
  DIP pin 24's VU among them ([cmoda7-wiring.md](cmoda7-wiring.md#4-the-coax-board-on-dip-pins-21-and-22)).
- **Board end, Molex KK 254:** polarized (the housing's ramp fits the header's
  friction-lock wall only one way, if the parts really block a reversed housing:
  **unverified**, test-fit as in the boards' checks before connecting) and held by a friction lock, not a positive
  latch; the header's 2.54 mm pins fit perfboard. The board end is where boards are
  connected and disconnected, so it is the most-mated interface; it can be misplugged
  too ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)).
- **Twisted pairs instead of flat ribbon:** a flat cable puts the output inside the
  input's return loop. In our earlier cable model (for a host pin with no series
  resistor, 2026-12-03) a flat ribbon gave spikes of about 0.8 V on the input at
  100 mm, twisted pairs 0.3–0.4 V; the Cmod's inputs have no hysteresis, so this
  matters more there ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)).
  Also, 1.27 mm ribbon does not match the 2.54 mm crimp positions.
- **Not chosen:** a 1-row IDC socket on a 1 × 6 ribbon (its body is about 5–6 mm thick,
  too thick beside the JA-12 wire, and it is female, needing a gender changer); a KK 254
  housing straight on JA (the friction-lock ramp makes it thicker than 2.54 mm, and it
  is female). Digilent's Pmod cables (2 × 6 ribbon and 12-to-dual-6 cable, checked
  2026-12-01) are ribbon cables with female ends and are not used.
- **Fallback** if the Pololu housing does not sit beside the JA-12 wire: a 1 × 6,
  2.54 mm male–male header (A201, double-ended pins) left in JA's upper row, with a
  1 × 6 female crimp housing of a documented 2.54 mm width on it (Harwin M20-1060600
  with M20-1180042 contacts; 2.54 mm wide per distributor data). A201 sitting shifted
  in JA adds to a housing shift and gives the same set of placements.

Mechanics on the Cmod A7 (our estimates):

- JA is the 2 × 6 right-angle female socket at the Cmod's top end (manual, section 9);
  the Cmod sits in the breadboard. W201's housing goes in the upper row, the row away
  from the board ([cmoda7-wiring.md](cmoda7-wiring.md#2-pmod-ja)); the lower row
  carries only the wire on JA-12. Position 1 is at the **right-hand end seen from
  outside** (looking into JA's opening, Cmod component side up; Digilent's Pmod drawing
  puts pin 1 at the top right), i.e. on JA-1. That corner comes from Digilent's drawing
  and is not checked on the board: mark position 1 on the housing (Pololu housings
  carry a triangle; add paint) and the JA-1 end on the Cmod.
- **Leave W201's housing in JA, and W301's contacts in their rows.** Boards are
  connected and disconnected at the KK end. Label the KK end of W201 "IN 1" and of
  W301 "IN 2", the input number of each board.
- **Strain relief:** only the friction of four 0.64 mm pins in JA holds W201's housing,
  and one breadboard contact each W301 wire, while the KK friction lock takes a few
  newtons to release, so a pull at the KK end can draw a contact partly out or tilt it
  unseen. Tie both cables down about 10–20 mm from their host ends, to the breadboard
  or whatever it stands on, with a little slack between the tie and the host end. When
  unplugging, hold the KK header and the housing, not the wires.
- **Length:** 100 mm (50–100 mm recommended; at most 150 mm). On the bench the optical
  board sits beyond the Cmod's JA end and the coax board beside the breadboard near DIP
  pins 21 and 22, cable edges facing the Cmod. Later both boards stand along the rear
  panel.
- **Crimping:** Pololu pins with Pololu 1928 (16–28 AWG) or an equivalent 0.1-inch
  "Dupont" ratchet crimper whose die crimps the full length of the wire barrel; not
  Pololu 1929, which by Pololu's own page does not crimp the full barrel of these
  pins. KK 2759 terminals with a Molex or generic KK crimp tool. Tug-test every crimp
  and check continuity with the wire flexed at the crimp: a half-crimped barrel gives
  an intermittent contact that shows up as receiver errors.

Checking a cable, unplugged: position n at the host end reaches KK position n for
n = 1, 3, 5, 6 (about 0 Ω, and steady while each wire is flexed at its crimps);
positions 2 and 4 empty at both ends; no two wires connected; pairs A (1 with 5) and B
(3 with 6) twisted; position 1 marked on W201's host-end housing; the KK ends labelled
IN 1 (W201) and IN 2 (W301).

## Pin mapping through the cables

- Each cable carries position n of its host end to position n of its KK housing, and
  so to pin n of J201 or J301 (n = 1, 3, 5, 6; positions 2 and 4 are empty at both
  ends). So **J201 pin n and J301 pin n are position n**.
- On the Cmod A7:

  | Position | Optical board (W201): Cmod A7, JA | Coax board (W301): Cmod A7, breadboard | Wire | J201 / J301 | Optical board | Coax board |
  |---|---|---|---|---|---|---|
  | 1 | JA-1 → 200 Ω → G17, `spdif_in1` | row of DIP pin 21 (N1), `spdif_in2` | yellow, pair A | pin 1 | ← R202 ← U201 Vout | ← R308 ← U301 OUT |
  | 2 | JA-2 (G19), unused | – | none | pin 2 | open | open |
  | 3 | JA-3 ← 200 Ω ← N18, `spdif_out1` | row of DIP pin 22 (N2), `spdif_out2` | blue, pair B | pin 3 | → R201 → U202 Vin | → R301 → C301 → R302 ‖ T301 |
  | 4 | JA-4 (L18), unused | – | none | pin 4 | open | open |
  | 5 | JA-5, GND | GND rail (fed from DIP pin 25) | black, pair A | pin 5 | GND | GND |
  | 6 | JA-6, 3.3 V | row of DIP pin 15 (3.3 V from JA-12) | red, pair B | pin 6 | L201 → U201; U202 Vcc; C203 | U301 V+, R305, C305, C306 |

- **Orientation:** W201's housing goes into JA with position 1 on the right seen from
  outside (on JA-1). At the KK end: J201 or J301 seen from above with the ports or
  terminals away from you has pin 1 on the right, so the header reads like JA's upper
  row seen from outside (6 … 1). The KK housing fits only one way (ramp against the
  header's wall).
- **Pairing at the housings:** position 1 (yellow) crosses over to pair with position 5
  (black), routed behind the housing, away from blue; position 3 (blue) pairs with 6
  (red). Form both pairs right where the wires leave each housing, and take the wires
  out of W201's host-end housing straight. In our earlier cable model, which wire pairs
  with which mattered more than the twist rate
  ([cmoda7-wiring.md](cmoda7-wiring.md#5-misplugging-and-crosstalk)).

## Connecting boards

1. Unplug the Cmod's USB first (it also powers the XIAO through VU). Never connect or
   disconnect a board, at either end, while the Cmod is powered: C306, C203 and the
   modules' capacitors would load the 3.3 V rail live, a housing going in at an angle
   passes through misplug positions, and a breadboard contact on its way in can touch a
   neighbouring row (VU, 5 V, is two rows from DIP pin 22).
2. Leave W201's housing in JA (upper row, position 1 on the marked JA-1 end) and
   W301's contacts in their rows; connect and disconnect the boards at the KK end. The
   optical board (W201) is input 1, the coax board (W301) input 2.
3. Before every power-up after any board change: all six positions of W201's housing
   inside JA's upper row, position 1 on JA-1 (nothing hangs past either end of JA);
   W301's contacts in the rows of DIP pins 21 (position 1) and 22 (3), the GND rail (5)
   and the row of DIP pin 15 (6), with DIP pin 23's row empty; each KK housing covering
   all six header pins with its ramp on the header's wall.
4. Plug in USB. The image is the same for any arrangement; select the input you want
   (command `I` 1, 2 or 3, e.g. `uv run python host/selftest.py --select 1`;
   [uart-link.md](uart-link.md#commands)).

## Sources

- Pololu 1905 (0.1-inch crimp connector housing, 1 × 6) and Pololu 1931 (male crimp
  pins for 0.1-inch housings, 22–28 AWG) product pages, read 2026-12-03; the housing
  width is not stated there. Pololu 1929 crimping tool page, read 2026-12-03: it "does
  not crimp the full extent of the wire barrel" on the 0.1-inch housing pins, and
  Pololu 1928 (16–28 AWG) can.
- Harwin M20-1060600 (1 × 6 female crimp housing, 2.54 mm wide per the RS and
  datasheets.com listings; contacts M20-1180042), read 2026-12-03 (fallback only).
- Molex KK 254: housing 22-01-3067 (2695 series, friction ramp and polarizing ribs),
  terminal 08-50-0114 (2759 series, 22–30 AWG), header 22-23-2061 (6373 series; the
  6-way 6410-series headers are 22-27-2061 and 22-29-2061, our reading);
  distributor listings and the Molex part page, read 2026-12-03 (dimensions not read:
  check the parts).
- Digilent, Pmod Interface Specification 1.3.1 (2020-10-28): 12-pin layout, pins
  1–6 the upper row, host series resistors and ESD, ~100 mA module current, power pins.
- Digilent, Cmod A7 reference manual (section 9, Pmod JA, Figure 9.1) and schematic
  (JA's 200 Ω resistors R14–R22; DIP pins without series resistors), read 2026-12-06
  and 2026-12-11, listed in [cmoda7-board.md](cmoda7-board.md); AMD DS181 (LVCMOS33
  levels); [cmoda7.xdc](../cmoda7/cmoda7.xdc) (pin settings).
- AMD's IBIS model `LVCMOS33_S_8_HR` for the xc7a35tcpg236-1, written by Vivado 2026.2
  on 2026-12-22: [coax-board.md](coax-board.md#sources).
- Digilent Pmod cables (listings read 2026-12-01; not used): Pmod Cable Kit 12-pin,
  240-021-2 (Trenz article 26742,
  <https://www.trenz-electronic.de/en/Pmod-Cable-Kit-12-pin/26742>); 2x6 Pin Cable,
  240-109 (Trenz article 24450).
