"""Draw the wiring diagrams for docs/max1000-wiring.md as SVG files.

Standard library only. Run from the repo root:

    uv run python docs/img/max1000-wiring/make_svgs.py

Every drawing sits on a white card with rounded corners, so it stays legible in
dark-mode Markdown viewers. Colours: dark ink for symbols, blue for signal nets,
red for 3.3 V, grey for ground, amber only for "planned / unverified" marks.

Designators: S/PDIF test parts (perfboard carrier or Pmod adapter) are 1xx,
optional DIX4192 board parts 2xx, so none clashes with the MAX1000's own (J1..J12, R24, ...).

Pins: the MKR pin set (header J2, carrier under the board) is the default; the
circuit diagrams give the Pmod J6 pin as the alternative (hdr_block()).

Text is laid out for fonts as wide as Verdana / DejaVu Sans: long lines are
wrapped by para() and note(), and badges are sized generously.
"""

import math
import re
import textwrap
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parent

FONT = "Segoe UI, Helvetica, Arial, Liberation Sans, sans-serif"
NBSP = "\u00a0"      # keeps a value and its unit on one line
CHAR_W = 0.55        # worst-case average glyph width, in em, for wrapping
INK = "#1f2328"      # symbols, text
MUTED = "#57606a"    # secondary text
SIG = "#0969da"      # signal nets
PWR = "#cf222e"      # 3.3 V (and other supplies)
GND = "#57606a"      # ground
BORDER = "#d0d7de"   # card border
FILL = "#f6f8fa"     # block fill
WARN = "#9a6700"     # planned / unverified text
WARN_BG = "#fff8c5"  # planned / unverified background
OPT = SIG            # optical fibre (drawn dashed)

STUB = 24            # pin stub length


class Sheet:
    def __init__(self, name, w, h, title, subtitle=None, badge=None):
        self.name, self.w, self.h = name, w, h  # h may be changed before save()
        self.el = []
        self.text(24, 36, title, size=18, weight="600")
        if subtitle:
            self.text(24, 58, subtitle, size=13, color=MUTED)
        if badge:
            self.badge(w - 24, 22, badge, anchor="end")

    # ---- primitives -------------------------------------------------------
    def text(self, x, y, s, size=13, anchor="start", color=INK, weight="normal",
             italic=False, halo=None):
        if not s:
            return
        style = ' font-style="italic"' if italic else ""
        wt = f' font-weight="{weight}"' if weight != "normal" else ""
        # halo: a background-coloured outline so lines behind the text stop short
        ha = (f' stroke="{halo}" stroke-width="5" stroke-linejoin="round" '
              f'paint-order="stroke"') if halo else ""
        self.el.append(
            f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" '
            f'fill="{color}"{wt}{style}{ha}>{escape(s)}</text>')

    def para(self, x, y, text, width, size=12.5, color=MUTED, step=19, gap=6,
             **kw):
        """Wrap text (a string, or a list of paragraphs) to width px, with gap px
        between paragraphs. Returns the baseline y of the line after the last one.
        """
        n = int(width / (size * CHAR_W))
        for i, p in enumerate([text] if isinstance(text, str) else text):
            y += gap if i else 0
            # keep a number with its unit, and a relation sign with its value
            p = re.sub(r"(\d) (?=[a-zA-Zµ°Ω%])", r"\1" + NBSP, p)
            p = re.sub(r"([≥≤≈±=]) ", r"\1" + NBSP, p)
            for ln in textwrap.wrap(p, n):
                self.text(x, y, ln, size=size, color=color, **kw)
                y += step
        return y

    def note(self, x, y, w, paras, size=12.5, step=19, color=INK):
        """Grey note box with wrapped text; returns its bottom y."""
        idx = len(self.el)
        end = self.para(x + 16, y + 24, paras, w - 32, size=size, color=color,
                        step=step)
        h = end - step - y + 14
        self.el.insert(idx, f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" '
                            f'fill="{FILL}" stroke="{BORDER}" stroke-width="1"/>')
        return y + h

    def lines(self, x, y, items, size=13, anchor="start", color=INK, step=None,
              weight="normal"):
        step = step or round(size * 1.35)
        for i, s in enumerate(items):
            self.text(x, y + i * step, s, size=size, anchor=anchor, color=color,
                      weight=weight)

    def wire(self, *pts, net=SIG, w=2.0, dash=None, arrow=False):
        d = " ".join(f"{x},{y}" for x, y in pts)
        da = f' stroke-dasharray="{dash}"' if dash else ""
        mk = f' marker-end="url(#a{self._mk(net)})"' if arrow else ""
        self.el.append(
            f'<polyline points="{d}" fill="none" stroke="{net}" stroke-width="{w}" '
            f'stroke-linejoin="round" stroke-linecap="round"{da}{mk}/>')

    def _mk(self, net):
        return {SIG: "s", GND: "g", PWR: "p", INK: "k"}.get(net, "s")

    def dot(self, x, y, net=SIG):
        self.el.append(f'<circle cx="{x}" cy="{y}" r="4" fill="{net}"/>')

    def rect(self, x, y, w, h, rx=6, fill=FILL, stroke=INK, sw=1.6, dash=None):
        da = f' stroke-dasharray="{dash}"' if dash else ""
        self.el.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="{sw}"{da}/>')

    def badge(self, x, y, s, anchor="start"):
        w = round(len(s) * 8.8 + 22)  # room for wide fallback fonts
        x0 = x - w if anchor == "end" else x
        self.el.append(
            f'<rect x="{x0}" y="{y}" width="{w}" height="22" rx="11" fill="{WARN_BG}" '
            f'stroke="{WARN}" stroke-width="1"/>')
        self.text(x0 + w / 2, y + 15.5, s, size=12, anchor="middle", color=WARN,
                  weight="600")

    def label(self, x, y, s, net=SIG, anchor="middle", size=13):
        """Net name written on a wire."""
        self.text(x, y, s, size=size, anchor=anchor, color=net, weight="600")

    # ---- symbols ----------------------------------------------------------
    def resistor(self, x, y, ref, val, v=False, net=SIG, side=None):
        """IEC resistor, 60 px from (x, y) to the right, or down if v."""
        if not v:
            self.wire((x, y), (x + 12, y), net=net)
            self.wire((x + 48, y), (x + 60, y), net=net)
            self.rect(x + 12, y - 8, 36, 16, rx=2, fill="#ffffff", sw=2)
            if side == "below":
                self.text(x + 30, y + 26, f"{ref}  {val}", anchor="middle")
            else:
                self.text(x + 30, y - 15, ref, anchor="middle", weight="600")
                self.text(x + 30, y + 26, val, anchor="middle")
            return (x + 60, y)
        self.wire((x, y), (x, y + 12), net=net)
        self.wire((x, y + 48), (x, y + 60), net=net)
        self.rect(x - 8, y + 12, 16, 36, rx=2, fill="#ffffff", sw=2)
        self._vlabel(x, y, ref, val, side)
        return (x, y + 60)

    def _vlabel(self, x, y, ref, val, side, mid=30):
        if side == "left":
            self.text(x - 15, y + mid - 3, ref, anchor="end", weight="600")
            self.text(x - 15, y + mid + 14, val, anchor="end")
        else:
            self.text(x + 15, y + mid - 3, ref, weight="600")
            self.text(x + 15, y + mid + 14, val)

    def capacitor(self, x, y, ref, val, v=False, net=SIG, side=None):
        """Capacitor, 40 px from (x, y) to the right, or down if v."""
        if not v:
            self.wire((x, y), (x + 16, y), net=net)
            self.wire((x + 24, y), (x + 40, y), net=net)
            for px in (x + 16, x + 24):
                self.wire((px, y - 13), (px, y + 13), net=INK, w=3)
            self.text(x + 20, y - 21, ref, anchor="middle", weight="600")
            self.text(x + 20, y + 32, val, anchor="middle")
            return (x + 40, y)
        self.wire((x, y), (x, y + 16), net=net)
        self.wire((x, y + 24), (x, y + 40), net=net)
        for py in (y + 16, y + 24):
            self.wire((x - 13, py), (x + 13, py), net=INK, w=3)
        if side == "left":
            self.text(x - 19, y + 17, ref, anchor="end", weight="600")
            self.text(x - 19, y + 34, val, anchor="end")
        else:
            self.text(x + 19, y + 17, ref, weight="600")
            self.text(x + 19, y + 34, val)
        return (x, y + 40)

    def inductor(self, x, y, ref, val, net=PWR):
        """Inductor, 60 px from (x, y) to the right, four turns."""
        self.wire((x, y), (x + 10, y), net=net)
        self.wire((x + 50, y), (x + 60, y), net=net)
        d = f"M{x + 10},{y} " + " ".join("a5,5 0 0 1 10,0" for _ in range(4))
        self.el.append(f'<path d="{d}" fill="none" stroke="{INK}" stroke-width="2.2"/>')
        self.text(x + 30, y - 15, ref, anchor="middle", weight="600")
        self.text(x + 30, y + 22, val, anchor="middle")
        return (x + 60, y)

    def ground(self, x, y, net=GND):
        self.wire((x, y), (x, y + 10), net=net)
        for dy, hw in ((10, 12), (15, 7.5), (20, 3)):
            self.wire((x - hw, y + dy), (x + hw, y + dy), net=net, w=2.2)

    def power(self, x, y, s="3.3 V", net=PWR):
        self.wire((x, y), (x, y - 14), net=net)
        self.wire((x - 12, y - 14), (x + 12, y - 14), net=net, w=2.6)
        self.text(x, y - 21, s, size=12.5, anchor="middle", color=net, weight="600")

    def noconn(self, x, y):
        for a, b in (((-5, -5), (5, 5)), ((-5, 5), (5, -5))):
            self.wire((x + a[0], y + a[1]), (x + b[0], y + b[1]), net=INK, w=1.8)

    def block(self, x, y, w, h, pins=(), title=(), title_y=None, fill=FILL,
              dash=None, rnum_left=False):
        """Box with pins. pins: (side l/r/t/b, position, number, name, net).

        position is a y for l/r pins and an x for t/b pins. Returns a dict
        {number: (x, y)} of the outer stub ends. rnum_left: right-side pin
        numbers start just outside the box instead of being centred on the
        stub (for long names such as D10).
        """
        self.rect(x, y, w, h, rx=8, fill=fill, dash=dash)
        ends = {}
        for side, pos, num, name, net in pins:
            if side == "l":
                ex, ey = x - STUB, pos
                self.wire((x, pos), (ex, pos), net=net)
                self.text(x - STUB / 2, pos - 6, num, size=12, anchor="middle",
                          color=MUTED)
                self.text(x + 9, pos + 4.5, name)
            elif side == "r":
                ex, ey = x + w + STUB, pos
                self.wire((x + w, pos), (ex, pos), net=net)
                if rnum_left:
                    self.text(x + w + 5, pos - 6, num, size=12, color=MUTED)
                else:
                    self.text(x + w + STUB / 2, pos - 6, num, size=12,
                              anchor="middle", color=MUTED)
                self.text(x + w - 9, pos + 4.5, name, anchor="end")
            elif side == "t":
                ex, ey = pos, y - STUB
                self.wire((pos, y), (pos, ey), net=net)
                self.text(pos + 5, y - 8, num, size=12, color=MUTED)
                self.text(pos, y + 19, name, anchor="middle")
            else:
                ex, ey = pos, y + h + STUB
                self.wire((pos, y + h), (pos, ey), net=net)
                self.text(pos + 5, y + h + 16, num, size=12, color=MUTED)
                self.text(pos, y + h - 10, name, anchor="middle")
            ends[num] = (ex, ey)
        ty = title_y if title_y is not None else y + 24
        for i, t in enumerate(title):
            bold = i == 0
            self.text(x + w / 2, ty + i * 18, t, size=14 if bold else 12.5,
                      anchor="middle", color=INK if bold else MUTED,
                      weight="600" if bold else "normal")
        return ends

    def rca(self, cx, cy, ref, note="RCA", lead="left", net=SIG, label_side="above"):
        """Coax socket: circle with centre pin. Returns (tip end, shield end)."""
        tx = cx - 30 if lead == "left" else cx + 30
        self.wire((tx, cy), (cx, cy), net=net)
        self.el.append(f'<circle cx="{cx}" cy="{cy}" r="13" fill="#ffffff" '
                       f'stroke="{INK}" stroke-width="2"/>')
        self.el.append(f'<circle cx="{cx}" cy="{cy}" r="3.5" fill="{INK}"/>')
        self.wire((cx, cy + 13), (cx, cy + 30), net=GND)
        lx = cx + 20 if lead == "left" else cx - 20
        an = "start" if lead == "left" else "end"
        if label_side == "above":
            self.text(cx, cy - 36, ref, anchor="middle", weight="600")
            self.text(cx, cy - 20, note, anchor="middle", size=12.5, color=MUTED)
        else:
            self.text(lx, cy - 2, ref, anchor=an, weight="600")
            self.text(lx, cy + 15, note, anchor=an, size=12.5, color=MUTED)
        return (tx, cy), (cx, cy + 30)

    def port(self, x, y, h=56, side="r"):
        """Optical port drawn on a module's side; returns its outer centre."""
        w = 16
        x0 = x if side == "r" else x - w
        self.rect(x0, y - h / 2, w, h, rx=3, fill="#eaeef2", sw=1.6)
        self.el.append(f'<circle cx="{x0 + w / 2}" cy="{y}" r="4.5" fill="#ffffff" '
                       f'stroke="{INK}" stroke-width="1.5"/>')
        return (x0 + w if side == "r" else x0, y)

    def fibre(self, *pts, arrow=True):
        self.wire(*pts, net=OPT, w=3, dash="9 6", arrow=arrow)

    def save(self):
        head = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" '
            f'height="{self.h}" viewBox="0 0 {self.w} {self.h}" '
            f'font-family="{FONT}">\n'
            "<defs>\n" + "".join(
                f'<marker id="a{k}" viewBox="0 0 10 10" refX="8.5" refY="5" '
                f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
                f'<path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>\n'
                for k, c in (("s", SIG), ("g", GND), ("p", PWR), ("k", INK)))
            + "</defs>\n")
        card = (f'<rect x="1" y="1" width="{self.w - 2}" height="{self.h - 2}" '
                f'rx="14" fill="#ffffff" stroke="{BORDER}" stroke-width="1.5"/>')
        body = "\n".join([card] + self.el)
        path = OUT / f"{self.name}.svg"
        path.write_text(head + body + "\n</svg>\n", encoding="utf-8", newline="\n")
        return path


