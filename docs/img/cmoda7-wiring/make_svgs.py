"""Draw the wiring diagrams for docs/cmoda7-wiring.md and docs/test-rig.md as SVG files.

Standard library only. Run from the repo root:

    uv run python docs/img/cmoda7-wiring/make_svgs.py

Shared drawing kit: docs/img/svgkit.py (also used by the daughter boards' and the
control board's drawings). Running the script rewrites every drawing and deletes any
other .svg in this folder.

Designators on the Cmod A7's side: 5xx for parts off the board (the oscillator X501
with R501 and C501); the Cmod's own parts keep Digilent's names (JA, J3, BTN0, LD1).
1xx is not used (it belonged to an earlier board's carrier), so old notes can't be
mistaken.

Drawings: dip-header, osc-x501, ja-header, test-setup.
"""

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import svgkit  # noqa: E402  (docs/img/svgkit.py: Sheet, colours, pads)
from svgkit import (BORDER, FILL, GND, INK, KINDS, MUTED, PWR, SIG, WARN,  # noqa: E402,F401
                    Sheet, pad)

svgkit.start(Path(__file__).resolve().parent)

OSC = "#1a7f37"      # oscillator candidates (green)
KINDS["osc"] = (OSC, "#dafbe1")

# DIP header, from Digilent's Cmod-A7-Master.xdc (pin -> FPGA ball) and Vivado 2026.2's
# package data for xc7a35tcpg236 (pin function, bank). Left side, pin 1 (JA end) to
# pin 24 (USB end): (pin, name, ball, use, kind)
LEFT = [(1, "pio1", "M3", "", "free"),
        (2, "pio2", "L3", "", "free"),
        (3, "pio3", "A16", "MRCC P: oscillator possible", "osc"),
        (4, "pio4", "K3", "ctl_txd → R402 → U401 D10", "prop"),
        (5, "pio5", "C15", "ctl_rxd ← R401 ← U401 D9", "prop"),
        (6, "pio6", "H1", "pll_lock_o → R407 → U401 D8", "prop"),
        (7, "pio7", "A15", "", "free"),
        (8, "pio8", "B15", "SRCC N: no clock (PLIO-9)", "free"),
        (9, "pio9", "A14", "", "free"),
        (10, "pio10", "J3", "", "free"),
        (11, "pio11", "J1", "", "free"),
        (12, "pio12", "K2", "", "free"),
        (13, "pio13", "L1", "", "free"),
        (14, "pio14", "L2", "", "free"),
        (15, "AIN15", "G3/G2", "3.3 V from JA-12: X501 VDD; XADC reads it", "pwr"),
        (16, "AIN16", "H2/J2", "analog only (XADC VAUX12)", "dnc"),
        (17, "pio17", "M1", "", "free"),
        (18, "pio18", "N3", "clk50m ← X501 OUT (direct)", "osc"),
        (19, "pio19", "P3", "MRCC N: no clock (PLIO-9)", "free"),
        (20, "pio20", "M2", "", "free"),
        (21, "pio21", "N1", "spdif_in2 ← coax input (not connected)", "sig"),
        (22, "pio22", "N2", "", "free"),
        (23, "pio23", "P1", "", "free"),
        (24, "VU", "", "5 V → XIAO (U401) 5V pad", "pwr")]
# Right side, pin 25 (USB end) to pin 48 (JA end)
RIGHT = [(25, "GND", "", "GND: the breadboard's GND rail", "gnd"),
         (26, "pio26", "R3", "", "free"),
         (27, "pio27", "T3", "", "free")]
_RB = {28: "R2", 29: "T1", 30: "T2", 31: "U1", 32: "W2", 33: "V2", 34: "W3", 35: "V3",
       36: "W5", 37: "V4", 38: "U4", 39: "V5", 40: "W4", 41: "U5", 42: "U2", 43: "W6",
       44: "U3", 45: "U7", 46: "W7", 47: "U8", 48: "V8"}
_RCC = {36: "MRCC P", 38: "SRCC P", 46: "MRCC P", 47: "SRCC P"}
RIGHT += [(p, f"pio{p}", b, f"{_RCC[p]}: clock-capable" if p in _RCC else "", "free")
          if p != 43 else (p, "pio43", b, "spdif_out2 → R301 (coax out)", "sig")
          for p, b in _RB.items()]


