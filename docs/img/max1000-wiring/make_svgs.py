"""Draw the wiring diagrams for docs/max1000-wiring.md as SVG files.

Standard library only. Run from the repo root:

    uv run python docs/img/max1000-wiring/make_svgs.py

Every drawing sits on a white card with rounded corners, so it stays legible in
dark-mode Markdown viewers. Colours: dark ink for symbols, blue for signal nets,
red for 3.3 V, grey for ground, amber only for "planned / unverified" marks.

Designators: Pmod adapter parts are 1xx, DIX4192 board parts 2xx, so none
clashes with the MAX1000's own (J1..J12, R24, ...).

Text is laid out for fonts as wide as Verdana / DejaVu Sans: long lines are
wrapped by para() and note(), and badges are sized generously.
"""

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
    s = Sheet("pmod-header", 900, 570, "MAX1000 Pmod header J6: what goes where",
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
    items = [("sig", "S/PDIF signal (normal build)"), ("pwr", "3.3 V"),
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
        "nothing sits between the FPGA and J6."], 840)
    s.h = y + 2
    s.save()


# ---------------------------------------------------------------------------
# Optical input: PLR135
# ---------------------------------------------------------------------------
def j6_block(s, x, y, w, h, pins, side="r", title=("MAX1000", "J6 Pmod")):
    nets = {"3.3 V": PWR, "GND": GND}
    p = [(side, py, num, name, nets.get(name, SIG)) for py, num, name in pins]
    return s.block(x, y, w, h, p, title=title)


def optical_in():
    s = Sheet("optical-in", 900, 440, "Optical input: PLR135 receiver",
              "TOSLINK in → spdif_in (PIN_M3). U101 runs from the Pmod 3.3 V "
              "through an LC filter.")
    j = j6_block(s, 40, 84, 170, 266,
                 [(150, "6", "3.3 V"), (230, "5", "GND"), (310, "1", "PIO_01 · M3")])
    u = s.block(560, 84, 180, 266,
                [("l", 150, "3", "Vcc", PWR), ("l", 230, "2", "GND", GND),
                 ("l", 310, "1", "Vout", SIG)],
                title=("U101", "PLR135/T9", "optical receiver"))
    # supply
    s.wire(j["6"], (330, 150), net=PWR)
    s.inductor(330, 150, "L101", "47 µH")
    s.wire((390, 150), u["3"], net=PWR)
    s.dot(450, 150, PWR)
    s.wire((450, 150), (450, 170), net=PWR)
    s.capacitor(450, 170, "C101", "100 nF", v=True, net=GND)
    s.wire((450, 210), (450, 230), net=GND)
    s.dot(450, 230, GND)
    s.wire(j["5"], u["2"], net=GND)
    s.label(282, 142, "3.3 V", net=PWR)
    s.label(282, 222, "GND", net=GND)
    # signal
    s.wire(u["1"], j["1"], net=SIG)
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
              "spdif_opt (PIN_M1) → TOSLINK out. Same stream as the coax output, "
              "its own output register.")
    j = j6_block(s, 40, 84, 170, 266,
                 [(150, "6", "3.3 V"), (230, "5", "GND"), (310, "4", "PIO_04 · M1")])
    u = s.block(560, 84, 180, 266,
                [("l", 150, "2", "Vcc", PWR), ("l", 230, "3", "GND", GND),
                 ("l", 310, "1", "Vin", SIG), ("b", 640, "4", "NC", INK),
                 ("b", 700, "5", "NC", INK)],
                title=("U102", "PLT133/T10W", "optical transmitter"))
    s.noconn(*u["4"])
    s.noconn(*u["5"])
    s.wire(j["6"], u["2"], net=PWR)
    s.dot(450, 150, PWR)
    s.wire((450, 150), (450, 170), net=PWR)
    s.capacitor(450, 170, "C103", "100 nF", v=True, net=GND)
    s.wire((450, 210), (450, 230), net=GND)
    s.dot(450, 230, GND)
    s.wire(j["5"], u["3"], net=GND)
    s.label(330, 142, "3.3 V", net=PWR)
    s.label(330, 222, "GND", net=GND)
    s.wire(j["4"], u["1"], net=SIG)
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
              "spdif_out (PIN_L3) → 75 Ω, 0.5 Vpp S/PDIF on an RCA socket.")
    j = j6_block(s, 40, 84, 170, 266,
                 [(170, "2", "PIO_02 · L3"), (300, "5", "GND")])
    s.lines(125, 210, ["pin driver", "≈ 35 Ω (IBIS)"], size=12, anchor="middle",
            color=MUTED)
    s.wire(j["2"], (270, 170))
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
    s.wire(j["5"], (590, 300), net=GND)
    s.label(282, 292, "GND", net=GND)
    s.label(500, 160, "")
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
        "Keep R101 at the Pmod end of the wiring."])
    s.h = y + 16
    s.save()


