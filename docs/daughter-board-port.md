# Daughter-board port and cables

Both daughter boards, the [optical board](optical-board.md) and the
[coax board](coax-board.md), use one interface: a 6-position port, which the host FPGA
board provides on each row of a 12-pin Pmod socket, and a 4-wire cable (two twisted
pairs) between that socket and the board's Molex KK header. This document defines the
port, the two identical cables W201 and W301, and how boards are connected and
swapped. Status: **planned, not built** (the coax output was wired up for the
2026-12-04 soak test).

What depends on the host stays in the host's document: which FPGA pins, the misplug
currents and the crosstalk margin. Today the host is the MAX1000, whose Pmod socket is
J6 ([max1000-wiring.md](max1000-wiring.md#3-pmod-header-j6-misplugging-and-crosstalk));
"J6" below means that socket, or the Pmod socket of whichever host is in use. The next
host is the Digilent Cmod A7-35T ([cmod-a7-transition.md](cmod-a7-transition.md)).
Moved out of max1000-wiring.md on 2026-12-06.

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
4. [Connecting and swapping boards](#connecting-and-swapping-boards)
5. [Sources](#sources)

## The port

Each row of the host's 12-pin Pmod socket is one port (row 1: socket pins 1–6, row 2:
pins 7–12, pin n + 6 being position n of row 2):

| Position | Use | Seen from the host |
|---|---|---|
| 1 | S/PDIF from the board (optical: U201 via R202; coax: U301 via R308) | input |
| 2 | unused: no wire, no contact | undriven input |
| 3 | S/PDIF to the board (optical: R201 → U202; coax: R301 → C301 → R302 ‖ T301) | output |
| 4 | unused: no wire, no contact | undriven input |
| 5 | GND | GND |
| 6 | 3.3 V, from the host | 3.3 V supply |

Both rows have the same pinout, so either board works on either row; only the input
number changes. Default: the optical board on row 1 (input 1), the coax board on row 2
(input 2). Both outputs always carry the same stream.

What a host has to provide (taken from the MAX1000 design; each host's document checks
it):

- **3.3 V logic** on positions 1 and 3; never a 5 V supply on position 6 (a 5 V
  PLR135 would put about 5 V on the host's input pin).
- **The input (position 1):** ideally with hysteresis. The MAX1000 uses its Schmitt
  trigger input; its margin against the crosstalk spike from position 3 (about
  0.3–0.45 V in the MAX1000 model) rests on it
  ([Signal integrity and crosstalk](max1000-wiring.md#signal-integrity-and-crosstalk)).
  A weak pull-up keeps an unplugged input from floating.
- **The output (position 3):** push-pull with a low output resistance. The coax
  board's output level and 75 Ω source impedance assume about 35 Ω (the MAX 10 pin at
  8 mA); a host with series resistors on its Pmod pins (the Pmod specification
  recommends 200 Ω) needs a new R301/R302 pair ([coax output](coax-board.md#coax-output-isolated)).
- **Positions 2 and 4** left as undriven inputs: the misplug analysis assumes it.
- **Supply:** up to 22 mA per row for the optical board, about 5 mA for the coax board,
  plus the output pin's current (about ±5.6 mA into the coax network).
- **Why S/PDIF in on position 1 and out on 3** (the 2026-12-02 choice): with the
  output on position 4 instead, a one-position shift towards pin 1 puts a board's GND
  on the output pin and its 3.3 V on board GND: on the MAX1000 about 55–100 mA out of
  the FPGA pin (2–4 × its ±25 mA limit;
  [Misplugging at J6](max1000-wiring.md#misplugging-at-j6)).

## The cables W201 and W301

The drawings of the two boards show the cables:
[optical-board.svg](img/max1000-wiring/optical-board.svg) in the
[optical board layout](optical-board.md#layout) (W201, J201) and
[coax-board.svg](img/max1000-wiring/coax-board.svg) in the
[coax board layout](coax-board.md#layout) (W301, J301).

| Ref | Part | Note |
|---|---|---|
| W201 | **Row-1 cable** (default: to the optical board). Four stranded wires, 26 AWG (28 AWG also fine), PVC about 1 mm across, as **two twisted pairs**: pair A = position 1 (S/PDIF in, `spdif_in1`/`spdif_in2`, yellow) with position 5 (GND, black); pair B = position 3 (S/PDIF out, `spdif_out1`/`spdif_out2`, blue) with position 6 (3.3 V, red) (colours our choice). Length **100 mm** between the housings (50–100 mm recommended; 150 mm at most, then check the overshoot as in step 10 of the MAX1000 [checklist](max1000-wiring.md#5-bring-up-and-test-checklist)). About one full twist per 10–15 mm, the two pairs with different lay lengths; the wires paired (1 with 5, 3 with 6) right where they leave each housing. Positions 2 and 4: no wire, no contact. | J6 end: Pololu 1905 (1 × 6, 0.1-inch crimp housing) with Pololu 1931 male crimp pins (22–28 AWG) in positions 1, 3, 5, 6. Board end: Molex KK 254 housing 22-01-3067 (2695 series, polarized, friction lock) with 08-50-0114 female crimp terminals (2759 series, 22–30 AWG, tin) in positions 1, 3, 5, 6. |
| W301 | **Row-2 cable** (default: to the coax board). **Identical to W201.** | as W201 |
| J201 | Molex KK 254 6-way vertical friction-lock header 22-23-2061 (6373 series), 2.54 mm, on the optical board; check that the part ordered has the friction-lock wall | was a 2 × 6 shrouded header |
| J301 | same part as J201, on the coax board | was a 2 × 6 shrouded header |

Why each end:

- **J6 end, 1 × 6 crimp housing with male pins:** two of them sit side by side in J6's
  two rows (2.54 mm apart, so each housing may be at most 2.54 mm thick); no adapter;
  male pins of the Pmod size (0.64 mm square) go straight into J6's contacts (J6
  contact depth 6.5 mm; check that the pins seat fully). Such housings are made for
  the 0.1-inch grid and sit side by side on 2-row headers in common use (our reading);
  Pololu does not state the width: **unverified**, check that two sit side by side in
  J6 without force (step 4 of the MAX1000 [checklist](max1000-wiring.md#5-bring-up-and-test-checklist)).
- **No key at J6** (user decision): a 1 × 6 housing can go into either row (both fine
  by design), turned round, or shifted along the row: see
  [Misplugging at J6](max1000-wiring.md#misplugging-at-j6).
- **Board end, Molex KK 254:** polarized (the housing's ramp fits the header's
  friction-lock wall only one way, if the parts really block a reversed housing:
  **unverified**, test-fit as in the boards' checks before connecting) and held by a friction lock, not a positive
  latch; the header's 2.54 mm pins fit perfboard. The board end is where boards are
  connected and swapped, so it is the most-mated interface; it can be misplugged too
  ([Misplugging at J6](max1000-wiring.md#misplugging-at-j6)).
- **Twisted pairs instead of flat ribbon:** a flat cable puts the output inside the
  input's return loop and fails the crosstalk margin at 100 mm
  ([Signal integrity and crosstalk](max1000-wiring.md#signal-integrity-and-crosstalk)); also, 1.27 mm
  ribbon does not match the 2.54 mm crimp positions.
- **Not chosen:** a 1-row IDC socket on a 1 × 6 ribbon (its body is about 5–6 mm thick,
  so two do not fit side by side, and it is female, needing a gender changer); a KK 254
  housing straight on J6 (the friction-lock ramp makes it thicker than 2.54 mm, and it
  is female). Digilent's Pmod cables (2 × 6 ribbon and 12-to-dual-6 cable, checked
  2026-12-01) are ribbon cables with female ends and are not used.
- **Fallback** if two Pololu housings do not fit side by side: a 2 × 6, 2.54 mm
  male–male header (A201, double-ended pins) left in J6, with two 1 × 6 female crimp
  housings of a documented 2.54 mm width on it (Harwin M20-1060600 with M20-1180042
  contacts; 2.54 mm wide per distributor data). The misplug analysis covers it: A201
  sitting shifted in J6 adds to a housing shift and gives the same set of placements.

Mechanics on the MAX1000 (our estimates):

- The two J6-end housings stick out about 14 mm beyond J6 (J6 ends about 8.9 mm past
  the MAX1000's Pmod edge), at about 12–17 mm above the carrier (the rows are 1.25 mm
  and 3.75 mm above the MAX1000's top surface, which is about 12.2 mm above the carrier;
  **unverified**). Nothing on the carrier may rise there.
- Row-1 housing (W201) in the upper row, row-2 housing (W301) in the lower row;
  position 1 at the **right-hand end seen from outside** (MAX1000 component side up),
  i.e. on J6-1 and J6-7. Mark position 1 on each J6-end housing (Pololu housings carry
  a triangle; add paint) and the J6-1 end on the MAX1000.
- **Leave both J6-end housings in J6.** Boards are connected, disconnected and swapped
  between rows at the KK end: W201 and W301 are identical, so plugging the optical board
  onto W301 and the coax board onto W201 swaps their rows without touching J6. Label the
  KK end of W201 "IN 1" and of W301 "IN 2", so the input number of each board is
  obvious.
- **Strain relief:** only the friction of four 0.64 mm pins in J6 holds each J6-end
  housing, while the KK friction lock takes a few newtons to release and the boards
  sit below J6, so a pull at the KK end can draw a J6-end housing partly out or tilt
  it unseen. Tie both cables down with a cable tie about 10–20 mm beyond the J6-end
  housings, to whatever the boards stand on (or to an extension of the carrier
  perfboard: the carrier itself ends about 2 mm past the MAX1000's Pmod edge), with a
  little slack between the tie and J6. When unplugging, hold the KK header and the
  housing, not the wires.
- **Length:** 100 mm (50–100 mm recommended; at most 150 mm). On the bench both boards
  sit on standoffs beyond the MAX1000's Pmod end, cable edges facing J6, side by side
  (optical about 36 mm wide, coax about 61 mm); 100 mm cables reach. Later both boards
  stand along the rear panel.
- **Crimping:** Pololu pins with Pololu 1928 (16–28 AWG) or an equivalent 0.1-inch
  "Dupont" ratchet crimper whose die crimps the full length of the wire barrel; not
  Pololu 1929, which by Pololu's own page does not crimp the full barrel of these
  pins. KK 2759 terminals with a Molex or generic KK crimp tool. Tug-test every crimp
  and check continuity with the wire flexed at the crimp (step 4 of the MAX1000 checklist): a half-crimped
  barrel gives an intermittent contact that shows up as receiver errors.

## Pin mapping through the cables

- Each cable carries position n of its J6 row to position n of its KK housing, and so
  to pin n of J201 or J301 (n = 1, 3, 5, 6; positions 2 and 4 are empty at both ends).
  So **J201 pin n and J301 pin n are row position n**: J6 pin n on row 1, J6 pin n + 6
  on row 2.
- Both boards, either row:

  | Position | Row 1 (W201 default), MAX1000 pin and ball | Row 2 (W301 default), MAX1000 pin and ball | Wire | J201 / J301 | Optical board | Coax board |
  |---|---|---|---|---|---|---|
  | 1 | J6-1, M3 | J6-7, N3 | yellow, pair A | pin 1 | ← R202 ← U201 Vout | ← R308 ← U301 OUT |
  | 2 | J6-2, L3 | J6-8, N2 | none | pin 2 | open | open |
  | 3 | J6-3, M2 | J6-9, K2 | blue, pair B | pin 3 | → R201 → U202 Vin | → R301 → C301 → R302 ‖ T301 |
  | 4 | J6-4, M1 | J6-10, K1 | none | pin 4 | open | open |
  | 5 | J6-5, GND | J6-11, GND | black, pair A | pin 5 | GND | GND |
  | 6 | J6-6, 3.3 V | J6-12, 3.3 V | red, pair B | pin 6 | L201 → U201; U202 Vcc; C203 | U301 V+, R305, C305, C306 |

- **Orientation:** the J6-end housing goes in with position 1 on the right seen from
  outside (on J6-1 or J6-7). At the KK end: J201 or J301 seen from above with the ports
  or terminals away from you has pin 1 on the right, so the header reads like a J6 row
  seen from outside (6 … 1). The KK housing fits only one way (ramp against the
  header's wall).
- **Pairing at the housings:** position 1 (yellow) crosses over to pair with position 5
  (black), routed behind the housing, away from blue; position 3 (blue) pairs with 6
  (red). Form both pairs right where the wires leave each housing, and take the wires
  out of the J6-end housing straight. Which wire pairs with which matters more than
  the twist rate ([Signal integrity and crosstalk](max1000-wiring.md#signal-integrity-and-crosstalk)).

## Connecting and swapping boards

1. Unplug USB first (or whatever powers the host). Never connect or disconnect a board,
   at either end, while the host is powered: C306, C203 and the modules' capacitors would load the rail
   live, and a housing going in at an angle passes through misplug positions.
2. Leave both J6-end housings in J6 (W201 in row 1, W301 in row 2, position 1 on the
   marked end). Connect, disconnect or swap boards at the KK end: the cables are
   identical, so the board on W201 is input 1 and the board on W301 is input 2.
3. Before every power-up after any board change: check that all six positions of each
   J6-end housing sit inside J6, in one row, position 1 on J6-1 or J6-7 (nothing hangs
   past either end of J6), and that each KK housing covers all six header pins with its
   ramp on the header's wall.
4. Plug in USB. The image is the same for any arrangement; select the input you want.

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
- Digilent Pmod cables (listings read 2026-12-01; not used): Pmod Cable Kit 12-pin,
  240-021-2 (Trenz article 26742,
  <https://www.trenz-electronic.de/en/Pmod-Cable-Kit-12-pin/26742>); 2x6 Pin Cable,
  240-109 (Trenz article 24450).