def dip_header():
    P = 26                          # px per 100 mil (pin pitch, not to scale elsewhere)
    bx0, bx1 = 380, 520             # board edges
    xl, xr = 396, 504               # pin rows
    y1 = 206                        # pin 1 / pin 48
    yb0, yb1 = 140, y1 + 23 * P + 44
    s = Sheet("dip-header", 900, 1000, "Cmod A7-35T DIP header: what goes where",
              "Board seen from above, Pmod JA up, USB down (as in Digilent's manual). "
              "Square pad = pin 1.")
    s.text(24, 84, "Pin order from Digilent's manual and XDC; the board outline and "
           "the row spacing are not to scale. Check against the silkscreen.",
           size=12.5, color=WARN)
    band = "#eef6ee"
    s.rect(bx0, yb0, bx1 - bx0, yb1 - yb0, rx=10, fill=band, stroke="#8fb996", sw=1.5)
    # JA: right-angle 2 x 6 socket at the top edge, opening upwards
    s.rect(bx0 + 6, yb0 - 34, bx1 - bx0 - 12, 62, rx=4, fill="#2d333b", stroke="#2d333b")
    s.text((bx0 + bx1) / 2, yb0 - 9, "Pmod JA", size=13, anchor="middle",
           color="#ffffff", weight="600")
    s.text((bx0 + bx1) / 2, yb0 + 9, "S/PDIF ports,", size=11.5, anchor="middle",
           color="#ffffff")
    s.text((bx0 + bx1) / 2, yb0 + 23, "3.3 V, GND", size=11.5, anchor="middle",
           color="#ffffff")
    # micro-USB J3 at the bottom edge
    s.rect((bx0 + bx1) / 2 - 34, yb1 - 30, 68, 42, rx=4, fill="#d8dee4", stroke=MUTED,
           sw=1.4)
    s.text((bx0 + bx1) / 2, yb1 - 4, "USB", size=12, anchor="middle", weight="600")
    cx = (bx0 + bx1) / 2
    s.text(cx, yb0 + 60, "↑ JA end", size=12, anchor="middle", color="#3d7a46")
    s.text(cx, y1 + 11 * P, "Cmod A7", size=14, anchor="middle", weight="600",
           color="#3d7a46")
    s.text(cx, y1 + 11 * P + 18, "top view", size=12, anchor="middle", color="#3d7a46")
    s.text(cx, yb1 - 44, "↓ USB end", size=12, anchor="middle", color="#3d7a46")

    def use_color(kind):
        return MUTED if kind == "free" else KINDS[kind][0]

    for pin, name, ball, use, kind in LEFT:
        cy = y1 + (pin - 1) * P
        s.wire((xl - 9, cy), (bx0 - 12, cy), net=BORDER, w=1.2)
        pad(s, xl, cy, kind, pin == 1, num=pin)
        s.text(bx0 - 18, cy + 4.5, name, size=13, anchor="end", color=KINDS[kind][0],
               weight="600")
        s.text(bx0 - 70, cy + 4.5, ball, size=12, anchor="end", color=MUTED)
        if use:
            s.text(bx0 - 116, cy + 4.5, use, size=12.5, anchor="end",
                   color=use_color(kind), weight="600" if pin in (15, 18, 21) else "normal")
    for pin, name, ball, use, kind in RIGHT:
        cy = y1 + (48 - pin) * P
        s.wire((xr + 9, cy), (bx1 + 12, cy), net=BORDER, w=1.2)
        pad(s, xr, cy, kind, False, num=pin)
        s.text(bx1 + 18, cy + 4.5, name, size=13, color=KINDS[kind][0], weight="600")
        s.text(bx1 + 70, cy + 4.5, ball, size=12, color=MUTED)
        if use:
            s.text(bx1 + 108, cy + 4.5, use, size=12.5, color=use_color(kind),
                   weight="600" if pin == 43 else "normal")
    # the pins in use (2026-12-11; the XIAO 2026-12-14; the coax output on pin 43
    # 2026-12-23): a ring around each; dashed: the coax input, not connected yet
    for pin, col in ((4, KINDS['prop'][0]), (5, KINDS['prop'][0]), (15, PWR), (18, OSC),
                     (24, PWR)):
        s.el.append(f'<circle cx="{xl}" cy="{y1 + (pin - 1) * P}" r="14" fill="none" '
                    f'stroke="{col}" stroke-width="2.2"/>')
    for cx_, row, da in ((xr, 48 - 43, ""), (xl, 21 - 1, ' stroke-dasharray="4 3"')):
        s.el.append(f'<circle cx="{cx_}" cy="{y1 + row * P}" r="14" fill="none" '
                    f'stroke="{SIG}" stroke-width="2.2"{da}/>')

    y = yb1 + 40
    x = 30
    for kind, t in (("osc", "oscillator input"), ("sig", "S/PDIF"), ("prop", "XIAO"),
                    ("pwr", "3.3 V / 5 V"), ("gnd", "GND"), ("dnc", "analog only"),
                    ("free", "unused (pulled down)")):
        pad(s, x + 9, y, kind, False, r=8)
        s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
        x += 50 + len(t) * 7.4
    y = s.para(30, y + 36, [
        "Oscillator inputs on the left side (green): the P pins of clock-capable "
        "pairs. Vivado 2026.2 placed and routed a 50 MHz input into a PLL (×29, 362.5 "
        "and 90.625 MHz) on pio3, pio5 and pio18, and refused pio8 and pio19, the N pins "
        "of their pairs (DRC PLIO-9), on 2026-12-11. pio5 carries ctl_rxd since 2026-12-14.",
        "Wired 2026-12-11 (ringed): X501 beside the left pins, its output in pin 18's "
        "breadboard row (clk50m), its VDD in pin 15's row, which carries 3.3 V from JA-12 "
        "(the DIP header has no 3.3 V); its GND rail fed from pin 25. Pin 15's divider (2.32 kΩ / 1 kΩ, about 1 mA) lets the XADC read that "
        "rail: selftest.py --sensors, the XIAO's page.",
        "Coax output (2026-12-23; ringed blue): on pin 43, the sixth pin from the top on "
        "the right, straight into R301 on the same breadboard; its GND is the "
        "breadboard's GND rail (pin 25). It was on pin 22 before. The coax input (dashed) "
        "is planned on pin 21 (from U301 through R308) and not connected yet. Pin 24 "
        "carries 5 V (VU): keep pin 23's row empty.",
        "XIAO ESP32C6 (U401, 2026-12-14): on the breadboard, its 5V pad on pin 24 (VU, "
        "ringed; no diode), its USB-C unplugged; its UART on pins 4 (ctl_txd → R402 → D10) "
        "and 5 (ctl_rxd ← R401 ← D9), 1 kΩ each at the XIAO: the link works. Pin 6: the PLL's "
        "lock to its D8 through R407, 1 kΩ (wire not fitted yet, 2026-12-24).",
        "The DIP pins have no series resistors (JA's have 200 Ω). No pin may be driven "
        "while the Cmod is unpowered (0.55 V absolute maximum)."], 840)
    s.h = round(y + 2)
    s.save()