def coax_out_iso():
    s = Sheet("coax-out-iso", 900, 450, "Coax output with pulse transformer "
              "(for a TV or AVR)",
              "Same network; T101 across R102 isolates the socket from the board "
              "ground (2 kV).")
    j = j6_block(s, 40, 84, 170, 266,
                 [(170, "2", "PIO_02 · L3"), (300, "5", "GND")])
    s.wire(j["2"], (260, 170))
    s.resistor(260, 170, "R101", "220 Ω")
    s.wire((320, 170), (350, 170))
    s.capacitor(350, 170, "C102", "100 nF")
    s.wire((390, 170), (560, 170))
    s.dot(450, 170)
    s.wire((450, 170), (450, 200))
    s.resistor(450, 200, "R102", "110 Ω", v=True, net=GND)
    s.wire((450, 260), (450, 300), net=GND)
    s.dot(450, 300, GND)
    s.wire(j["5"], (560, 300), net=GND)
    s.label(282, 292, "GND", net=GND)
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
              "RCA → comparator → a free Pmod pin. Lets the board take the "
              "Juli@'s coax out as well as optical.", badge="PROPOSED · NOT BUILT")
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
    # output to J6 pin 7
    j = s.block(760, 196, 120, 260,
                [("l", 230, "7", "PIO_05 · N3", SIG), ("l", 330, "12", "3.3 V", PWR),
                 ("l", 400, "11", "GND", GND)],
                title=("J6",), title_y=300)
    s.text(678, 222, "5 OUT", size=12, color=MUTED)
    s.wire((xa, 230), j["7"])
    s.power(712, 330)
    s.wire(j["12"], (712, 330), net=PWR)
    s.wire(j["11"], (712, 400), net=GND)
    s.ground(712, 400)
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