def arrow_on(s, x, y, direction, net=SIG):
    """Small filled direction arrow on a horizontal wire."""
    d = 1 if direction == "right" else -1
    s.el.append(
        f'<path d="M{x - 6 * d},{y - 6} L{x + 6 * d},{y} L{x - 6 * d},{y + 6} z" '
        f'fill="{net}"/>')


# ---------------------------------------------------------------------------
# Pmod pin map
# ---------------------------------------------------------------------------
def pmod_header():
    s = Sheet("pmod-header", 900, 570, "MAX1000 Pmod header J6 (alternative pin set)",
              "Board seen from above, USB connector away from you, J6 at the board "
              "edge nearest you. Square pad = pin 1.")
    col_w, x0 = 132, 54
    top = [  # inner row, left to right: 6 5 4 3 2 1
        ("6", "3.3 V", "U101, U102 supply", "", "pwr"),
        ("5", "GND", "", "", "gnd"),
        ("4", "spdif_opt", "PIN_M1 · PIO_04", "→ U102 PLT133", "sig"),
        ("3", "test_out", "PIN_M2 · PIO_03", "self-test: scope", "self"),
        ("2", "spdif_out", "PIN_L3 · PIO_02", "→ coax network", "sig"),
        ("1", "spdif_in", "PIN_M3 · PIO_01", "← U101 PLR135", "sig"),
    ]
    bot = [  # edge row: 12 11 10 9 8 7
        ("12", "3.3 V", "", "", "pwr"),
        ("11", "GND", "", "", "gnd"),
        ("10", "free", "PIN_K1 · PIO_08", "", "free"),
        ("9", "free", "PIN_K2 · PIO_07", "", "free"),
        ("8", "free", "PIN_N2 · PIO_06", "", "free"),
        ("7", "coax in?", "PIN_N3 · PIO_05", "proposed (not built)", "prop"),
    ]
    # board outline (part of it) and header body
    band = "#eef6ee"
    s.rect(30, 236, 840, 150, rx=10, fill=band, stroke="#8fb996", sw=1.5)
    s.rect(x0 - 8, 268, 6 * col_w - 16, 86, rx=6, fill="#2d333b", stroke="#2d333b")
    s.text(30, 84, "Pin 1 is taken from the schematic's board drawing: check the "
           "square pad, and that J6 is fitted.", size=12.5, color=WARN)
    colors = {"pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
              "sig": (SIG, "#ddf4ff"), "self": (MUTED, "#ffffff"),
              "free": (MUTED, "#ffffff"), "prop": (WARN, WARN_BG)}

    def pad(cx, cy, num, kind, square):
        c, bg = colors[kind]
        if square:
            s.rect(cx - 15, cy - 15, 30, 30, rx=2, fill=bg, stroke=c, sw=2.5)
        else:
            s.el.append(f'<circle cx="{cx}" cy="{cy}" r="15" fill="{bg}" '
                        f'stroke="{c}" stroke-width="2.5"/>')
        s.text(cx, cy + 4.5, num, size=13, anchor="middle", weight="700", color=INK)

    for i, (num, name, pin, use, kind) in enumerate(top):
        cx = x0 + i * col_w + col_w / 2 - 8
        pad(cx, 292, num, kind, num == "1")
        c = colors[kind][0]
        s.wire((cx, 277), (cx, 196), net=BORDER, w=1.2)
        s.text(cx, 116, name, size=14, anchor="middle", color=c if kind != "self"
               else INK, weight="600")
        if pin:
            s.text(cx, 136, pin, size=12, anchor="middle", color=MUTED)
        if use:
            s.text(cx, 155, use, size=12, anchor="middle", color=MUTED)
        if kind == "self":
            s.text(cx, 174, "(normal build: free)", size=12, anchor="middle",
                   color=MUTED, italic=True)
        if num in ("2",):
            s.text(cx, 174, "(self-test: same)", size=12, anchor="middle",
                   color=MUTED, italic=True)
        if num in ("1", "4"):
            s.text(cx, 174, "(self-test: free)", size=12, anchor="middle",
                   color=MUTED, italic=True)
    for i, (num, name, pin, use, kind) in enumerate(bot):
        cx = x0 + i * col_w + col_w / 2 - 8
        pad(cx, 330, num, kind, False)
        c = colors[kind][0]
        s.wire((cx, 345), (cx, 400), net=BORDER, w=1.2)
        s.text(cx, 424, name, size=14, anchor="middle", color=c, weight="600")
        if pin:
            s.text(cx, 444, pin, size=12, anchor="middle", color=MUTED)
        if use:
            s.text(cx, 463, use, size=12, anchor="middle", color=WARN)
    # PCB band texts last, with a halo, so the leader lines stop short of them
    for x, y, t, an in ((46, 258, "MAX1000 PCB", "start"),
                        (854, 258, "↑ USB connector this way (away from you)", "end"),
                        (854, 376, "board edge (socket opening faces you) ↓", "end")):
        s.text(x, y, t, size=12.5, anchor=an, color="#3d7a46",
               weight="600" if an == "start" else "normal", halo=band)
    # legend
    y = 492
    items = [("sig", "S/PDIF signal (Pmod set)"), ("pwr", "3.3 V"),
             ("gnd", "GND"), ("self", "self-test build / free"),
             ("prop", "proposed")]
    x = 30
    for kind, t in items:
        c, bg = colors[kind]
        s.el.append(f'<circle cx="{x + 9}" cy="{y}" r="8" fill="{bg}" stroke="{c}" '
                    f'stroke-width="2.2"/>')
        s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
        x += 50 + len(t) * 7.4
    y = s.para(30, 522, [
        "Labels: signal in the normal build, FPGA pin · Pmod name, what it connects "
        "to, (use in the self-test build).",
        "Inner row = pins 1–6, edge row = pins 7–12. All PIO pins are bank 2, 3.3 V; "
        "nothing sits between the FPGA and J6.",
        "These pins are used only by build.sh pmod and build_selftest.sh pmod "
        "(pins_pmod.tcl); the default build puts S/PDIF on MKR J2."], 840)
    s.h = y + 2
    s.save()


# ---------------------------------------------------------------------------
# MKR headers J1 / J2: pin map, and the perfboard carrier under the board
# ---------------------------------------------------------------------------
DNC = "#8250df"      # do not connect
# kind: (stroke / text colour, pad fill)
KINDS = {"sig": (SIG, "#ddf4ff"), "pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
         "self": (INK, INK), "prop": (WARN, WARN_BG), "dix": (MUTED, "#ffffff"),
         "dnc": (DNC, "#fbefff"), "free": (MUTED, "#ffffff")}
DASHED = ("dix",)    # drawn with a dashed outline

# MAX1000 geometry in mm (Trenz TEI0001 dimension drawing): board 61.5 x 25, header
# rows 20.32 apart and 2.34 in from the long edges, the USB-end pin pair 22.29 from
# the USB edge (the last pair is 4.10 from the Pmod-end hole, 6.2 from that edge).
MKR_FIRST = 22.29
PITCH = 2.54

# J2, pin 1..14 (D6 at the Pmod end ... 5V at the USB end):
# (pin, name, FPGA ball, use, kind, also a DIX4192 SPI pin)
J2 = [(1, "D6", "L12", "DIX4192 SDOUTA", "dix", False),
      (2, "D7", "J12", "DIX4192 SDINA", "dix", False),
      (3, "D8", "J13", "coax in (proposed)", "prop", True),
      (4, "D9", "K11", "test_out (self-test)", "self", True),
      (5, "D10", "K12", "spdif_opt → U102", "sig", True),
      (6, "D11", "J10", "4.7 kΩ link to B11", "dnc", False),
      (7, "D12", "H10", "4.7 kΩ link to G13", "dnc", False),
      (8, "D13", "H13", "spdif_in ← U101", "sig", True),
      (9, "D14", "G12", "spdif_out → R101", "sig", False),
      (10, "RESET", "E7", "nCONFIG: leave open", "dnc", False),
      (11, "GND", "", "GND: all returns", "gnd", False),
      (12, "3.3V", "", "3.3 V: U101, U102 (+ U103, X101)", "pwr", False),
      (13, "VIN", "", "power input: never feed", "dnc", False),
      (14, "5V", "", "5 V rail: not for optics", "dnc", False)]