def osc_x501():
    """X501, Abracon ACHL-50.000MHZ-EK: package, pins and hookup to the Cmod A7."""
    s = Sheet("osc-x501", 900, 800, "Oscillator X501: Abracon ACHL-50.000MHZ-EK",
              "50 MHz, 3.3 V HCMOS, half-size DIP with four pins; hookup to the "
              "Cmod A7 as wired on the breadboard, 2026-12-11")
    # ---- package, top view, pin 1 top left (the datasheet's top view turned
    # 90° clockwise: its dot is at the bottom left there)
    S = 14                               # px per mm
    cx0, cy0 = 112, 150                  # can corner
    can = 13.2 * S
    off = (13.2 - 7.62) / 2 * S          # pin centres from the can's edges
    s.text(cx0 + can / 2, 112, "Top view (pins down)", size=13.5, anchor="middle",
           weight="600")
    s.rect(cx0, cy0, can, can, rx=14, fill="#d8dee4", stroke=INK, sw=1.8)
    s.rect(cx0 + 10, cy0 + 10, can - 20, can - 20, rx=10, fill="#eaeef2", stroke=MUTED,
           sw=1)
    s.text(cx0 + can / 2, cy0 + can / 2 - 4, "ACHL", size=14, anchor="middle",
           weight="600")
    s.text(cx0 + can / 2, cy0 + can / 2 + 14, "50.000", size=12, anchor="middle",
           color=MUTED)
    s.el.append(f'<circle cx="{cx0 + 22}" cy="{cy0 + 22}" r="5" fill="{INK}"/>')
    pins = {1: (cx0 + off, cy0 + off, "NC", "free"),
            4: (cx0 + off, cy0 + can - off, "GND", "gnd"),
            5: (cx0 + can - off, cy0 + can - off, "OUT", "sig"),
            8: (cx0 + can - off, cy0 + off, "VDD", "pwr")}
    for n, (px, py, name, kind) in pins.items():
        c = KINDS[kind][0]
        s.el.append(f'<circle cx="{px}" cy="{py}" r="9" fill="#ffffff" stroke="{c}" '
                    f'stroke-width="2" stroke-dasharray="3 2"/>')
        s.text(px, py + 4, str(n), size=11, anchor="middle", weight="700")
        left = px < cx0 + can / 2
        lx = cx0 - 12 if left else cx0 + can + 12
        s.wire((px + (-10 if left else 10), py), (lx + (4 if left else -4), py),
               net=BORDER, w=1.2)
        s.text(lx, py - 3, f"{n}  {name}", size=13, anchor="end" if left else "start",
               color=c if kind != "free" else MUTED, weight="600")
    s.text(cx0, cy0 - 10, "the dot marks pin 1", size=11.5, color=MUTED)
    # dimensions
    yd = cy0 + can + 22
    s.wire((cx0, yd), (cx0 + can, yd), net=MUTED, w=1)
    for x in (cx0, cx0 + can):
        s.wire((x, yd - 5), (x, yd + 5), net=MUTED, w=1)
    s.text(cx0 + can / 2, yd + 17, "13.2 mm (max) square, 5.5 mm high", size=12,
           anchor="middle", color=MUTED)
    s.lines(cx0 - 40, yd + 42, ["Pins on a 7.62 mm (0.3 in) square, 0.45 mm thick,",
                                "6.35 mm long: they fit a breadboard and straddle",
                                "its centre gap like a DIP-8."],
            size=12, color=MUTED, step=17)

    # ---- hookup
    bx, by, bw, bh = 560, 150, 120, 150
    s.text(620, 112, "Hookup (as wired)", size=13.5, anchor="middle", weight="600")
    ends = s.block(bx, by, bw, bh, pins=[
        ("l", 190, "8", "VDD", PWR), ("l", 270, "4", "GND", GND),
        ("r", 190, "1", "NC", INK), ("r", 270, "5", "OUT", SIG)],
        title=("X501", "ACHL"), title_y=by + bh / 2 - 4)
    xv, xg = 450, 490
    s.wire(ends["8"], (xv, 190), net=PWR)
    s.power(xv, 190, "3.3 V")
    s.dot(xg, 190, PWR)
    s.capacitor(xg, 190, "C501", "100 nF", v=True, net=PWR, side="left")
    s.wire((xg, 230), (xg, 270), net=GND)
    s.wire(ends["4"], (xv, 270), net=GND)
    s.dot(xg, 270, GND)
    s.ground(xv, 270)
    s.lines(xv - 30, 320, ["3.3 V: JA-12 → the breadboard row",
                           "of DIP pin 15 (also read by the XADC)",
                           "GND: the breadboard's GND rail ← DIP 25"],
            size=12, color=MUTED, step=17)
    x1, y1_ = ends["1"]
    s.wire((x1, y1_), (x1 + 14, y1_), net=GND)
    s.ground(x1 + 14, y1_)
    s.text(x1 + 26, y1_ + 4.5, "GND", size=12, color=MUTED)
    s.wire(ends["5"], (780, 270), net=SIG, arrow=True)
    s.text(740, 290, "~1 cm", size=12, anchor="middle", color=MUTED)
    s.rect(782, 236, 100, 68, rx=8, fill="#ddf4ff", stroke=SIG, sw=1.6)
    s.lines(832, 258, ["Cmod DIP 18", "pio18", "N3 (MRCC)"], size=12.5,
            anchor="middle", step=17)
    s.text(832, 324, "clk50m", size=13, anchor="middle", color=SIG, weight="600")

    # ---- data
    y = 490
    s.text(30, y, "From the datasheet (ACHL series, revised 2016-01-20)", size=13.5,
           weight="600")
    rows = [("Supply", "2.97–3.63 V (3.3 V); at most 40 mA (25–100 MHz)"),
            ("Output", "HCMOS: VOH ≥ 0.9 VDD, VOL ≤ 0.1 VDD; load ≤ 15 pF; "
                       "rise and fall ≤ 5 ns"),
            ("Symmetry", "40–60 % at VDD/2 (no S option); the PLL takes 30–70 % at "
                         "50–199 MHz (DS181)"),
            ("Stability", "E: −20 to +70 °C; K: ±30 ppm overall (tolerance, "
                          "temperature and first-year aging)"),
            ("Pin 1", "NC: no A option, so no tri-state. Tied to GND on the breadboard: "
                      "harmless (on a part with tri-state it would only switch the "
                      "output off)"),
            ("Start-up", "≤ 10 ms"),
            ("Bypass", "about 10 nF (0.01 µF) at the part; fitted: C501, 100 nF, "
                       "which works as well (our estimate)")]
    y += 26
    for k, v in rows:
        s.text(30, y, k, size=12.5, weight="600")
        y = s.para(120, y, v, 750, size=12.5, color=INK, step=18) + 4
    y = s.para(30, y + 14, [
        "The datasheet's bypass note says \"between PIN 2 and 4\"; the part has no "
        "pin 2, so we read it as VDD (8) and GND (4).",
        "On the breadboard X501 sits beside the Cmod's left pins: its pin 8 in DIP pin "
        "15's row, its pin 5 in DIP pin 18's row (about 1 cm of contact strip, no wire), "
        "its pins 1 and 4 in the GND rail. No series resistor: that short a path doesn't "
        "ring enough to matter, and nothing else drives pin 18 (this project's bitstream: "
        "an input with a pull-down; Digilent's factory demo uses no DIP pin). A 33–100 Ω "
        "resistor would only guard against a wrong bitstream driving the pin.",
        "X501 is powered from the Cmod's 3.3 V, so it is off whenever the Cmod is off "
        "and never drives an unpowered FPGA pin (0.55 V limit)."], 840)
    s.h = round(y + 2)
    s.save()


