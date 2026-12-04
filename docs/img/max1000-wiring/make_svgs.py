"""Draw the wiring diagrams for docs/max1000-wiring.md as SVG files.

Standard library only. Run from the repo root:

    uv run python docs/img/max1000-wiring/make_svgs.py

Every drawing sits on a white card with rounded corners, so it stays legible in
dark-mode Markdown viewers. Colours: dark ink for symbols, blue for signal nets,
red for 3.3 V, grey for ground, amber only for "planned / unverified" marks.

Designators: the perfboard carrier under the MAX1000 is 1xx (only the planned
oscillator X101 and its bypass C101), the optical daughter board and its row-1
cable are 2xx (W201, J201, ...), the coax daughter board and its row-2 cable
are 3xx (W301, J301, ...), so none clashes with the MAX1000's own (J1..J6, R24,
...). Renumbered on 2026-12-02 when the coax parts left the carrier: R101->R301,
C102->C301, R102->R302, T101->T301, J101->J302, J103->J304, J104->J305,
J102->J303, T102->T302, R103..R107->R303..R307, C104->C302, C105/C106->
C303/C304, C107->C305, U103->U301, C108->C101; new J301, R308, C306;
TP101/TP102 removed. 2026-12-03: A201 removed (kept only as the fallback
adapter, see "The cables W201 and W301") and the 12-way ribbon removed; W201 is
now the row-1 cable, W301 (new) the row-2 cable; J201/J301 are 1 x 6 KK
headers; C203 added (suggested).

Pmod J6 carries two identical ports, one per row: position 1 S/PDIF in, 3 out,
5 GND, 6 3.3 V; row 1 = J6-1..6 (spdif_in1 M3, spdif_out1 M2), row 2 =
J6-7..12 (spdif_in2 N3, spdif_out2 K2). The optical board is on row 1 and the
coax board on row 2 by default, both connected at once by two identical 4-wire
cables (two twisted pairs) with 1 x 6 crimp housings at J6 and Molex KK 254 at
the boards. One build, with an input selector (input 1 = row 1, input 2 =
row 2, input 3 = the internal test-signal generator). The planned oscillator
X101 is on MKR J1-12 (D3), powered from J2-12 / J2-11.

Drawings: pmod-header, mkr-header, mkr-carrier, optical-board, coax-board,
optical-in, optical-out, coax-out, coax-in, overview-test, overview-final.

Text is laid out for fonts as wide as Verdana / DejaVu Sans: long lines are
wrapped by para() and note(), and badges are sized generously.

Running the script rewrites every drawing and deletes any other .svg in this
folder, so no stale drawing survives a rename.
"""

import math
import re
import textwrap
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parent
WRITTEN = set()      # names of the SVGs written by this run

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
ISO = "#bc4c00"      # isolated side of a transformer (no link to board GND)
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
        WRITTEN.add(path.name)
        return path


def arrow_on(s, x, y, direction, net=SIG):
    """Small filled direction arrow on a horizontal wire."""
    d = 1 if direction == "right" else -1
    s.el.append(
        f'<path d="M{x - 6 * d},{y - 6} L{x + 6 * d},{y} L{x - 6 * d},{y + 6} z" '
        f'fill="{net}"/>')


# ---------------------------------------------------------------------------
# Shared symbols
# ---------------------------------------------------------------------------
def transformer(s, xp, yc, ref, sub, nums=("1", "2", "3", "4"), label_x=None,
                label_y=None, nums_out=False):
    """1:1 transformer: primary coil at xp, secondary at xp + 60, both from
    yc - 40 to yc + 40; dots on the pins nums[0] and nums[2] (same phase).
    nums_out puts the pin numbers above / below the coil ends, clear of wires
    that attach horizontally. Returns the coil ends (p_top, p_bot, s_top, s_bot)."""
    xs, y0, y1 = xp + 60, yc - 40, yc + 40
    d1 = f"M{xp},{y0} " + " ".join("a10,10 0 0 1 0,20" for _ in range(4))
    d2 = f"M{xs},{y0} " + " ".join("a10,10 0 0 0 0,20" for _ in range(4))
    for d in (d1, d2):
        s.el.append(f'<path d="{d}" fill="none" stroke="{INK}" stroke-width="2.2"/>')
    for cx in (xp + 26, xp + 34):
        s.wire((cx, y0 - 5), (cx, y1 + 5), net=INK, w=2)
    s.el.append(f'<circle cx="{xp + 14}" cy="{y0 - 6}" r="3.5" fill="{INK}"/>')
    s.el.append(f'<circle cx="{xs - 14}" cy="{y0 - 6}" r="3.5" fill="{INK}"/>')
    ny0, ny1 = (y0 - 6, y1 + 16) if nums_out else (y0 + 4, y1 + 4)
    s.text(xp - 7, ny0, nums[0], size=12, anchor="end", color=MUTED)
    s.text(xp - 7, ny1, nums[1], size=12, anchor="end", color=MUTED)
    s.text(xs + 7, ny0, nums[2], size=12, color=MUTED)
    s.text(xs + 7, ny1, nums[3], size=12, color=MUTED)
    lx = label_x if label_x is not None else xp + 30
    ly = label_y if label_y is not None else y1 + 30
    s.text(lx, ly, ref, anchor="middle", weight="600")
    s.text(lx, ly + 17, sub, anchor="middle", size=12, color=MUTED)
    return (xp, y0), (xp, y1), (xs, y0), (xs, y1)


def terminal(s, x, ya, yb, ref, sub="screw terminal", label="above"):
    """2-way screw terminal drawn as a 36 px wide body with two clamps at ya
    and yb. Returns {'l': (left points), 'r': (right points)}."""
    s.rect(x, ya - 22, 36, yb - ya + 44, rx=4, fill="#eaeef2", sw=1.6)
    for y in (ya, yb):
        s.el.append(f'<circle cx="{x + 18}" cy="{y}" r="9" fill="#ffffff" '
                    f'stroke="{INK}" stroke-width="1.6"/>')
        s.wire((x + 12, y + 6), (x + 24, y - 6), net=INK, w=1.6)
    if label == "above":
        s.text(x + 18, ya - 46, ref, anchor="middle", weight="600")
        s.text(x + 18, ya - 30, sub, anchor="middle", size=12, color=MUTED)
    else:
        s.text(x + 18, yb + 42, ref, anchor="middle", weight="600")
        s.text(x + 18, yb + 58, sub, anchor="middle", size=12, color=MUTED)
    return {"l": ((x, ya), (x, yb)), "r": ((x + 36, ya), (x + 36, yb))}


def twisted(s, x1, x2, ya, yb, n=3, net_a=SIG, net_b=INK):
    """Horizontal wire pair from x1 to x2 at ya and yb, twisted n times in the
    middle third."""
    w = (x2 - x1) / 3
    xa, step = x1 + w, w / n
    s.wire((x1, ya), (xa, ya), net=net_a)
    s.wire((x1, yb), (xa, yb), net=net_b)
    for i in range(n):
        p0, p1 = xa + i * step, xa + (i + 1) * step
        top, bot = (ya, yb) if i % 2 == 0 else (yb, ya)
        s.wire((p0, top), (p1, bot), net=net_a if i % 2 == 0 else net_b)
        s.wire((p0, bot), (p1, top), net=net_b if i % 2 == 0 else net_a)
    ea, eb = (ya, yb) if n % 2 == 0 else (yb, ya)
    s.wire((xa + w, ea), (x2, ya), net=net_a)
    s.wire((xa + w, eb), (x2, yb), net=net_b)


def panel_rca(s, cx, cy, ref, note, tip_from, sleeve_from, label="above"):
    """Panel RCA socket (front view symbol). tip_from / sleeve_from: points the
    tip and sleeve wires come from (drawn as elbows)."""
    s.wire(tip_from, (tip_from[0], cy) if tip_from[1] != cy else tip_from, (cx, cy))
    s.wire(sleeve_from, (cx, sleeve_from[1]), (cx, cy + 13), net=INK)
    s.el.append(f'<circle cx="{cx}" cy="{cy}" r="13" fill="#ffffff" '
                f'stroke="{INK}" stroke-width="2"/>')
    s.el.append(f'<circle cx="{cx}" cy="{cy}" r="3.5" fill="{INK}"/>')
    if label == "above":
        s.text(cx, cy - 36, ref, anchor="middle", weight="600")
        s.text(cx, cy - 20, note, anchor="middle", size=12, color=MUTED)
    else:
        s.text(cx + 20, cy - 2, ref, weight="600")
        s.text(cx + 20, cy + 15, note, size=12, color=MUTED)


def hdr(s, x, y, w, h, pins, title, side="r", title_y=None):
    """Connector or header as a block. pins: (y, stub label, name, grey line).

    The stub label (e.g. "J2-9") is written on the stub, the name inside the
    box, and the grey line (e.g. "PIN_G12") under the name; a tuple of grey
    lines is written one under the other. Returns {stub label: outer stub end}.
    """
    nets = {"3.3 V": PWR, "GND": GND}
    s.block(x, y, w, h, [(side, py, "", name, nets.get(name, SIG))
                         for py, _, name, _ in pins], title=title, title_y=title_y)
    out = {}
    for py, lab, name, grey in pins:
        greys = (grey,) if isinstance(grey, str) else grey
        if side == "r":
            out[lab] = (x + w + STUB, py)
            s.text(x + w + 5, py - 6, lab, size=12, color=MUTED)
            s.lines(x + w - 9, py + 21, greys, size=12, anchor="end", color=MUTED,
                    step=15)
        else:
            out[lab] = (x - STUB, py)
            s.text(x - 5, py - 6, lab, size=12, anchor="end", color=MUTED)
            s.lines(x + 9, py + 21, greys, size=12, color=MUTED, step=15)
    return out


# ---------------------------------------------------------------------------
# Pmod J6: pin map
# ---------------------------------------------------------------------------
def pmod_header():
    s = Sheet("pmod-header", 900, 700,
              "MAX1000 Pmod header J6: two daughter-board ports",
              "Board seen from above, USB connector away from you, J6 at the board "
              "edge nearest you. Square pad = pin 1.")
    col_w, x0 = 132, 54
    # (pin, signal, FPGA pin · Pmod name, use lines, kind)
    top = [  # inner row = row 1, left to right: 6 5 4 3 2 1
        ("6", "3.3 V", "", ("row-1 board",), "pwr"),
        ("5", "GND", "", ("row-1 board",), "gnd"),
        ("4", "unused", "PIN_M1 · PIO_04", (), "free"),
        ("3", "spdif_out1", "PIN_M2 · PIO_03", ("→ row-1 board",), "sig"),
        ("2", "unused", "PIN_L3 · PIO_02", (), "free"),
        ("1", "spdif_in1", "PIN_M3 · PIO_01", ("← row-1 board", "(optical)"), "sig"),
    ]
    bot = [  # edge row = row 2: 12 11 10 9 8 7
        ("12", "3.3 V", "", ("row-2 board",), "pwr"),
        ("11", "GND", "", ("row-2 board",), "gnd"),
        ("10", "unused", "PIN_K1 · PIO_08", (), "free"),
        ("9", "spdif_out2", "PIN_K2 · PIO_07", ("→ row-2 board",), "sig"),
        ("8", "unused", "PIN_N2 · PIO_06", (), "free"),
        ("7", "spdif_in2", "PIN_N3 · PIO_05", ("← row-2 board", "(coax)"), "sig"),
    ]
    colors = {"pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
              "sig": (SIG, "#ddf4ff"), "free": (MUTED, "#ffffff")}
    s.text(30, 84, "Pin 1 is taken from the schematic's board drawing: check the "
           "square pad, and that J6 is fitted.", size=12.5, color=WARN)
    # the two ports: a tinted band behind each row's labels
    port_bg, port_edge = "#f3f8ff", "#b6d4fb"
    yp1, yp2 = 318, 356                       # pad rows
    s.rect(30, 98, 840, 116, rx=10, fill=port_bg, stroke=port_edge, sw=1.2)
    s.rect(30, 440, 840, 136, rx=10, fill=port_bg, stroke=port_edge, sw=1.2)
    s.text(46, 120, "Row 1 = port 1 (input 1): J6-1 … J6-6, the optical board by "
           "default", size=13, color=SIG, weight="600")
    s.text(46, 564, "Row 2 = port 2 (input 2): J6-7 … J6-12, the coax board by "
           "default", size=13, color=SIG, weight="600")
    band = "#eef6ee"
    s.rect(30, 262, 840, 150, rx=10, fill=band, stroke="#8fb996", sw=1.5)
    s.rect(x0 - 8, 294, 6 * col_w - 16, 86, rx=6, fill="#2d333b", stroke="#2d333b")
    for y in (yp1, yp2):                      # one 1 x 6 cable end per row
        s.rect(x0 + 24, y - 17, 5 * col_w + 68, 34, rx=5, fill="none",
               stroke="#8c959f", sw=1.2, dash="4 3")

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
        pad(cx, yp1, num, kind, num == "1")
        c = colors[kind][0]
        s.wire((cx, yp1 - 15), (cx, 214), net=BORDER, w=1.2)
        s.text(cx, 146, name, size=14, anchor="middle", color=c, weight="600")
        if pin:
            s.text(cx, 166, pin, size=12, anchor="middle", color=MUTED)
        s.lines(cx, 166 if not pin else 184, use, size=12, anchor="middle",
                color=MUTED, step=15)
    for i, (num, name, pin, use, kind) in enumerate(bot):
        cx = x0 + i * col_w + col_w / 2 - 8
        pad(cx, yp2, num, kind, False)
        c = colors[kind][0]
        s.wire((cx, yp2 + 15), (cx, 438), net=BORDER, w=1.2)
        s.text(cx, 466, name, size=14, anchor="middle", color=c, weight="600")
        if pin:
            s.text(cx, 486, pin, size=12, anchor="middle", color=MUTED)
        s.lines(cx, 486 if not pin else 504, use, size=12, anchor="middle",
                color=MUTED, step=15)
    for x, y, t, an in ((46, 284, "MAX1000 PCB", "start"),
                        (854, 284, "↑ USB connector this way (away from you)", "end"),
                        (854, 402, "board edge (socket opening faces you) ↓", "end")):
        s.text(x, y, t, size=12.5, anchor=an, color="#3d7a46",
               weight="600" if an == "start" else "normal", halo=band)
    y = 606
    items = [("sig", "S/PDIF in / out"), ("pwr", "3.3 V"), ("gnd", "GND"),
             ("free", "unused (tri-stated)")]
    x = 30
    for kind, t in items:
        c, bg = colors[kind]
        s.el.append(f'<circle cx="{x + 9}" cy="{y}" r="8" fill="{bg}" stroke="{c}" '
                    f'stroke-width="2.2"/>')
        s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
        x += 50 + len(t) * 7.4
    s.rect(x, y - 9, 30, 18, rx=4, fill="none", stroke="#8c959f", sw=1.2, dash="4 3")
    s.text(x + 40, y + 4.5, "where a 1 × 6 cable end sits", size=12.5, color=MUTED)
    y = s.para(30, 638, [
        "Each row is one port with the same pinout (1 in, 3 out, 5 GND, 6 3.3 V). "
        "A 1 × 6 cable end plugs into either row, position 1 on J6-1 or J6-7. "
        "Nothing keys J6: mark the pin-1 end. Both outputs always carry the same "
        "stream.",
        "Labels: signal, FPGA pin · Pmod name, what it connects to. Inner row = "
        "pins 1–6 (row 1), edge row = pins 7–12 (row 2). All PIO pins are bank 2, "
        "3.3 V; nothing sits between the FPGA and J6. Pins 2, 4, 8 and 10 stay "
        "tri-stated inputs."],
        840)
    s.h = y + 2
    s.save()