# J1, pin 1..14 (AREF at the USB end ... D5 at the Pmod end)
J1 = ([(1, "AREF", "", "ADC_VREF (ball D3): leave open", "dnc", False)]
      + [(2 + i, f"A{i}", b, "", "free", False)
         for i, b in enumerate(("E1", "C2", "C1", "D1", "E3", "F1", "E4"))]
      + [(9, "D0", "H8", "DIX4192 RST", "dix", False),
         (10, "D1", "K10", "DIX4192 INT", "dix", False),
         (11, "D2", "H5", "CLK1n: unused", "free", False),
         (12, "D3", "H4", "X101 24.576 MHz XO †", "prop", False),
         (13, "D4", "J1", "DIX4192 BCKA", "dix", False),
         (14, "D5", "J2", "DIX4192 LRCKA", "dix", False)])


def mkr_pad(s, cx, cy, kind, square, r=9, num=None, size=10):
    c, bg = KINDS[kind]
    if square:
        s.rect(cx - r, cy - r, 2 * r, 2 * r, rx=1.5, fill=bg, stroke=c, sw=2,
               dash="3 2" if kind in DASHED else None)
    else:
        da = ' stroke-dasharray="3 2"' if kind in DASHED else ""
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{bg}" stroke="{c}" '
                    f'stroke-width="2"{da}/>')
    if num is not None:
        s.text(cx, cy + size * 0.36, str(num), size=size, anchor="middle",
               weight="700", color="#ffffff" if kind == "self" else INK)


def mkr_header():
    S = 10                      # px per mm
    x0, y0 = 325, 150           # board corner: USB end, J1 side
    s = Sheet("mkr-header", 900, 900, "MAX1000 MKR headers J1 / J2: what goes where",
              "Board seen from above (component side), USB end up. Default (MKR) pin "
              "set. Square pad = pin 1.")
    s.text(24, 84, "Pin-1 ends and the J1 / J2 sides come from the Trenz drawings and "
           "3D render: check the silkscreen on your board.", size=12.5, color=WARN)
    band = "#eef6ee"

    def bx(mm):                 # across the board, from the J1 edge
        return round(x0 + mm * S, 1)

    def by(mm):                 # along the board, from the USB edge
        return round(y0 + mm * S, 1)

    def rowy(k):                # header pin row k, 0 = USB end
        return by(MKR_FIRST + k * PITCH)

    xj1, xj2 = bx(2.34), bx(25 - 2.34)
    xj3, xj4 = bx(2.34 + PITCH), bx(25 - 2.34 - PITCH)
    # board, USB receptacle and Pmod socket
    s.rect(x0, y0, 250, 615, rx=12, fill=band, stroke="#8fb996", sw=1.5)
    s.rect(bx(8.5), by(-1.6), 80, 58, rx=4, fill="#d8dee4", stroke=MUTED, sw=1.4)
    s.text(bx(12.5), by(1.4), "USB", size=12, anchor="middle", weight="600")
    s.rect(bx(5.5), by(59.6), 140, 74, rx=4, fill="#2d333b", stroke="#2d333b")
    s.text(bx(12.5), by(59.6) + 50, "Pmod J6", size=12.5, anchor="middle",
           color="#ffffff", weight="600")
    for hx in (xj1, xj2):
        for hy in (by(2.09), by(61.5 - 2.09)):
            s.el.append(f'<circle cx="{hx}" cy="{hy}" r="11" fill="#ffffff" '
                        f'stroke="#8fb996" stroke-width="1.5"/>')
    # user LEDs along the J2 edge, above J4
    for i in range(8):
        s.rect(bx(22.0), by(9.0 + i * 1.35) - 4, 13, 8, rx=1, fill="#ff8182",
               stroke="#cf222e", sw=1)
    s.text(bx(21.0), by(14.2), "LED1..8", size=12, anchor="end", color="#3d7a46")
    s.text(bx(12.5), by(44.5), "MAX1000", size=14, anchor="middle", weight="600",
           color="#3d7a46")
    s.text(bx(12.5), by(46.5), "top view", size=12, anchor="middle",
           color="#3d7a46")
    s.text(bx(12.5), by(8.5), "↑ USB end", size=12, anchor="middle",
           color="#3d7a46")
    s.text(bx(12.5), by(56.4), "↓ Pmod end", size=12, anchor="middle",
           color="#3d7a46")
    # J3 / J4: optional headers 2.54 mm inboard
    s.rect(xj3 - 12, rowy(0) - 12, 24, 2 * 25.4 + 24, rx=3, fill="none", stroke=WARN,
           sw=1.3, dash="4 3")
    s.rect(xj4 - 12, rowy(0) - 12, 24, 5 * 25.4 + 24, rx=3, fill="none", stroke=WARN,
           sw=1.3, dash="4 3")
    for k in range(3):
        mkr_pad(s, xj3, rowy(k), "free", k == 0, r=7)
    for k in range(6):
        mkr_pad(s, xj4, rowy(k), "free", k == 0, r=7)
    s.lines(xj3 + 18, rowy(0) + 4.5, ["J3", "AIN, GND,", "A7"], size=11.5,
            color=WARN, step=15)
    s.lines(xj4 - 18, rowy(1.5) + 4.5, ["J4", "JTAG"], size=11.5, anchor="end",
            color=WARN, step=15)
    s.text(xj1, by(MKR_FIRST - 1.8), "J1", size=13, anchor="middle", weight="600")
    s.text(xj2, by(MKR_FIRST - 1.8), "J2", size=13, anchor="middle", weight="600")

    def use_color(kind):
        return MUTED if kind in ("dix", "self", "free") else KINDS[kind][0]

    # J2 on the right: pin 14 (5V) at the USB end
    for pin, name, ball, use, kind, dix in J2:
        cy = rowy(14 - pin)
        s.wire((xj2 + 9, cy), (594, cy), net=BORDER, w=1.2)
        mkr_pad(s, xj2, cy, kind, pin == 1, num=pin)
        s.text(600, cy + 4.5, name, size=13, color=KINDS[kind][0], weight="600")
        s.text(650, cy + 4.5, ball, size=12, color=MUTED)
        s.text(688, cy + 4.5, use + (" *" if dix else ""), size=12.5,
               color=use_color(kind))
    # J1 on the left: pin 1 (AREF) at the USB end
    for pin, name, ball, use, kind, dix in J1:
        cy = rowy(pin - 1)
        s.wire((xj1 - 9, cy), (306, cy), net=BORDER, w=1.2)
        mkr_pad(s, xj1, cy, kind, pin == 1, num=pin)
        s.text(300, cy + 4.5, name, size=13, anchor="end", color=KINDS[kind][0],
               weight="600")
        s.text(254, cy + 4.5, ball, size=12, anchor="end", color=MUTED)
        if use:
            s.text(218, cy + 4.5, use, size=12.5, anchor="end", color=use_color(kind))
    # A0..A6: one bracket
    ya, yb = rowy(1) - 6, rowy(7) + 6
    s.wire((224, ya), (218, ya), (218, yb), (224, yb), net=MUTED, w=1.2)
    s.lines(208, (ya + yb) / 2 - 14, ["ADC inputs, bank 1A:", "unused (GPIO only",
                                      "without the ADC)"], size=12.5, anchor="end",
            color=MUTED, step=18)
    # legend, two rows
    y = by(61.5) + 100
    rows = [[("sig", "S/PDIF test (MKR set)"), ("pwr", "3.3 V"), ("gnd", "GND"),
             ("self", "self-test only"), ("prop", "planned / proposed")],
            [("dnc", "do not connect"), ("dix", "optional DIX4192 board"),
             ("free", "unused")]]
    for row in rows:
        x = 30
        for kind, t in row:
            mkr_pad(s, x + 9, y, kind, False, r=8)
            s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
            x += 50 + len(t) * 7.4
        y += 26
    y = s.para(30, y + 10, [
        "† planned for the final build: X101, a 24.576 MHz oscillator on the carrier, "
        "into D3 (CLK1p, a dedicated clock input). With the optional DIX4192 board, "
        "D3 would carry its RXCKO instead.",
        "* also a DIX4192 SPI pin (CS, CCLK, CDIN, CDOUT). The optional DIX4192 board "
        "would replace the carrier; to use both, build the Pmod pin set.",
        "J2-11 is the only ground pin on J1 / J2. J2-12 is the board's 3.3 V rail, "
        "with no fuse. J3 and J4 (dashed) are optional; fitted pins-down, their tips "
        "end about 2.5 mm above a carrier."], 840)
    s.h = round(y + 2)
    s.save()


def hop_rail(s, y, x1, x2, hops, net, r=6, dash=None):
    """Horizontal wire from x1 to x2 that hops (semicircle) over the given xs."""
    d = f"M{x1},{y}"
    for hx in sorted(hops):
        d += f" L{hx - r},{y} a{r},{r} 0 0 1 {2 * r},0"
    d += f" L{x2},{y}"
    da = f' stroke-dasharray="{dash}"' if dash else ""
    s.el.append(f'<path d="{d}" fill="none" stroke="{net}" stroke-width="2.4" '
                f'stroke-linejoin="round" stroke-linecap="round"{da}/>')