# Pmod JA, from the manual (section 9, Table 9.1), the schematic and the master XDC:
# (pin, name, ball, kind); all signal pins through 200 Ω (R14-R22)
JA_TOP = [(1, "spdif_in1", "G17", "sig"), (2, "unused", "G19", "free"),
          (3, "spdif_out1", "N18", "sig"), (4, "unused", "L18", "free"),
          (5, "GND", "", "gnd"), (6, "3.3 V", "", "pwr")]
JA_BOT = [(7, "unused", "H17", "free"), (8, "unused", "H19", "free"),
          (9, "unused", "J19", "free"), (10, "unused", "K18", "free"),
          (11, "GND", "", "gnd"), (12, "3.3 V → X501", "", "pwr")]


def ja_header():
    s = Sheet("ja-header", 900, 780, "Cmod A7 Pmod JA: where 3.3 V and GND are",
              "Board seen from above with JA up, as in the DIP drawing: the socket's "
              "opening faces away from you. Square pad = pin 1.")
    s.text(24, 84, "Left-right order from Digilent's generic Pmod drawing (manual, "
           "Figure 9.1). Check: 3.3 V between pins 6 and 5 with a multimeter.",
           size=12.5, color=WARN)
    col, x0 = 116, 190
    y1, y2 = 226, 280                    # upper row (1-6), lower row (7-12)
    band = "#eef6ee"
    s.rect(30, 186, 840, 200, rx=10, fill=band, stroke="#8fb996", sw=1.5)
    s.rect(x0 - 44, 196, 5 * col + 88, 112, rx=6, fill="#2d333b", stroke="#2d333b")
    s.text(x0 + 2.5 * col, 140, "↑ socket opening (the board's JA end)", size=12.5,
           anchor="middle", color="#3d7a46")
    s.text(46, 372, "Cmod A7, top end", size=12.5, color="#3d7a46", weight="600",
           halo=band)
    s.text(854, 372, "↓ DIP pins and USB this way", size=12.5, anchor="end",
           color="#3d7a46", halo=band)

    def use_color(kind):
        return MUTED if kind == "free" else KINDS[kind][0]

    for i, ((n1, a1, b1, k1), (n2, a2, b2, k2)) in enumerate(zip(JA_TOP, JA_BOT)):
        cx = x0 + i * col
        for n, name, ball, kind, cy, ty in ((n1, a1, b1, k1, y1, 166),
                                            (n2, a2, b2, k2, y2, 334)):
            pad(s, cx, cy, kind, n == 1, r=15, num=n, size=13)
        s.wire((cx, y1 - 15), (cx, 196), net=BORDER, w=1.2)
        s.text(cx, 166, f"{n1}: {a1}", size=14, anchor="middle", color=use_color(k1),
               weight="600")
        s.text(cx, 184, b1, size=12, anchor="middle", color=MUTED)
        s.text(cx, 334, f"{n2}: {a2}", size=14, anchor="middle", color=use_color(k2),
               weight="600", halo=band)
        s.text(cx, 352, b2, size=12, anchor="middle", color=MUTED, halo=band)
    for yy, a, b in ((y1, "upper row", "away from board"),
                     (y2, "lower row", "on the board")):
        s.text(x0 - 54, yy - 2, a, size=12, anchor="end", color="#3d7a46",
               weight="600", halo=band)
        s.text(x0 - 54, yy + 13, b, size=11.5, anchor="end", color="#3d7a46",
               halo=band)

    # ---- inset: looking into the opening
    yi = 420
    s.text(30, yi, "Looking into the opening (standing beyond the JA end, the board "
           "flat below it): the same socket, mirrored", size=13.5, weight="600")
    ix0, icol = 120, 52
    s.rect(ix0 - 30, yi + 20, 5 * icol + 60, 92, rx=5, fill="#2d333b",
           stroke="#2d333b")
    s.wire((ix0 - 60, yi + 122), (ix0 + 5 * icol + 60, yi + 122), net="#3d7a46", w=3)
    s.text(ix0 + 5 * icol + 68, yi + 126, "board (PCB)", size=12, color="#3d7a46")
    for i, ((n1, _, _, k1), (n2, _, _, k2)) in enumerate(zip(JA_TOP[::-1],
                                                           JA_BOT[::-1])):
        cx = ix0 + i * icol
        pad(s, cx, yi + 46, k1, n1 == 1, r=13, num=n1, size=11)
        pad(s, cx, yi + 88, k2, False, r=13, num=n2, size=11)
    s.text(ix0, yi + 14, "3.3 V", size=12, anchor="middle", color=PWR, weight="600")
    s.text(ix0 + icol, yi + 14, "GND", size=12, anchor="middle", color=GND,
           weight="600")
    s.text(ix0 + 5 * icol, yi + 14, "pin 1", size=12, anchor="middle", color=MUTED)
    s.lines(ix0 + 5 * icol + 68, yi + 50, ["As in Digilent's Figure 9.1:",
                                          "VCC and GND at the left,",
                                          "pin 1 at the top right."],
            size=12, color=MUTED, step=17)

    y = yi + 166
    x = 30
    for kind, t in (("pwr", "3.3 V"), ("gnd", "GND"), ("sig", "S/PDIF in / out (optical board, planned)"),
                    ("free", "unused (pulled down)")):
        pad(s, x + 9, y, kind, False, r=8)
        s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
        x += 50 + len(t) * 7.4
    y = s.para(30, y + 34, [
        "3.3 V on pins 6 and 12, GND on pins 5 and 11, in both rows. The 3.3 V is the "
        "board's own rail (VCC3V3, 0.6 A regulator, shared with the FPGA's I/O, the SRAM "
        "and the USB chip): it is off whenever the Cmod is off.",
        "In use: pin 12 feeds 3.3 V to the breadboard row of DIP pin 15, which powers "
        "the oscillator X501 (since 2026-12-11) and later the coax input's U301 (planned). "
        "The optical board (planned) goes on the upper "
        "row through W201.",
        "Every signal pin passes a 200 Ω series resistor on the board. While this "
        "project's bitstream runs, pin 3 carries the S/PDIF output and pin 1 is an input "
        "with a pull-up (the optical board's row). The lower row's signal pins are "
        "unused: the coax circuit is on DIP pins 43 (out) and 21 (in), which "
        "have no series resistors. Don't drive any JA pin above 3.4 V."], 840)
    s.h = round(y + 2)
    s.save()