# ---------------------------------------------------------------------------
# MKR headers J1 / J2: pin map, and the perfboard carrier under the board
# ---------------------------------------------------------------------------
DNC = "#8250df"      # do not connect
# kind: (stroke / text colour, pad fill)
KINDS = {"sig": (SIG, "#ddf4ff"), "pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
         "self": (INK, INK), "prop": (WARN, WARN_BG),
         "dnc": (DNC, "#fbefff"), "free": (MUTED, "#ffffff")}

# MAX1000 geometry in mm (Trenz TEI0001 dimension drawing): board 61.5 x 25, header
# rows 20.32 apart and 2.34 in from the long edges, the USB-end pin pair 22.29 from
# the USB edge (the last pair is 4.10 from the Pmod-end hole, 6.2 from that edge).
MKR_FIRST = 22.29
PITCH = 2.54

# J2, pin 1..14 (D6 at the Pmod end ... 5V at the USB end): (pin, name, ball, use, kind)
J2 = [(1, "D6", "L12", "unused", "free"),
      (2, "D7", "J12", "unused", "free"),
      (3, "D8", "J13", "ctl_txd → U401 (planned)", "prop"),
      (4, "D9", "K11", "ctl_rxd ← U401 (planned)", "prop"),
      (5, "D10", "K12", "unused", "free"),
      (6, "D11", "J10", "4.7 kΩ link to B11", "dnc"),
      (7, "D12", "H10", "4.7 kΩ link to G13", "dnc"),
      (8, "D13", "H13", "unused", "free"),
      (9, "D14", "G12", "unused", "free"),
      (10, "RESET", "E7", "nCONFIG: leave open", "dnc"),
      (11, "GND", "", "GND: X101, U401 (planned)", "gnd"),
      (12, "3.3V", "", "3.3 V: X101 (planned)", "pwr"),
      (13, "VIN", "", "power input: never feed", "dnc"),
      (14, "5V", "", "5 V rail: never use", "dnc")]
# J1, pin 1..14 (AREF at the USB end ... D5 at the Pmod end)
J1 = ([(1, "AREF", "", "ADC_VREF (ball D3): leave open", "dnc")]
      + [(2 + i, f"A{i}", b, "", "free")
         for i, b in enumerate(("E1", "C2", "C1", "D1", "E3", "F1", "E4"))]
      + [(9, "D0", "H8", "unused", "free"),
         (10, "D1", "K10", "unused", "free"),
         (11, "D2", "H5", "CLK1n: unused", "free"),
         (12, "D3", "H4", "X101 OUT (planned) †", "prop"),
         (13, "D4", "J1", "unused", "free"),
         (14, "D5", "J2", "unused", "free")])


def mkr_pad(s, cx, cy, kind, square, r=9, num=None, size=10):
    c, bg = KINDS[kind]
    if square:
        s.rect(cx - r, cy - r, 2 * r, 2 * r, rx=1.5, fill=bg, stroke=c, sw=2)
    else:
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{bg}" stroke="{c}" '
                    f'stroke-width="2"/>')
    if num is not None:
        s.text(cx, cy + size * 0.36, str(num), size=size, anchor="middle",
               weight="700", color="#ffffff" if kind == "self" else INK)


def mkr_header():
    S = 10                      # px per mm
    x0, y0 = 325, 150           # board corner: USB end, J1 side
    s = Sheet("mkr-header", 900, 900, "MAX1000 MKR headers J1 / J2: what goes where",
              "Board seen from above (component side), USB end up. Square pad = "
              "pin 1. The S/PDIF ports are on Pmod J6, not here.")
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
    s.rect(x0, y0, 250, 615, rx=12, fill=band, stroke="#8fb996", sw=1.5)
    s.rect(bx(8.5), by(-1.6), 80, 58, rx=4, fill="#d8dee4", stroke=MUTED, sw=1.4)
    s.text(bx(12.5), by(1.4), "USB", size=12, anchor="middle", weight="600")
    s.rect(bx(5.5), by(59.6), 140, 74, rx=4, fill="#2d333b", stroke="#2d333b")
    s.text(bx(12.5), by(59.6) + 50, "Pmod J6: S/PDIF", size=12.5, anchor="middle",
           color="#ffffff", weight="600")
    for hx in (xj1, xj2):
        for hy in (by(2.09), by(61.5 - 2.09)):
            s.el.append(f'<circle cx="{hx}" cy="{hy}" r="11" fill="#ffffff" '
                        f'stroke="#8fb996" stroke-width="1.5"/>')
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
        return MUTED if kind in ("self", "free") else KINDS[kind][0]

    for pin, name, ball, use, kind in J2:
        cy = rowy(14 - pin)
        s.wire((xj2 + 9, cy), (594, cy), net=BORDER, w=1.2)
        mkr_pad(s, xj2, cy, kind, pin == 1, num=pin)
        s.text(600, cy + 4.5, name, size=13, color=KINDS[kind][0], weight="600")
        s.text(650, cy + 4.5, ball, size=12, color=MUTED)
        s.text(688, cy + 4.5, use, size=12.5, color=use_color(kind))
    for pin, name, ball, use, kind in J1:
        cy = rowy(pin - 1)
        s.wire((xj1 - 9, cy), (306, cy), net=BORDER, w=1.2)
        mkr_pad(s, xj1, cy, kind, pin == 1, num=pin)
        s.text(300, cy + 4.5, name, size=13, anchor="end", color=KINDS[kind][0],
               weight="600")
        s.text(254, cy + 4.5, ball, size=12, anchor="end", color=MUTED)
        if use:
            s.text(218, cy + 4.5, use, size=12.5, anchor="end", color=use_color(kind))
    ya, yb = rowy(1) - 6, rowy(7) + 6
    s.wire((224, ya), (218, ya), (218, yb), (224, yb), net=MUTED, w=1.2)
    s.lines(208, (ya + yb) / 2 - 14, ["ADC inputs, bank 1A:", "unused (GPIO only",
                                      "without the ADC)"], size=12.5, anchor="end",
            color=MUTED, step=18)
    y = by(61.5) + 100
    rows = [[("pwr", "3.3 V"), ("gnd", "GND"), ("prop", "planned"),
             ("dnc", "do not connect"), ("free", "unused (tri-stated)")]]
    for row in rows:
        x = 30
        for kind, t in row:
            mkr_pad(s, x + 9, y, kind, False, r=8)
            s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
            x += 50 + len(t) * 7.4
        y += 26
    y = s.para(30, y + 10, [
        "† planned for the final build: X101, a 24.576 MHz oscillator, sits on the "
        "carrier's J1 side next to J1-12, so its OUT wire to D3 (CLK1p, a dedicated "
        "clock input) is a few mm. J1 has no power pins: X101's 3.3 V and GND come "
        "from J2-12 and J2-11 as a twisted pair under the board. D3, because no J2 "
        "pin can feed the PLL.",
        "J2-11 is the only ground pin on J1 / J2. J2-12 is the board's 3.3 V rail, "
        "with no fuse. J3 and J4 (dashed) are optional; fitted pins-down, their tips "
        "end about 2.5 mm above a carrier."], 840)
    s.h = round(y + 2)
    s.save()


# XIAO ESP32C6 (U401, planned), top view. Pad pitch, row spacing and the first pad's
# distance from the USB edge from Seeed's KiCad footprint XIAO-ESP32-C6-SMD; pad order
# and the other parts' positions read off Seeed's front pinout drawing (approximate).
XIAO_W, XIAO_L = 17.8, 21.0
XIAO_ROWS = (0.835, 17.0)       # pad centres across the board, from the left edge
XIAO_FIRST = 2.88               # first pad centre from the USB edge
# (pad, GPIO (Seeed's label), use, kind), USB end first
XIAO_LEFT = [("D0", "GPIO0 (A0)", "free: W5500 reset, later", "free"),
             ("D1", "GPIO1 (A1)", "free: W5500 interrupt, later", "free"),
             ("D2", "GPIO2 (A2)", "free: W5500 chip select, later", "free"),
             ("D3", "GPIO21", "free", "free"),
             ("D4", "GPIO22 (SDA)", "UART1 TX → R401 → J2-4 ctl_rxd", "prop"),
             ("D5", "GPIO23 (SCL)", "UART1 RX ← R402 ← J2-3 ctl_txd", "prop"),
             ("D6", "GPIO16 (TX)", "UART0 TX, boot log: not used", "dnc")]
XIAO_RIGHT = [("5V", "VBUS", "leave unwired (USB-C feeds the board)", "pwr"),
              ("GND", "", "GND → W401 middle wire → J2-11", "gnd"),
              ("3V3", "3V3_OUT", "regulator output: leave unwired", "pwr"),
              ("D10", "GPIO18 (MOSI)", "free: W5500 SPI, later", "free"),
              ("D9", "GPIO20 (MISO)", "free: W5500 SPI, later", "free"),
              ("D8", "GPIO19 (SCK)", "free: W5500 SPI, later", "free"),
              ("D7", "GPIO17 (RX)", "UART0 RX: not used", "dnc")]


def xiao_top():
    S = 14                      # px per mm
    x0, y0 = 440, 160           # board corner: USB end, left side
    s = Sheet("xiao-top", 1110, 900, "XIAO ESP32C6 (U401, planned): what goes where",
              "Top view (component side), USB-C up. The UART to the FPGA is on D4 "
              "and D5, not on the pads Seeed labels TX / RX.")
    s.text(24, 84, "Pad order from Seeed's pinout drawing; other parts placed roughly "
           "from the same drawing: check against your board.", size=12.5, color=WARN)

    def bx(mm):
        return round(x0 + mm * S, 1)

    def by(mm):
        return round(y0 + mm * S, 1)

    def pady(k):
        return by(XIAO_FIRST + k * PITCH)

    xl, xr = bx(XIAO_ROWS[0]), bx(XIAO_ROWS[1])
    # the two UART pads: highlight band behind their rows
    s.rect(20, pady(4) - 17, xl + 14 - 20, pady(5) - pady(4) + 34, rx=8,
           fill=WARN_BG, stroke=WARN, sw=1.2, dash="5 3")
    # board, USB-C, shield, buttons, LEDs, U.FL, antenna
    s.rect(x0, y0, round(XIAO_W * S), round(XIAO_L * S), rx=22, fill="#eef1f4",
           stroke="#8c959f", sw=1.5)
    s.rect(bx(5.0), by(-1.9), round(8.0 * S), round(7.4 * S), rx=6, fill="#d8dee4",
           stroke=MUTED, sw=1.4)
    s.text(bx(8.9), by(1.8), "USB-C", size=12, anchor="middle", weight="600")
    s.rect(bx(2.75), by(6.35), round(12.5 * S), round(11.0 * S), rx=3,
           fill="#ffffff", stroke=MUTED, sw=1.4)
    s.lines(bx(9.0), by(11.4), ["ESP32-C6", "under the shield"], size=12,
            anchor="middle", color=MUTED, step=17)
    for cx, t, name in ((3.0, "R", "RESET"), (14.8, "B", "BOOT")):
        s.rect(bx(cx - 0.9), by(0.15), round(1.8 * S), round(1.8 * S), rx=3,
               fill="#ffffff", stroke=INK, sw=1.2)
        s.text(bx(cx), by(1.45), t, size=11, anchor="middle", weight="700")
        s.text(bx(cx), by(-0.5), name, size=11, anchor="middle", color=MUTED)
    for cx, col, t in ((3.5, "#cf222e", "PWR"), (14.1, "#e16f24", "USER")):
        s.rect(bx(cx - 0.5), by(3.9), round(1.0 * S), round(0.6 * S), rx=1,
               fill=col, stroke=col, sw=1)
        s.text(bx(cx), by(5.6), t, size=10, anchor="middle", color=MUTED)
    s.el.append(f'<circle cx="{bx(5.35)}" cy="{by(19.4)}" r="{0.9 * S}" '
                f'fill="#ffffff" stroke="{WARN}" stroke-width="1.6"/>')
    s.rect(bx(9.35), by(18.3), round(4.9 * S), round(2.0 * S), rx=2, fill="#c9a66b",
           stroke="#8a6d3b", sw=1.2)
    s.text(bx(5.35), by(XIAO_L) + 20, "U.FL", size=11.5, anchor="middle",
           color=MUTED)
    s.text(bx(11.8), by(XIAO_L) + 20, "ceramic antenna", size=11.5, anchor="middle",
           color=MUTED)
    s.text(bx(XIAO_W / 2), by(XIAO_L) + 38, "↓ antenna end: away from the MAX1000",
           size=12, anchor="middle", color="#3d7a46")

    def use_color(kind):
        return MUTED if kind == "free" else KINDS[kind][0]

    for k, (name, gpio, use, kind) in enumerate(XIAO_LEFT):
        cy = pady(k)
        s.wire((xl - 10, cy), (xl - 22, cy), net=BORDER, w=1.2)
        mkr_pad(s, xl, cy, kind, False, r=10)
        s.text(xl - 28, cy + 4.5, name, size=13, anchor="end",
               color=KINDS[kind][0], weight="600")
        s.text(xl - 66, cy + 4.5, gpio, size=12, anchor="end", color=MUTED)
        s.text(xl - 166, cy + 4.5, use, size=12.5, anchor="end",
               color=use_color(kind), weight="600" if kind == "prop" else "normal")
    for k, (name, gpio, use, kind) in enumerate(XIAO_RIGHT):
        cy = pady(k)
        s.wire((xr + 10, cy), (xr + 22, cy), net=BORDER, w=1.2)
        mkr_pad(s, xr, cy, kind, False, r=10)
        s.text(xr + 28, cy + 4.5, name, size=13, color=KINDS[kind][0], weight="600")
        s.text(xr + 66, cy + 4.5, gpio, size=12, color=MUTED)
        s.text(xr + 166, cy + 4.5, use, size=12.5, color=use_color(kind))
    y = by(XIAO_L) + 80
    x = 30
    for kind, t in (("prop", "planned: UART to the FPGA"), ("gnd", "GND"),
                    ("pwr", "power pads: leave unwired"),
                    ("dnc", "UART0: not used"), ("free", "free")):
        mkr_pad(s, x + 9, y, kind, False, r=8)
        s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
        x += 50 + len(t) * 7.4
    y = s.para(30, y + 36, [
        "D6 / D7 (Seeed's TX / RX) are the ESP32-C6's UART0, which prints the boot "
        "log after every reset; the firmware routes UART1 to D4 / D5 instead. R401 and "
        "R402 (1 kΩ) sit at the XIAO, so the MAX1000's carrier gets only the three "
        "wires of W401: J2-3, J2-11 (GND, the middle wire) and J2-4.",
        "Back side (not drawn, nothing used): the battery pads BAT− (towards D8) and "
        "BAT+ (towards D5) at the antenna end, and eight pads near the USB end: "
        "MTDO, MTDI, GND, EN, MTCK, MTMS, 3V3, BOOT (GPIO9).",
        "Geometry: board 21 × 17.8 mm; pads 2.54 mm apart, rows 16.17 mm apart "
        "(centres), first pad 2.88 mm from the USB edge (Seeed's KiCad footprint). "
        "Antenna switch: GPIO3 low enables it, then GPIO14 low = ceramic antenna "
        "(default), high = U.FL."], 1040)
    s.h = round(y + 2)
    s.save()


def hop_rail(s, y, x1, x2, hops, net, r=6, dash=None, w=2.4):
    """Horizontal wire from x1 to x2 that hops (semicircle) over the given xs."""
    d = f"M{x1},{y}"
    for hx in sorted(hops):
        d += f" L{hx - r},{y} a{r},{r} 0 0 1 {2 * r},0"
    d += f" L{x2},{y}"
    da = f' stroke-dasharray="{dash}"' if dash else ""
    s.el.append(f'<path d="{d}" fill="none" stroke="{net}" stroke-width="{w}" '
                f'stroke-linejoin="round" stroke-linecap="round"{da}/>')