def mkr_carrier():
    S = 11                                  # px per mm
    ox, oy = 104, 707                       # where mm (0, 0) is: USB edge, J1 row
    s = Sheet("mkr-carrier", 900, 1000,
              "Perfboard carrier under the MAX1000 (top view)",
              "Suggested layout, roughly to scale. The MAX1000 (dashed) presses into "
              "the two sockets, component side up.")

    def X(mm):
        return round(ox + mm * S, 1)

    def Y(mm):
        return round(oy - mm * S, 1)

    def c(k):                   # grid column k: J2 pin 14 - k, J1 pin k + 1
        return MKR_FIRST + k * PITCH

    def r(k):                   # grid row k: 0 = J1, 8 = J2
        return k * PITCH

    def P(kc, kr):
        return (X(c(kc)), Y(r(kr)))

    # perfboard and its 0.1-inch grid, aligned to the sockets
    s.rect(X(-4), Y(51.5), 74 * S, 71 * S, rx=6, fill="#f7f1e1", stroke="#c9b98f",
           sw=1.5)
    for kc in range(-10, 20):
        for kr in range(-8, 21):
            if -3.2 < c(kc) < 69.2 and -18.7 < r(kr) < 50.8:
                s.el.append(f'<circle cx="{X(c(kc))}" cy="{Y(r(kr))}" r="1.6" '
                            f'fill="#d8cba6"/>')
    # keep-out zones under J4 and J3
    for k0, k1, kr, t in ((0, 5, 7, "J4 pin tips: keep bare"),
                          (0, 2, 1, "J3 tips: bare")):
        x1, x2 = X(c(k0) - 1.5), X(c(k1) + 1.5)
        s.rect(x1, Y(r(kr) + 1.5), x2 - x1, 3 * S, rx=3, fill=WARN_BG, stroke=WARN,
               sw=1.2, dash="4 3")
        s.text((x1 + x2) / 2, Y(r(kr)) + 4, t, size=11.5, anchor="middle",
               color=WARN)
    # sockets: 1 x 14 female headers on rows 0 and 8
    for kr in (0, 8):
        s.rect(X(c(0) - 1.27), Y(r(kr) + 1.27), round(14 * PITCH * S, 1),
               round(PITCH * S, 1), rx=2, fill="#2d333b", stroke="#2d333b", sw=1)
        for kc in range(14):
            x, y = P(kc, kr)
            s.rect(x - 4, y - 4, 8, 8, rx=1, fill="#8c959f", stroke="#8c959f", sw=1)
    s.text(X(c(13) + 2.2), Y(r(8)) + 4.5, "J2", size=13, weight="600")
    s.text(X(c(13) + 2.2), Y(r(0)) + 4.5, "J1", size=13, weight="600")
    # MAX1000 outline (it sits above the carrier), its USB receptacle and Pmod J6
    s.rect(X(0), Y(22.66), 61.5 * S, 25 * S, rx=10, fill="none", stroke=INK, sw=1.4,
           dash="7 5")
    s.rect(X(-1.4), Y(14.16), 6 * S, 8 * S, rx=3, fill="none", stroke=MUTED, sw=1.2,
           dash="4 3")
    s.text(X(1.6), Y(10.16) + 4.5, "USB", size=11.5, anchor="middle", color=MUTED)
    s.rect(X(61.5), Y(16.66), 4.5 * S, 13 * S, rx=3, fill="none", stroke=MUTED,
           sw=1.2, dash="4 3")
    s.text(X(63.2), Y(10.16) + 4.5, "J6", size=11.5, anchor="middle", color=MUTED)
    s.lines(X(13), Y(18), ["MAX1000", "outline"], size=12, anchor="middle",
            step=16)
    s.text(X(-2), Y(-17.3), "J1 socket: only J1-12 (D3) gets wired, to X101 (planned). "
           "AREF (J1-1) and 5V (J2-14) are at the USB end.", size=12, color=MUTED)
    # J2 pin labels under the row, inside the outline, rotated
    labels = {0: ("J2-14 5V: open", "dnc"), 1: ("J2-13 VIN: open", "dnc"),
              2: ("J2-12 3.3 V", "pwr"), 3: ("J2-11 GND", "gnd"),
              4: ("J2-10 RESET: open", "dnc"), 5: ("J2-9 D14 spdif_out", "sig"),
              6: ("J2-8 D13 spdif_in", "sig"), 7: ("J2-7 D12: open", "dnc"),
              8: ("J2-6 D11: open", "dnc"), 9: ("J2-5 D10 spdif_opt", "sig"),
              10: ("J2-4 D9 test_out", "self"), 11: ("J2-3 D8 coax in?", "prop"),
              12: ("J2-2 D7", "dix"), 13: ("J2-1 D6 (pin 1)", "dix")}
    for kc, (t, kind) in labels.items():
        x, y = round(X(c(kc)) + 4, 1), Y(15.4)
        s.el.append(f'<text x="{x}" y="{y}" font-size="11.5" text-anchor="end" '
                    f'fill="{KINDS[kind][0]}" font-weight="600" '
                    f'transform="rotate(-90 {x} {y})">{escape(t)}</text>')
    for kc in (0, 1, 4, 7, 8):                  # not connected: cross on the contact
        x, y = P(kc, 8)
        for a, b in (((-6, -6), (6, 6)), ((-6, 6), (6, -6))):
            s.wire((x + a[0], y + a[1]), (x + b[0], y + b[1]), net=DNC, w=2.2)

    # ---- nets: GND rail on row 10, 3.3 V rail on row 11 --------------------
    def vw(kc, k0, k1, net):
        s.wire(P(kc, k0), P(kc, k1), net=net, w=2.4)

    hop_rail(s, Y(r(10)), X(c(-4)), X(c(14)), [X(c(k)) for k in (2, 5, 6, 12)], GND)
    hop_rail(s, Y(r(11)), X(c(2)), X(c(13)), [X(c(k)) for k in (5, 6, 8, 12)], PWR)
    vw(3, 8, 10, GND)                           # J2-11 up to the GND rail
    vw(2, 8, 11, PWR)                           # J2-12 up to the 3.3 V rail
    vw(5, 8, 12, SIG)                           # J2-9 D14 to R101
    s.wire(P(3, 16), P(1, 16), P(-2, 16), P(-2, 17), net=SIG, w=2.4)  # to J101 tip
    vw(1, 10, 12, GND)                          # R102 to the GND rail
    vw(-4, 10, 17, GND)                         # J101 shield to the GND rail
    s.wire(P(6, 8), P(6, 14), P(7, 14), P(7, 15), net=SIG, w=2.4)   # D13 to Vout
    vw(8, 10, 15, GND)                          # U101 GND
    s.wire(P(10, 13), P(9, 13), P(9, 15), net=PWR, w=2.4)   # L101 to U101 Vcc
    s.wire(P(9, 8), P(9, 8.75), P(12, 8.75), P(12, 15), net=SIG, w=2.4)  # D10 to Vin
    vw(13, 11, 15, PWR)                         # U102 Vcc
    vw(14, 10, 15, GND)                         # U102 GND
    for kc, kr, net in ((3, 10, GND), (2, 11, PWR), (1, 10, GND), (-4, 10, GND),
                        (8, 10, GND), (10, 11, PWR), (13, 11, PWR), (14, 10, GND),
                        (1, 16, SIG), (8, 14, GND), (9, 14, PWR), (13, 14, PWR),
                        (14, 14, GND)):
        s.dot(*P(kc, kr), net=net)
    s.text(X(c(-4)) - 8, Y(r(10)) + 4.5, "GND", size=12, anchor="end", color=GND,
           weight="600")
    s.text(X(c(14)) + 8, Y(r(11)) + 4.5, "3.3 V", size=12, color=PWR, weight="600")

    # ---- planned: X101, the 24.576 MHz oscillator of the final build ----------
    # beside J1-12 (D3, CLK1p), outside the MAX1000 outline. Its GND and 3.3 V
    # are a dedicated pair from the J2-11 / J2-12 socket pins (the star point),
    # not taps on the U101/U102 rails; the pair runs round the Pmod end, clear
    # of J6 and the outline. Dashed = planned.
    PL = "6 4"
    (xg0, y8), (xp0, _) = P(3, 8), P(2, 8)           # J2-11, J2-12 contacts
    yg, yp = Y(r(9.2)), Y(r(9.62))                   # pair, above the socket
    xg1, xp1 = X(c(18)) - 5, X(c(18)) + 5            # pair, outside J6
    s.wire((xg0, y8), (xg0 + 10, y8 - 10), (xg0 + 10, yg), net=GND, w=2.4, dash=PL)
    hop_rail(s, yg, xg0 + 10, xg1, [X(c(k)) for k in (5, 6, 12)], GND, r=4,
             dash=PL)
    s.wire((xg1, yg), (xg1, Y(r(-2))), P(15, -2), net=GND, w=2.4, dash=PL)
    s.wire((xp0, y8), (xp0 + 10, y8 - 10), (xp0 + 10, yp), net=PWR, w=2.4, dash=PL)
    hop_rail(s, yp, xp0 + 10, xp1, [X(c(k)) for k in (3, 5, 6, 12)], PWR, r=4,
             dash=PL)
    s.wire((xp1, yp), (xp1, Y(r(-6))), P(11, -6), P(11, -4), net=PWR, w=2.4,
           dash=PL)
    s.wire(P(15, -4), P(15, -6), net=PWR, w=2.4, dash=PL)       # E/D high
    s.wire(P(11, -2), P(11, 0), net=SIG, w=2.4, dash=PL)        # OUT to J1-12
    s.dot(*P(15, -6), net=PWR)
    x, y = P(11, 0)                                             # J1-12 contact
    s.rect(x - 4, y - 4, 8, 8, rx=1, fill=SIG, stroke=SIG, sw=1)
    s.text(x + 8, Y(-3.4), "J1-12 D3", size=11.5, color=SIG, weight="600")
    xl, xr = X(c(10.6)), X(c(15.4))
    yt, yb = Y(r(-1.6)), Y(r(-4.6))
    s.rect(xl, yt, round(xr - xl, 1), round(yb - yt, 1), rx=4, fill="#ffffff",
           stroke=WARN, sw=1.6, dash="5 3")
    # C108 straight across the Vcc and GND pads (diagonal corners)
    (x1, y1), (x2, y2) = P(11, -4), P(15, -2)
    mx, my = round((x1 + x2) / 2, 1), round((y1 + y2) / 2, 1)
    ang = round(math.degrees(math.atan2(y2 - y1, x2 - x1)), 2)
    half = round(math.hypot(x2 - x1, y2 - y1) / 2, 1)
    s.el.append(
        f'<g transform="translate({mx} {my}) rotate({ang})">'
        f'<line x1="{-half}" y1="0" x2="-4" y2="0" stroke="{PWR}" stroke-width="2"/>'
        f'<line x1="4" y1="0" x2="{half}" y2="0" stroke="{GND}" stroke-width="2"/>'
        f'<line x1="-4" y1="-10" x2="-4" y2="10" stroke="{INK}" stroke-width="3"/>'
        f'<line x1="4" y1="-10" x2="4" y2="10" stroke="{INK}" stroke-width="3"/></g>')
    s.text(mx - 24, my - 10, "C108 10 nF", size=11.5, anchor="middle", weight="600",
           halo="#ffffff")
    for (kc, kr), name, net, side in (((11, -2), "OUT", SIG, "l"),
                                      ((15, -2), "GND", GND, "rb"),
                                      ((11, -4), "Vcc", PWR, "l"),
                                      ((15, -4), "E/D", PWR, "in")):
        x, y = P(kc, kr)
        if name == "E/D":                       # pin 1: square pad
            s.rect(x - 4.5, y - 4.5, 9, 9, rx=1, fill="#ffffff", stroke=net, sw=2)
        else:
            s.el.append(f'<circle cx="{x}" cy="{y}" r="4.5" fill="#ffffff" '
                        f'stroke="{net}" stroke-width="2"/>')
        if side == "l":
            s.text(x - 15, y + 4, name, size=10.5, anchor="end", color=net)
        elif side == "rb":                      # below the incoming GND wire
            s.text(x + 15, y + 17, name, size=10.5, color=net)
        else:
            s.text(x - 9, y + 4, name, size=10.5, anchor="end", color=net)
    s.lines(X(c(10.6)) - 34, yt + 26, ["X101 (planned)"], size=13, anchor="end",
            color=WARN, weight="600")
    s.lines(X(c(10.6)) - 34, yt + 43, ["24.576 MHz XO,", "pin 1 = E/D (square)"],
            size=12, anchor="end", color=MUTED, step=16)

    # ---- parts -------------------------------------------------------------
    def part_v(kc, k0, k1, ref, w=2.4, left=False):
        """Part standing between rows k0 and k1 of column kc, labelled beside it."""
        x, ya = P(kc, k0)
        _, yb = P(kc, k1)
        top, bot = min(ya, yb) + 8, max(ya, yb) - 8
        s.rect(round(x - w * S / 2, 1), top, round(w * S, 1), bot - top, rx=3,
               fill="#ffffff", stroke=INK, sw=1.6)
        tx = x - w * S / 2 - 5 if left else x + w * S / 2 + 5
        s.text(round(tx, 1), (top + bot) / 2 + 4.5, ref, size=12, weight="600",
               anchor="end" if left else "start")

    def part_h(k0, k1, kr, ref, above=True):
        xa, y = P(k0, kr)
        xb, _ = P(k1, kr)
        left, right = min(xa, xb) + 6, max(xa, xb) - 6
        s.rect(left, y - 7, right - left, 14, rx=3, fill="#ffffff", stroke=INK, sw=1.6)
        s.text((left + right) / 2, y - 12 if above else y + 23, ref, size=12,
               anchor="middle", weight="600")

    part_v(5, 12, 16, "R101", left=True)
    part_h(5, 3, 16, "C102")
    part_v(1, 12, 16, "R102")
    part_v(10, 11, 13, "L101", w=2.6)
    part_h(8, 9, 14, "C101", above=False)
    part_h(13, 14, 14, "C103", above=False)

    def module(kc, ref, sub, pins, into):
        """TOSLINK module: pins on row 15, columns kc-1..kc+1; port at the top."""
        cx = X(c(kc))
        top, bot = Y(r(15) + 12.0), Y(r(15) - 1.5)
        w = round(9.7 * S, 1)
        s.rect(round(cx - w / 2, 1), top, w, round(bot - top, 1), rx=4, fill="#eaeef2",
               stroke=INK, sw=1.6)
        s.rect(cx - 22, top - 8, 44, 12, rx=2, fill="#d0d7de", stroke=INK, sw=1.4)
        s.text(cx, top + 30, ref, size=13, anchor="middle", weight="600")
        s.text(cx, top + 47, sub, size=12, anchor="middle", color=MUTED)
        for i, (name, net) in enumerate(pins):
            x, y = P(kc - 1 + i, 15)
            s.el.append(f'<circle cx="{x}" cy="{y}" r="4.5" fill="#ffffff" '
                        f'stroke="{net}" stroke-width="2"/>')
            s.text(x, y - 10, name, size=10.5, anchor="middle", color=net)
        if into:
            s.fibre((cx, top - 46), (cx, top - 12))
        else:
            s.fibre((cx, top - 10), (cx, top - 46))
        return cx, top

    cx, top = module(8, "U101", "PLR135", [("Vout", SIG), ("GND", GND), ("Vcc", PWR)],
                     True)
    s.text(cx - 16, top - 26, "optical in", size=12, anchor="end", color=MUTED)
    for dx in (-3.81, 3.81):                    # latch pegs: 3.2 mm holes
        s.el.append(f'<circle cx="{round(cx + dx * S, 1)}" cy="{Y(r(15) + 3.81)}" '
                    f'r="{1.6 * S}" fill="none" stroke="{MUTED}" stroke-width="1.2" '
                    f'stroke-dasharray="3 2"/>')
    cx, top = module(13, "U102", "PLT133", [("Vin", SIG), ("Vcc", PWR), ("GND", GND)],
                     False)
    s.text(cx + 16, top - 26, "optical out", size=12, color=MUTED)
    s.lines(cx, top + 62, ["unverified:", "pin-1 end,", "support side"], size=11,
            anchor="middle", color=WARN, step=14)
    for kc in (12, 14):                         # support pins: 1.1 mm holes
        s.el.append(f'<circle cx="{X(c(kc))}" cy="{Y(r(15) + 2.62)}" r="7" '
                    f'fill="none" stroke="{MUTED}" stroke-width="1.2" '
                    f'stroke-dasharray="3 2"/>')
    # J101 RCA: body around its two leads, socket opening at the top edge
    xl, xr = X(c(-4) - 2.2), X(c(-2) + 2.2)
    top, bot = Y(51), Y(r(17) - 2)
    xm = round((xl + xr) / 2, 1)
    s.rect(xl, top, round(xr - xl, 1), round(bot - top, 1), rx=4, fill="#eaeef2",
           stroke=INK, sw=1.6)
    s.el.append(f'<circle cx="{xm}" cy="{top + 24}" r="13" fill="#ffffff" '
                f'stroke="{INK}" stroke-width="2"/>')
    s.el.append(f'<circle cx="{xm}" cy="{top + 24}" r="3.5" fill="{INK}"/>')
    for kc, net in ((-2, SIG), (-4, GND)):      # metric pins: drilled, off grid
        x, y = P(kc, 17)
        s.el.append(f'<circle cx="{x}" cy="{y}" r="7" fill="#ffffff" '
                    f'stroke="{net}" stroke-width="1.6" stroke-dasharray="3 2"/>')
    s.text(xl - 8, top + 30, "J101", size=13, anchor="end", weight="600")
    s.lines(xl - 8, top + 47, ["RCA, metric pins:", "drill, or panel", "RCA on a lead"],
            size=12, anchor="end", color=MUTED, step=16)
    s.wire((xm, top - 4), (xm, top - 40), net=SIG, w=3)
    s.text(xm + 10, top - 22, "coax out", size=12, color=MUTED)

    y = s.note(24, Y(-19.5) + 22, 852, [
        "Sockets: two 1 × 14 female headers, 8 grid pitches (20.32 mm) apart. Not "
        "keyed: the MAX1000's USB end goes where AREF (J1-1) and 5V (J2-14) are. "
        "Wire only J2-12, J2-11, J2-9, J2-8 and J2-5 (J2-4 for a scope; J2-3 and "
        "J1-12 later); leave RESET (J2-10) and the rest of J1 unwired. All returns go "
        "to J2-11.",
        "Planned (dashed): X101, the 24.576 MHz oscillator of the final build, "
        "outside the outline beside J1-12 (D3, a dedicated clock input), its OUT pad "
        "about 5 mm from the pin. Its GND and 3.3 V are a dedicated pair soldered to "
        "the J2-11 and J2-12 socket pins (the star point), not taps on the U101/U102 "
        "rails, run side by side (or twisted) round the Pmod end; C108 10 nF goes "
        "straight across X101's Vcc and GND pads. The pads are "
        "drawn on the grid: wire them by name (Crystek glued upside down, or the NDK "
        "part on a breakout).",
        "Parts stay outside the MAX1000 outline: the S/PDIF parts beside the J2 edge, "
        "X101 beside J1. L101, C101 and "
        "C103 within 7 mm of their module; R101 as close to J2-9 as the rails allow "
        "(here about 10 mm). Drawn from the component side: from the solder side "
        "everything is mirrored (USB end on the right). Rails on the underside; a "
        "hop, or a crossing without a dot, is not a connection.",
        "Dashed circles are holes to drill (or clip the pegs and glue the part): "
        "U101 latch pegs 3.2 mm, U102 support pins 1.1 mm, J101's metric pins; or use "
        "a panel RCA on a short lead. U102's pin-1 end and support-pin side are "
        "unverified: find the 1 mark and wire Vin, Vcc and GND by name."])
    s.h = round(y + 16)
    s.save()