# ---------------------------------------------------------------------------
# Test rig overview (docs/test-rig.md)
# ---------------------------------------------------------------------------
GREY_PAIRS = ((-3.2, "#8c959f", "#57606a", 13), (3.2, "#8c959f", "#57606a", 17))


def box(s, x, y, w, h, title, sub=None, fill="#ffffff", stroke=INK, dash=None,
        tsize=14):
    s.rect(x, y, w, h, rx=10, fill=fill, stroke=stroke, sw=1.6, dash=dash)
    s.text(x + 14, y + 23, title, size=tsize, weight="600")
    if sub:
        s.text(x + 14, y + 41, sub, size=12, color=MUTED)


def chip(s, x, y, w, h, title, sub=None, fill="#ffffff", dash=None):
    s.rect(x, y, w, h, rx=7, fill=fill, stroke=INK, sw=1.4, dash=dash)
    if sub:
        s.text(x + w / 2, y + h / 2 - 3, title, size=13, anchor="middle", weight="600")
        s.text(x + w / 2, y + h / 2 + 14, sub, size=12, anchor="middle", color=MUTED)
    else:
        s.text(x + w / 2, y + h / 2 + 5, title, size=13, anchor="middle",
               weight="600")


def _densify(pts, r=12, step=2.0):
    """Points along a polyline with its corners rounded (radius r), at most
    step px apart: [(x, y, arc length)]."""
    P = [(float(x), float(y)) for x, y in pts]
    path = [P[0]]
    for i in range(1, len(P) - 1):
        (x0, y0), (x1, y1), (x2, y2) = P[i - 1], P[i], P[i + 1]
        d0, d1 = math.hypot(x1 - x0, y1 - y0), math.hypot(x2 - x1, y2 - y1)
        rr = min(r, d0 / 2, d1 / 2)
        a = (x1 - (x1 - x0) / d0 * rr, y1 - (y1 - y0) / d0 * rr)
        b = (x1 + (x2 - x1) / d1 * rr, y1 + (y2 - y1) / d1 * rr)
        path.append(a)
        for k in range(1, 8):
            t = k / 8
            path.append(((1 - t) ** 2 * a[0] + 2 * (1 - t) * t * x1 + t * t * b[0],
                         (1 - t) ** 2 * a[1] + 2 * (1 - t) * t * y1 + t * t * b[1]))
        path.append(b)
    path.append(P[-1])
    out, acc = [(path[0][0], path[0][1], 0.0)], 0.0
    for (xa, ya), (xb, yb) in zip(path, path[1:]):
        d = math.hypot(xb - xa, yb - ya)
        if d < 1e-9:
            continue
        n = max(1, math.ceil(d / step))
        for k in range(1, n + 1):
            out.append((xa + (xb - xa) * k / n, ya + (yb - ya) * k / n,
                        acc + d * k / n))
        acc += d
    return out