def twisted_line(s, p0, p1, n, net_a, net_b, sep=4.5, dash=None, w=2.2, lead=0.12):
    """Twisted pair along any straight line from p0 to p1: straight leads at
    both ends (fraction lead of the length), n crossings in between. Wire a
    ends on the left of the direction of travel, wire b on the right."""
    (x0, y0), (x1, y1) = p0, p1
    dx, dy = x1 - x0, y1 - y0
    ln = math.hypot(dx, dy)
    ux, uy = dx / ln, dy / ln
    nx, ny = -uy, ux

    def at(t, side):
        return (round(x0 + dx * t + nx * side * sep, 1),
                round(y0 + dy * t + ny * side * sep, 1))

    ts = [lead + (1 - 2 * lead) * i / n for i in range(n + 1)]
    for net, sg in ((net_a, 1), (net_b, -1)):
        pts = [at(0, sg)]
        for i, t in enumerate(ts):
            pts.append(at(t, sg if i % 2 == 0 else -sg))
        pts.append(at(1, sg if n % 2 == 0 else -sg))
        s.wire(*pts, net=net, w=w, dash=dash)
    end_a = at(1, 1 if n % 2 == 0 else -1)
    end_b = at(1, -1 if n % 2 == 0 else 1)
    return at(0, 1), at(0, -1), end_a, end_b


def mkr_carrier():
    S = 11                                  # px per mm
    ox, oy = 104, 500                       # where mm (0, 0) is: USB edge, J1 row
    s = Sheet("mkr-carrier", 900, 1100,
              "Perfboard carrier under the MAX1000 (top view)",
              "Roughly to scale. The MAX1000 (dashed) presses into the two sockets; "
              "the only part is the planned X101, on the J1 side.")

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

    PL = "6 4"                              # dash for planned parts and wires
    # perfboard (about 66 x 45 mm) and its 0.1-inch grid, aligned to the sockets
    s.rect(X(-2.5), Y(24.5), 66 * S, 44.5 * S, rx=6, fill="#f7f1e1",
           stroke="#c9b98f", sw=1.5)
    for kc in range(-9, 17):
        for kr in range(-7, 10):
            if -2.2 < c(kc) < 63.2 and -19.7 < r(kr) < 24.2:
                s.el.append(f'<circle cx="{X(c(kc))}" cy="{Y(r(kr))}" r="1.6" '
                            f'fill="#d8cba6"/>')
    # keep-out zones under J4 and J3 (top surface only)
    for k0, k1, kr, t in ((0, 5, 7, "J4 tips: bare"),
                          (0, 2, 1, "J3 tips: bare")):
        x1, x2 = X(c(k0) - 1.5), X(c(k1) + 1.5)
        s.rect(x1, Y(r(kr) + 1.5), x2 - x1, 3 * S, rx=3, fill=WARN_BG, stroke=WARN,
               sw=1.2, dash="4 3")
        s.text(x1 + 8, Y(r(kr)) + 4, t, size=11.5, color=WARN)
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
    s.lines(X(3.2), Y(5.2), ["mark the", "USB end"], size=11.5, anchor="middle",
            color=WARN, step=14)
    # J6: about 15.8 mm wide, from 0.3 to 8.9 mm past the Pmod edge (61.5 mm)
    s.rect(X(61.8), Y(18.06), round(8.6 * S, 1), round(15.8 * S, 1), rx=3,
           fill="none", stroke=MUTED, sw=1.2, dash="4 3")
    s.lines(X(66.1), Y(10.16) - 4, ["J6 →", "W201, W301"], size=11.5,
            anchor="middle", color=MUTED, step=15)
    s.lines(X(55), Y(10.5), ["MAX1000", "outline"], size=12, anchor="middle",
            step=16)
    # J2 contact labels: above the row, outside the board, with leader lines
    labels = {0: ("J2-14 5V: open", "dnc"), 1: ("J2-13 VIN: open", "dnc"),
              2: ("J2-12 3.3 V (X101)", "pwr"), 3: ("J2-11 GND (X101, W401)", "gnd"),
              4: ("J2-10 RESET: open", "dnc"), 5: ("J2-9 unused", "free"),
              6: ("J2-8 unused", "free"), 7: ("J2-7 D12: open", "dnc"),
              8: ("J2-6 D11: open", "dnc"), 9: ("J2-5 unused", "free"),
              10: ("J2-4 ctl_rxd (W401)", "prop"), 11: ("J2-3 ctl_txd (W401)", "prop"),
              12: ("J2-2 unused", "free"), 13: ("J2-1 unused (pin 1)", "free")}
    ytop = Y(24.5) - 8
    for kc, (t, kind) in labels.items():
        x, y = P(kc, 8)
        s.wire((x, y - 6), (x, ytop + 4), net=BORDER, w=1.2)
        tx = round(x + 4, 1)
        col = KINDS[kind][0]
        s.el.append(f'<text x="{tx}" y="{ytop}" font-size="11.5" text-anchor="start" '
                    f'fill="{col}" font-weight="{600 if kind != "free" else 400}" '
                    f'transform="rotate(-90 {tx} {ytop})">{escape(t)}</text>')
    for kc in (0, 1, 4, 7, 8):                  # do not connect: cross on the contact
        x, y = P(kc, 8)
        for a, b in (((-6, -6), (6, 6)), ((-6, 6), (6, -6))):
            s.wire((x + a[0], y + a[1]), (x + b[0], y + b[1]), net=DNC, w=2.2)
    # J1: AREF (do not connect) at the USB end; J1-12 (D3) gets X101's OUT
    x, y = P(0, 0)
    for a, b in (((-6, -6), (6, 6)), ((-6, 6), (6, -6))):
        s.wire((x + a[0], y + a[1]), (x + b[0], y + b[1]), net=DNC, w=2.2)
    s.lines(x - 8, Y(-4.6), ["J1-1 AREF: open"], size=11.5, color=DNC,
            weight="600")
    s.lines(x - 8, Y(-4.6) + 18, ["J1-2 … J1-11,", "J1-13, J1-14: unused"],
            size=11.5, color=MUTED, step=15)

    def pad(kc, kr, net, square=False, r_=4.5, dash=None):
        x, y = P(kc, kr)
        da = f' stroke-dasharray="{dash}"' if dash else ""
        if square:
            s.el.append(f'<rect x="{x - r_}" y="{y - r_}" width="{2 * r_}" '
                        f'height="{2 * r_}" rx="1" fill="#ffffff" stroke="{net}" '
                        f'stroke-width="2"{da}/>')
        else:
            s.el.append(f'<circle cx="{x}" cy="{y}" r="{r_}" fill="#ffffff" '
                        f'stroke="{net}" stroke-width="2"{da}/>')

    # ---- planned: X101 beside J1-12 (component side, J1 side) ----------------
    # pads (grid units): OUT (11, -1.6), GND (11, -3.8), Vcc (7.8, -1.6),
    # E/D (7.8, -3.8); body about -2.3 ... -11.4 mm across
    bx0, bx1 = X(c(7.2)), X(c(11.6))
    by0, by1 = Y(-2.3), Y(-11.4)
    s.rect(bx0, by0, round(bx1 - bx0, 1), round(by1 - by0, 1), rx=4, fill="#ffffff",
           stroke=MUTED, sw=1.4, dash="5 3")
    s.wire(P(7.8, -3.8), P(7.8, -1.6), net=PWR, w=2.4, dash=PL)      # E/D high
    (x1, y1), (x2, y2) = P(7.8, -1.6), P(11, -3.8)                    # C101
    mx, my = round((x1 + x2) / 2, 1), round((y1 + y2) / 2, 1)
    ang = round(math.degrees(math.atan2(y2 - y1, x2 - x1)), 2)
    half = round(math.hypot(x2 - x1, y2 - y1) / 2, 1)
    s.el.append(
        f'<g transform="translate({mx} {my}) rotate({ang})">'
        f'<line x1="{-half}" y1="0" x2="-4" y2="0" stroke="{PWR}" stroke-width="2"/>'
        f'<line x1="4" y1="0" x2="{half}" y2="0" stroke="{GND}" stroke-width="2"/>'
        f'<line x1="-4" y1="-10" x2="-4" y2="10" stroke="{INK}" stroke-width="3"/>'
        f'<line x1="4" y1="-10" x2="4" y2="10" stroke="{INK}" stroke-width="3"/></g>')
    s.text(mx, my + 24, "C101", size=11.5, anchor="middle", weight="600",
           halo="#ffffff")
    # OUT: one short wire to the J1-12 contact
    s.wire(P(11, -1.6), P(11, 0), net=SIG, w=2.6, dash="3 3")
    x, y = P(11, 0)
    s.rect(x - 4, y - 4, 8, 8, rx=1, fill=SIG, stroke=SIG, sw=1)
    s.lines(X(c(12.45)), Y(-5.0), ["J1-12 (D3):", "X101 OUT,", "wire ≈ 4–6 mm"],
            size=11.5, color=SIG, weight="600", step=14)
    # supply: a twisted pair from the J2-12 / J2-11 socket pins (the star point),
    # on the underside, straight across under the MAX1000 to X101
    a0, b0, a1, b1 = twisted_line(s, P(2.5, 7.3), P(6.6, -1.9), 5, PWR, GND,
                                  sep=4.5, dash="4 3", w=2.2)
    s.wire(P(2, 8), P(2, 7.6), a0, net=PWR, w=2.2, dash="4 3")
    s.wire(P(3, 8), P(3, 7.6), b0, net=GND, w=2.2, dash="4 3")
    s.wire(a1, P(7.8, -1.6), net=PWR, w=2.2, dash="4 3")
    s.wire(b1, P(6.6, -4.9), P(11, -4.9), P(11, -3.8), net=GND, w=2.2, dash="4 3")
    for (kc, kr), name, net, sq, dx, dy, an in (
            ((11, -1.6), "OUT", SIG, False, 8, 4, "start"),
            ((7.8, -1.6), "Vcc", PWR, False, 0, -9, "middle"),
            ((7.8, -3.8), "E/D", PWR, True, 0, 18, "middle"),
            ((11, -3.8), "GND", GND, False, 8, 4, "start")):
        pad(kc, kr, net, square=sq)
        x, y = P(kc, kr)
        s.text(x + dx, y + dy, name, size=10.5, anchor=an, color=net,
               halo="#ffffff")
    s.text((bx0 + bx1) / 2, by1 + 34, "X101 24.576 MHz (planned)", size=12.5,
           anchor="middle", color=WARN, weight="600")
    s.lines(X(c(5.4)), Y(r(4.6)), ["X101 supply (planned):", "twisted pair from",
                                   "J2-12 / J2-11, underside,", "≈ 30–35 mm"],
            size=11.5, color=MUTED, step=14)

    y = s.note(24, Y(-20) + 22, 852, [
        "Sockets: two 1 × 14 female headers, 8 grid pitches (20.32 mm) apart. Not "
        "keyed: mark the USB end; the MAX1000's USB end goes where AREF (J1-1) and "
        "5V (J2-14) are. Turned round, X101's OUT meets the 3.3 V rail (MAX1000 "
        "J2-12), so check before power.",
        "Wire only J1-12, J2-11 and J2-12, and only when X101 is fitted; until then "
        "both sockets are mechanical only. Leave RESET (J2-10) unwired, and every "
        "other contact.",
        "Planned (dashed): X101 beside the J1 socket's outer face, its OUT pad "
        "towards J1-12, OUT wire ≈ 4–6 mm; C101 straight across Vcc and GND; E/D "
        "tied to Vcc. Its 3.3 V and GND are a twisted pair from the J2-12 and J2-11 "
        "socket pins, on the carrier's underside, straight across under the MAX1000. "
        "Pads drawn off the grid: wire them by name.",
        "Drawn from the component side: from the solder side everything is mirrored "
        "(USB end on the right). The two cable housings stand about 12–17 mm above "
        "the carrier beyond J6: nothing may rise there. The S/PDIF ports are on the "
        "daughter boards (optical-board.svg, coax-board.svg), not on the carrier."])
    s.h = round(y + 16)
    s.save()


# ---------------------------------------------------------------------------
# Daughter boards on Pmod J6: cables, pin mapping, layouts
# ---------------------------------------------------------------------------
NETCOL = {"sig": (SIG, "#ddf4ff"), "pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
          "free": (MUTED, "#ffffff")}
# row position -> kind (the same in both J6 rows, on J201 and on J301)
POS_KIND = {1: "sig", 3: "sig", 5: "gnd", 6: "pwr"}
PMOD_FPGA = {1: "M3", 2: "L3", 3: "M2", 4: "M1", 7: "N3", 8: "N2", 9: "K2", 10: "K1"}
BOARD, BOARD_EDGE, HOLE = "#f7f1e1", "#c9b98f", "#d8cba6"
KK_BODY, KK_WALL = "#2d333b", "#8c959f"   # KK 254 header body, friction-lock wall
# cable wire colours (our choice): pair A = position 1 yellow + 5 black,
# pair B = position 3 blue + 6 red
YEL, BLK, BLU, RED = "#f2c200", "#24292f", "#0969da", "#cf222e"
WIRE_COL = {1: YEL, 3: BLU, 5: BLK, 6: RED}
WIRE_NAME = {1: "yellow (A)", 3: "blue (B)", 5: "black (A)", 6: "red (B)"}
PAIRS = ((-4.5, YEL, BLK, 22), (4.5, BLU, RED, 30))     # (offset, a, b, lay)
GREY_PAIRS = ((-3.2, "#8c959f", "#57606a", 13), (3.2, "#8c959f", "#57606a", 17))


def head(s, y, t):
    s.text(24, y, t, size=14.5, weight="600")


def cwire(s, pts, col, w=1.8):
    """A cable wire in its insulation colour; yellow gets a blue (net) outline
    so it stays visible on white."""
    if col == YEL:
        s.wire(*pts, net=SIG, w=w + 1.8)
    s.wire(*pts, net=col, w=w)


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