# ---------------------------------------------------------------------------
# Optical input: PLR135
# ---------------------------------------------------------------------------
def hdr_block(s, x, y, w, h, pins, side="r", title=("MAX1000", "MKR J2 (Pmod J6)"),
              title_y=None):
    """MAX1000 header as a block. pins: (y, MKR pin, Pmod pin, name, Pmod name).

    The MKR pin (e.g. "J2-8") is written on the stub, the name inside the box, and
    the Pmod alternative (e.g. "Pmod J6-1 · M3") in grey under the name.
    """
    nets = {"3.3 V": PWR, "GND": GND}
    s.block(x, y, w, h, [(side, py, "", name, nets.get(name, SIG))
                         for py, _, _, name, _ in pins], title=title, title_y=title_y)
    out = {}
    for py, mkr, pmod, name, alt in pins:
        out[mkr] = (x + w + STUB, py) if side == "r" else (x - STUB, py)
        if side == "r":
            s.text(x + w + 5, py - 6, mkr, size=12, color=MUTED)
            s.text(x + w - 9, py + 21, f"Pmod {pmod}" + (f" · {alt}" if alt else ""),
                   size=12, anchor="end", color=MUTED)
        else:
            s.text(x - 5, py - 6, mkr, size=12, anchor="end", color=MUTED)
            s.text(x + 9, py + 21, f"Pmod {pmod}" + (f" · {alt}" if alt else ""),
                   size=12, color=MUTED)
    return out


def optical_in():
    s = Sheet("optical-in", 900, 440, "Optical input: PLR135 receiver",
              "TOSLINK in → spdif_in: MKR J2-8 (D13, PIN_H13), or Pmod J6-1 "
              "(PIN_M3). U101 runs from 3.3 V through an LC filter.")
    j = hdr_block(s, 40, 84, 170, 266,
                  [(150, "J2-12", "J6-6", "3.3 V", None),
                   (230, "J2-11", "J6-5", "GND", None),
                   (310, "J2-8", "J6-1", "D13 · H13", "M3")])
    u = s.block(560, 84, 180, 266,
                [("l", 150, "3", "Vcc", PWR), ("l", 230, "2", "GND", GND),
                 ("l", 310, "1", "Vout", SIG)],
                title=("U101", "PLR135/T9", "optical receiver"))
    # supply
    s.wire(j["J2-12"], (330, 150), net=PWR)
    s.inductor(330, 150, "L101", "47 µH")
    s.wire((390, 150), u["3"], net=PWR)
    s.dot(450, 150, PWR)
    s.wire((450, 150), (450, 170), net=PWR)
    s.capacitor(450, 170, "C101", "100 nF", v=True, net=GND)
    s.wire((450, 210), (450, 230), net=GND)
    s.dot(450, 230, GND)
    s.wire(j["J2-11"], u["2"], net=GND)
    s.label(290, 142, "3.3 V", net=PWR)
    s.label(290, 222, "GND", net=GND)
    # signal
    s.wire(u["1"], j["J2-8"], net=SIG)
    arrow_on(s, 385, 310, "left")
    s.label(385, 300, "spdif_in")
    # optical port and fibre
    pe = s.port(740, 217)
    s.fibre((872, 217), (pe[0] + 4, 217))
    s.lines(872, 186, ["TOSLINK fibre in"], size=12.5, anchor="end", color=MUTED)
    s.lines(872, 266, ["Juli@ optical out", "or VT1708S optical out"], size=12.5,
            anchor="end", color=MUTED)
    y = s.para(24, 384, [
        "L101 and C101 within 7 mm of U101 (datasheet application circuit). U101 "
        "must run from 3.3 V, not 5 V: its output then stays below the FPGA's "
        "4.12 V limit.",
        "Pin numbers are for PLR135/T9. PLR135/T numbers them the other way "
        "(1 Vcc, 3 Vout); the physical order is the same, so wire by name."],
        852, step=20)
    s.h = y + 2
    s.save()