def chip(s, x, y, w, h, title, sub=None, fill="#ffffff"):
    s.rect(x, y, w, h, rx=7, fill=fill, stroke=INK, sw=1.4)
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
              "Test bed PC plays and records S/PDIF; the MAX1000 sits in the loop. "
              "Windows PC builds and programs.")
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

    box(s, 336, 80, 236, 330, "Pmod adapter", "perfboard, plugs into J6", fill=FILL)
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
    s.text(674, 172, "J6", size=12.5, anchor="middle", weight="600")
    for py, num, name in ((200, "2", "spdif_out"), (270, "1", "spdif_in"),
                          (353, "4", "spdif_opt")):
        s.text(674, py + 4.5, num, size=13, anchor="middle", color="#ffffff",
               weight="700")
        s.text(712, py + 4.5, name, size=12.5, color=SIG, weight="600")
    for py, num, name, net in ((303, "6", "3.3 V", PWR), (322, "5", "GND", GND)):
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
    s = Sheet("overview-final", 900, 470, "Final use (planned)",
              "A DIX4192 board does the S/PDIF line interfaces and clock; the "
              "MAX1000 does the EQ.", badge="PLANNED")
    box(s, 24, 120, 150, 80, "Source", "TV, streamer, player")
    s.fibre((174, 160), (262, 160))
    s.text(218, 150, "optical", size=12, anchor="middle", color=MUTED)
    box(s, 266, 80, 380, 230, "DIX4192 board", "own 3.3 V / 1.8 V regulators",
            fill=FILL)
    chip(s, 278, 138, 114, 44, "PLR135", "optical in")
    chip(s, 410, 130, 114, 100, "DIX4192", "DIR · DIT · ports")
    chip(s, 278, 196, 114, 44, "24.576 MHz", "oscillator")
    chip(s, 542, 128, 92, 44, "coax out", "R + T")
    chip(s, 542, 190, 92, 44, "PLT133", "optical out")
    s.wire((392, 160), (410, 160), net=SIG, w=1.8, arrow=True)
    s.wire((392, 218), (410, 218), net=SIG, w=1.8, arrow=True)
    s.wire((524, 150), (542, 150), net=SIG, w=1.8, arrow=True)
    s.wire((524, 212), (542, 212), net=SIG, w=1.8, arrow=True)
    box(s, 716, 100, 160, 80, "AVR / soundbar", "coax in")
    box(s, 716, 200, 160, 80, "Active speakers", "or AVR, optical in")
    s.wire((634, 150), (712, 140), net=SIG, w=3, arrow=True)
    s.fibre((634, 212), (712, 240))
    # MAX1000: I2S in and out of the DIX4192 (which does the S/PDIF framing)
    box(s, 266, 350, 380, 90, "Arrow MAX1000", "I²S in / out, EQ (IIR / FIR),",
        fill=FILL)
    s.text(280, 409, "SPI setup of the DIX4192", size=12, color=MUTED)
    s.wire((464, 310), (464, 346), net=SIG, w=6)
    s.wire((464, 346), (464, 310), net=SIG, w=6)
    s.text(476, 326, "I²S in + out, RXCKO, SPI, RST, INT", size=12, color=MUTED)
    s.text(476, 342, "MKR headers J1 / J2, 3.3 V logic", size=12, color=MUTED)
    box(s, 24, 350, 200, 90, "Later", None, dash="6 5", stroke=MUTED)
    s.lines(38, 395, ["HDMI eARC in (SiI9437)", "UMIK-1 mic + REW",
                      "for measuring"], size=12, color=MUTED)
    s.lines(716, 322, ["Coax to a TV or AVR:", "add the pulse", "transformer"],
            size=12, color=MUTED)
    s.save()


# ---------------------------------------------------------------------------
# DIX4192 board (planned)
# ---------------------------------------------------------------------------
def dix4192():
    s = Sheet("dix4192", 900, 960, "DIX4192 board (planned)",
              "Pin numbers checked against the TI datasheet; part values not built "
              "or tested.", badge="PLANNED · NOT BUILT")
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
        "U201 and U202 keep the supply parts of the Pmod adapter (L201 + C203 and "
        "C204 within 7 mm). DIX4192: 100 nF X7R at each supply pin, and an RC or "
        "ferrite filter into VCC. AESOUT drives U202 directly because VIO ≥ 3.0 V.",
        "MCLK is also the receiver reference (register bit RXCLK = 1). R201/R202 on "
        "TX+ are estimates: TI gives the topology, not values. CPM low = SPI "
        "control. RXCKO is high-impedance until RXCKOE is set, so the FPGA "
        "configures the chip from its 12 MHz clock first."])
    s.h = y + 16
    s.save()


if __name__ == "__main__":
    for f in (pmod_header, overview_test, overview_final, optical_in, coax_out,
              optical_out, coax_out_iso, coax_in, dix4192):
        f()
    print("wrote", ", ".join(sorted(p.name for p in OUT.glob("*.svg"))))