def twisted_cable(s, pts, pairs=PAIRS, sep=2.2, lead=10, r=12, w=1.6):
    """Twisted pairs along a polyline with rounded corners. pairs: (offset to
    the right of the direction of travel, colour a, colour b, lay length px).
    Each pair runs straight for lead px at both ends and makes a whole number
    of twists in between, so its wires end on the sides they started on."""
    d = _densify(pts, r=r)
    total = d[-1][2]
    span = max(total - 2 * lead, 1.0)
    tang = []
    for i in range(len(d)):
        a, b = d[max(i - 1, 0)], d[min(i + 1, len(d) - 1)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(dx, dy) or 1.0
        tang.append((dx / ln, dy / ln))
    for off, ca, cb, lay in pairs:
        k = max(1, round(span / lay))
        for sg, col in ((1, ca), (-1, cb)):
            line = []
            for (x, y, sa), (tx, ty) in zip(d, tang):
                u = min(max(sa - lead, 0.0), span)
                o = off + sg * sep * math.cos(2 * math.pi * k * u / span)
                line.append((round(x - ty * o, 1), round(y + tx * o, 1)))
            cwire(s, line, col, w=w)


def cable_side(s, ref, row, coax=False):
    """Section 1: MAX1000 -> J6 -> two 1 x 6 crimp housings -> this board's
    cable (two twisted pairs) -> KK housing on ref, side view."""
    head(s, 98, "1. The cable, side view (not to scale)")
    w_ref = "W201" if row == 1 else "W301"
    s.rect(30, 196, 128, 10, rx=2, fill="#8fb996", stroke="#3d7a46", sw=1.2)
    s.rect(150, 156, 52, 40, rx=3, fill="#2d333b", stroke="#2d333b")
    s.text(166, 181, "J6", size=12, anchor="middle", color="#ffffff", weight="600")
    ys = {1: 168, 2: 185}                      # upper row = row 1
    for rw, y in ys.items():
        on = rw == row
        s.wire((184, y), (206, y), net="#8c959f", w=3)       # male pins in J6
        s.rect(204, y - 8, 42, 16, rx=2, fill="#d0d7de" if on else "#f6f8fa",
               stroke=INK if on else "#8c959f", sw=1.4 if on else 1.2,
               dash=None if on else "3 2")
        if not on:                              # the other board's cable
            s.wire((247, y), (268, y), net="#d0d7de", w=7)
            s.wire((268, y), (284, y), net="#d0d7de", w=7, dash="3 3")
    yc = ys[row]
    twisted_cable(s, [(246, yc), (300, yc), (300, 124), (656, 124), (656, 206)])
    # KK 254: vertical header with its friction-lock wall, housing on top
    s.rect(560, 266, 310, 10, rx=2, fill=HOLE, stroke="#b0a070", sw=1.2)
    for x in (640, 656, 672):
        s.wire((x, 236), (x, 252), net="#8c959f", w=2.5)
    s.rect(620, 252, 72, 14, rx=1, fill=KK_BODY, stroke=KK_BODY, sw=1)
    s.rect(620, 214, 7, 38, rx=1, fill=KK_BODY, stroke=KK_BODY, sw=1)
    s.rect(630, 206, 58, 38, rx=3, fill="#d0d7de", stroke=INK, sw=1.4)
    s.el.append(f'<path d="M630,218 L626,224 L630,230 z" fill="{INK}"/>')  # ramp
    s.text(659, 230, f"IN {row}", size=11.5, anchor="middle", weight="700")
    if coax:
        for x0 in (700, 740):                   # T301, T302 (side by side here)
            s.rect(x0, 236, 34, 30, rx=3, fill="#eaeef2", stroke=INK, sw=1.4)
        s.rect(796, 244, 58, 22, rx=2, fill="#d0e8d0", stroke=INK, sw=1.4)
        for x in (810, 840):                    # screw heads, wire entries outward
            s.el.append(f'<circle cx="{x}" cy="244" r="5" fill="#ffffff" '
                        f'stroke="{INK}" stroke-width="1.2"/>')
        s.wire((854, 255), (872, 255), net=SIG, w=2)
        s.text(780, 220, "T301, T302; J302, J303 →", size=12, anchor="middle",
               color=MUTED)
    else:
        for x0 in (735, 800):
            s.rect(x0, 236, 52, 30, rx=3, fill="#eaeef2", stroke=INK, sw=1.4)
            s.rect(x0 + 52, 243, 10, 16, rx=2, fill="#d0d7de", stroke=INK, sw=1.2)
        s.text(800, 228, "U202, U201: ports face out →", size=12, anchor="middle",
               color=MUTED)
    # cable text
    if row == 1:
        t = "W201: two twisted pairs, 100 mm (≤ 150 mm)"
    else:
        t = "W301, same as W201: 100 mm (≤ 150 mm)"
    s.text(320, 146, t, size=12.5, weight="600")
    for y, (ca, cb), txt in (
            (164, (YEL, BLK), f"pair A: position 1 (spdif_in{row}) + 5 (GND)"),
            (181, (BLU, RED), f"pair B: position 3 (spdif_out{row}) + 6 (3.3 V)")):
        cwire(s, [(320, y - 4), (334, y - 4)], ca, w=3)
        cwire(s, [(338, y - 4), (352, y - 4)], cb, w=3)
        s.text(360, y, txt, size=12, color=MUTED)
    s.text(320, 198, "pair the wires right at each housing", size=12, color=MUTED)
    # labels
    s.lines(30, 240, ["MAX1000,", "Pmod end"], size=12, color=MUTED, step=15)
    s.lines(126, 240, ["J6 (female,", "2 rows)"], size=12, color=MUTED, step=15)
    for k, (rw, t) in enumerate(((1, "upper: W201, row 1 (optical board)"),
                                 (2, "lower: W301, row 2 (coax board)"))):
        on = rw == row
        s.text(206, 216 + 15 * k, t, size=12, color=INK if on else MUTED,
               weight="600" if on else "normal")
    s.lines(206, 262, ["1 × 6 crimp housings, male pins,", "position 1 on J6-1 / "
                       "J6-7 (marked)"], size=12, color=MUTED, step=15)
    s.lines(576, 294, [f"{ref}: Molex KK 254 header;", f"housing labelled IN {row}:",
                       "polarized, friction lock"], size=12, color=MUTED, step=15)
    s.lines(800, 294, ["daughter board", "(perfboard)"], size=12, color=MUTED,
            step=15)


def end_views(s, ref, sub, row, y0=352):
    """Section 2: J6 with both cable ends, and the board's KK header."""
    head(s, y0, "2. End views: position 1 at the right, at both ends")
    s.text(230, y0 + 32, "J6 seen from outside", size=13, anchor="middle",
           weight="600")
    s.text(230, y0 + 49, "(MAX1000 component side up)", size=12, anchor="middle",
           color=MUTED)
    s.rect(96, y0 + 64, 280, 96, rx=6, fill="#2d333b", stroke="#2d333b")
    for rw, y in ((1, y0 + 92), (2, y0 + 132)):
        on = rw == row
        s.rect(108, y - 17, 248, 34, rx=5, fill="#d0d7de" if on else "#8c959f",
               stroke="#ffffff" if on else "#d0d7de", sw=2.2 if on else 1.2,
               dash=None if on else "4 3")
        for i in range(6):
            pos = 6 - i
            x, n = 130 + i * 41, pos + 6 * (rw - 1)
            if pos in POS_KIND:
                col, bg = NETCOL[POS_KIND[pos]]
                s.el.append(f'<circle cx="{x}" cy="{y}" r="13" fill="{bg}" '
                            f'stroke="{col}" stroke-width="2.2"/>')
            else:
                s.el.append(f'<circle cx="{x}" cy="{y}" r="13" fill="#ffffff" '
                            f'stroke="{MUTED}" stroke-width="1.4" '
                            f'stroke-dasharray="3 2"/>')
            s.text(x, y + 4.5, str(n), size=12, anchor="middle", color=INK,
                   weight="700")
        s.el.append(f'<path d="M361,{y + 5} L371,{y + 5} L366,{y - 5} z" '
                    f'fill="#ffffff"/>')
        s.text(88, y - 1, f"row {rw}", size=12.5, anchor="end",
               color=INK if on else MUTED, weight="600" if on else "normal")
        s.text(88, y + 14, "W201" if rw == 1 else "W301", size=11.5, anchor="end",
               color=MUTED)
    s.text(236, y0 + 182, "▲ = position 1 (J6-1 / J6-7); dashed = no contact (2, 4)",
           size=12, anchor="middle", color=MUTED)
    s.text(236, y0 + 199, "mark position 1: nothing keys J6; either row works",
           size=12, anchor="middle", color=WARN)
    # the board's KK header, seen from above
    s.text(670, y0 + 32, f"{ref} seen from above", size=13, anchor="middle",
           weight="600")
    s.text(670, y0 + 49, sub, size=12, anchor="middle", color=MUTED)
    s.rect(540, y0 + 64, 260, 80, rx=4, fill=KK_BODY, stroke=KK_BODY)
    s.rect(540, y0 + 132, 260, 12, rx=2, fill=KK_WALL, stroke=KK_WALL)
    for i in range(6):
        pos = 6 - i
        x, y = 560 + i * 44, y0 + 102
        if pos in POS_KIND:
            col, bg = NETCOL[POS_KIND[pos]]
            dash = ""
        else:                   # a real header pin, wired to nothing
            col, bg = INK, "#ffffff"
            dash = ""
            s.text(x, y - 20, "n.c.", size=11, anchor="middle", color="#ffffff")
        if pos == 1:
            s.el.append(f'<rect x="{x - 13}" y="{y - 13}" width="26" height="26" '
                        f'rx="2" fill="{bg}" stroke="{col}" stroke-width="2.2"/>')
        else:
            s.el.append(f'<circle cx="{x}" cy="{y}" r="13" fill="{bg}" '
                        f'stroke="{col}" stroke-width="2.2"{dash}/>')
        s.text(x, y + 4.5, str(pos), size=12, anchor="middle", color=INK,
               weight="700")
    s.text(670, y0 + 162, "grey: friction-lock wall, on the board-edge side",
           size=12, anchor="middle", color=MUTED)
    s.text(670, y0 + 182, "the KK housing fits one way (its ramp against the wall)",
           size=12, anchor="middle", color=MUTED)
    s.text(670, y0 + 199, f"{ref} pin n = position n; pin 1 square, at the right",
           size=12, anchor="middle", color=MUTED)
    x = 56
    for kind, t in (("sig", "S/PDIF in (1), out (3)"), ("gnd", "GND (5)"),
                    ("pwr", "3.3 V (6)"), ("empty", "housing: empty (2, 4)"),
                    ("nc", "header: n.c. (2, 4)")):
        if kind == "empty":
            s.el.append(f'<circle cx="{x + 9}" cy="{y0 + 232}" r="8" fill="#ffffff" '
                        f'stroke="{MUTED}" stroke-width="1.4" stroke-dasharray="3 2"/>')
        elif kind == "nc":
            s.el.append(f'<circle cx="{x + 9}" cy="{y0 + 232}" r="8" fill="#ffffff" '
                        f'stroke="{INK}" stroke-width="2.2"/>')
        else:
            col, bg = NETCOL[kind]
            s.el.append(f'<circle cx="{x + 9}" cy="{y0 + 232}" r="8" fill="{bg}" '
                        f'stroke="{col}" stroke-width="2.2"/>')
        s.text(x + 24, y0 + 236.5, t, size=12.5, color=MUTED)
        x += 40 + len(t) * 6.6


def map_table(s, x0, y0, ref, uses, foot, w=852):
    """Position-to-pin table for one board, either row. Returns the bottom y."""
    cols = [x0 + d for d in (0, 52, 186, 320, 444, 530)]
    idx = len(s.el)
    for x, t in zip(cols, ("pos.", "row 1 (J6, FPGA)", "row 2 (J6, FPGA)", "wire",
                           ref, "use")):
        s.text(x, y0, t, size=12.5, weight="600")
    for k in range(1, 7):
        y = y0 + 22 + (k - 1) * 21
        kind = POS_KIND.get(k, "free")
        col = NETCOL[kind][0]
        bold = "600" if kind != "free" else "normal"
        r1 = f"J6-{k} · {PMOD_FPGA[k]}" if k in PMOD_FPGA else f"J6-{k}"
        r2 = (f"J6-{k + 6} · {PMOD_FPGA[k + 6]}" if k + 6 in PMOD_FPGA
              else f"J6-{k + 6}")
        s.text(cols[0], y, str(k), size=12, color=col, weight=bold)
        s.text(cols[1], y, r1, size=12, color=col, weight=bold)
        s.text(cols[2], y, r2, size=12, color=col, weight=bold)
        if k in WIRE_COL:
            cwire(s, [(cols[3], y - 4), (cols[3] + 18, y - 4)], WIRE_COL[k], w=3)
            s.text(cols[3] + 26, y, WIRE_NAME[k], size=12, color=MUTED)
        else:
            s.text(cols[3], y, "– (no contact)", size=12, color=MUTED)
        s.text(cols[4], y, f"{ref}-{k}", size=12, color=col, weight=bold)
        s.text(cols[5], y, uses[k], size=12, color=col if kind != "free" else MUTED)
    end = s.para(x0, y0 + 22 + 6 * 21 + 6, foot, w - 28, size=12, step=16)
    bottom = end - 16 + 14
    s.el.insert(idx, f'<rect x="{x0 - 12}" y="{y0 - 26}" width="{w}" '
                     f'height="{bottom - y0 + 26}" rx="8" fill="{FILL}" '
                     f'stroke="{BORDER}" stroke-width="1"/>')
    return bottom


def optical_board():
    s = Sheet("optical-board", 900, 1600, "Optical daughter board on Pmod J6 (row 1)",
              "U201 (optical in) and U202 (optical out) on a small perfboard, joined "
              "to J6 row 1 by the 6-way cable W201 (two twisted pairs).")
    cable_side(s, "J201", 1)
    end_views(s, "J201", "(ports away from you)", 1)

    # ---- 3. layout, to scale ------------------------------------------------------
    head(s, 640, "3. Optical board, top view (to scale)")
    K = 12.0                                  # px per mm
    ox, oy = 40, 1130                         # board corner (0, 0): bottom left

    def B(x, y):
        return (round(ox + x * K, 1), round(oy - y * K, 1))

    def brect(x0, y0, x1, y1, **kw):
        (a, b), (c_, d) = B(x0, y1), B(x1, y0)
        s.rect(a, b, round(c_ - a, 1), round(d - b, 1), **kw)

    def hole(x, y, d):
        cx, cy = B(x, y)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{round(d / 2 * K, 1)}" '
                    f'fill="#ffffff" stroke="{MUTED}" stroke-width="1.3" '
                    f'stroke-dasharray="3 2"/>')

    brect(0, 0, 35.56, 30.48, rx=4, fill=BOARD, stroke=BOARD_EDGE, sw=1.5)
    for i in range(14):
        for j in range(12):
            cx, cy = B(1.27 + 2.54 * i, 1.27 + 2.54 * j)
            s.el.append(f'<circle cx="{cx}" cy="{cy}" r="1.4" fill="{HOLE}"/>')
    for x, y in ((2.54, 2.54), (33.02, 2.54), (17.78, 26.67)):
        hole(x, y, 3.2)
    # modules (drawn under the wires)
    brect(4.04, 19.19, 13.74, 32.69, rx=3, fill="#eaeef2", stroke=INK, sw=1.4)
    brect(21.82, 20.57, 31.52, 31.37, rx=3, fill="#eaeef2", stroke=INK, sw=1.4)
    brect(24.4, 31.37, 28.9, 34.07, rx=2, fill="#d0d7de", stroke=INK, sw=1.2)
    for x in (6.35, 11.43):
        hole(x, 24.21, 1.1)
    for x in (22.86, 30.48):
        hole(x, 22.86, 3.2)
    # fibres
    x, y = B(26.67, 34.07)
    s.fibre((x, y - 44), (x, y - 4))
    s.text(x + 14, y - 26, "optical in", size=12, color=MUTED)
    x, y = B(8.89, 32.69)
    s.fibre((x, y - 2), (x, y - 44))
    s.text(x + 14, y - 26, "optical out", size=12, color=MUTED)
    # J201: 1 x 6 KK header (body approximate), friction-lock wall at the edge
    brect(10.2, 3.3, 25.4, 9.3, rx=2, fill=KK_BODY, stroke=KK_BODY, sw=1)
    brect(10.2, 3.3, 25.4, 4.3, rx=1, fill=KK_WALL, stroke=KK_WALL, sw=1)
    # C203 (suggested): 5 mm radial electrolytic, + at (6.35, 6.35), - above
    cx, cy = B(6.35, 7.62)
    s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{2.5 * K}" fill="#eaeef2" '
                f'stroke="{INK}" stroke-width="1.4" stroke-dasharray="5 3"/>')
    s.el.append(f'<path d="M{cx - 2.5 * K},{cy} A{2.5 * K},{2.5 * K} 0 0 1 '
                f'{cx + 2.5 * K},{cy} z" fill="#8c959f"/>')     # - stripe side
    jp = {n: (24.13 - (n - 1) * 2.54, 6.35) for n in range(1, 7)}
    # wires (solder side), drawn before the pads
    W = 1.8

    def w(*pts, net):
        s.wire(*[B(*p) for p in pts], net=net, w=W)

    w((13.97, 6.35), (13.97, 11.43), net=GND)                       # J201-5 up
    rail_y = B(0, 11.43)[1]
    hop_rail(s, rail_y, B(6.35, 0)[0], B(26.67, 0)[0],
             [B(x, 0)[0] for x in (8.89, 19.05, 24.13)], GND, r=4, w=W)
    w((6.35, 8.89), (6.35, 21.59), net=GND)                         # C203 -, U202
    w((26.67, 11.43), (26.67, 26.67), net=GND)
    # C203 + to J201-6; U202 supply from J201-6; U201 supply from J201-6 along
    # the board edge under J201 (solder side), up the right of J201 to L201,
    # round the PLR135's latch-peg hole to U201 Vcc
    w((6.35, 6.35), (11.43, 6.35), net=PWR)
    w((11.43, 6.35), (8.89, 8.89), (8.89, 21.59), net=PWR)
    w((11.43, 6.35), (11.43, 1.27), (27.94, 1.27), (27.94, 10.2), (29.21, 11.43),
      net=PWR)
    w((29.21, 16.51), (33.02, 16.51), (33.02, 26.67), (29.21, 26.67), net=PWR)
    # spdif_out: J201-3 -> R201 -> U202 Vin; spdif_in: U201 Vout -> R202 -> J201-1
    w((19.05, 6.35), (19.05, 13.97), (11.43, 13.97), net=SIG)
    w((11.43, 16.51), (11.43, 21.59), net=SIG)
    w((24.13, 6.35), (24.13, 13.97), net=SIG)
    w((24.13, 16.51), (25.4, 19.05), (25.4, 25.4), (24.13, 26.67), net=SIG)
    for p, net in (((13.97, 11.43), GND), ((6.35, 11.43), GND), ((26.67, 11.43), GND)):
        s.dot(*B(*p), net=net)
    # C203 pads
    for (x, y), net in (((6.35, 6.35), PWR), ((6.35, 8.89), GND)):
        cx, cy = B(x, y)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="5" fill="#ffffff" '
                    f'stroke="{net}" stroke-width="2"/>')
    tx, ty = B(4.0, 4.6)
    s.text(tx, ty + 4, "+", size=13, anchor="middle", weight="700", color=PWR)
    s.lines(B(0.5, 0)[0], B(0, 17.0)[1], ["C203", "10 µF", "(suggested)"], size=11,
            weight="600", step=13)
    # J201 pads: position n, pin 1 square at the right
    for n, (x, y) in jp.items():
        col, bg = NETCOL[POS_KIND.get(n, "free")]
        cx, cy = B(x, y)
        if n == 1:
            s.el.append(f'<rect x="{cx - 8}" y="{cy - 8}" width="16" height="16" '
                        f'rx="1.5" fill="{bg}" stroke="{col}" stroke-width="1.8"/>')
        else:
            s.el.append(f'<circle cx="{cx}" cy="{cy}" r="8" fill="{bg}" '
                        f'stroke="{col}" stroke-width="1.8"/>')
        s.text(cx, cy + 3.5, str(n), size=9.5, anchor="middle", color=INK,
               weight="700")
    x, y = B(17.78, 4.75)
    s.text(x, y + 4, "J201", size=10.5, anchor="middle", color="#ffffff",
           weight="600")
    # small parts
    for (x, y0, y1), ref in (((11.43, 13.97, 16.51), "R201"),
                             ((24.13, 13.97, 16.51), "R202")):
        brect(x - 0.8, y0 + 0.4, x + 0.8, y1 - 0.4, rx=2, fill="#ffffff", stroke=INK,
              sw=1.4)
        tx, ty = B(x + 1.3, (y0 + y1) / 2)
        s.text(tx, ty + 4, ref, size=11, weight="600", halo=BOARD)
    w((29.21, 11.43), (29.21, 16.51), net=PWR)                      # L201 leads
    brect(28.11, 11.9, 30.31, 16.04, rx=2, fill="#ffffff", stroke=INK, sw=1.4)
    tx, ty = B(30.7, 13.97)
    s.text(tx, ty + 4, "L201", size=11, weight="600", halo=BOARD)
    for (xa, xb, y), ref, dy in (((6.35, 8.89, 21.59), "C202", -12),
                                 ((26.67, 29.21, 26.67), "C201", -12)):
        brect(xa + 0.4, y - 0.7, xb - 0.4, y + 0.7, rx=1, fill="none", stroke=INK,
              sw=1.3, dash="3 2")
        tx, ty = B((xa + xb) / 2, y)
        s.text(tx, ty + dy, ref, size=10.5, anchor="middle", weight="600",
               halo="#eaeef2")
    for (x, y), name, net in (((6.35, 21.59), "GND", GND), ((8.89, 21.59), "Vcc", PWR),
                              ((11.43, 21.59), "Vin", SIG), ((24.13, 26.67), "Vout", SIG),
                              ((26.67, 26.67), "GND", GND), ((29.21, 26.67), "Vcc", PWR)):
        cx, cy = B(x, y)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="5" fill="#ffffff" '
                    f'stroke="{net}" stroke-width="2"/>')
        s.text(cx, cy + 17, name, size=9.5, anchor="middle", color=net,
               halo="#eaeef2")
    x, y = B(8.89, 29.6)
    s.text(x, y, "U202", size=12, anchor="middle", weight="600", halo="#eaeef2")
    s.text(x, y + 14, "PLT133", size=11, anchor="middle", color=MUTED, halo="#eaeef2")
    x, y = B(23.9, 29.9)                      # clear of the Vout and GND wires
    s.text(x, y, "U201", size=12, anchor="middle", weight="600", halo="#eaeef2")
    s.text(x, y + 14, "PLR135", size=11, anchor="middle", color=MUTED, halo="#eaeef2")
    x, y = B(17.78, 0)
    s.text(x, y + 20, "about 36 × 30 mm (14 × 12 holes); wires on the solder side",
           size=12, anchor="middle", color=MUTED)
    s.text(x, y + 36, "dashed circles: drill (M3 3.2 mm, PLR135 pegs 3.2 mm, "
           "PLT133 pins 1.1 mm)", size=12, anchor="middle", color=MUTED)
    s.text(x, y + 52, "C201, C202 on the solder side; J201 body approximate (check "
           "the part)", size=12, anchor="middle", color=WARN)
    s.text(x, y + 68, "U202 pin-1 end unverified", size=12, anchor="middle",
           color=WARN)
    s.note(500, 690, 376, [
        "J201: 1 × 6 Molex KK 254 header (22-23-2061) at the cable edge, pins at "
        "y 6.35 mm; pin 1 (square) at the right; friction-lock wall (grey) towards "
        "the board edge.",
        "J201-1 → R202 47 Ω → U201 Vout. J201-3 → R201 220 Ω → U202 Vin. J201-5 "
        "GND; J201-6 3.3 V (L201 → U201, U202 Vcc). Pins 2 and 4 stay unconnected, "
        "and no wire runs over them.",
        "C203 10 µF (suggested, dashed) next to J201: + to J201-6, − to the GND "
        "rail. It damps the cable's supply loop, as C306 on the coax board."],
        size=12, step=17)

    # ---- 4. mapping table ---------------------------------------------------------
    y = oy + 114
    head(s, y, "4. Pin mapping: J201 pin n = row position n")
    bot = map_table(s, 36, y + 40, "J201",
                    {1: "spdif_in1/2 ← R202 ← U201", 2: "n.c.",
                     3: "spdif_out1/2 → R201 → U202", 4: "n.c.", 5: "GND",
                     6: "3.3 V"},
                    ["J201 pin n = row position n. Default row 1 (input 1); after a "
                     "swap row 2 (input 2)."])

    y = s.note(24, bot + 24, 852, [
        "Misplugging (our estimate): no key at J6. No FPGA pin above 25 mA in any "
        "of the 88 placements we modelled (44 per board: either row, turned round "
        "or not, shifted along the row); worst about 10.6 mA through U202's input "
        "clamp. One placement reverses the board's supply (turned round, four "
        "positions hanging past J6-6): check that all six positions are inside J6 "
        "before power.",
        "Signal integrity (our estimate): with two twisted pairs the crosstalk "
        "spikes on the input are about 0.3–0.45 V, set mostly by the untwisted "
        "length at the J6 end (a flat ribbon would give 0.8 V); U202 Vin peaks at "
        "about 3.3 V at 100 mm. Keep the J6-end housing short, take the wires out "
        "of it straight and pair 1 with 5 and 3 with 6 right there.",
        "Connect and swap boards only with USB unplugged, at the KK end; leave both "
        "J6-end housings in J6. W201 and W301 are identical: on W201 the board is "
        "input 1, on W301 input 2.",
        "Drawn from the component side. Never mount J201 on the solder side: the KK "
        "housing would then fit only with position n on pin 7 − n, and nothing "
        "works."])
    s.h = round(y + 16)
    s.save()