def optical_out():
    s = Sheet("optical-out", 900, 460, "Optical output: PLT133 transmitter",
              "spdif_opt → TOSLINK out: MKR J2-5 (D10, PIN_K12), or Pmod J6-4 "
              "(PIN_M1). Same stream as the coax output.")
    j = hdr_block(s, 40, 84, 170, 266,
                  [(150, "J2-12", "J6-6", "3.3 V", None),
                   (230, "J2-11", "J6-5", "GND", None),
                   (310, "J2-5", "J6-4", "D10 · K12", "M1")])
    u = s.block(560, 84, 180, 266,
                [("l", 150, "2", "Vcc", PWR), ("l", 230, "3", "GND", GND),
                 ("l", 310, "1", "Vin", SIG), ("b", 640, "4", "NC", INK),
                 ("b", 700, "5", "NC", INK)],
                title=("U102", "PLT133/T10W", "optical transmitter"))
    s.noconn(*u["4"])
    s.noconn(*u["5"])
    s.wire(j["J2-12"], u["2"], net=PWR)
    s.dot(450, 150, PWR)
    s.wire((450, 150), (450, 170), net=PWR)
    s.capacitor(450, 170, "C103", "100 nF", v=True, net=GND)
    s.wire((450, 210), (450, 230), net=GND)
    s.dot(450, 230, GND)
    s.wire(j["J2-11"], u["3"], net=GND)
    s.label(330, 142, "3.3 V", net=PWR)
    s.label(330, 222, "GND", net=GND)
    s.wire(j["J2-5"], u["1"], net=SIG)
    arrow_on(s, 385, 310, "right")
    s.label(385, 300, "spdif_opt")
    pe = s.port(740, 217)
    s.fibre((pe[0], 217), (872, 217))
    s.lines(872, 186, ["TOSLINK fibre out"], size=12.5, anchor="end", color=MUTED)
    s.lines(872, 266, ["loop back into U101,", "or a soundbar / AVR"], size=12.5,
            anchor="end", color=MUTED)
    y = s.para(24, 406, [
        "C103 within 7 mm of U102. Pins 4 and 5 are mechanical support pins (no "
        "connection). Vin floating = LED on, so U102 glows while the FPGA is "
        "unconfigured.",
        "Check the '1' mark on the part: which end is pin 1 is unclear in the "
        "drawing, and older PLT133 sheets reportedly number 1 GND, 3 Vin."],
        852, step=20)
    s.h = y + 2
    s.save()


# ---------------------------------------------------------------------------
# Coax output: resistor network, with and without pulse transformer
# ---------------------------------------------------------------------------
def coax_out():
    s = Sheet("coax-out", 900, 470, "Coax output: resistor network",
              "spdif_out → 75 Ω, 0.5 Vpp S/PDIF on an RCA socket. MKR J2-9 (D14, "
              "PIN_G12), or Pmod J6-2 (PIN_L3).")
    j = hdr_block(s, 40, 84, 170, 266,
                  [(170, "J2-9", "J6-2", "D14 · G12", "L3"),
                   (300, "J2-11", "J6-5", "GND", None)])
    s.lines(125, 230, ["pin driver", "≈ 35 Ω (IBIS)"], size=12, anchor="middle",
            color=MUTED)
    s.wire(j["J2-9"], (270, 170))
    s.resistor(270, 170, "R101", "220 Ω")
    s.wire((330, 170), (370, 170))
    s.capacitor(370, 170, "C102", "100 nF")
    s.wire((410, 170), (560, 170))
    s.dot(480, 170)
    s.resistor(480, 200, "R102", "110 Ω", v=True, net=GND)
    s.wire((480, 170), (480, 200))
    s.wire((480, 260), (480, 300), net=GND)
    s.dot(480, 300, GND)
    tip, sh = s.rca(590, 170, "J101", "RCA socket")
    s.wire(sh, (590, 300), net=GND)
    s.wire(j["J2-11"], (590, 300), net=GND)
    s.label(290, 292, "GND", net=GND)
    # cable and receiver
    s.wire((603, 170), (720, 170), net=INK, w=5)
    s.wire((603, 170), (720, 170), net="#ffffff", w=2)
    s.text(662, 156, "75 Ω coax", size=12, anchor="middle", color=MUTED)
    s.rect(720, 100, 150, 240, rx=8, fill="#ffffff", stroke=MUTED, dash="6 5")
    s.lines(795, 124, ["Juli@ coax in"], size=13, anchor="middle", weight="600")
    s.lines(795, 142, ["(receiver)"], size=12, anchor="middle", color=MUTED)
    s.wire((720, 170), (770, 170))
    s.wire((770, 170), (770, 200))
    s.resistor(770, 200, "RL", "75 Ω", v=True, net=GND)
    s.ground(770, 260)
    # results box
    y = s.note(24, 372, 852, [
        "Source ≈ 77 Ω · 0.49 Vpp into 75 Ω at 3.3 V, 0.45–0.53 Vpp over supply "
        "and temperature (spec 0.4–0.6).",
        "High-pass corner ≈ 5.3 kHz (1.6 % droop over the longest 3-UI run) · "
        "FPGA pin current ≈ ±5.5 mA (abs max ±25 mA).",
        "C102 between R101 and R102 blocks DC, so the pin never drives a DC load. "
        "Keep R101 at the header pin (J2-9 or J6-2)."])
    s.h = y + 16
    s.save()


def coax_out_iso():
    s = Sheet("coax-out-iso", 900, 450, "Coax output with pulse transformer "
              "(for a TV or AVR)",
              "Same network; T101 across R102 isolates the socket from the board "
              "ground (2 kV).")
    j = hdr_block(s, 40, 84, 170, 266,
                  [(170, "J2-9", "J6-2", "D14 · G12", "L3"),
                   (300, "J2-11", "J6-5", "GND", None)])
    s.wire(j["J2-9"], (260, 170))
    s.resistor(260, 170, "R101", "220 Ω")
    s.wire((320, 170), (350, 170))
    s.capacitor(350, 170, "C102", "100 nF")
    s.wire((390, 170), (560, 170))
    s.dot(450, 170)
    s.wire((450, 170), (450, 200))
    s.resistor(450, 200, "R102", "110 Ω", v=True, net=GND)
    s.wire((450, 260), (450, 300), net=GND)
    s.dot(450, 300, GND)
    s.wire(j["J2-11"], (560, 300), net=GND)
    s.label(290, 292, "GND", net=GND)
    # transformer: primary 1-2 at x=560, secondary 3-4 at x=620
    xp, xs, yt, yb = 560, 620, 170, 300
    s.wire((xp, yb), (xp, 275), net=GND)
    s.wire((xp, yt), (xp, 195))
    d1 = f"M{xp},195 " + " ".join("a10,10 0 0 1 0,20" for _ in range(4))
    d2 = f"M{xs},195 " + " ".join("a10,10 0 0 0 0,20" for _ in range(4))
    for d in (d1, d2):
        s.el.append(f'<path d="{d}" fill="none" stroke="{INK}" stroke-width="2.2"/>')
    for cx in (586, 594):
        s.wire((cx, 190), (cx, 280), net=INK, w=2)
    s.el.append(f'<circle cx="{xp + 14}" cy="188" r="3.5" fill="{INK}"/>')
    s.el.append(f'<circle cx="{xs - 14}" cy="188" r="3.5" fill="{INK}"/>')
    s.wire((xs, 195), (xs, yt))
    s.wire((xs, 275), (xs, yb), net=INK)
    s.text(xp - 8, 188, "1", size=12, anchor="end", color=MUTED)
    s.text(xp - 8, 292, "2", size=12, anchor="end", color=MUTED)
    s.text(xs + 8, 188, "3", size=12, color=MUTED)
    s.text(xs + 8, 292, "4", size=12, color=MUTED)
    s.text(592, 322, "T101", anchor="end", weight="600")
    s.text(592, 340, "PE-65612NL 1:1", anchor="end", size=12.5, color=MUTED)
    # isolated side
    s.rect(604, 96, 272, 262, rx=10, fill="none", stroke=WARN, sw=1.2, dash="6 5")
    s.text(866, 116, "isolated: no link to board GND", size=12, anchor="end",
           color=WARN)
    s.wire((xs, yt), (700, yt))
    tip, sh = s.rca(730, 170, "J101", "RCA socket", label_side="right")
    s.wire(sh, (730, yb), (xs, yb), net=INK)
    s.text(668, 316, "shield", size=12, anchor="middle", color=MUTED)
    y = s.note(24, 372, 852, [
        "T101: 1:1, 2.5 mH, 2000 Vrms isolation, rated 1–7 Mb/s (48 kHz S/PDIF = "
        "3.07 Mb/s; 96 kHz is at the edge). Dots mark pins 1 and 3.",
        "Levels and impedance as without T101. Low corner from its 2.5 mH ≈ 2.4 kHz "
        "(harmless). Not needed for the Juli@ test bed."])
    s.h = y + 16
    s.save()