def cable_link(s, *pts, sep=1.6, lead=6, r=8, w=1.4):
    """A daughter-board cable (two twisted pairs) in an overview, drawn grey: each
    pair makes a whole number of twists between straight leads at both ends."""
    d = _densify(list(pts), r=r)
    total = d[-1][2]
    span = max(total - 2 * lead, 1.0)
    tang = []
    for i in range(len(d)):
        a, b = d[max(i - 1, 0)], d[min(i + 1, len(d) - 1)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(dx, dy) or 1.0
        tang.append((dx / ln, dy / ln))
    for off, ca, cb, lay in GREY_PAIRS:
        k = max(1, round(span / lay))
        for sg, col in ((1, ca), (-1, cb)):
            line = []
            for (x, y, sa), (tx, ty) in zip(d, tang):
                u = min(max(sa - lead, 0.0), span)
                o = off + sg * sep * math.cos(2 * math.pi * k * u / span)
                line.append((round(x - ty * o, 1), round(y + tx * o, 1)))
            s.wire(*line, net=col, w=w)


def coax_link(s, *pts):
    s.wire(*pts, net=SIG, w=3, arrow=True)


def hop_line(s, pts, hop_x, net=SIG, w=1.8, r=6, arrow=True):
    """Polyline whose first segment (horizontal, left to right) hops over a
    vertical wire at hop_x."""
    (x0, y0), rest = pts[0], pts[1:]
    d = f"M{x0},{y0} L{hop_x - r},{y0} a{r},{r} 0 0 1 {2 * r},0"
    d += "".join(f" L{x},{y}" for x, y in rest)
    mk = f' marker-end="url(#a{s._mk(net)})"' if arrow else ""
    s.el.append(f'<path d="{d}" fill="none" stroke="{net}" stroke-width="{w}" '
                f'stroke-linejoin="round" stroke-linecap="round"{mk}/>')


def hdr_strip(s, x, y, h, name, rows):
    """Dark header strip on a board's edge; rows: (y, pin, label, colour)."""
    s.rect(x, y, 52, h, rx=0, fill="#2d333b", stroke="#2d333b", sw=1)
    s.text(x + 26, y - 6, name, size=12.5, anchor="middle", weight="600")
    for py, num, lab, col in rows:
        s.text(x + 26, py + 4.5, num, size=12.5, anchor="middle", color="#ffffff",
               weight="700")
        s.text(x + 62, py + 4.5, lab, size=12.5, color=col, weight="600")


def legend(s, y, items, x=30):
    for kind, t in items:
        if kind == "fibre":
            s.fibre((x, y), (x + 36, y), arrow=False)
        elif kind == "coax":
            s.wire((x, y), (x + 36, y), net=SIG, w=3)
        elif kind == "wire":
            s.wire((x, y), (x + 36, y), net=SIG, w=1.8)
        elif kind == "cable":
            cable_link(s, (x, y), (x + 36, y))
        else:
            s.wire((x, y), (x + 36, y), net=GND, w=2.5, dash="2 5" if kind == "lan"
                   else None)
        s.text(x + 44, y + 4.5, t, size=12.5, color=MUTED)
        x += 60 + len(t) * 6.9


def test_setup():
    s = Sheet("test-setup", 900, 740, "Test rig (hardware-in-the-loop) with the Cmod A7",
              "The test bed PC plays and records S/PDIF; the optical board on JA, the coax "
              "circuit on DIP pins 43 and 21; a UART command picks the input.")
    box(s, 24, 96, 250, 360, "Test bed PC (phenom)", "Debian, reached over ssh",
        fill=FILL)
    s.rect(40, 140, 218, 84, rx=8, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(54, 162, "VIA VT1708S (onboard)", size=13.5, weight="600")
    s.text(54, 179, "own crystal, no input", size=12, color=MUTED)
    s.rect(40, 240, 218, 204, rx=8, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(54, 262, "ESI Juli@ (PCI)", size=13.5, weight="600")
    s.text(54, 279, "48 kHz; IEC958 In to record", size=12, color=MUTED)
    for py, t in ((206, "optical out (44.1–192k)"), (312, "optical out (≤ 96 kHz)"),
                  (372, "coax out"), (426, "coax in")):
        s.text(244, py + 4.5, t, size=12.5, anchor="end")
        s.rect(252, py - 6, 12, 12, rx=2, fill=INK, stroke=INK, sw=1)

    # the optical board and the coax circuit
    box(s, 316, 96, 208, 170, "Optical board", "JA upper row · W201 · input 1",
        fill=FILL, stroke=WARN, dash="6 4")
    s.text(510, 119, "planned", size=12, anchor="end", color=WARN, weight="600")
    chip(s, 330, 150, 170, 44, "U201 FCR684205R", "optical receiver")
    chip(s, 330, 206, 170, 44, "U202 FCR684205T", "optical transmitter")
    box(s, 316, 300, 208, 162, "Coax circuit", "on the Cmod's breadboard",
        fill=FILL)
    chip(s, 330, 350, 180, 44, "J305 → T302 → U301", "coax in: not connected",
         dash="6 4")
    chip(s, 330, 404, 180, 44, "R301 … T301 → J304", "coax out")

    # optical: Juli@ or VT1708S into U201 (one TOSLINK plug)
    s.fibre((264, 312), (296, 312), (296, 206), arrow=False)
    s.fibre((264, 206), (296, 206), (296, 172), (326, 172))
    s.text(302, 262, "or", size=12, color=MUTED, halo="#ffffff")
    s.fibre((500, 228), (512, 228), (512, 283), (480, 283))
    s.text(474, 287, "loopback or soundbar", size=12, anchor="end", color=MUTED)
    # coax: the recording loop
    s.wire((264, 372), (326, 372), net=SIG, w=1.8, arrow=True, dash="6 4")   # planned
    coax_link(s, (330, 426), (268, 426))
    s.lines(316, 480, ["J304 → Juli@ coax in records the output;",
                       "isolated by T301, T302"], size=12, color=MUTED, step=15)

    # the Cmod A7 with JA, the DIP pins and the FPGA's input selector
    box(s, 590, 96, 286, 384, "Cmod A7-35T", None, fill=FILL)
    s.text(866, 119, "Artix-7, 90.625 MHz", size=12, anchor="end", color=MUTED)
    hdr_strip(s, 590, 150, 122, "JA",
              [(166, "1", "in1", SIG), (188, "3", "out1", SIG), (210, "5", "GND", GND),
               (232, "6", "3.3 V", PWR), (260, "12", "tap", PWR)])
    s.wire((592, 246), (640, 246), net="#8c959f", w=1.2)
    hdr_strip(s, 590, 296, 54, "DIP", [(310, "21", "in2", SIG), (332, "43", "out2", SIG)])
    cable_link(s, (524, 199), (590, 199))
    # the coax circuit: straight wires on the breadboard (the input planned)
    s.wire((510, 372), (546, 372), (546, 310), (586, 310), net=SIG, w=1.8, arrow=True,
           dash="6 4")
    s.wire((590, 332), (566, 332), (566, 426), (514, 426), net=SIG, w=1.8, arrow=True)
    s.text(557, 186, "W201", size=11.5, anchor="middle", color=MUTED)
    # input selector: each input arrow meets its own line; in2 hops over the
    # transmitter's line to out1
    s.rect(712, 150, 154, 118, rx=7, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(789, 259, "input selector", size=13, anchor="middle", weight="600")
    s.text(722, 170, "1: JA-1 (optical)", size=12, color=MUTED)
    s.lines(722, 214, ["2: DIP 21 (coax)", "3: test signals"], size=12, color=MUTED,
            step=22)
    s.wire((680, 166), (710, 166), net=SIG, w=1.8, arrow=True)
    hop_line(s, [(680, 310), (707, 310), (707, 210), (710, 210)], 701)
    chip(s, 770, 282, 96, 40, "test", "signals (3)")
    s.wire((818, 282), (818, 270), net=SIG, w=1.8, arrow=True)
    chip(s, 712, 336, 154, 50, "receiver → ASRC", "→ EQ → transmitter")
    s.wire((740, 268), (740, 334), net=SIG, w=1.8, arrow=True)
    # both outputs from the transmitter
    s.wire((712, 361), (701, 361), (701, 188), (684, 188), net=SIG, w=1.8,
           arrow=True)
    s.wire((701, 332), (684, 332), net=SIG, w=1.8, arrow=True)
    s.dot(701, 332, SIG)
    chip(s, 712, 404, 154, 46, "UART × 2", "commands, status")
    chip(s, 600, 404, 96, 46, "PLL", "← X501, DIP 18")

    # XIAO on the breadboard, its UART on DIP 4/5, 5 V from VU
    box(s, 316, 516, 230, 58, "XIAO ESP32C6 (U401)", "Wi-Fi web page; 5 V from VU",
        tsize=13)
    s.wire((546, 545), (760, 545), (760, 452), net=SIG, w=1.8)
    s.text(650, 538, "UART, DIP 4/5", size=12, anchor="middle", color=MUTED)

    box(s, 600, 590, 276, 76, "Windows dev PC", "Vivado, programming,")
    s.text(614, 649, "host/selftest.py (COM5)", size=12, color=MUTED)
    s.wire((830, 452), (830, 590), net=GND, w=2.5)
    s.lines(838, 512, ["USB:", "JTAG,", "UART"], size=12, color=MUTED, step=15)
    s.wire((600, 640), (149, 640), (149, 456), net=GND, w=2.5, dash="2 5")
    s.text(400, 633, "LAN (ssh)", size=12, color=MUTED)
    legend(s, 700, [("fibre", "TOSLINK fibre"), ("coax", "coax, isolated (T301, T302)"),
                    ("cable", "cable W201 (two twisted pairs)"), ("usb", "USB"),
                    ("lan", "LAN")])
    s.h = 728
    s.save()


if __name__ == "__main__":
    for f in (dip_header, osc_x501, ja_header, test_setup):
        f()
    svgkit.finish()