def coax_board():
    s = Sheet("coax-board", 900, 2400, "Coax daughter board on Pmod J6 (row 2)",
              "Isolated coax output (T301) and input (T302, U301) on one perfboard, "
              "joined to J6 row 2 by the 6-way cable W301, identical to W201.")
    cable_side(s, "J301", 2, coax=True)
    end_views(s, "J301", "(terminals away from you)", 2)

    # ---- 3. layout, to scale ------------------------------------------------------
    head(s, 640, "3. Coax board, top view (to scale)")
    K = 12.0                                  # px per mm
    ox, oy = 84, 1400                         # board corner (0, 0): bottom left
    BW, BH = 60.96, 48.26                     # 24 x 19 holes

    def B(x, y):
        return (round(ox + x * K, 1), round(oy - y * K, 1))

    def H(i, j):                              # hole (i, j) in mm
        return (round(1.27 + 2.54 * i, 2), round(1.27 + 2.54 * j, 2))

    def BH_(i, j):                            # hole (i, j) in px
        return B(*H(i, j))

    def brect(x0, y0, x1, y1, **kw):
        (a, b), (c_, d) = B(x0, y1), B(x1, y0)
        s.rect(a, b, round(c_ - a, 1), round(d - b, 1), **kw)

    def hole(x, y, d):
        cx, cy = B(x, y)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{round(d / 2 * K, 1)}" '
                    f'fill="#ffffff" stroke="{MUTED}" stroke-width="1.3" '
                    f'stroke-dasharray="3 2"/>')

    def pad(i, j, net, r=5):
        cx, cy = BH_(i, j)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="#ffffff" '
                    f'stroke="{net}" stroke-width="2"/>')

    W = 1.8

    def w(*ij, net, dash=None):
        s.wire(*[BH_(*p) for p in ij], net=net, w=W, dash=dash)

    # board and grid
    brect(0, 0, BW, BH, rx=4, fill=BOARD, stroke=BOARD_EDGE, sw=1.5)
    for i in range(24):
        for j in range(19):
            cx, cy = BH_(i, j)
            s.el.append(f'<circle cx="{cx}" cy="{cy}" r="1.4" fill="{HOLE}"/>')
    for x, y in ((2.54, 2.54), (58.42, 2.54), (30.48, 44.45)):
        hole(x, y, 3.2)

    # ---- bodies (under the wires) ----------------------------------------------
    for x0, ref in ((4.45, "T301"), (47.63, "T302")):
        brect(x0, 22.86, x0 + 8.89, 35.56, rx=3, fill="#eaeef2", stroke=INK, sw=1.4)
        tx, ty = B(x0 + 4.445, 27.9)
        s.text(tx, ty, ref, size=12, anchor="middle", weight="600")
        s.text(tx, ty + 14, "PE-65612NL", size=10.5, anchor="middle", color=MUTED)
    for x0 in (3.79, 46.97):                   # J302, J303 (5.08 mm pitch)
        brect(x0, 40.4, x0 + 10.2, 48.26, rx=2, fill="#d0e8d0", stroke=INK, sw=1.4)
    brect(45.3, 10.1, 56.5, 18.9, rx=2, fill="#ffffff", stroke=INK, sw=1.4)  # U301
    # C306: 5 mm radial electrolytic, + at (5, 2), - at (5, 3)
    cx, cy = B(13.97, 7.62)
    s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{2.5 * K}" fill="#eaeef2" '
                f'stroke="{INK}" stroke-width="1.4"/>')
    s.el.append(f'<path d="M{cx - 2.5 * K},{cy} A{2.5 * K},{2.5 * K} 0 0 1 '
                f'{cx + 2.5 * K},{cy} z" fill="#8c959f"/>')     # - stripe side
    tx, ty = B(16.0, 4.9)
    s.text(tx, ty + 4, "+", size=13, anchor="middle", weight="700", color=PWR)
    # small-parts zone of the input
    brect(33.0, 10.16, 44.9, 22.86, rx=4, fill="#ffffff", stroke=MUTED, sw=1.2,
          dash="5 3")
    s.lines(B(33.4, 0)[0], B(0, 21.2)[1], ["C302, R304–R307,", "C303, C304:",
                                           "standing parts,", "wire per",
                                           "coax-in.svg"],
            size=11, color=MUTED, step=13.5)
    # J301: 1 x 6 KK header (body approximate), friction-lock wall at the edge
    # ---- wires (solder side) ---------------------------------------------------
    # GND rail along j 3 (hops over the J301-3 riser), J301-5, C306 -
    hop_rail(s, BH_(0, 3)[1], BH_(0, 3)[0], BH_(15, 3)[0], [BH_(12, 3)[0]], GND,
             r=4, w=W)
    w((10, 2), (10, 3), net=GND)
    w((0, 3), (0, 7), (2, 7), net=GND)                 # R302 to GND
    w((2, 7), (2, 9), net=GND)                         # T301 board-side GND end
    s.wire(BH_(14, 3), (BH_(14, 3)[0], B(0, 10.16)[1]), net=GND, w=W)  # zone GND
    # 3.3 V: J301-6, C306 +, along j 0 to U301 V+; branch to the zone
    w((5, 2), (9, 2), net=PWR)
    w((9, 2), (9, 0), (21, 0), (21, 4), net=PWR)
    w((21, 3), (16, 3), net=PWR)
    s.wire(BH_(16, 3), (BH_(16, 3)[0], B(0, 10.16)[1]), net=PWR, w=W)
    # output: J301-3 -> R301 -> C301 -> node A -> R302 || T301
    w((12, 2), (12, 5), net=SIG)
    w((8, 5), (8, 6), net=SIG)
    w((6, 6), (6, 8), (4, 8), (4, 9), net=SIG)
    # isolated windings to the screw terminals
    w((4, 13), (4, 17), net=SIG)
    w((2, 13), (2, 17), net=INK)
    w((19, 13), (19, 17), net=SIG)
    w((21, 13), (21, 17), net=INK)
    # input: T302 board side -> R303; signal into the zone; GND end -> SHDN
    w((19, 9), (19, 8), net=SIG)
    s.wire(BH_(19, 8), (B(44.9, 0)[0], BH_(19, 8)[1]), net=SIG, w=W)
    w((21, 9), (21, 8), (22, 8), (22, 6), (21, 6), net=GND)
    # U301 left column into the zone
    for j, net in ((4, SIG), (5, GND), (6, SIG)):
        s.wire(BH_(18, j), (B(44.9, 0)[0], BH_(18, j)[1]), net=net, w=W)
    # on the adapter: SHDN tied to V-, C305 across V+ and V-
    xm = B(50.8, 0)[0]
    s.wire(BH_(21, 6), (xm, BH_(21, 6)[1]), (xm, BH_(18, 5)[1]), BH_(18, 5), net=GND,
           w=W)
    s.wire(BH_(21, 4), (xm + 14, BH_(21, 4)[1]), net=PWR, w=W)
    # spdif_in: U301 OUT -> R308 -> J301-1, hopping over the 3.3 V riser
    w((21, 5), (22, 5), net=SIG)
    w((22, 4), (22, 2), net=SIG)
    hop_rail(s, BH_(0, 2)[1], BH_(14, 2)[0], BH_(22, 2)[0], [BH_(21, 2)[0]], SIG,
             r=4, w=W)
    # J301: 1 x 6 KK header (body approximate), friction-lock wall at the edge;
    # drawn see-through over the wires, because the GND rail at y 8.89 mm runs on
    # the solder side under the edge of the body
    n0 = len(s.el)
    brect(22.9, 3.3, 38.1, 9.3, rx=2, fill=KK_BODY, stroke=KK_BODY, sw=1)
    brect(22.9, 3.3, 38.1, 4.3, rx=1, fill=KK_WALL, stroke=KK_WALL, sw=1)
    s.el[n0:] = [e.replace("<rect ", '<rect opacity="0.6" ', 1) for e in s.el[n0:]]
    for (i, j), net in (((2, 7), GND), ((6, 7), SIG), ((10, 3), GND),
                        ((14, 3), GND), ((21, 3), PWR), ((19, 8), SIG)):
        s.dot(*BH_(i, j), net=net)
    s.dot(xm, BH_(18, 5)[1], net=GND)

    # ---- small parts -----------------------------------------------------------
    def part_h(i0, i1, j, ref, val=None, label="above", wid=1.7):
        xa, y = H(i0, j)
        xb, _ = H(i1, j)
        lo, hi = min(xa, xb), max(xa, xb)
        s.wire(B(lo, y), B(hi, y), net=INK, w=1.4)
        brect(lo + 0.9, y - wid / 2, hi - 0.9, y + wid / 2, rx=2, fill="#ffffff",
              stroke=INK, sw=1.4)
        tx, ty = B((lo + hi) / 2, y)
        t = ref if val is None else f"{ref} {val}"
        s.text(tx, ty - 16 if label == "above" else ty + 22, t, size=11,
               anchor="middle", weight="600", halo=BOARD)

    part_h(8, 12, 5, "R301", "220 Ω")
    part_h(6, 8, 6, "C301", label="below", wid=1.3)
    part_h(2, 6, 7, "R302", "110 Ω", label="below")
    part_h(19, 21, 8, "R303", label="below", wid=1.3)
    # R308 standing at the adapter's OUT side
    xr, _ = H(22, 4)
    brect(xr - 0.8, H(0, 4)[1] + 0.35, xr + 0.8, H(0, 5)[1] - 0.35, rx=2,
          fill="#ffffff", stroke=INK, sw=1.4)
    tx, ty = B(61.6, 13.2)
    s.lines(tx, ty, ["R308", "47 Ω"], size=11.5, weight="600", step=14)
    # C305 on the adapter (vertical, V+ wire to the V- tie)
    cy0, cy1 = BH_(18, 5)[1], BH_(21, 4)[1]
    ym = (cy0 + cy1) / 2
    s.wire((xm + 14, cy1), (xm + 14, ym + 4), net=PWR, w=W)
    s.wire((xm + 14, ym - 4), (xm + 14, cy0), (xm, cy0), net=GND, w=W)
    for dy in (-4, 4):
        s.wire((xm + 6, ym + dy), (xm + 22, ym + dy), net=INK, w=2.4)
    s.text(xm + 3, ym + 4, "C305", size=9.5, anchor="end", weight="600")
    # C306 label
    tx, ty = B(7.9, 11.4)
    s.lines(tx, ty, ["C306", "10 µF"], size=11, weight="600", anchor="middle",
            step=13)

    # ---- pads --------------------------------------------------------------------
    for n in range(1, 7):                      # J301: position n, pin 1 square
        col, bg = NETCOL[POS_KIND.get(n, "free")]
        cx, cy = BH_(15 - n, 2)
        if n == 1:
            s.el.append(f'<rect x="{cx - 8}" y="{cy - 8}" width="16" height="16" '
                        f'rx="1.5" fill="{bg}" stroke="{col}" stroke-width="1.8"/>')
        else:
            s.el.append(f'<circle cx="{cx}" cy="{cy}" r="8" fill="{bg}" '
                        f'stroke="{col}" stroke-width="1.8"/>')
        s.text(cx, cy + 3.5, str(n), size=9.5, anchor="middle", color=INK,
               weight="700")
    x, y = B(30.48, 4.75)
    s.text(x, y + 4, "J301", size=10.5, anchor="middle", color="#ffffff",
           weight="600")
    for (i, j), net in (((2, 9), GND), ((4, 9), SIG), ((2, 13), INK), ((4, 13), SIG),
                        ((19, 9), SIG), ((21, 9), GND), ((19, 13), SIG),
                        ((21, 13), INK), ((5, 2), PWR), ((5, 3), GND)):
        pad(i, j, net)
    for i, j, nm, net, dy in ((18, 6, "−IN", SIG, -10), (18, 5, "V−", GND, -10),
                              (18, 4, "+IN", SIG, -10), (21, 4, "V+", PWR, -10),
                              (21, 5, "OUT", SIG, -10), (21, 6, "SHDN", GND, -10)):
        pad(i, j, net)
        cx, cy = BH_(i, j)
        n = {"−IN": 1, "V−": 2, "+IN": 3, "V+": 4, "OUT": 5, "SHDN": 6}[nm]
        s.text(cx, cy + dy, f"{n} {nm}", size=9.5, anchor="middle", color=net,
               weight="600", halo="#ffffff")
    tx, ty = B(50.9, 10.6)
    s.text(tx, ty, "U301 TLV3501", size=10.5, anchor="middle", weight="600",
           halo="#ffffff")
    # screw terminals: clamps over the pins, drill marks 1.3 mm
    for i in (2, 4, 19, 21):
        cx, cy = BH_(i, 17)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="7.8" fill="none" '
                    f'stroke="{MUTED}" stroke-width="1.2" stroke-dasharray="3 2"/>')
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="4.5" fill="#ffffff" '
                    f'stroke="{INK}" stroke-width="1.4"/>')
    for x0, ref, an, dx in ((14.3, "J302", "start", 0), (46.7, "J303", "end", 0)):
        tx, ty = B(x0, 45.6)
        s.text(tx, ty, ref, size=12, weight="600", anchor=an)
        s.text(tx, ty + 14, "out" if ref == "J302" else "in", size=11, anchor=an,
               color=MUTED)

    # ---- isolated zones (drawn over the bodies: only the transformer crosses) --
    for x0, x1, tx_mm, t, an in ((0.35, 17.8, 12.4, "(output)", "start"),
                                 (43.2, 60.6, 48.6, "(input)", "end")):
        brect(x0, 29.2, x1, 47.9, rx=6, fill="none", stroke=ISO, sw=1.6, dash="6 4")
        tx, ty = B(tx_mm, 38.6)
        s.lines(tx, ty, ["isolated", t], size=11, color=ISO, weight="600",
                anchor=an, step=13)

    # ---- panel RCAs and the pairs (off the board) ------------------------------
    def to_panel(i_hot, i_ret, cx_rca, ref, lines_, side):
        """Pair from the terminal's wire entries (far edge) up to a panel RCA."""
        xh, xr_ = BH_(i_hot, 17)[0], BH_(i_ret, 17)[0]
        ytop_ = B(0, BH)[1]
        xc = (xh + xr_) / 2
        sh = 1 if xh > xr_ else -1             # side the hot wire arrives on
        want = -1 if side == "r" else 1        # side it must leave the pair on
        s.wire((xh, ytop_), (xh, ytop_ - 10), (xc + 5 * sh, ytop_ - 26), net=SIG)
        s.wire((xr_, ytop_), (xr_, ytop_ - 10), (xc - 5 * sh, ytop_ - 26), net=INK)
        twisted_line(s, (xc, ytop_ - 26), (xc, ytop_ - 96), 4 if want == sh else 3,
                     SIG if sh == 1 else INK, INK if sh == 1 else SIG, sep=5, w=2,
                     lead=0.05)
        yr = 690
        s.wire((xc + 5 * want, ytop_ - 96), (xc + 5 * want, yr + 4), (cx_rca, yr),
               net=SIG)
        s.wire((xc - 5 * want, ytop_ - 96), (xc - 5 * want, yr + 26),
               (cx_rca, yr + 26), (cx_rca, yr + 13), net=INK)
        s.el.append(f'<circle cx="{cx_rca}" cy="{yr}" r="13" fill="#ffffff" '
                    f'stroke="{INK}" stroke-width="2"/>')
        s.el.append(f'<circle cx="{cx_rca}" cy="{yr}" r="3.5" fill="{INK}"/>')
        tx = cx_rca + 22 if side == "r" else cx_rca - 22
        an = "start" if side == "r" else "end"
        s.text(tx, yr - 2, ref, size=12.5, anchor=an, weight="600")
        s.lines(tx, yr + 15, lines_, size=12, anchor=an, color=MUTED, step=15)

    to_panel(4, 2, BH_(3, 0)[0] + 70, "J304 panel RCA: coax out",
             ["insulated from the panel;", "pair ≤ 15 cm"], "r")
    to_panel(19, 21, BH_(20, 0)[0] - 70, "J305 panel RCA: coax in",
             ["insulated from the panel;", "pair ≤ 15 cm"], "l")

    # ---- captions under the board -------------------------------------------------
    x, y = B(30.48, 0)
    s.text(x, y + 22, "J301: 1 × 6 Molex KK 254 header on the cable edge, pin 1 "
           "(square) at the right, wall (grey) towards the edge", size=12,
           anchor="middle", weight="600")
    s.text(x, y + 40, "about 61 × 48 mm (24 × 19 holes); wires on the solder side; "
           "dashed circles: drill (M3 3.2 mm,", size=12, anchor="middle",
           color=MUTED)
    s.text(x, y + 56, "J302 / J303 pins 1.3 mm). Hops are not connections. Exact "
           "holes for the small parts may move.", size=12, anchor="middle",
           color=MUTED)
    s.text(x, y + 72, "U301 adapter pin n = chip pin n unverified; C305 sits on "
           "the adapter; J301 body approximate (check the part)", size=12,
           anchor="middle", color=WARN)

    # ---- 4. mapping table and parts list -----------------------------------------
    y += 114
    head(s, y, "4. Pin mapping: J301 pin n = row position n")
    bot = map_table(s, 36, y + 40, "J301",
                    {1: "spdif_in1/2 ← R308 ← U301", 2: "n.c.",
                     3: "spdif_out1/2 → R301",
                     4: "n.c.", 5: "GND", 6: "3.3 V"},
                    ["J301 pin n = row position n. Default row 2 (input 2); after a "
                     "swap row 1 (input 1)."])
    parts = [("J301", "1 × 6 Molex KK 254 header (22-23-2061)"),
             ("R301", "220 Ω 1 %"), ("C301", "100 nF X7R"), ("R302", "110 Ω 1 %"),
             ("T301", "PE-65612NL 1:1 (mandatory)"),
             ("J302 / J303", "2-way screw terminal, 5.08 mm"),
             ("J304 / J305", "panel RCA, insulated (off board)"),
             ("T302", "PE-65612NL 1:1 (mandatory)"), ("R303", "75 Ω 1 %"),
             ("C302", "100 nF"), ("R304", "10 kΩ"), ("R305, R307", "10 kΩ 1 %"),
             ("R306", "120 Ω 1 %"), ("C303, C304, C305", "100 nF X7R"),
             ("U301", "TLV3501 on SOT-23-6 adapter"), ("R308", "47 Ω"),
             ("C306", "10 µF ≥ 16 V, electrolytic")]
    ty0 = bot + 50
    idx = len(s.el)
    s.text(36, ty0, "Parts", size=12.5, weight="600")
    half = (len(parts) + 1) // 2
    for k, (ref, val) in enumerate(parts):
        px = 36 if k < half else 470
        yy = ty0 + 22 + (k % half) * 19
        s.text(px, yy, ref, size=12, weight="600")
        s.text(px + 122, yy, val, size=12, color=MUTED)
    pbot = ty0 + 22 + half * 19 - 4
    s.el.insert(idx, f'<rect x="24" y="{ty0 - 26}" width="852" '
                     f'height="{pbot - ty0 + 26}" rx="8" fill="{FILL}" '
                     f'stroke="{BORDER}" stroke-width="1"/>')

    y = s.note(24, pbot + 24, 852, [
        "Isolation (our rules): plain perfboard with separate pads, never "
        "stripboard. Nothing crosses an isolated zone's edge (orange dashed) except "
        "the transformer itself; no board GND or 3.3 V copper inside, and at least "
        "two empty hole pitches (≈ 5 mm) between isolated copper and any other. The "
        "two isolated sides are separate islands: no link between them, or to board "
        "GND, the 3.3 V or the chassis. Winding polarity does not matter (1:1, "
        "biphase code); each winding stays on its own side.",
        "Panel RCAs J304 (out) and J305 (in) are insulated from the panel; check with "
        "a meter. Twisted pairs ≤ 15 cm (RG-179 coax if longer than about 20–30 cm); "
        "never bond an RCA sleeve to the chassis or board GND.",
        "R308 47 Ω (same role as R202): source termination for the cable and "
        "misplug current limit. With the twisted-pair cable U301's 1.5 ns edges "
        "reach about 3.6–3.8 V at the FPGA pin (our model); scope it at bring-up "
        "and fit 150 Ω (about 3.3 V) if it goes above about 4.1 V. C306 at J301 "
        "damps the cable's supply loop against C305 (our estimate).",
        "Drawn from the component side. Never mount J301 on the solder side: the KK "
        "housing would then fit only with position n on pin 7 − n. Connect and swap "
        "boards only with USB unplugged, at the KK end; both J6-end housings stay "
        "in J6 (position 1 marked)."])
    s.h = round(y + 16)
    s.save()