# ---------------------------------------------------------------------------
# Coax input (proposed)
# ---------------------------------------------------------------------------
def coax_in():
    s = Sheet("coax-in", 900, 640, "Coax input front end (proposed)",
              "RCA → comparator → MKR J2-3 (D8), or Pmod J6-7. Lets the board "
              "take the Juli@'s coax out too.", badge="PROPOSED · NOT BUILT")
    # J102 RCA, lead to the right
    tip, sh = s.rca(64, 200, "J102", "RCA in", lead="right")
    s.ground(*sh)
    s.wire(tip, (160, 200))
    s.dot(142, 200)
    s.wire((142, 200), (142, 220))
    s.resistor(142, 220, "R103", "75 Ω", v=True, net=GND, side="left")
    s.ground(142, 280)
    s.capacitor(160, 200, "C104", "100 nF")
    s.wire((200, 200), (560, 200))
    s.dot(300, 200)
    s.label(400, 190, "IN+")
    # bias R104 from IN+ down to VREF
    s.wire((300, 200), (300, 290))
    s.resistor(300, 290, "R104", "10 kΩ", v=True, side="left")
    s.wire((300, 350), (300, 470), (440, 470))
    # divider column x = 440
    s.power(440, 300)
    s.resistor(440, 300, "R105", "10 kΩ", v=True, net=PWR, side="left")
    s.wire((440, 360), (440, 380))
    s.dot(440, 380)
    s.wire((440, 380), (520, 380), (520, 260), (560, 260))
    s.label(527, 350, "IN−", anchor="start")
    s.resistor(440, 380, "R106", "120 Ω", v=True, side="left")
    s.wire((440, 440), (440, 470))
    s.dot(440, 470)
    s.label(370, 462, "VREF")
    s.resistor(440, 470, "R107", "10 kΩ", v=True, net=GND, side="left")
    s.ground(440, 530)
    s.dot(480, 380)
    s.wire((480, 380), (480, 395))
    s.capacitor(480, 395, "C106", "100 nF", v=True, net=GND)
    s.ground(480, 435)
    s.wire((440, 470), (480, 470), (480, 485))
    s.dot(480, 470)
    s.capacitor(480, 485, "C105", "100 nF", v=True, net=GND)
    s.ground(480, 525)
    # comparator triangle: left x=580 (y 170..290), apex (690, 230)
    xl, ya, yb, xa = 580, 170, 290, 690
    s.el.append(f'<path d="M{xl},{ya} L{xa},{(ya + yb) / 2} L{xl},{yb} z" '
                f'fill="{FILL}" stroke="{INK}" stroke-width="2"/>')
    s.wire((560, 200), (xl, 200))
    s.wire((560, 260), (xl, 260))
    s.text(xl + 8, 205, "+", size=16, weight="700")
    s.text(xl + 8, 266, "−", size=16, weight="700")
    s.text(567, 192, "3", size=12, anchor="middle", color=MUTED)
    s.text(567, 252, "1", size=12, anchor="middle", color=MUTED)
    s.text(606, 236, "U103", size=14, weight="600")
    s.text(566, 150, "TLV3501", size=12.5, anchor="end", color=MUTED)
    s.text(566, 166, "SOT-23-6", size=12, anchor="end", color=MUTED)

    def edge(x, top):  # triangle edge y at x
        f = (x - xl) / (xa - xl) * 60
        return ya + f if top else yb - f

    # V+ (4) top, V- (2) and SHDN (6) bottom
    vx = 625
    s.wire((vx, edge(vx, True)), (vx, 140), net=PWR)
    s.power(vx, 140)
    s.text(vx + 6, 172, "4 V+", size=12, color=MUTED)
    s.dot(vx, 150, PWR)
    s.wire((vx, 150), (720, 150), net=PWR)
    s.capacitor(720, 150, "C107", "100 nF", v=True, net=GND)
    s.ground(720, 190)
    # V- (2) and SHDN (6): own stubs below the triangle, labels outside it,
    # joined by one bar to a ground symbol
    gx, hx, yb2 = 640, 598, 324
    s.wire((gx, edge(gx, False)), (gx, yb2), net=GND)
    s.wire((hx, edge(hx, False)), (hx, yb2), net=GND)
    s.wire((hx, yb2), (gx, yb2), net=GND)
    s.dot(hx, yb2, GND)
    s.dot(gx, yb2, GND)
    s.ground(619, yb2)
    s.text(gx + 6, 300, "2 V−", size=12, color=MUTED)
    s.text(hx - 6, 312, "6 SHDN", size=12, anchor="end", color=MUTED)
    # output to MKR J2-3 (Pmod J6-7)
    j = hdr_block(s, 760, 196, 120, 260,
                  [(230, "J2-3", "J6-7", "D8 · J13", "N3"),
                   (340, "J2-12", "J6-12", "3.3 V", None),
                   (410, "J2-11", "J6-11", "GND", None)],
                  side="l", title=("MAX1000", "MKR J2 (Pmod J6)"), title_y=286)
    s.text(678, 222, "5 OUT", size=12, color=MUTED)
    s.wire((xa, 230), j["J2-3"])
    s.power(696, 340)
    s.wire(j["J2-12"], (696, 340), net=PWR)
    s.wire(j["J2-11"], (696, 410), net=GND)
    s.ground(696, 410)
    y = s.note(24, 566, 852, [
        "R105/R106/R107 set IN− ≈ 20 mV above VREF (1.64 V), so with no signal the "
        "output sits low instead of chattering. TLV3501: 4.5 ns, 6 mV hysteresis, "
        "push-pull output straight to a 3.3 V Schmitt pin; SHDN low = on. Own "
        "design, not tested; needs a new input port in the top level."])
    s.h = y + 16
    s.save()


# ---------------------------------------------------------------------------
# Overview diagrams
# ---------------------------------------------------------------------------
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


def legend(s, y, items, x=30):
    for kind, t in items:
        if kind == "fibre":
            s.fibre((x, y), (x + 36, y), arrow=False)
        elif kind == "coax":
            s.wire((x, y), (x + 36, y), net=SIG, w=3)
        elif kind == "wire":
            s.wire((x, y), (x + 36, y), net=SIG, w=1.8)
        elif kind == "bus":
            s.wire((x, y), (x + 36, y), net=SIG, w=6)
        else:
            s.wire((x, y), (x + 36, y), net=GND, w=2.5, dash="2 5" if kind == "lan"
                   else None)
        s.text(x + 44, y + 4.5, t, size=12.5, color=MUTED)
        x += 60 + len(t) * 6.9