# ---------------------------------------------------------------------------
# Optical input / output schematics
# ---------------------------------------------------------------------------
def optical_in():
    s = Sheet("optical-in", 900, 440, "Optical input: PLR135 receiver (optical board)",
              "TOSLINK in → U201 Vout → R202 → J201-1 → W201 → J6-1 (input 1; "
              "J6-7 = input 2 on row 2)")
    j = hdr(s, 40, 84, 170, 276,
            [(150, "J201-6", "3.3 V", "J6-6 (J6-12)"),
             (230, "J201-5", "GND", "J6-5 (J6-11)"),
             (310, "J201-1", "spdif_in1", ("J6-1 · PIN_M3", "(row 2: J6-7 · PIN_N3)"))],
            title=("J201", "to J6 row 1", "via W201"))
    u = s.block(560, 84, 180, 266,
                [("l", 150, "3", "Vcc", PWR), ("l", 230, "2", "GND", GND),
                 ("l", 310, "1", "Vout", SIG)],
                title=("U201", "PLR135/T9", "optical receiver"))
    s.wire(j["J201-6"], (330, 150), net=PWR)
    s.inductor(330, 150, "L201", "47 µH")
    s.wire((390, 150), u["3"], net=PWR)
    s.dot(450, 150, PWR)
    s.wire((450, 150), (450, 170), net=PWR)
    s.capacitor(450, 170, "C201", "100 nF", v=True, net=GND)
    s.wire((450, 210), (450, 230), net=GND)
    s.dot(450, 230, GND)
    s.wire(j["J201-5"], u["2"], net=GND)
    # C203 (suggested): bulk bypass at J201, + to 3.3 V
    s.dot(262, 150, PWR)
    s.wire((262, 150), (262, 170), net=PWR)
    s.capacitor(262, 170, "C203", "10 µF", v=True, net=GND)
    s.text(281, 220, "(suggested)", size=12, color=WARN)
    s.text(249, 184, "+", size=13, anchor="middle", weight="700", color=PWR)
    s.wire((262, 210), (262, 230), net=GND)
    s.dot(262, 230, GND)
    s.label(300, 142, "3.3 V", net=PWR)
    s.label(390, 222, "GND", net=GND)
    s.wire(u["1"], (480, 310))
    s.resistor(420, 310, "R202", "47 Ω")
    s.wire((420, 310), j["J201-1"])
    arrow_on(s, 330, 310, "left")
    s.label(330, 300, "spdif_in1")
    pe = s.port(740, 217)
    s.fibre((872, 217), (pe[0] + 4, 217))
    s.lines(872, 186, ["TOSLINK fibre in"], size=12.5, anchor="end", color=MUTED)
    s.lines(872, 266, ["Juli@ optical out", "or VT1708S optical out"], size=12.5,
            anchor="end", color=MUTED)
    y = s.para(24, 384, [
        "L201 and C201 within 7 mm of U201 (datasheet application circuit): U201 "
        "runs from 3.3 V through this LC filter. It must run from 3.3 V, not 5 V: "
        "its output then stays below the FPGA's 4.12 V limit. R202 (our "
        "suggestion) source-terminates the cable and limits fault current. C203 "
        "(10 µF, our suggestion) at J201 damps the cable's supply loop.",
        "Pin numbers are for PLR135/T9. PLR135/T numbers them the other way "
        "(1 Vcc, 3 Vout); the physical order is the same, so wire by name."],
        852, step=20)
    s.h = y + 2
    s.save()


def optical_out():
    s = Sheet("optical-out", 900, 460, "Optical output: PLT133 transmitter (optical board)",
              "spdif_out1 (J6-3, PIN_M2; spdif_out2 / J6-9 on row 2) → W201 → "
              "J201-3 → R201 → U202 Vin. Both outputs: the same stream.")
    j = hdr(s, 40, 84, 170, 276,
            [(150, "J201-6", "3.3 V", "J6-6 (J6-12)"),
             (230, "J201-5", "GND", "J6-5 (J6-11)"),
             (310, "J201-3", "spdif_out1", ("J6-3 · PIN_M2", "(row 2: J6-9 · PIN_K2)"))],
            title=("J201", "to J6 row 1", "via W201"))
    u = s.block(560, 84, 180, 266,
                [("l", 150, "2", "Vcc", PWR), ("l", 230, "3", "GND", GND),
                 ("l", 310, "1", "Vin", SIG), ("b", 640, "4", "NC", INK),
                 ("b", 700, "5", "NC", INK)],
                title=("U202", "PLT133/T10W", "optical transmitter"))
    s.noconn(*u["4"])
    s.noconn(*u["5"])
    s.wire(j["J201-6"], u["2"], net=PWR)
    s.dot(450, 150, PWR)
    s.wire((450, 150), (450, 170), net=PWR)
    s.capacitor(450, 170, "C202", "100 nF", v=True, net=GND)
    s.wire((450, 210), (450, 230), net=GND)
    s.dot(450, 230, GND)
    s.wire(j["J201-5"], u["3"], net=GND)
    s.label(330, 142, "3.3 V", net=PWR)
    s.label(330, 222, "GND", net=GND)
    s.wire(j["J201-3"], (420, 310))
    s.resistor(420, 310, "R201", "220 Ω")
    s.wire((480, 310), u["1"])
    arrow_on(s, 330, 310, "right")
    s.label(330, 300, "spdif_out1")
    s.lines(450, 362, ["about 3.3 V peak at Vin in our model", "(twisted pair, 100 mm)"],
            size=12, anchor="middle", color=MUTED, step=15)
    pe = s.port(740, 217)
    s.fibre((pe[0], 217), (872, 217))
    s.lines(872, 186, ["TOSLINK fibre out"], size=12.5, anchor="end", color=MUTED)
    s.lines(872, 266, ["loop back into U201,", "or a soundbar / AVR"], size=12.5,
            anchor="end", color=MUTED)
    y = s.para(24, 406, [
        "C202 within 7 mm of U202. R201 (our suggestion) right at Vin damps the "
        "cable's overshoot, to about 3.3 V peak in our model (twisted pair, 100 mm; "
        "3.4–3.7 V at 150 mm), inside the rating of −0.5 V to Vcc + 0.5 V (3.8 V). "
        "Pins 4 and 5 are mechanical support pins (no connection). Vin floating "
        "turns the LED on: the image drives both outputs, so U202 glows only before "
        "configuration or under an image that leaves its pin undriven.",
        "Check the '1' mark on the part: which end is pin 1 is unclear in the "
        "drawing, and older PLT133 sheets reportedly number 1 GND, 3 Vin."],
        852, step=20)
    s.h = y + 2
    s.save()


# ---------------------------------------------------------------------------
# Coax output: resistor network and isolating transformer
# ---------------------------------------------------------------------------
def coax_out():
    s = Sheet("coax-out", 900, 520, "Coax output: isolated, screw terminal, panel RCA",
              "spdif_out2 (J6-9, PIN_K2; spdif_out1 / J6-3 on row 1) → W301 → "
              "J301-3 → 75 Ω, 0.5 Vpp S/PDIF, isolated by T301.")
    j = hdr(s, 30, 80, 140, 270,
            [(170, "J301-3", "spdif_out2", ("J6-9 · PIN_K2", "(row 1: J6-3 · PIN_M2)")),
             (300, "J301-5", "GND", "J6-11 (J6-5)")],
            title=("J301", "to J6 row 2", "via W301"), title_y=104)
    s.lines(100, 240, ["pin ≈ 35 Ω (IBIS),", "100 mm twisted pair"], size=12,
            anchor="middle", color=MUTED, step=15)
    s.wire(j["J301-3"], (200, 170))
    s.resistor(200, 170, "R301", "220 Ω")
    s.wire((260, 170), (280, 170))
    s.capacitor(280, 170, "C301", "100 nF")
    s.wire((320, 170), (430, 170), (430, 195))
    s.dot(370, 170)
    s.label(400, 160, "A")
    s.wire((370, 170), (370, 200))
    s.resistor(370, 200, "R302", "110 Ω", v=True, net=GND, side="left")
    s.wire((370, 260), (370, 300), net=GND)
    s.dot(370, 300, GND)
    s.wire(j["J301-5"], (430, 300), (430, 275), net=GND)
    s.label(270, 292, "GND", net=GND)
    pt, pb, st, sb = transformer(s, 430, 235, "T301", "PE-65612NL 1:1",
                                 label_x=398, label_y=340)
    # isolated side
    s.rect(460, 96, 282, 282, rx=10, fill="none", stroke=ISO, sw=1.4, dash="6 5")
    s.text(734, 116, "isolated: no link to board GND", size=12, anchor="end",
           color=ISO)
    t = terminal(s, 520, 170, 300, "J302", "screw terminal", label="below")
    s.wire(st, (490, 170), t["l"][0])
    s.wire(sb, (490, 300), t["l"][1], net=INK)
    s.wire(t["r"][0], (576, 170), (592, 218))
    s.wire(t["r"][1], (576, 300), (592, 252), net=INK)
    twisted(s, 592, 672, 218, 252, n=3)
    s.text(632, 276, "twisted pair", size=12, anchor="middle", color=MUTED)
    s.text(632, 292, "≤ 15 cm", size=12, anchor="middle", color=MUTED)
    s.wire((672, 218), (684, 170))
    s.wire((672, 252), (684, 300), net=INK)
    panel_rca(s, 714, 170, "J304", "panel RCA", (684, 170), (684, 300))
    s.text(696, 330, "insulated from", size=12, anchor="middle", color=MUTED)
    s.text(696, 346, "the panel", size=12, anchor="middle", color=MUTED)
    # cable and receiver
    s.wire((727, 170), (790, 170), net=INK, w=5)
    s.wire((727, 170), (790, 170), net="#ffffff", w=2)
    s.text(761, 196, "75 Ω", size=12, anchor="middle", color=MUTED)
    s.text(761, 212, "coax", size=12, anchor="middle", color=MUTED)
    s.rect(780, 100, 96, 278, rx=8, fill="#ffffff", stroke=MUTED, dash="6 5")
    s.lines(828, 124, ["Juli@", "coax in"], size=13, anchor="middle", weight="600",
            step=17)
    s.wire((790, 170), (828, 170))
    s.wire((828, 170), (828, 200))
    s.resistor(828, 200, "RL", "75 Ω", v=True, net=GND, side="left")
    s.ground(828, 260)
    s.lines(828, 310, ["other PC's", "ground"], size=12, anchor="middle",
            color=MUTED, step=15)
    y = s.note(24, 400, 852, [
        "Source ≈ 77 Ω · 0.49 Vpp into 75 Ω at 3.3 V, 0.45–0.53 Vpp over supply "
        "and temperature (spec 0.4–0.6). Same with T301: its 1:1 ratio passes level "
        "and impedance through. The cable changes nothing here (our estimate): "
        "100 mm of pair B adds about 0.05 µH and 5 pF, a few ohms at 6 MHz against "
        "the ≈ 255 Ω arm. The line rings at R301's input (about 3.5–3.8 V peak at "
        "100 mm in our model; a resistor, no rating issue); C301, R302 and T301's "
        "leakage filter it.",
        "R301 right at J301-3 (within about 10 mm), so the cable ends in R301. C301 "
        "blocks DC (pin current ≈ ±5.6 mA). T301 (mandatory): 2000 Vrms; its 2.5 mH "
        "on the ≈ 38 Ω node gives a 2.4 kHz corner (0.74 % droop at 48 kHz). Dots: "
        "pins 1 and 3. No resistor on the secondary; never bond J304's sleeve to the "
        "chassis or the board ground."])
    s.h = y + 16
    s.save()


# ---------------------------------------------------------------------------
# Coax input: isolated, screw terminal, on position 1 like the optical board
# ---------------------------------------------------------------------------
def coax_in():
    s = Sheet("coax-in", 940, 680, "Coax input: isolated, screw terminal",
              "Panel RCA J305 → J303 → T302 (isolation) → comparator U301 → R308 → "
              "J301-1 → W301 → J6-7 (spdif_in2, PIN_N3).")
    # isolated side: J305, the pair, J303, T302 primary
    s.rect(14, 118, 202, 244, rx=10, fill="none", stroke=ISO, sw=1.4, dash="6 5")
    s.lines(20, 382, ["isolated: no link", "to board GND"], size=12, color=ISO,
            step=15)
    s.el.append(f'<circle cx="40" cy="200" r="13" fill="#ffffff" stroke="{INK}" '
                f'stroke-width="2"/>')
    s.el.append(f'<circle cx="40" cy="200" r="3.5" fill="{INK}"/>')
    s.text(22, 164, "J305", weight="600")
    s.text(22, 180, "panel RCA", size=12, color=MUTED)
    s.wire((40, 213), (40, 280), (62, 280), (72, 252), net=INK)
    s.wire((40, 200), (62, 200), (72, 228))
    twisted(s, 72, 104, 228, 252, n=3)
    s.wire((104, 228), (112, 200), (118, 200))
    s.wire((104, 252), (112, 280), (118, 280), net=INK)
    t = terminal(s, 118, 200, 280, "J303", "", label="below")
    s.text(136, 338, "screw terminal", size=12, anchor="middle", color=MUTED)
    s.wire(t["r"][0], (186, 200))
    s.wire(t["r"][1], (186, 280), net=INK)
    pt, pb, st, sb = transformer(s, 186, 240, "T302", "1:1, as T301",
                                 label_x=216, label_y=400, nums_out=True)
    # secondary: R303 across it, lower end to board GND
    s.wire(st, (306, 200))
    s.dot(306, 200)
    s.wire((306, 200), (306, 210))
    s.resistor(306, 210, "R303", "75 Ω", v=True, side="left")
    s.wire((306, 270), (306, 280), net=GND)
    s.wire(sb, (306, 280), net=GND)
    s.dot(306, 280, GND)
    s.ground(306, 280)
    s.wire((306, 200), (320, 200))
    s.capacitor(320, 200, "C302", "100 nF")
    s.wire((360, 200), (560, 200))
    s.dot(380, 200)
    s.label(470, 190, "IN+")
    # bias R304 from IN+ down to VREF
    s.wire((380, 200), (380, 290))
    s.resistor(380, 290, "R304", "10 kΩ", v=True, side="left")
    s.wire((380, 350), (380, 470), (440, 470))
    # divider column x = 440
    s.power(440, 300)
    s.resistor(440, 300, "R305", "10 kΩ", v=True, net=PWR, side="left")
    s.wire((440, 360), (440, 380))
    s.dot(440, 380)
    s.wire((440, 380), (520, 380), (520, 260), (560, 260))
    s.label(527, 350, "IN−", anchor="start")
    s.resistor(440, 380, "R306", "120 Ω", v=True, side="left")
    s.wire((440, 440), (440, 470))
    s.dot(440, 470)
    s.label(410, 462, "VREF")
    s.resistor(440, 470, "R307", "10 kΩ", v=True, net=GND, side="left")
    s.ground(440, 530)
    s.dot(480, 380)
    s.wire((480, 380), (480, 395))
    s.capacitor(480, 395, "C304", "100 nF", v=True, net=GND)
    s.ground(480, 435)
    s.wire((440, 470), (480, 470), (480, 485))
    s.dot(480, 470)
    s.capacitor(480, 485, "C303", "100 nF", v=True, net=GND)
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
    s.text(606, 236, "U301", size=14, weight="600")
    s.text(566, 150, "TLV3501", size=12.5, anchor="end", color=MUTED)
    s.text(566, 166, "SOT-23-6", size=12, anchor="end", color=MUTED)

    def edge(x, top):  # triangle edge y at x
        f = (x - xl) / (xa - xl) * 60
        return ya + f if top else yb - f

    vx = 625
    s.wire((vx, edge(vx, True)), (vx, 140), net=PWR)
    s.power(vx, 140)
    s.text(vx + 6, 172, "4 V+", size=12, color=MUTED)
    s.dot(vx, 150, PWR)
    s.wire((vx, 150), (720, 150), net=PWR)
    s.capacitor(720, 150, "C305", "100 nF", v=True, net=GND)
    s.ground(720, 190)
    gx, hx, yb2 = 640, 598, 324
    s.wire((gx, edge(gx, False)), (gx, yb2), net=GND)
    s.wire((hx, edge(hx, False)), (hx, yb2), net=GND)
    s.wire((hx, yb2), (gx, yb2), net=GND)
    s.dot(hx, yb2, GND)
    s.dot(gx, yb2, GND)
    s.ground(619, yb2)
    s.text(gx + 6, 300, "2 V−", size=12, color=MUTED)
    s.text(hx - 6, 312, "6 SHDN", size=12, anchor="end", color=MUTED)
    j = hdr(s, 790, 196, 140, 260,
            [(230, "J301-1", "spdif_in2", ("J6-7 · PIN_N3", "(row 1: J6-1 · PIN_M3)")),
             (340, "J301-6", "3.3 V", "J6-12 (J6-6)"),
             (410, "J301-5", "GND", "J6-11 (J6-5)")],
            title=("J301", "to J6 row 2", "via W301"), title_y=292, side="l")
    s.text(670, 218, "5 OUT", size=12, color=MUTED)
    s.wire((xa, 230), (696, 230))
    s.resistor(696, 230, "R308", "47 Ω", side="below")
    s.wire((756, 230), j["J301-1"])
    arrow_on(s, 758, 230, "right")
    s.power(696, 340)
    s.wire(j["J301-6"], (696, 340), net=PWR)
    s.wire(j["J301-5"], (696, 410), net=GND)
    s.ground(696, 410)
    # C306: bulk bypass at J301 (+ to 3.3 V)
    s.dot(730, 340, PWR)
    s.capacitor(730, 340, "C306", "10 µF", v=True, net=PWR, side="left")
    s.text(740, 352, "+", size=13, weight="700", color=PWR)
    s.wire((730, 380), (730, 410), net=GND)
    s.dot(730, 410, GND)
    y = s.note(24, 566, 892, [
        "T302 (mandatory; same part as T301) keeps the source's ground off the "
        "board, as T301 does for the output (TI Figure 73(a)). R303 terminates the "
        "line on the board-side winding.",
        "R305/R306/R307 set IN− ≈ 20 mV above VREF (1.64 V), so with no signal the "
        "output sits low instead of chattering. TLV3501: 4.5 ns, 6 mV hysteresis, "
        "push-pull output; SHDN tied to V− = on. C305 at U301; C306 (10 µF) at J301 "
        "damps the cable's supply loop (about 0.1 µH; our estimate).",
        "R308 47 Ω (same role as R202): source termination for the cable and "
        "misplug current limit. With the twisted-pair cable U301's 1.5 ns edges "
        "reach about 3.6–3.8 V at the FPGA pin in our model (50–150 mm), below the "
        "4.12 V absolute maximum; scope it at bring-up and fit 150 Ω (about 3.3 V) "
        "if it goes above about 4.1 V. Our own design, planned, not tested."])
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
        elif kind == "cable":
            cable_link(s, (x, y), (x + 36, y))
        else:
            s.wire((x, y), (x + 36, y), net=GND, w=2.5, dash="2 5" if kind == "lan"
                   else None)
        s.text(x + 44, y + 4.5, t, size=12.5, color=MUTED)
        x += 60 + len(t) * 6.9