def overview_test():
    s = Sheet("overview-test", 900, 560, "Test setup now (hardware-in-the-loop)",
              "Test bed PC plays and records S/PDIF; the MAX1000 on its carrier sits "
              "in the loop. Windows PC builds and programs.")
    box(s, 24, 80, 250, 330, "Test bed PC", "Debian, reached over ssh", fill=FILL)
    s.rect(40, 132, 218, 160, rx=8, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(54, 154, "ESI Juli@ (PCI)", size=13.5, weight="600")
    s.text(54, 171, "48 kHz; clock mode: see text", size=12, color=MUTED)
    ports = [(200, "coax in (RCA)"), (235, "coax out (unused)"),
             (270, "optical out (48 kHz)")]
    for py, t in ports:
        s.text(244, py + 4.5, t, size=12.5, anchor="end")
        s.rect(252, py - 6, 12, 12, rx=2, fill=INK, stroke=INK, sw=1)
    s.rect(40, 312, 218, 84, rx=8, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(54, 334, "VIA VT1708S (onboard)", size=13.5, weight="600")
    s.text(54, 351, "own crystal, no input", size=12, color=MUTED)
    s.text(244, 379.5, "optical out (44.1–192k)", size=12.5, anchor="end")
    s.rect(252, 369, 12, 12, rx=2, fill=INK, stroke=INK, sw=1)

    box(s, 336, 80, 236, 330, "Carrier (perfboard)", "MAX1000 plugs in on J1 / J2",
        fill=FILL)
    chip(s, 356, 178, 196, 46, "R101 C102 R102", "coax network")
    chip(s, 356, 247, 196, 46, "U101 PLR135", "optical receiver")
    chip(s, 356, 330, 196, 46, "U102 PLT133", "optical transmitter")

    # Juli@ coax in <- network
    s.wire((356, 200), (270, 200), net=SIG, w=3, arrow=True)
    s.text(313, 192, "coax", size=12, anchor="middle", color=MUTED)
    # Juli@ optical -> U101
    s.fibre((264, 270), (352, 270))
    s.fibre((264, 375), (300, 375), (300, 284), (352, 284))
    s.text(306, 330, "or", size=12, color=MUTED)

    box(s, 648, 80, 228, 300, "Arrow MAX1000", "10M08 FPGA, 12 MHz", fill=FILL)
    s.rect(648, 178, 52, 200, rx=0, fill="#2d333b", stroke="#2d333b", sw=1)
    s.text(674, 172, "J2", size=12.5, anchor="middle", weight="600")
    s.lines(662, 139, ["S/PDIF on MKR J2", "(alternative: Pmod J6)"], size=12,
            color=MUTED, step=16)
    for py, num, name in ((200, "9", "spdif_out"), (270, "8", "spdif_in"),
                          (353, "5", "spdif_opt")):
        s.text(674, py + 4.5, num, size=13, anchor="middle", color="#ffffff",
               weight="700")
        s.text(712, py + 4.5, name, size=12.5, color=SIG, weight="600")
    for py, num, name, net in ((303, "12", "3.3 V", PWR), (322, "11", "GND", GND)):
        s.text(674, py + 4.5, num, size=12.5, anchor="middle", color="#ffffff",
               weight="700")
        s.text(712, py + 4.5, name, size=12.5, color=net, weight="600")
        s.wire((572, py), (648, py), net=net, w=1.8)
    s.wire((648, 200), (556, 200), net=SIG, w=1.8, arrow=True)
    s.wire((556, 270), (644, 270), net=SIG, w=1.8, arrow=True)
    s.wire((648, 353), (556, 353), net=SIG, w=1.8, arrow=True)
    # optical out of U102
    s.fibre((454, 376), (454, 448))
    s.lines(466, 432, ["optical out: loop back", "into U101, or a soundbar"],
            size=12, color=MUTED)

    box(s, 648, 420, 228, 70, "Windows dev PC", "Quartus, programming, self-test")
    s.wire((762, 380), (762, 420), net=GND, w=2.5)
    s.text(772, 404, "USB: JTAG + UART", size=12, color=MUTED)
    s.wire((648, 470), (149, 470), (149, 410), net=GND, w=2.5, dash="2 5")
    s.text(300, 463, "LAN (ssh)", size=12, color=MUTED)
    legend(s, 528, [("fibre", "TOSLINK fibre"), ("coax", "75 Ω coax"),
                    ("wire", "short wire (< 10 cm)"), ("usb", "USB"),
                    ("lan", "LAN")])
    s.save()


def overview_final():
    s = Sheet("overview-final", 900, 600, "Final target (planned)",
              "S/PDIF receive, resampling (ASRC), EQ and transmit all in the FPGA, "
              "timed by an external 24.576 MHz oscillator.", badge="PLANNED")
    box(s, 24, 150, 130, 150, "Source", "TV, streamer,")
    s.text(38, 207, "player", size=12, color=MUTED)
    box(s, 24, 336, 140, 112, "Later", None, dash="6 5", stroke=MUTED)
    s.lines(38, 380, ["HDMI eARC in", "(SiI9437)", "UMIK-1 mic + REW",
                      "for measuring"], size=12, color=MUTED, step=16)

    # the carrier, with the MAX1000 plugged into it
    box(s, 176, 84, 532, 380, "Carrier (perfboard)",
        "the MAX1000 plugs in on MKR J1 / J2", fill=FILL)
    chip(s, 190, 189, 100, 44, "PLR135", "optical in")
    chip(s, 190, 255, 100, 44, "TLV3501", "coax in", dash="5 4")
    s.text(240, 316, "proposed", size=12, anchor="middle", color=WARN)
    s.fibre((154, 211), (186, 211))
    s.wire((154, 277), (186, 277), net=SIG, w=3, arrow=True)

    box(s, 318, 140, 248, 242, "Arrow MAX1000", "10M08 FPGA", fill="#ffffff")
    stages = ["S/PDIF receiver", "ASRC (resampler)", "EQ (IIR / FIR)",
              "S/PDIF transmitter"]
    ys = [194 + 46 * i for i in range(4)]
    for t, y in zip(stages, ys):
        chip(s, 380, y, 140, 34, t, fill=FILL)
    for y in ys[:-1]:
        s.wire((450, y + 34), (450, y + 44), net=SIG, w=1.8, arrow=True)
    # inputs: J2-8 (optical) and J2-3 (coax, proposed) into the receiver
    yr, yt = ys[0] + 17, ys[3] + 17
    s.wire((290, yr), (376, yr), net=SIG, w=1.8, arrow=True)
    s.wire((290, 277), (350, 277), (350, yr), net=SIG, w=1.8)
    s.dot(350, yr)
    s.text(314, yr - 7, "J2-8", size=11.5, anchor="end", color=MUTED)
    s.text(314, 270, "J2-3", size=11.5, anchor="end", color=MUTED)
    # outputs: J2-9 (coax network) and J2-5 (optical)
    yc, yo = 280, 364                       # coax and optical output lines
    chip(s, 596, yc - 22, 100, 44, "coax out", "R101 C102 R102")
    chip(s, 596, yo - 22, 100, 44, "PLT133", "optical out")
    s.wire((520, yt), (550, yt), (550, yc), (592, yc), net=SIG, w=1.8, arrow=True)
    s.wire((550, yt), (550, yo), (592, yo), net=SIG, w=1.8, arrow=True)
    s.dot(550, yt)
    s.text(581, yc - 7, "J2-9", size=11.5, anchor="middle", color=MUTED)
    s.text(581, yo - 7, "J2-5", size=11.5, anchor="middle", color=MUTED)
    # the oscillator on D3
    chip(s, 380, 404, 140, 44, "X101 24.576 MHz", "low-jitter XO")
    s.wire((450, 404), (450, ys[3] + 38), net=SIG, w=1.8, arrow=True)
    s.text(458, 397, "J1-12 D3", size=11.5, color=MUTED)

    box(s, 756, yc - 32, 130, 64, "AVR / soundbar", "coax in", tsize=13)
    box(s, 756, yo - 32, 130, 64, "Active speakers", "or AVR, optical in", tsize=13)
    s.wire((696, yc), (752, yc), net=SIG, w=3, arrow=True)
    s.fibre((696, yo), (752, yo))
    s.lines(756, yo + 56, ["Coax to a TV or AVR:", "add the pulse", "transformer"],
            size=12, color=MUTED, step=16)
    y = s.para(24, 496, [
        "Clock plan (not built): X101 on D3, a dedicated clock input, times the "
        "S/PDIF output directly; the PLL makes the core clock from it (× 4 = "
        "98.304 MHz = 2048 × 48 kHz). Today everything runs from the board's 12 MHz "
        "through the PLL. Optional instead of the carrier: the DIX4192 board."], 852)
    legend(s, y + 8, [("fibre", "TOSLINK fibre"), ("coax", "75 Ω coax"),
                      ("wire", "short wire (< 10 cm)")])
    s.h = round(y + 30)
    s.save()


# ---------------------------------------------------------------------------
# DIX4192 board (optional)
# ---------------------------------------------------------------------------
def dix4192():
    s = Sheet("dix4192", 900, 960, "DIX4192 board (optional)",
              "Pin numbers checked against the TI datasheet; part values not built "
              "or tested.", badge="OPTIONAL · NOT BUILT")
    # MAX1000 MKR headers on the left
    sigs = [  # (header, fpga pin, dix pin, dix name, direction: 'in' = to FPGA)
        ("D1", "K10", "23", "INT", "in"),
        ("D3", "H4", "12", "RXCKO", "in"),
        ("D4", "J1", "37", "BCKA", "in"),
        ("D5", "J2", "38", "LRCKA", "in"),
        ("D6", "L12", "40", "SDOUTA", "in"),
        ("D7", "J12", "39", "SDINA", "out"),
        ("D8", "J13", "19", "CS", "out"),
        ("D9", "K11", "20", "CCLK", "out"),
        ("D10", "K12", "21", "CDIN", "out"),
        ("D13", "H13", "22", "CDOUT", "in"),
        ("D0", "H8", "24", "RST", "out"),
    ]
    y0, dy = 166, 36
    mk = []
    dl = []
    for i, (hd, fp, dn, name, d) in enumerate(sigs):
        y = y0 + i * dy
        mk.append(("r", y, hd, f"PIN_{fp}", SIG))
        dl.append(("l", y, dn, name, SIG))
    ycpm = y0 + len(sigs) * dy
    dl.append(("l", ycpm, "18", "CPM", GND))
    m = s.block(40, 104, 130, ycpm - 60, mk, title=("MAX1000", "MKR J1 / J2"),
                title_y=126, rnum_left=True)
    s.text(105, ycpm + 4, "FPGA pin inside,", size=12, anchor="middle", color=MUTED)
    s.text(105, ycpm + 20, "header pin outside", size=12, anchor="middle",
           color=MUTED)
    # DIX4192 body; right-side rows
    yrx1p, yrx1m, yrxcki, ymclk, ytxp, ytxm, yaes = 180, 372, 428, 484, 562, 610, 708
    dr = [("r", yrx1p, "1", "RX1+", SIG), ("r", yrx1m, "2", "RX1−", SIG),
          ("r", yrxcki, "13", "RXCKI", GND), ("r", ymclk, "25", "MCLK", SIG),
          ("r", ytxp, "32", "TX+", SIG), ("r", ytxm, "31", "TX−", SIG),
          ("r", yaes, "34", "AESOUT", SIG)]
    dt = [("t", 410, "9", "VCC", PWR), ("t", 460, "33", "VDD33", PWR),
          ("t", 510, "42", "VIO", PWR), ("t", 560, "17", "VDD18", PWR)]
    d = s.block(390, 120, 200, 620, dl + dr + dt, title=("U203", "DIX4192"),
                title_y=430)
    s.text(490, 730, "GND pins: see datasheet", size=12, anchor="middle",
           color=MUTED)
    for i, (hd, fp, dn, name, dirn) in enumerate(sigs):
        y = y0 + i * dy
        s.wire(m[hd], d[dn])
        x = 300 if name != "INT" else 260
        arrow_on(s, x, y, "left" if dirn == "in" else "right")
    s.wire(d["18"], (340, ycpm), net=GND)
    s.ground(340, ycpm)
    # INT pull-up
    yi = y0
    s.dot(320, yi)
    s.wire((320, yi), (320, yi - 12))
    s.el.append(f'<rect x="312" y="{yi - 48}" width="16" height="36" rx="2" '
                f'fill="#ffffff" stroke="{INK}" stroke-width="2"/>')
    s.wire((320, yi - 48), (320, yi - 58), net=PWR)
    s.wire((308, yi - 58), (332, yi - 58), net=PWR, w=2.6)
    s.text(320, yi - 64, "VIO", size=12, anchor="middle", color=PWR, weight="600")
    s.text(306, yi - 33, "R203", size=12.5, anchor="end", weight="600")
    s.text(306, yi - 18, "10 kΩ", size=12.5, anchor="end")
    # supplies
    for x in (410, 460, 510):
        s.power(x, 96)
    s.power(560, 96, "1.8 V")

    def module_supply(ub, xv, xg, ys, cref, lref=None):
        """Vcc pin (bottom, x = xv) fed from 3.3 V along row ys, through lref if
        given, with cref from the pin side of the filter to GND; GND pin at xg."""
        s.ground(*ub[xg])
        s.wire(ub[xv], (ub[xv][0], ys), net=PWR)
        if lref:
            s.power(620, ys)
            s.wire((620, ys), (640, ys), net=PWR)
            s.inductor(640, ys, lref, "47 µH")
            s.wire((700, ys), (ub[xv][0], ys), net=PWR)
        else:
            s.power(680, ys)
            s.wire((680, ys), (ub[xv][0], ys), net=PWR)
        s.dot(726, ys, PWR)
        s.capacitor(726, ys, cref, "100 nF", v=True, net=GND)
        s.ground(726, ys + 40)

    # RX1: PLR135 direct to RX1+, RX1- 100 nF to GND (TI Figure 74)
    u = s.block(740, 136, 126, 90,
                [("l", yrx1p, "1", "Vout", SIG), ("b", 770, "3", "Vcc", PWR),
                 ("b", 836, "2", "GND", GND)],
                title=("U201", "PLR135"), title_y=156)
    s.wire(d["1"], u["1"])
    module_supply(u, "3", "2", 276, "C203", "L201")
    s.wire(d["2"], (660, yrx1m))
    s.capacitor(660, yrx1m, "C201", "100 nF")
    s.wire((700, yrx1m), (720, yrx1m), net=GND)
    s.ground(720, yrx1m)
    s.wire(d["13"], (650, yrxcki), net=GND)
    s.ground(650, yrxcki)
    s.text(668, yrxcki + 10, "tie low (good practice)", size=12, color=MUTED)
    # MCLK from the oscillator
    o = s.block(730, ymclk - 28, 146, 56, [("l", ymclk, "3", "OUT", SIG)])
    s.text(818, ymclk - 4, "24.576 MHz", size=13, anchor="middle", weight="600")
    s.text(818, ymclk + 14, "X201, low jitter", size=12, anchor="middle",
           color=MUTED)
    s.wire(d["25"], o["3"])
    # TX+: 100 nF -> R201 -> node, R202 shunt -> RCA
    s.wire(d["32"], (626, ytxp))
    s.capacitor(626, ytxp, "C202", "100 nF")
    s.resistor(666, ytxp, "R201", "220 Ω")
    s.wire((726, ytxp), (800, ytxp))
    s.dot(760, ytxp)
    s.resistor(760, ytxp, "R202", "110 Ω", v=True, net=GND)
    s.ground(760, ytxp + 60)
    tip, sh = s.rca(830, ytxp, "J201", "coax out")
    s.ground(*sh)
    s.noconn(*d["31"])
    s.text(624, ytxm + 4, "unused", size=12, color=MUTED)
    # AESOUT -> PLT133 Vin directly (VIO >= 3.0 V, TI Figure 79)
    p = s.block(740, yaes - 44, 126, 90,
                [("l", yaes, "1", "Vin", SIG), ("b", 770, "2", "Vcc", PWR),
                 ("b", 836, "3", "GND", GND)],
                title=("U202", "PLT133"), title_y=yaes - 24)
    s.wire(d["34"], p["1"])
    module_supply(p, "2", "3", yaes + 96, "C204")
    y = s.note(24, yaes + 160, 852, [
        "Optional, not the plan: worth building only if the discrete coax input "
        "misbehaves, the FPGA runs out of room for the EQ filters, or measured "
        "output jitter matters. Locked to the source, it would make the resampler "
        "unnecessary.",
        "D8, D9, D10 and D13 are also the S/PDIF test pins of the perfboard carrier "
        "(MKR pin set). This board would replace the carrier; to use both, build the "
        "Pmod pin set and move the test circuits to J6.",
        "U201 and U202 keep the supply parts of the test carrier (L201 + C203 and "
        "C204 within 7 mm). DIX4192: 100 nF X7R at each supply pin, and an RC or "
        "ferrite filter into VCC. AESOUT drives U202 directly because VIO ≥ 3.0 V.",
        "MCLK is also the receiver reference (register bit RXCLK = 1). R201/R202 on "
        "TX+ are estimates: TI gives the topology, not values. CPM low = SPI "
        "control. RXCKO is high-impedance until RXCKOE is set, so the FPGA "
        "configures the chip from its 12 MHz clock first."])
    s.h = y + 16
    s.save()


if __name__ == "__main__":
    for f in (mkr_header, mkr_carrier, pmod_header, overview_test, overview_final,
              optical_in, coax_out, optical_out, coax_out_iso, coax_in, dix4192):
        f()
    print("wrote", ", ".join(sorted(p.name for p in OUT.glob("*.svg"))))