def hdr_strip(s, x, y, h, name, rows):
    """Dark header strip on a board's edge; rows: (y, pin, label, colour)."""
    s.rect(x, y, 52, h, rx=0, fill="#2d333b", stroke="#2d333b", sw=1)
    s.text(x + 26, y - 6, name, size=12.5, anchor="middle", weight="600")
    for py, num, lab, col in rows:
        s.text(x + 26, py + 4.5, num, size=12.5, anchor="middle", color="#ffffff",
               weight="700")
        s.text(x + 62, py + 4.5, lab, size=12.5, color=col, weight="600")


def coax_link(s, *pts):
    s.wire(*pts, net=SIG, w=3, arrow=True)


def cable_link(s, *pts):
    """A daughter-board cable (two twisted pairs) in an overview, drawn grey."""
    twisted_cable(s, list(pts), GREY_PAIRS, sep=1.6, lead=6, r=8, w=1.4)


def hop_line(s, pts, hop_x, net=SIG, w=1.8, r=6, arrow=True):
    """Polyline whose first segment (horizontal, left to right) hops over a
    vertical wire at hop_x."""
    (x0, y0), rest = pts[0], pts[1:]
    d = f"M{x0},{y0} L{hop_x - r},{y0} a{r},{r} 0 0 1 {2 * r},0"
    d += "".join(f" L{x},{y}" for x, y in rest)
    mk = f' marker-end="url(#a{s._mk(net)})"' if arrow else ""
    s.el.append(f'<path d="{d}" fill="none" stroke="{net}" stroke-width="{w}" '
                f'stroke-linejoin="round" stroke-linecap="round"{mk}/>')


def overview_test():
    s = Sheet("overview-test", 900, 700, "Test setup now (hardware-in-the-loop)",
              "The test bed PC plays and records S/PDIF; both daughter boards are on "
              "J6 at once, and a UART command picks the input.")
    box(s, 24, 96, 250, 360, "Test bed PC", "Debian, reached over ssh", fill=FILL)
    s.rect(40, 140, 218, 84, rx=8, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(54, 162, "VIA VT1708S (onboard)", size=13.5, weight="600")
    s.text(54, 179, "own crystal, no input", size=12, color=MUTED)
    s.rect(40, 240, 218, 204, rx=8, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(54, 262, "ESI Juli@ (PCI)", size=13.5, weight="600")
    s.text(54, 279, "48 kHz; clock mode: see text", size=12, color=MUTED)
    for py, t in ((206, "optical out (44.1–192k)"), (312, "optical out (≤ 96 kHz)"),
                  (372, "coax out"), (426, "coax in")):
        s.text(244, py + 4.5, t, size=12.5, anchor="end")
        s.rect(252, py - 6, 12, 12, rx=2, fill=INK, stroke=INK, sw=1)

    # both daughter boards, connected at the same time
    box(s, 316, 96, 208, 170, "Optical daughter board", "J6 row 1 · W201 · input 1",
        fill=FILL)
    chip(s, 330, 150, 170, 44, "U201 PLR135", "optical receiver")
    chip(s, 330, 206, 170, 44, "U202 PLT133", "optical transmitter")
    box(s, 316, 300, 208, 162, "Coax daughter board", "J6 row 2 · W301 · input 2",
        fill=FILL)
    chip(s, 330, 350, 180, 44, "J305 → T302 → U301", "coax in")
    chip(s, 330, 404, 180, 44, "R301 … T301 → J304", "coax out")

    # optical: Juli@ or VT1708S into U201 (one TOSLINK plug)
    s.fibre((264, 312), (296, 312), (296, 206), arrow=False)
    s.fibre((264, 206), (296, 206), (296, 172), (326, 172))
    s.text(302, 262, "or", size=12, color=MUTED, halo="#ffffff")
    s.fibre((500, 228), (512, 228), (512, 283), (480, 283))
    s.text(474, 287, "loopback or soundbar", size=12, anchor="end", color=MUTED)
    # coax: the recording loop
    coax_link(s, (264, 372), (326, 372))
    coax_link(s, (330, 426), (268, 426))
    s.lines(316, 482, ["J304 → Juli@ coax in records the output;",
                       "isolated by T301, T302"], size=12, color=MUTED, step=15)

    # MAX1000 with J6 and the FPGA's input selector
    box(s, 590, 96, 286, 384, "Arrow MAX1000", None, fill=FILL)
    s.text(866, 119, "10M08, 12 MHz", size=12, anchor="end", color=MUTED)
    hdr_strip(s, 590, 150, 198, "J6",
              [(166, "1", "in1", SIG), (188, "3", "out1", SIG), (210, "5", "GND", GND),
               (232, "6", "3.3 V", PWR), (270, "7", "in2", SIG), (292, "9", "out2", SIG),
               (314, "11", "GND", GND), (336, "12", "3.3 V", PWR)])
    s.wire((592, 251), (640, 251), net="#8c959f", w=1.2)
    cable_link(s, (524, 199), (590, 199))
    cable_link(s, (524, 381), (556, 381), (556, 303), (590, 303))
    s.text(557, 186, "W201", size=11.5, anchor="middle", color=MUTED)
    s.text(540, 404, "W301", size=11.5, anchor="middle", color=MUTED)
    # input selector
    # each input arrow meets its own line; in2 enters at the GND row, away
    # from the out1 arrow
    s.rect(712, 150, 154, 118, rx=7, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(789, 259, "input selector", size=13, anchor="middle", weight="600")
    s.text(722, 170, "1: J6-1, row 1", size=12, color=MUTED)
    s.lines(722, 214, ["2: J6-7, row 2", "3: test signals"], size=12, color=MUTED,
            step=22)
    s.wire((678, 166), (710, 166), net=SIG, w=1.8, arrow=True)
    hop_line(s, [(678, 270), (707, 270), (707, 210), (710, 210)], 701)
    chip(s, 770, 282, 96, 40, "test", "signals (3)")
    s.wire((818, 282), (818, 270), net=SIG, w=1.8, arrow=True)
    chip(s, 712, 336, 154, 50, "receiver → ASRC", "→ transmitter")
    s.wire((740, 268), (740, 334), net=SIG, w=1.8, arrow=True)
    # both outputs from the transmitter
    s.wire((712, 361), (701, 361), (701, 188), (682, 188), net=SIG, w=1.8,
           arrow=True)
    s.wire((701, 292), (682, 292), net=SIG, w=1.8, arrow=True)
    s.dot(701, 292, SIG)
    chip(s, 712, 404, 154, 46, "UART", "commands, status, audio")

    box(s, 590, 496, 170, 52, "Carrier (J1 / J2)", "sockets; X101 later",
        dash="6 4", stroke=MUTED, tsize=13)
    box(s, 600, 570, 276, 76, "Windows dev PC", "Quartus, programming,")
    s.text(614, 629, "selftest.py (commands, checks)", size=12, color=MUTED)
    s.wire((820, 450), (820, 570), net=GND, w=2.5)
    s.lines(828, 506, ["USB:", "JTAG,", "UART"], size=12, color=MUTED, step=15)
    s.wire((600, 608), (149, 608), (149, 456), net=GND, w=2.5, dash="2 5")
    s.text(400, 601, "LAN (ssh)", size=12, color=MUTED)
    legend(s, 676, [("fibre", "TOSLINK fibre"), ("coax", "coax, isolated (T301, T302)"),
                    ("cable", "cable (two twisted pairs)"), ("usb", "USB"),
                    ("lan", "LAN")])
    s.h = 700
    s.save()


def overview_final():
    s = Sheet("overview-final", 900, 680, "Final target (planned)",
              "S/PDIF receive, resampling (ASRC), EQ and transmit all in the FPGA, "
              "timed by an external 24.576 MHz oscillator.", badge="PLANNED")
    box(s, 24, 112, 150, 56, "Optical source", "TV, streamer, player", tsize=13)
    box(s, 24, 186, 150, 56, "Active speakers", "or AVR, optical in", tsize=13)
    box(s, 24, 328, 150, 56, "Coax source", "player, streamer", tsize=13)
    box(s, 24, 402, 150, 56, "AVR / soundbar", "coax in", tsize=13)
    box(s, 24, 500, 150, 92, "Later", None, dash="6 5", stroke=MUTED)
    s.lines(38, 544, ["HDMI eARC (SiI9437)", "UMIK-1 + REW"], size=12, color=MUTED,
            step=16)

    box(s, 226, 84, 210, 172, "Optical daughter board", "J6 row 1, both ports",
        fill=FILL)
    chip(s, 246, 134, 170, 44, "U201 PLR135", "optical in")
    chip(s, 246, 194, 170, 44, "U202 PLT133", "optical out")
    box(s, 226, 300, 210, 172, "Coax daughter board", "J6 row 2, panel RCAs",
        fill=FILL)
    chip(s, 246, 350, 170, 44, "coax in", "J305, T302, U301")
    chip(s, 246, 410, 170, 44, "coax out", "T301 → J304")
    chip(s, 246, 500, 170, 56, "X101 24.576 MHz", "carrier, J1 side", dash="5 4")
    s.text(331, 574, "planned", size=12, anchor="middle", color=WARN)
    # outside links: both outputs always active
    s.fibre((174, 156), (242, 156))
    s.fibre((242, 216), (178, 216))
    coax_link(s, (174, 372), (242, 372))
    coax_link(s, (242, 432), (178, 432))

    box(s, 496, 84, 380, 486, "Arrow MAX1000", None, fill="#ffffff")
    s.text(620, 107, "10M08 FPGA", size=12, color=MUTED)
    hdr_strip(s, 496, 134, 96, "J6",
              [(150, "1", "in1", SIG), (172, "3", "out1", SIG), (194, "5", "GND", GND),
               (216, "6", "3.3 V", PWR)])
    hdr_strip(s, 496, 314, 96, "",
              [(330, "7", "in2", SIG), (352, "9", "out2", SIG), (374, "11", "GND", GND),
               (396, "12", "3.3 V", PWR)])
    hdr_strip(s, 496, 500, 44, "J1", [(522, "12", "", SIG)])
    cable_link(s, (436, 183), (496, 183))
    cable_link(s, (436, 362), (496, 362))
    s.text(466, 172, "W201", size=11.5, anchor="middle", color=MUTED)
    s.text(466, 351, "W301", size=11.5, anchor="middle", color=MUTED)
    s.wire((436, 522), (496, 522), net=SIG, w=1.8)
    arrow_on(s, 466, 522, "right")
    s.text(466, 514, "D3", size=11.5, anchor="middle", color=MUTED)
    # input selector, chosen by command
    # each input arrow meets its own line; in2 enters at the GND row, away
    # from the out1 arrow
    s.rect(640, 120, 150, 132, rx=7, fill=FILL, stroke=INK, sw=1.4)
    s.text(715, 139, "input selector", size=13, anchor="middle", weight="600")
    s.text(650, 154, "1: J6-1, row 1", size=12, color=MUTED)
    s.lines(650, 198, ["2: J6-7, row 2", "3: test signals"], size=12, color=MUTED,
            step=24)
    s.wire((596, 150), (638, 150), net=SIG, w=1.8, arrow=True)
    hop_line(s, [(596, 330), (632, 330), (632, 194), (638, 194)], 618)
    chip(s, 806, 120, 62, 132, "test", "signals")
    s.wire((806, 218), (792, 218), net=SIG, w=1.8, arrow=True)
    stages = ["S/PDIF receiver", "ASRC (resampler)", "EQ (IIR / FIR)",
              "S/PDIF transmitter"]
    ys = [274 + 60 * i for i in range(4)]
    for t, y in zip(stages, ys):
        chip(s, 640, y, 170, 40, t, fill=FILL)
    s.wire((725, 252), (725, ys[0] - 2), net=SIG, w=1.8, arrow=True)
    for y in ys[:-1]:
        s.wire((725, y + 40), (725, y + 58), net=SIG, w=1.8, arrow=True)
    yt = ys[3] + 20
    s.wire((640, yt), (618, yt), (618, 172), (598, 172), net=SIG, w=1.8, arrow=True)
    s.wire((618, 352), (598, 352), net=SIG, w=1.8, arrow=True)
    s.dot(618, 352, SIG)
    s.lines(818, 420, ["both", "outputs", "always", "active"], size=11.5,
            color=MUTED, step=14)
    # clock from X101 (D3, CLK1p) to the transmitter and the PLL
    s.wire((548, 522), (725, 522), (725, ys[3] + 44), net=SIG, w=1.8, arrow=True)
    s.lines(735, 506, ["clock: output register", "and PLL (× 4)"], size=11.5,
            color=MUTED, step=14)
    y = s.para(24, 610, [
        "Clock plan (not built): X101 on D3, a dedicated clock input, times the "
        "S/PDIF output directly; the PLL makes the core clock from it (× 4 = "
        "98.304 MHz = 2048 × 48 kHz). Today everything runs from the board's 12 MHz "
        "through the PLL. Both outputs (J6-3, J6-9) always carry the same stream; a "
        "command picks input 1 (optical), input 2 (coax) or the test signals."], 852)
    legend(s, y + 8, [("fibre", "TOSLINK fibre"), ("coax", "coax (isolated)"),
                      ("wire", "short wire"), ("cable", "cable (two twisted pairs)")])
    s.h = round(y + 30)
    s.save()


if __name__ == "__main__":
    for f in (mkr_header, mkr_carrier, xiao_top, pmod_header, optical_board, coax_board,
              overview_test, overview_final, optical_in, optical_out, coax_out,
              coax_in):
        f()
    for p in sorted(OUT.glob("*.svg")):         # no stale drawing survives
        if p.name not in WRITTEN:
            p.unlink()
            print("deleted", p.name)
    print("wrote", ", ".join(sorted(WRITTEN)))
