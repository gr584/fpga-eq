"""Draw the wiring diagrams for docs/max1000-wiring.md as SVG files.

Standard library only. Run from the repo root:

    uv run python docs/img/max1000-wiring/make_svgs.py

Every drawing sits on a white card with rounded corners, so it stays legible in
dark-mode Markdown viewers. Colours: dark ink for symbols, blue for signal nets,
red for 3.3 V, grey for ground, amber only for "planned / unverified" marks.

Designators: parts on the perfboard carrier under the MAX1000 (coax output,
test points, the planned oscillator, the proposed coax input) are 1xx, parts on
the optical daughter board on Pmod J6 are 2xx, so none clashes with the
MAX1000's own (J1..J6, R24, ...).

One pin set: the optical ports are on Pmod J6 (through the ribbon cable W201),
the coax output, test_out and the proposed coax input on MKR J2, the planned
oscillator on MKR J1-12 (D3).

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
    box, and the grey line (e.g. "PIN_G12") under the name. Returns
    {stub label: outer stub end}.
    """
    nets = {"3.3 V": PWR, "GND": GND}
    s.block(x, y, w, h, [(side, py, "", name, nets.get(name, SIG))
                         for py, _, name, _ in pins], title=title, title_y=title_y)
    out = {}
    for py, lab, name, grey in pins:
        if side == "r":
            out[lab] = (x + w + STUB, py)
            s.text(x + w + 5, py - 6, lab, size=12, color=MUTED)
            s.text(x + w - 9, py + 21, grey, size=12, anchor="end", color=MUTED)
        else:
            out[lab] = (x - STUB, py)
            s.text(x - 5, py - 6, lab, size=12, anchor="end", color=MUTED)
            s.text(x + 9, py + 21, grey, size=12, color=MUTED)
    return out


# ---------------------------------------------------------------------------
# Pmod J6: pin map
# ---------------------------------------------------------------------------
def pmod_header():
    s = Sheet("pmod-header", 900, 570, "MAX1000 Pmod header J6: the optical ports",
              "Board seen from above, USB connector away from you, J6 at the board "
              "edge nearest you. Square pad = pin 1.")
    col_w, x0 = 132, 54
    top = [  # inner row, left to right: 6 5 4 3 2 1
        ("6", "3.3 V", "", "U201, U202 supply", "pwr"),
        ("5", "GND", "", "U201, U202 return", "gnd"),
        ("4", "spdif_opt", "PIN_M1 · PIO_04", "→ U202 PLT133", "sig"),
        ("3", "unused", "PIN_M2 · PIO_03", "A201 pin pulled: key", "key"),
        ("2", "unused", "PIN_L3 · PIO_02", "", "free"),
        ("1", "spdif_in", "PIN_M3 · PIO_01", "← U201 PLR135", "sig"),
    ]
    bot = [  # edge row: 12 11 10 9 8 7
        ("12", "3.3 V", "", "", "pwr"),
        ("11", "GND", "", "", "gnd"),
        ("10", "unused", "PIN_K1 · PIO_08", "", "free"),
        ("9", "unused", "PIN_K2 · PIO_07", "", "free"),
        ("8", "unused", "PIN_N2 · PIO_06", "", "free"),
        ("7", "unused", "PIN_N3 · PIO_05", "", "free"),
    ]
    band = "#eef6ee"
    s.rect(30, 236, 840, 150, rx=10, fill=band, stroke="#8fb996", sw=1.5)
    s.rect(x0 - 8, 268, 6 * col_w - 16, 86, rx=6, fill="#2d333b", stroke="#2d333b")
    s.text(30, 84, "Pin 1 is taken from the schematic's board drawing: check the "
           "square pad, and that J6 is fitted.", size=12.5, color=WARN)
    colors = {"pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
              "sig": (SIG, "#ddf4ff"), "free": (MUTED, "#ffffff"),
              "key": (WARN, "#ffffff")}

    def pad(cx, cy, num, kind, square):
        c, bg = colors[kind]
        da = ' stroke-dasharray="4 3"' if kind == "key" else ""
        if square:
            s.rect(cx - 15, cy - 15, 30, 30, rx=2, fill=bg, stroke=c, sw=2.5)
        else:
            s.el.append(f'<circle cx="{cx}" cy="{cy}" r="15" fill="{bg}" '
                        f'stroke="{c}" stroke-width="2.5"{da}/>')
        s.text(cx, cy + 4.5, num, size=13, anchor="middle", weight="700", color=INK)

    for i, (num, name, pin, use, kind) in enumerate(top):
        cx = x0 + i * col_w + col_w / 2 - 8
        pad(cx, 292, num, kind, num == "1")
        c = colors[kind][0]
        s.wire((cx, 277), (cx, 196), net=BORDER, w=1.2)
        s.text(cx, 116, name, size=14, anchor="middle", color=c, weight="600")
        if pin:
            s.text(cx, 136, pin, size=12, anchor="middle", color=MUTED)
        if use:
            s.text(cx, 155, use, size=12, anchor="middle",
                   color=WARN if kind == "key" else MUTED)
        if num in ("1", "4"):
            s.text(cx, 174, f"(J201-{num}; self-test: idle)", size=12,
                   anchor="middle", color=MUTED, italic=True)
    for i, (num, name, pin, use, kind) in enumerate(bot):
        cx = x0 + i * col_w + col_w / 2 - 8
        pad(cx, 330, num, kind, False)
        c = colors[kind][0]
        s.wire((cx, 345), (cx, 400), net=BORDER, w=1.2)
        s.text(cx, 424, name, size=14, anchor="middle", color=c, weight="600")
        if pin:
            s.text(cx, 444, pin, size=12, anchor="middle", color=MUTED)
    for x, y, t, an in ((46, 258, "MAX1000 PCB", "start"),
                        (854, 258, "↑ USB connector this way (away from you)", "end"),
                        (854, 376, "board edge (socket opening faces you) ↓", "end")):
        s.text(x, y, t, size=12.5, anchor=an, color="#3d7a46",
               weight="600" if an == "start" else "normal", halo=band)
    y = 492
    items = [("sig", "S/PDIF (to the daughter board)"), ("pwr", "3.3 V"),
             ("gnd", "GND"), ("free", "unused (tri-stated)"),
             ("key", "A201 key")]
    x = 30
    for kind, t in items:
        c, bg = colors[kind]
        da = ' stroke-dasharray="3 2"' if kind == "key" else ""
        s.el.append(f'<circle cx="{x + 9}" cy="{y}" r="8" fill="{bg}" stroke="{c}" '
                    f'stroke-width="2.2"{da}/>')
        s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
        x += 50 + len(t) * 7.4
    y = s.para(30, 522, [
        "Labels: signal, FPGA pin · Pmod name, what it connects to on the optical "
        "daughter board. The ribbon W201 keeps the numbers: J6 pin n reaches J201 "
        "pin n.",
        "Inner row = pins 1–6, edge row = pins 7–12. All PIO pins are bank 2, 3.3 V; "
        "nothing sits between the FPGA and J6.",
        "J6 holds A201, a 2 × 6 male–male header, as gender changer for the ribbon's "
        "IDC socket. Its pin at J6-3 is pulled out as a key (optical-board.svg)."],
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
      (3, "D8", "J13", "coax in (proposed)", "prop"),
      (4, "D9", "K11", "test_out → TP101", "self"),
      (5, "D10", "K12", "unused", "free"),
      (6, "D11", "J10", "4.7 kΩ link to B11", "dnc"),
      (7, "D12", "H10", "4.7 kΩ link to G13", "dnc"),
      (8, "D13", "H13", "unused", "free"),
      (9, "D14", "G12", "spdif_out → R101", "sig"),
      (10, "RESET", "E7", "nCONFIG: leave open", "dnc"),
      (11, "GND", "", "GND: carrier returns", "gnd"),
      (12, "3.3V", "", "3.3 V: X101, U103 (later)", "pwr"),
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
              "pin 1. The optical ports are on Pmod J6, not here.")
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
    s.text(bx(12.5), by(59.6) + 50, "Pmod J6: optical", size=12.5, anchor="middle",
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
    rows = [[("sig", "S/PDIF out"), ("pwr", "3.3 V"), ("gnd", "GND"),
             ("self", "self-test only"), ("prop", "planned / proposed")],
            [("dnc", "do not connect"), ("free", "unused (tri-stated)")]]
    for row in rows:
        x = 30
        for kind, t in row:
            mkr_pad(s, x + 9, y, kind, False, r=8)
            s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
            x += 50 + len(t) * 7.4
        y += 26
    y = s.para(30, y + 10, [
        "† planned for the final build: X101, a 24.576 MHz oscillator, sits on the "
        "carrier's J2 side next to J2-3. One wire of about 25–30 mm runs across under "
        "the MAX1000 to D3 (CLK1p, a dedicated clock input): no J2 pin can feed the "
        "PLL.",
        "J2-11 is the only ground pin on J1 / J2. J2-12 is the board's 3.3 V rail, "
        "with no fuse. J3 and J4 (dashed) are optional; fitted pins-down, their tips "
        "end about 2.5 mm above a carrier."], 840)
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


def mkr_carrier():
    S = 11                                  # px per mm
    ox, oy = 104, 800                       # where mm (0, 0) is: USB edge, J1 row
    s = Sheet("mkr-carrier", 900, 1200,
              "Perfboard carrier under the MAX1000 (top view)",
              "Suggested layout, roughly to scale. The MAX1000 (dashed) presses into "
              "the two sockets; every part sits beside J2.")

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
    # perfboard and its 0.1-inch grid, aligned to the sockets
    s.rect(X(-4), Y(53.5), 74 * S, 59 * S, rx=6, fill="#f7f1e1", stroke="#c9b98f",
           sw=1.5)
    for kc in range(-12, 20):
        for kr in range(-3, 22):
            if -3.2 < c(kc) < 69.2 and -4.7 < r(kr) < 52.7:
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
    s.lines(X(63.2), Y(10.16) - 4, ["J6", "→ W201"], size=11.5, anchor="middle",
            color=MUTED, step=15)
    s.lines(X(13), Y(18), ["MAX1000", "outline"], size=12, anchor="middle",
            step=16)
    s.text(X(-2), Y(-4.4), "J1 socket: only J1-12 (D3) gets wired, to X101's OUT "
           "(planned). AREF (J1-1) and 5V (J2-14) are at the USB end.", size=12,
           color=MUTED)
    # J2 pin labels under the row, inside the outline, rotated
    labels = {0: ("J2-14 5V: open", "dnc"), 1: ("J2-13 VIN: open", "dnc"),
              2: ("J2-12 3.3 V (X101)", "pwr"), 3: ("J2-11 GND", "gnd"),
              4: ("J2-10 RESET: open", "dnc"), 5: ("J2-9 D14 spdif_out", "sig"),
              6: ("J2-8 D13", "free"), 7: ("J2-7 D12: open", "dnc"),
              8: ("J2-6 D11: open", "dnc"), 9: ("J2-5 D10", "free"),
              10: ("J2-4 D9 test_out", "self"), 11: ("J2-3 D8 coax in?", "prop"),
              12: ("J2-2 D7", "free"), 13: ("J2-1 D6 (pin 1)", "free")}
    for kc, (t, kind) in labels.items():
        x, y = round(X(c(kc)) + 4, 1), Y(15.4)
        s.el.append(f'<text x="{x}" y="{y}" font-size="11.5" text-anchor="end" '
                    f'fill="{KINDS[kind][0]}" font-weight="600" '
                    f'transform="rotate(-90 {x} {y})">{escape(t)}</text>')
    for kc in (0, 1, 4, 7, 8):                  # not connected: cross on the contact
        x, y = P(kc, 8)
        for a, b in (((-6, -6), (6, 6)), ((-6, 6), (6, -6))):
            s.wire((x + a[0], y + a[1]), (x + b[0], y + b[1]), net=DNC, w=2.2)

    def vw(kc, k0, k1, net, dash=None):
        s.wire(P(kc, k0), P(kc, k1), net=net, w=2.4, dash=dash)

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

    # ---- planned: X101 supply pair along the J2 edge (dashed) ---------------
    # Dedicated pair from the J2-12 / J2-11 socket pins (the star point), not a
    # tap on the coax network's ground. Rows 9.05 (3.3 V) and 9.5 (GND).
    rp, rg, rl = 9.05, 9.5, 10.4                 # 3.3 V, X101 GND, local GND rail
    xo = X(c(11.5))                              # X101 OUT wire, underside
    s.wire(P(2, 8), P(2, rp), net=PWR, w=2.4, dash=PL)
    hop_rail(s, Y(r(rp)), X(c(2)), X(c(15.6)),
             [X(c(k)) for k in (3, 5, 10)] + [xo], PWR, r=4, dash=PL)
    s.wire(P(15.6, rp), P(15.6, 10.9), net=PWR, w=2.4, dash=PL)
    s.wire(P(3, 8), P(3.4, rg), net=GND, w=2.4, dash=PL)
    hop_rail(s, Y(r(rg)), X(c(3.4)), X(c(11.0)), [X(c(k)) for k in (5, 10)], GND,
             r=4, dash=PL)
    s.wire(P(11.0, rg), P(11.0, 13.1), P(12.4, 13.1), net=GND, w=2.4, dash=PL)

    # ---- coax output: J2-9 -> R101 -> C102 -> node A; R102 and T101 ----------
    vw(5, 8, 12, SIG)                           # J2-9 D14 to R101
    part_v(5, 12, 16, "R101")
    part_h(5, 3, 16, "C102")
    s.wire(P(3, 16), P(-1, 16), net=SIG, w=2.4)  # node A to T101 pin 1
    part_v(1, 12, 16, "R102")
    vw(1, rl, 12, GND)                          # R102 to the GND rail
    vw(3, 8, rl, GND)                           # J2-11 up to the GND rail
    vw(-1, rl, 14, GND)                         # T101 pin 2 to the GND rail
    hop_rail(s, Y(r(rl)), X(c(-1)), X(c(8)), [X(c(5))], GND)
    vw(8, rl, 12, GND)                          # TP102
    vw(10, 8, 12, SIG)                          # J2-4 test_out to TP101
    for kc, kr, net in ((3, rl, GND), (1, rl, GND), (1, 16, SIG)):
        s.dot(*P(kc, kr), net=net)
    s.text(X(c(-1)) - 8, Y(r(rl)) + 4.5, "GND", size=12, anchor="end", color=GND,
           weight="600")
    # T101: primary pins 1 (-1, 16), 2 (-1, 14); secondary 3 (-5, 16), 4 (-5, 14)
    tx0, tx1 = X(c(-3) - 6.35), X(c(-3) + 6.35)
    ty0, ty1 = Y(r(15) + 4.45), Y(r(15) - 4.45)
    s.rect(tx0, ty0, round(tx1 - tx0, 1), round(ty1 - ty0, 1), rx=4, fill="#eaeef2",
           stroke=INK, sw=1.6)
    s.text((tx0 + tx1) / 2, (ty0 + ty1) / 2 - 2, "T101", size=13, anchor="middle",
           weight="600")
    s.text((tx0 + tx1) / 2, (ty0 + ty1) / 2 + 15, "PE-65612NL", size=11.5,
           anchor="middle", color=MUTED)
    for kc, kr, num, net, dx in ((-1, 16, "1", SIG, -14), (-1, 14, "2", GND, -14),
                                 (-5, 16, "3", SIG, 14), (-5, 14, "4", INK, 14)):
        pad(kc, kr, net)
        x, y = P(kc, kr)
        s.text(x + dx, y + 4, num, size=11, anchor="middle", color=MUTED)
    for kc in (-1, -5):                         # dots: pins 1 and 3, same phase
        x, y = P(kc, 16)
        s.el.append(f'<circle cx="{x + (-9 if kc == -1 else 9)}" cy="{y - 11}" '
                    f'r="2.8" fill="{INK}"/>')
    # secondary to J101 (screw terminal, entries facing up, off the carrier)
    s.wire(P(-5, 16), P(-5, 18.5), net=SIG, w=2.4)
    s.wire(P(-5, 14), P(-7, 14), P(-7, 18.5), net=INK, w=2.4)
    jx0, jx1 = X(c(-6) - 5.1), X(c(-6) + 5.1)
    jy0, jy1 = Y(52.3), Y(44.2)
    s.rect(jx0, jy0, round(jx1 - jx0, 1), round(jy1 - jy0, 1), rx=3, fill="#d0e8d0",
           stroke=INK, sw=1.6)
    for kc, net in ((-5, SIG), (-7, INK)):
        x, y = P(kc, 18.5)
        s.el.append(f'<circle cx="{x}" cy="{y}" r="7.5" fill="#ffffff" '
                    f'stroke="{INK}" stroke-width="1.4"/>')
        s.wire((x - 4, y + 4), (x + 4, y - 4), net=INK, w=1.4)
        s.el.append(f'<circle cx="{x}" cy="{y}" r="11" fill="none" stroke="{MUTED}" '
                    f'stroke-width="1.2" stroke-dasharray="3 2"/>')
    s.text(jx1 + 6, Y(50.5), "J101", size=13, weight="600")
    s.lines(jx1 + 6, Y(50.5) + 16, ["screw terminal,", "holes 1.3 mm"], size=11.5,
            color=MUTED, step=14)
    # isolated zone: T101 secondary, J101 and what leaves the board; its own
    # colour (ISO), so it is not mistaken for the planned / reserved outlines
    zx1 = X(c(-3))
    s.rect(X(-3.4), Y(53.0), round(zx1 - X(-3.4), 1), round(Y(r(13.0)) - Y(53.0), 1),
           rx=6, fill="none", stroke=ISO, sw=1.6, dash="6 4")
    s.text(X(-3.4) + 8, Y(r(13.0)) - 8, "isolated side", size=11.5, color=ISO,
           weight="600")
    # twisted pair up to the panel RCA J103 (off the carrier)
    xa, xb = X(c(-5)), X(c(-7))
    ytop = 150
    s.wire((xa, jy0), (xa, jy0 - 14), net=SIG, w=2.4)
    s.wire((xb, jy0), (xb, jy0 - 14), net=INK, w=2.4)
    yy = jy0 - 14
    n = 4
    step = (yy - 178) / n
    for i in range(n):
        y_a, y_b = yy - i * step, yy - (i + 1) * step
        p, q = (xa, xb) if i % 2 == 0 else (xb, xa)
        s.wire((p, y_a), (q, y_b), net=SIG if i % 2 == 0 else INK, w=2.2)
        s.wire((q, y_a), (p, y_b), net=INK if i % 2 == 0 else SIG, w=2.2)
    cx = X(c(-3.2))
    s.wire((xa, 178), (xa, ytop), (cx, ytop), net=SIG, w=2.4)
    s.wire((xb, 178), (xb, ytop + 34), (cx, ytop + 34), (cx, ytop + 13), net=INK,
           w=2.4)
    s.el.append(f'<circle cx="{cx}" cy="{ytop}" r="13" fill="#ffffff" '
                f'stroke="{INK}" stroke-width="2"/>')
    s.el.append(f'<circle cx="{cx}" cy="{ytop}" r="3.5" fill="{INK}"/>')
    s.text(cx + 22, ytop - 2, "J103 panel RCA, insulated from the panel", size=12.5,
           weight="600")
    s.lines(cx + 22, ytop + 15, ["twisted pair ≤ 15 cm (75 Ω coax if longer); coax "
                                 "to the Juli@", "Orange dashed box: isolated side "
                                 "(T101 secondary, J101, pair, J103), no link to "
                                 "board GND"],
            size=12, color=MUTED, step=16)

    # ---- test points ------------------------------------------------------------
    for kc, ref, sub, net in ((8, "TP102", "GND", GND), (10, "TP101", "test_out", SIG)):
        x, y = P(kc, 12)
        s.el.append(f'<circle cx="{x}" cy="{y}" r="7" fill="#ffffff" '
                    f'stroke="{net}" stroke-width="2.4"/>')
        s.el.append(f'<circle cx="{x}" cy="{y}" r="2.5" fill="{net}"/>')
        s.text(x, y - 30, ref, size=12, anchor="middle", weight="600")
        s.text(x, y - 15, sub, size=11, anchor="middle", color=MUTED)

    # ---- planned: X101 beside J2-3 ------------------------------------------
    bx0, bx1 = X(c(11.9)), X(c(16.1))
    by0, by1 = Y(r(13.6)) - 10, Y(r(10.4)) + 10     # room for the pad names
    s.rect(bx0, by0, round(bx1 - bx0, 1), round(by1 - by0, 1), rx=4, fill="#ffffff",
           stroke=MUTED, sw=1.4, dash="5 3")
    # pads: OUT (12.4, 10.9), Vcc (15.6, 10.9), E/D (15.6, 13.1), GND (12.4, 13.1)
    s.wire(P(15.6, 13.1), P(15.6, 10.9), net=PWR, w=2.4, dash=PL)   # E/D high
    (x1, y1), (x2, y2) = P(15.6, 10.9), P(12.4, 13.1)               # C108
    mx, my = round((x1 + x2) / 2, 1), round((y1 + y2) / 2, 1)
    ang = round(math.degrees(math.atan2(y2 - y1, x2 - x1)), 2)
    half = round(math.hypot(x2 - x1, y2 - y1) / 2, 1)
    s.el.append(
        f'<g transform="translate({mx} {my}) rotate({ang})">'
        f'<line x1="{-half}" y1="0" x2="-4" y2="0" stroke="{PWR}" stroke-width="2"/>'
        f'<line x1="4" y1="0" x2="{half}" y2="0" stroke="{GND}" stroke-width="2"/>'
        f'<line x1="-4" y1="-10" x2="-4" y2="10" stroke="{INK}" stroke-width="3"/>'
        f'<line x1="4" y1="-10" x2="4" y2="10" stroke="{INK}" stroke-width="3"/></g>')
    s.text(mx + 30, my - 6, "C108", size=11.5, weight="600", halo="#ffffff")
    for (kc, kr), name, net, sq, dx, an in (((12.4, 10.9), "OUT", SIG, False, 9, "start"),
                                            ((15.6, 10.9), "Vcc", PWR, False, -9, "end"),
                                            ((15.6, 13.1), "E/D", PWR, True, -9, "end"),
                                            ((12.4, 13.1), "GND", GND, False, 9, "start")):
        pad(kc, kr, net, square=sq)
        x, y = P(kc, kr)
        s.text(x + dx, y + (16 if kr < 12 else -8), name, size=10.5, anchor=an,
               color=net)
    s.text((bx0 + bx1) / 2, by0 - 8, "X101 24.576 MHz (planned)", size=12.5,
           anchor="middle", color=WARN, weight="600")
    # OUT: underside wire between the J2-3 and J2-2 contacts, across to J1-12
    s.wire(P(12.4, 10.9), (xo, Y(r(9.9))), (xo, Y(r(0.8))), P(11, 0.25), net=SIG,
           w=2.4, dash="3 3")
    x, y = P(11, 0)
    s.rect(x - 4, y - 4, 8, 8, rx=1, fill=SIG, stroke=SIG, sw=1)
    s.text(x - 8, Y(1.6), "J1-12 D3", size=11.5, anchor="end", color=SIG,
           weight="600")
    s.lines(xo + 8, Y(5.6), ["X101 OUT,", "underside,", "≈ 28 mm"], size=11,
            color=SIG, step=13)

    # ---- reserved: proposed coax input -------------------------------------
    rx0, rx1 = X(c(6.5)), X(c(16.4))
    ry0, ry1 = Y(52.6), Y(r(15.0))
    s.rect(rx0, ry0, round(rx1 - rx0, 1), round(ry1 - ry0, 1), rx=6, fill="none",
           stroke=MUTED, sw=1.3, dash="6 4")
    s.para(rx0 + 12, ry0 + 22, [
        "Reserved: coax input (proposed, section 7)",
        "J102 screw terminal (from panel RCA J104), T102, R103–R107, C104–C107, "
        "U103 TLV3501. U103 OUT → J2-3; 3.3 V and GND from J2-12 / J2-11."],
        round(rx1 - rx0 - 24), size=12, color=WARN, step=17)

    y = s.note(24, Y(-5.5) + 22, 852, [
        "Sockets: two 1 × 14 female headers, 8 grid pitches (20.32 mm) apart. Not "
        "keyed: the MAX1000's USB end goes where AREF (J1-1) and 5V (J2-14) are. "
        "Wire only J2-9, J2-11 and J2-4 now (J2-12 and J1-12 with X101, J2-3 with "
        "the coax input); leave RESET (J2-10) and every other contact unwired.",
        "Coax output: R101 about 10 mm from J2-9, then C102; R102 to J2-11 with "
        "T101's primary across it. T101's secondary, J101 and the pair to the panel "
        "RCA J103 are isolated: keep them clear of every ground wire. Drill J101's "
        "holes to 1.3 mm (dashed circles).",
        "Planned (dashed): X101 beside J2-3. Its OUT wire runs on the underside, "
        "between the J2-3 and J2-2 contacts and straight across under the MAX1000 to "
        "the J1-12 contact. Its GND and 3.3 V are a dedicated pair from the J2-11 and "
        "J2-12 socket pins along the J2 edge; C108 straight across Vcc and GND. Pads "
        "drawn off the grid: wire them by name.",
        "Drawn from the component side: from the solder side everything is mirrored "
        "(USB end on the right). A hop, or a crossing without a dot, is not a "
        "connection. The optical ports are not on the carrier: they are on the "
        "daughter board on Pmod J6 (optical-board.svg)."])
    s.h = round(y + 16)
    s.save()


# ---------------------------------------------------------------------------
# Optical daughter board on Pmod J6: ribbon, pin mapping, layout
# ---------------------------------------------------------------------------
NETCOL = {"sig": (SIG, "#ddf4ff"), "pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
          "free": (MUTED, "#ffffff"), "key": (WARN, "#ffffff")}
# Pmod pin -> kind (same on J6 and J201)
PMOD_KIND = {1: "sig", 4: "sig", 5: "gnd", 11: "gnd", 6: "pwr", 12: "pwr", 3: "key"}


def optical_board():
    s = Sheet("optical-board", 900, 1400, "Optical daughter board on Pmod J6",
              "U201 (optical in) and U202 (optical out) on a small perfboard, joined "
              "to J6 by the short ribbon cable W201.")
    RIB, STRIPE = "#c9d1d9", "#cf222e"

    def head(y, t):
        s.text(24, y, t, size=14.5, weight="600")

    # ---- 1. side view of the chain ------------------------------------------
    head(98, "1. The cable, side view (not to scale)")
    s.rect(30, 196, 128, 10, rx=2, fill="#8fb996", stroke="#3d7a46", sw=1.2)
    s.rect(150, 166, 52, 42, rx=3, fill="#2d333b", stroke="#2d333b")
    s.text(176, 192, "J6", size=12, anchor="middle", color="#ffffff", weight="600")
    for y in (178, 196):
        s.wire((186, y), (250, y), net="#8c959f", w=3)
    s.rect(206, 168, 10, 38, rx=1, fill="#57606a", stroke="#57606a", sw=1)
    s.rect(228, 162, 36, 50, rx=3, fill="#d0d7de", stroke=INK, sw=1.4)
    s.el.append(f'<path d="M232,166 L242,166 L232,176 z" fill="{INK}"/>')
    # ribbon: it lies across the back of the MAX1000-end socket and leaves over
    # its upper long side (upward, away from the carrier), bends towards the
    # daughter board, gets a half twist, and comes down onto the J201 socket
    s.el.append(f'<path d="M270,208 L270,140 Q270,124 286,124 L400,124 L460,124 '
                f'L560,124 Q640,124 640,206" fill="none" stroke="{RIB}" '
                f'stroke-width="12"/>')
    s.el.append(f'<path d="M265,208 L265,140 Q265,119 286,119 L400,119 L460,129 '
                f'L560,129 Q635,129 635,206" fill="none" stroke="{STRIPE}" '
                f'stroke-width="2"/>')
    for x in (418, 442):                      # twist marks
        s.wire((x, 116), (x, 132), net="#8c959f", w=1.4)
    s.text(430, 110, "half twist (180°)", size=12, anchor="middle", color=MUTED)
    s.text(290, 156, "W201: 12-way ribbon, 1.27 mm, 100 mm (≤ 150 mm)",
           size=12.5, weight="600")
    s.lines(290, 176, ["red stripe = conductor 1 (J6-1 … J201-1)",
                       "the cable leaves the J6-end socket upward,",
                       "away from the carrier; the half twist puts the",
                       "stripe on J201's triangle (section 3)"], size=12,
            color=MUTED, step=15)
    s.rect(608, 206, 64, 30, rx=3, fill="#d0d7de", stroke=INK, sw=1.4)
    s.el.append(f'<path d="M664,210 L668,210 L668,214 z" fill="{INK}"/>')
    s.rect(604, 236, 72, 30, rx=3, fill="#2d333b", stroke="#2d333b")
    s.rect(560, 266, 310, 10, rx=2, fill="#d8cba6", stroke="#b0a070", sw=1.2)
    for x0 in (735, 800):
        s.rect(x0, 236, 52, 30, rx=3, fill="#eaeef2", stroke=INK, sw=1.4)
        s.rect(x0 + 52, 243, 10, 16, rx=2, fill="#d0d7de", stroke=INK, sw=1.2)
    s.text(800, 228, "U202, U201: ports face out →", size=12, anchor="middle",
           color=MUTED)
    s.lines(30, 240, ["MAX1000,", "Pmod end"], size=12, color=MUTED, step=15)
    s.lines(150, 240, ["J6", "(female)"], size=12, color=MUTED, step=15)
    s.lines(206, 240, ["A201: 2 × 6", "male–male;", "pin at J6-3", "pulled (key)"],
            size=12, color=WARN, step=15)
    s.lines(300, 254, ["IDC socket:", "triangle on J6-1,", "contact 5 blocked,",
                       "cable exits upward"], size=12, color=MUTED, step=15)
    s.lines(450, 254, ["IDC socket on J201:", "keyed, fits one way"], size=12,
            color=MUTED, step=15)
    s.lines(604, 292, ["J201: 2 × 6 shrouded", "header, 2.54 mm"], size=12,
            color=MUTED, step=15)
    s.lines(760, 292, ["daughter board", "(perfboard)"], size=12, color=MUTED,
            step=15)

    # ---- 2. end views -------------------------------------------------------------
    head(352, "2. Pin numbers: both ends read the same, pin 1 at the top right")

    def grid(x0, y0, cav):
        """2 x 6 pins, upper row 6..1, lower 12..7; returns pin -> (x, y)."""
        pos = {}
        for i in range(6):
            pos[6 - i] = (x0 + i * 44, y0)
            pos[12 - i] = (x0 + i * 44, y0 + 44)
        for n, (x, y) in pos.items():
            kind = PMOD_KIND.get(n, "free")
            col, bg = NETCOL[kind]
            if kind == "key" and cav == "J6":
                s.el.append(f'<circle cx="{x}" cy="{y}" r="14" fill="#ffffff" '
                            f'stroke="{WARN}" stroke-width="2" '
                            f'stroke-dasharray="4 3"/>')
                s.text(x, y + 4.5, "–", size=13, anchor="middle", color=WARN,
                       weight="700")
                continue
            if kind == "key":
                col, bg = NETCOL["free"]
            s.el.append(f'<circle cx="{x}" cy="{y}" r="14" fill="{bg}" '
                        f'stroke="{col}" stroke-width="2.2"/>')
            s.text(x, y + 4.5, str(n), size=12.5, anchor="middle", color=INK,
                   weight="700")
        return pos

    # J6 + A201 + socket
    s.text(230, 384, "J6 with A201, seen from outside", size=13, anchor="middle",
           weight="600")
    s.text(230, 401, "(MAX1000 component side up)", size=12, anchor="middle",
           color=MUTED)
    s.rect(94, 418, 272, 100, rx=6, fill="none", stroke=INK, sw=1.8)
    grid(120, 446, "J6")
    s.el.append(f'<path d="M352,422 L362,422 L362,432 z" fill="{INK}"/>')
    s.wire((374, 424), (374, 512), net=STRIPE, w=4)
    s.lines(384, 450, ["stripe", "(cond. 1)"], size=12, color=STRIPE, step=15)
    s.text(230, 540, "socket outline; ▲ = its triangle, on J6-1", size=12,
           anchor="middle", color=MUTED)
    s.text(230, 557, "dashed = A201's pulled pin (socket contact 5 blocked)",
           size=12, anchor="middle", color=WARN)
    # J201
    s.text(670, 384, "J201, seen from above", size=13, anchor="middle",
           weight="600")
    s.text(670, 401, "(daughter board, ports away from you)", size=12,
           anchor="middle", color=MUTED)
    s.rect(534, 418, 272, 100, rx=6, fill="none", stroke="#2d333b", sw=5)
    s.rect(650, 512, 40, 10, rx=0, fill="#ffffff", stroke="#ffffff", sw=1)
    s.text(670, 540, "key slot (its wall depends on the part)", size=12,
           anchor="middle", color=MUTED)
    grid(560, 446, "J201")
    s.el.append(f'<path d="M792,424 L802,424 L802,434 z" fill="{INK}"/>')
    s.wire((818, 424), (818, 512), net=STRIPE, w=4)
    s.lines(828, 450, ["stripe", "end"], size=12, color=STRIPE, step=15)
    s.text(670, 557, "▲ = J201's pin-1 triangle; turn the header so it is here",
           size=12, anchor="middle", color=MUTED)
    # legend
    x = 94
    for kind, t in (("sig", "spdif_in (1), spdif_opt (4)"), ("gnd", "GND (5, 11)"),
                    ("pwr", "3.3 V (6, 12)"), ("free", "unused")):
        col, bg = NETCOL[kind]
        s.el.append(f'<circle cx="{x + 9}" cy="590" r="8" fill="{bg}" stroke="{col}" '
                    f'stroke-width="2.2"/>')
        s.text(x + 24, 594.5, t, size=12.5, color=MUTED)
        x += 50 + len(t) * 7.2

    # ---- 3. layout, to scale ------------------------------------------------------
    head(640, "3. Daughter board, top view (to scale)")
    K = 12.0                                  # px per mm
    ox, oy = 40, 1130                         # board corner (0, 0): bottom left

    def B(x, y):
        return (round(ox + x * K, 1), round(oy - y * K, 1))

    def brect(x0, y0, x1, y1, **kw):
        (a, b), (c_, d) = B(x0, y1), B(x1, y0)
        s.rect(a, b, round(c_ - a, 1), round(d - b, 1), **kw)

    def hole(x, y, d, label=None):
        cx, cy = B(x, y)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{round(d / 2 * K, 1)}" '
                    f'fill="#ffffff" stroke="{MUTED}" stroke-width="1.3" '
                    f'stroke-dasharray="3 2"/>')

    brect(0, 0, 35.56, 30.48, rx=4, fill="#f7f1e1", stroke="#c9b98f", sw=1.5)
    for i in range(14):
        for j in range(12):
            cx, cy = B(1.27 + 2.54 * i, 1.27 + 2.54 * j)
            s.el.append(f'<circle cx="{cx}" cy="{cy}" r="1.4" fill="#d8cba6"/>')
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
    # J201 shroud and pins
    brect(6.35, 0.63, 29.21, 9.53, rx=3, fill="#2d333b", stroke="#2d333b", sw=1)
    brect(15.3, 0.63, 20.3, 1.5, rx=0, fill="#f7f1e1", stroke="#f7f1e1", sw=0.5)
    jp = {}
    for n in range(1, 13):
        col = 6 - ((n - 1) % 6)                # pin 1 / 7 at the right
        x = 11.43 + (col - 1) * 2.54
        y = 6.35 if n <= 6 else 3.81
        jp[n] = (x, y)
    # wires (solder side), drawn before the pads
    W = 1.8

    def w(*pts, net):
        s.wire(*[B(*p) for p in pts], net=net, w=W)

    w((13.97, 3.81), (13.97, 11.43), net=GND)                       # 11, 5 up
    rail_y = B(0, 11.43)[1]
    hop_rail(s, rail_y, B(6.35, 0)[0], B(26.67, 0)[0],
             [B(x, 0)[0] for x in (8.89, 16.51, 17.78, 24.13)], GND, r=4, w=W)
    w((6.35, 11.43), (6.35, 21.59), net=GND)
    w((26.67, 11.43), (26.67, 26.67), net=GND)
    w((11.43, 3.81), (11.43, 6.35), (8.89, 8.89), (8.89, 21.59), net=PWR)
    w((11.43, 3.81), (11.43, 2.03), (17.78, 2.03), (17.78, 15.24), (16.51, 16.51),
      net=PWR)
    w((21.59, 16.51), (20.32, 19.05), (20.32, 29.21), (29.21, 29.21), (29.21, 26.67),
      net=PWR)
    w((16.51, 6.35), (16.51, 13.97), (11.43, 13.97), net=SIG)
    w((11.43, 16.51), (11.43, 21.59), net=SIG)
    w((24.13, 6.35), (24.13, 13.97), net=SIG)
    w((24.13, 16.51), (25.4, 19.05), (25.4, 25.4), (24.13, 26.67), net=SIG)
    for p, net in (((13.97, 11.43), GND), ((6.35, 11.43), GND), ((26.67, 11.43), GND),
                   ((11.43, 3.81), PWR)):
        s.dot(*B(*p), net=net)
    # J201 pads (Pmod numbering)
    for n, (x, y) in jp.items():
        kind = PMOD_KIND.get(n, "free")
        col, bg = NETCOL["free" if kind == "key" else kind]
        cx, cy = B(x, y)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="8" fill="{bg}" stroke="{col}" '
                    f'stroke-width="1.8"/>')
        s.text(cx, cy + 3.5, str(n), size=9.5, anchor="middle", color=INK,
               weight="700")
    x, y = B(28.4, 8.6)
    s.el.append(f'<path d="M{x - 7},{y} L{x},{y} L{x},{y + 7} z" fill="#ffffff"/>')
    x, y = B(3.2, 7.0)
    s.text(x, y, "J201", size=12, anchor="middle", weight="600")
    # small parts
    for (x, y0, y1), ref in (((11.43, 13.97, 16.51), "R201"),
                             ((24.13, 13.97, 16.51), "R202")):
        brect(x - 0.8, y0 + 0.4, x + 0.8, y1 - 0.4, rx=2, fill="#ffffff", stroke=INK,
              sw=1.4)
        tx, ty = B(x + 1.3, (y0 + y1) / 2)
        s.text(tx, ty + 4, ref, size=11, weight="600", halo="#f7f1e1")
    brect(16.9, 15.4, 21.2, 17.6, rx=2, fill="#ffffff", stroke=INK, sw=1.4)
    tx, ty = B(19.05, 18.3)
    s.text(tx, ty, "L201", size=11, anchor="middle", weight="600", halo="#f7f1e1")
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
    x, y = B(26.67, 23.9)
    s.text(x, y, "U201", size=12, anchor="middle", weight="600", halo="#eaeef2")
    s.text(x, y + 14, "PLR135", size=11, anchor="middle", color=MUTED, halo="#eaeef2")
    x, y = B(17.78, 0)
    s.text(x, y + 20, "about 36 × 30 mm (14 × 12 holes); wires on the solder side",
           size=12, anchor="middle", color=MUTED)
    s.text(x, y + 36, "dashed circles: drill (M3 3.2 mm, PLR135 pegs 3.2 mm, "
           "PLT133 pins 1.1 mm)", size=12, anchor="middle", color=MUTED)
    s.text(x, y + 52, "C201, C202 on the solder side; U202 pin-1 end unverified",
           size=12, anchor="middle", color=WARN)

    # ---- mapping table ------------------------------------------------------------
    tx0, ty0 = 520, 700
    cols = (tx0, tx0 + 52, tx0 + 98, tx0 + 140, tx0 + 230)
    s.rect(tx0 - 12, ty0 - 26, 368, 350, rx=8, fill=FILL, stroke=BORDER, sw=1)
    for x, t in zip(cols, ("J6", "FPGA", "cond.", "J201 (IDC)", "use")):
        s.text(x, ty0, t, size=12.5, weight="600")
    rows = []
    fpga = {1: "M3", 2: "L3", 3: "M2", 4: "M1", 7: "N3", 8: "N2", 9: "K2", 10: "K1"}
    use = {1: "spdif_in ← U201", 4: "spdif_opt → U202", 3: "key: no pin",
           5: "GND", 11: "GND", 6: "3.3 V", 12: "3.3 V"}
    for k in range(1, 13):
        n = (k + 1) // 2 if k % 2 else k // 2 + 6
        rows.append((f"J6-{n}", fpga.get(n, "–"), f"{k}",
                     f"J201-{n} ({k})", use.get(n, "unused"), n))
    for i, row in enumerate(rows):
        y = ty0 + 22 + i * 21
        kind = PMOD_KIND.get(row[5], "free")
        col = NETCOL[kind][0]
        for j, (x, t) in enumerate(zip(cols, row[:5])):
            s.text(x, y, t, size=12, color=col if j in (0, 3, 4) else MUTED,
                   weight="600" if j in (0, 3) and kind in ("sig", "pwr", "gnd")
                   else "normal")
    s.para(tx0, ty0 + 22 + 12 * 21 + 6, [
        "J201 pin n = J6 pin n. Conductor 1 is the stripe. IDC numbers (in "
        "brackets) alternate between the rows; Pmod numbers run 1–6 along the "
        "triangle row."], 340, size=12, step=16)

    y = s.note(24, 1230, 852, [
        "Orientation: the socket on A201 is not keyed by J6. Turned round, J201 pin n "
        "meets J6 pin 13 − n: the board gets no power and U201's output meets the "
        "3.3 V rail, but no FPGA output is shorted (our estimate). Shifted by one "
        "column it is worse: 3.3 V onto the board's ground, or spdif_opt into it, "
        "enough to damage the FPGA pin. So key it (pull A201's pin at J6-3, block "
        "socket contact 5), and mark the J6-1 end and the stripe.",
        "Signal integrity (our estimate): spdif_opt leaves the FPGA with sub-ns edges "
        "into an unterminated ribbon, so it overshoots at U202. Keep W201 at 100 mm, "
        "fit R201 220 Ω at U202 Vin and R202 47 Ω at U201 Vout, leave the unused "
        "conductors open at both ends, and check U202 Vin on the scope. spdif_opt "
        "(conductor 7) lies inside spdif_in's loop to the GND pair (9–10), so "
        "expect crosstalk spikes on spdif_in at J6-1: scope it too (section 3).",
        "Ribbon routing: the cable leaves the J6-end socket upward. With the board in "
        "line beyond the Pmod end, an untwisted cable brings the stripe in on the "
        "wrong side of J201; the half twist (or a mirrored layout) fixes that, and "
        "the keyed socket fits only the right way."])
    s.h = round(y + 16)
    s.save()


# ---------------------------------------------------------------------------
# Optical input / output schematics
# ---------------------------------------------------------------------------
def optical_in():
    s = Sheet("optical-in", 900, 440, "Optical input: PLR135 receiver",
              "TOSLINK in → spdif_in: U201 Vout → R202 → J201-1 → ribbon W201 → "
              "Pmod J6-1 (PIN_M3). U201 runs from 3.3 V through an LC filter.")
    j = hdr(s, 40, 84, 170, 266,
            [(150, "J201-6", "3.3 V", "J6-6 (and 12)"),
             (230, "J201-5", "GND", "J6-5 (and 11)"),
             (310, "J201-1", "spdif_in", "J6-1 · PIN_M3")],
            title=("J201", "to Pmod J6", "via W201"))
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
    s.label(290, 142, "3.3 V", net=PWR)
    s.label(290, 222, "GND", net=GND)
    s.wire(u["1"], (480, 310))
    s.resistor(420, 310, "R202", "47 Ω")
    s.wire((420, 310), j["J201-1"])
    arrow_on(s, 330, 310, "left")
    s.label(330, 300, "spdif_in")
    pe = s.port(740, 217)
    s.fibre((872, 217), (pe[0] + 4, 217))
    s.lines(872, 186, ["TOSLINK fibre in"], size=12.5, anchor="end", color=MUTED)
    s.lines(872, 266, ["Juli@ optical out", "or VT1708S optical out"], size=12.5,
            anchor="end", color=MUTED)
    y = s.para(24, 384, [
        "L201 and C201 within 7 mm of U201 (datasheet application circuit). U201 "
        "must run from 3.3 V, not 5 V: its output then stays below the FPGA's "
        "4.12 V limit. R202 (our suggestion) source-terminates the ribbon.",
        "Pin numbers are for PLR135/T9. PLR135/T numbers them the other way "
        "(1 Vcc, 3 Vout); the physical order is the same, so wire by name."],
        852, step=20)
    s.h = y + 2
    s.save()


def optical_out():
    s = Sheet("optical-out", 900, 460, "Optical output: PLT133 transmitter",
              "spdif_opt → TOSLINK out: Pmod J6-4 (PIN_M1) → ribbon W201 → J201-4 → "
              "R201 → U202 Vin. Same stream as the coax output.")
    j = hdr(s, 40, 84, 170, 266,
            [(150, "J201-6", "3.3 V", "J6-6 (and 12)"),
             (230, "J201-5", "GND", "J6-5 (and 11)"),
             (310, "J201-4", "spdif_opt", "J6-4 · PIN_M1")],
            title=("J201", "to Pmod J6", "via W201"))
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
    s.wire(j["J201-4"], (420, 310))
    s.resistor(420, 310, "R201", "220 Ω")
    s.wire((480, 310), u["1"])
    arrow_on(s, 330, 310, "right")
    s.label(330, 300, "spdif_opt")
    pe = s.port(740, 217)
    s.fibre((pe[0], 217), (872, 217))
    s.lines(872, 186, ["TOSLINK fibre out"], size=12.5, anchor="end", color=MUTED)
    s.lines(872, 266, ["loop back into U201,", "or a soundbar / AVR"], size=12.5,
            anchor="end", color=MUTED)
    y = s.para(24, 406, [
        "C202 within 7 mm of U202. R201 (our suggestion) right at Vin damps the "
        "ribbon's overshoot, to about 3.3–3.4 V in our model, inside the rating of "
        "−0.5 V to Vcc + 0.5 V (3.8 V). Pins 4 and 5 are mechanical support pins (no "
        "connection). Vin floating = LED on.",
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
              "spdif_out (MKR J2-9, D14, PIN_G12) → 75 Ω, 0.5 Vpp S/PDIF. T101 "
              "isolates the output from the board ground.")
    j = hdr(s, 30, 100, 140, 250,
            [(170, "J2-9", "D14", "PIN_G12"), (300, "J2-11", "GND", "")],
            title=("MAX1000", "MKR J2"), title_y=228)
    s.lines(100, 262, ["pin ≈ 35 Ω", "(IBIS)"], size=12, anchor="middle",
            color=MUTED)
    s.wire(j["J2-9"], (200, 170))
    s.resistor(200, 170, "R101", "220 Ω")
    s.wire((260, 170), (280, 170))
    s.capacitor(280, 170, "C102", "100 nF")
    s.wire((320, 170), (430, 170), (430, 195))
    s.dot(370, 170)
    s.label(400, 160, "A")
    s.wire((370, 170), (370, 200))
    s.resistor(370, 200, "R102", "110 Ω", v=True, net=GND, side="left")
    s.wire((370, 260), (370, 300), net=GND)
    s.dot(370, 300, GND)
    s.wire(j["J2-11"], (430, 300), (430, 275), net=GND)
    s.label(270, 292, "GND", net=GND)
    pt, pb, st, sb = transformer(s, 430, 235, "T101", "PE-65612NL 1:1",
                                 label_x=398, label_y=340)
    # isolated side
    s.rect(460, 96, 282, 282, rx=10, fill="none", stroke=ISO, sw=1.4, dash="6 5")
    s.text(734, 116, "isolated: no link to board GND", size=12, anchor="end",
           color=ISO)
    t = terminal(s, 520, 170, 300, "J101", "screw terminal", label="below")
    s.wire(st, (490, 170), t["l"][0])
    s.wire(sb, (490, 300), t["l"][1], net=INK)
    s.wire(t["r"][0], (576, 170), (592, 218))
    s.wire(t["r"][1], (576, 300), (592, 252), net=INK)
    twisted(s, 592, 672, 218, 252, n=3)
    s.text(632, 276, "twisted pair", size=12, anchor="middle", color=MUTED)
    s.text(632, 292, "≤ 15 cm", size=12, anchor="middle", color=MUTED)
    s.wire((672, 218), (684, 170))
    s.wire((672, 252), (684, 300), net=INK)
    panel_rca(s, 714, 170, "J103", "panel RCA", (684, 170), (684, 300))
    s.text(702, 330, "insulated from", size=12, anchor="middle", color=MUTED)
    s.text(702, 346, "the panel", size=12, anchor="middle", color=MUTED)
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
        "and temperature (spec 0.4–0.6). Same with T101: its 1:1 ratio passes level "
        "and impedance through.",
        "C102 blocks DC (pin current ≈ ±5.6 mA). T101: 2000 Vrms; its 2.5 mH on the "
        "≈ 38 Ω node gives a 2.4 kHz corner (0.74 % droop at 48 kHz). Dots: pins 1 "
        "and 3. No resistor on the secondary; never bond J103's sleeve to the chassis "
        "or the board ground."])
    s.h = y + 16
    s.save()


# ---------------------------------------------------------------------------
# Coax input (proposed)
# ---------------------------------------------------------------------------
def coax_in():
    s = Sheet("coax-in", 900, 680, "Coax input front end (proposed)",
              "Panel RCA J104 → J102 → T102 (isolation) → comparator U103 → MKR "
              "J2-3 (D8). Lets the board take the Juli@'s coax out too.",
              badge="PROPOSED · NOT BUILT")
    # isolated side: J104, the pair, J102, T102 primary
    s.rect(14, 118, 202, 244, rx=10, fill="none", stroke=ISO, sw=1.4, dash="6 5")
    s.lines(20, 382, ["isolated: no link", "to board GND"], size=12, color=ISO,
            step=15)
    s.el.append(f'<circle cx="40" cy="200" r="13" fill="#ffffff" stroke="{INK}" '
                f'stroke-width="2"/>')
    s.el.append(f'<circle cx="40" cy="200" r="3.5" fill="{INK}"/>')
    s.text(22, 164, "J104", weight="600")
    s.text(22, 180, "panel RCA", size=12, color=MUTED)
    s.wire((40, 213), (40, 280), (62, 280), (72, 252), net=INK)
    s.wire((40, 200), (62, 200), (72, 228))
    twisted(s, 72, 104, 228, 252, n=3)
    s.wire((104, 228), (112, 200), (118, 200))
    s.wire((104, 252), (112, 280), (118, 280), net=INK)
    t = terminal(s, 118, 200, 280, "J102", "", label="below")
    s.text(136, 338, "screw terminal", size=12, anchor="middle", color=MUTED)
    s.wire(t["r"][0], (186, 200))
    s.wire(t["r"][1], (186, 280), net=INK)
    pt, pb, st, sb = transformer(s, 186, 240, "T102", "1:1, as T101",
                                 label_x=216, label_y=400, nums_out=True)
    # secondary: R103 across it, lower end to board GND
    s.wire(st, (306, 200))
    s.dot(306, 200)
    s.wire((306, 200), (306, 210))
    s.resistor(306, 210, "R103", "75 Ω", v=True, side="left")
    s.wire((306, 270), (306, 280), net=GND)
    s.wire(sb, (306, 280), net=GND)
    s.dot(306, 280, GND)
    s.ground(306, 280)
    s.wire((306, 200), (320, 200))
    s.capacitor(320, 200, "C104", "100 nF")
    s.wire((360, 200), (560, 200))
    s.dot(380, 200)
    s.label(470, 190, "IN+")
    # bias R104 from IN+ down to VREF
    s.wire((380, 200), (380, 290))
    s.resistor(380, 290, "R104", "10 kΩ", v=True, side="left")
    s.wire((380, 350), (380, 470), (440, 470))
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
    s.label(410, 462, "VREF")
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

    vx = 625
    s.wire((vx, edge(vx, True)), (vx, 140), net=PWR)
    s.power(vx, 140)
    s.text(vx + 6, 172, "4 V+", size=12, color=MUTED)
    s.dot(vx, 150, PWR)
    s.wire((vx, 150), (720, 150), net=PWR)
    s.capacitor(720, 150, "C107", "100 nF", v=True, net=GND)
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
    j = hdr(s, 760, 196, 120, 260,
            [(230, "J2-3", "D8", "PIN_J13"), (340, "J2-12", "3.3 V", ""),
             (410, "J2-11", "GND", "")],
            title=("MAX1000", "MKR J2"), title_y=286, side="l")
    s.text(678, 222, "5 OUT", size=12, color=MUTED)
    s.wire((xa, 230), j["J2-3"])
    s.power(696, 340)
    s.wire(j["J2-12"], (696, 340), net=PWR)
    s.wire(j["J2-11"], (696, 410), net=GND)
    s.ground(696, 410)
    y = s.note(24, 566, 852, [
        "T102 (required if the input is built; same part as T101) keeps the source's "
        "ground off the board, as T101 does for the output (TI DIX4192 Figure 73a). "
        "R103 terminates the line on the secondary.",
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
            s.wire((x, y), (x + 36, y), net="#8c959f", w=7)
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


def overview_test():
    s = Sheet("overview-test", 900, 600, "Test setup now (hardware-in-the-loop)",
              "Test bed PC plays and records S/PDIF; the MAX1000 with its optical "
              "daughter board and carrier sits in the loop.")
    box(s, 24, 80, 250, 330, "Test bed PC", "Debian, reached over ssh", fill=FILL)
    s.rect(40, 132, 218, 160, rx=8, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(54, 154, "ESI Juli@ (PCI)", size=13.5, weight="600")
    s.text(54, 171, "48 kHz; clock mode: see text", size=12, color=MUTED)
    for py, t in ((200, "optical out (48 kHz)"), (235, "coax out (unused)"),
                  (270, "coax in (RCA)")):
        s.text(244, py + 4.5, t, size=12.5, anchor="end")
        s.rect(252, py - 6, 12, 12, rx=2, fill=INK, stroke=INK, sw=1)
    s.rect(40, 312, 218, 84, rx=8, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(54, 334, "VIA VT1708S (onboard)", size=13.5, weight="600")
    s.text(54, 351, "own crystal, no input", size=12, color=MUTED)
    s.text(244, 379.5, "optical out (44.1–192k)", size=12.5, anchor="end")
    s.rect(252, 369, 12, 12, rx=2, fill=INK, stroke=INK, sw=1)

    # optical daughter board
    box(s, 340, 80, 220, 170, "Optical daughter board", "on J6 via ribbon W201",
        fill=FILL)
    chip(s, 360, 130, 180, 44, "U201 PLR135", "optical receiver")
    chip(s, 360, 190, 180, 44, "U202 PLT133", "optical transmitter")
    # carrier
    box(s, 340, 296, 220, 174, "Carrier (perfboard)", "MAX1000 plugs in on J1 / J2",
        fill=FILL)
    chip(s, 360, 346, 180, 44, "R101 C102 R102 T101", "coax out, isolated")
    chip(s, 360, 406, 180, 44, "TP101 / TP102", "self-test scope point")

    # fibres into U201
    s.fibre((264, 200), (300, 200), (300, 146), (356, 146))
    s.fibre((264, 375), (316, 375), (316, 160), (356, 160))
    s.text(286, 334, "or", size=12, color=MUTED)
    # coax: J103 (panel) to the Juli@ coax in, drawn over the fibre
    s.wire((360, 368), (330, 368), (330, 284), (280, 284), (280, 270), (270, 270),
           net=SIG, w=3, arrow=True)
    s.text(296, 298, "coax", size=12, color=MUTED, halo="#ffffff")
    s.lines(332, 440, ["J101 → panel", "RCA J103"], size=12, anchor="end",
            color=MUTED, step=15)
    # U202 optical out
    s.fibre((540, 212), (590, 212), (590, 268))
    s.lines(580, 262, ["optical out: loop back", "into U201, or a soundbar"],
            size=12, anchor="end", color=MUTED, step=15)

    box(s, 660, 80, 216, 390, "Arrow MAX1000", None, fill=FILL)
    s.text(746, 122, "10M08 FPGA, 12 MHz", size=12, color=MUTED)
    hdr_strip(s, 660, 130, 120, "J6",
              [(146, "1", "spdif_in", SIG), (168, "4", "spdif_opt", SIG),
               (198, "5", "GND", GND), (220, "6", "3.3 V", PWR)])
    hdr_strip(s, 660, 330, 120, "J2",
              [(368, "9", "spdif_out", SIG), (390, "11", "GND", GND),
               (428, "4", "test_out", SIG)])
    # ribbon W201
    s.wire((560, 176), (660, 176), net="#8c959f", w=8)
    s.text(610, 166, "W201", size=12, anchor="middle", color=MUTED)
    s.wire((660, 368), (544, 368), net=SIG, w=1.8, arrow=True)
    s.wire((660, 390), (560, 390), net=GND, w=1.8)
    s.wire((660, 428), (544, 428), net=SIG, w=1.8, arrow=True)

    box(s, 660, 500, 216, 64, "Windows dev PC", "Quartus, programming, self-test")
    s.wire((768, 470), (768, 500), net=GND, w=2.5)
    s.text(778, 490, "USB: JTAG + UART", size=12, color=MUTED)
    s.wire((660, 540), (149, 540), (149, 410), net=GND, w=2.5, dash="2 5")
    s.text(400, 533, "LAN (ssh)", size=12, color=MUTED)
    legend(s, 586, [("fibre", "TOSLINK fibre"), ("coax", "coax, isolated (T101)"),
                    ("wire", "short wire"), ("bus", "ribbon"), ("usb", "USB"),
                    ("lan", "LAN")])
    s.h = 604
    s.save()


def overview_final():
    s = Sheet("overview-final", 900, 640, "Final target (planned)",
              "S/PDIF receive, resampling (ASRC), EQ and transmit all in the FPGA, "
              "timed by an external 24.576 MHz oscillator.", badge="PLANNED")
    box(s, 24, 84, 150, 92, "Source", "TV, streamer, player")
    box(s, 24, 200, 150, 64, "Active speakers", "or AVR, optical in", tsize=13)
    box(s, 24, 330, 150, 64, "AVR / soundbar", "coax in", tsize=13)
    box(s, 24, 470, 150, 92, "Later", None, dash="6 5", stroke=MUTED)
    s.lines(38, 514, ["HDMI eARC (SiI9437)", "UMIK-1 + REW"], size=12, color=MUTED,
            step=16)

    box(s, 226, 84, 210, 172, "Optical daughter board", "on J6, ribbon W201",
        fill=FILL)
    chip(s, 246, 134, 170, 44, "U201 PLR135", "optical in")
    chip(s, 246, 194, 170, 44, "U202 PLT133", "optical out")
    box(s, 226, 280, 210, 290, "Carrier (perfboard)", "under the MAX1000, on J2",
        fill=FILL)
    chip(s, 246, 330, 170, 44, "coax out", "T101 → J103")
    chip(s, 246, 390, 170, 44, "coax in", "J104, T102, U103", dash="5 4")
    s.text(331, 450, "proposed", size=12, anchor="middle", color=WARN)
    chip(s, 246, 470, 170, 44, "X101 24.576 MHz", "low-jitter XO", dash="5 4")
    s.text(331, 530, "planned", size=12, anchor="middle", color=WARN)
    # outside links
    s.fibre((174, 150), (242, 150))
    s.fibre((242, 216), (178, 216))
    s.wire((242, 352), (178, 352), net=SIG, w=3, arrow=True)
    # source coax: hops over the two fibres and the coax out (r = 7)
    d = "M174,120 L200,120"
    for hy in (150, 216, 352):
        d += f" L200,{hy - 7} a7,7 0 0 1 0,14"
    d += " L200,412 L242,412"
    s.el.append(f'<path d="{d}" fill="none" stroke="{SIG}" stroke-width="3" '
                f'stroke-linejoin="round" stroke-linecap="round" '
                f'marker-end="url(#as)"/>')
    s.text(206, 300, "coax", size=12, color=MUTED, halo=FILL)

    box(s, 496, 84, 380, 486, "Arrow MAX1000", None, fill="#ffffff")
    s.text(620, 107, "10M08 FPGA", size=12, color=MUTED)
    hdr_strip(s, 496, 134, 104, "J6",
              [(156, "1", "", SIG), (216, "4", "", SIG)])
    hdr_strip(s, 496, 330, 104, "J2",
              [(352, "9", "", SIG), (412, "3", "", SIG)])
    hdr_strip(s, 496, 470, 44, "J1", [(492, "12", "", SIG)])
    s.wire((436, 186), (496, 186), net="#8c959f", w=8)
    s.text(466, 176, "W201", size=11.5, anchor="middle", color=MUTED)
    s.wire((416, 352), (496, 352), net=SIG, w=1.8)
    arrow_on(s, 456, 352, "left")
    s.wire((416, 412), (496, 412), net=SIG, w=1.8)
    arrow_on(s, 456, 412, "right")
    s.wire((416, 492), (496, 492), net=SIG, w=1.8)
    arrow_on(s, 456, 492, "right")
    s.text(456, 484, "D3", size=11.5, anchor="middle", color=MUTED)
    stages = ["S/PDIF receiver", "ASRC (resampler)", "EQ (IIR / FIR)",
              "S/PDIF transmitter"]
    ys = [150 + 70 * i for i in range(4)]
    for t, y in zip(stages, ys):
        chip(s, 640, y, 170, 40, t, fill=FILL)
    for y in ys[:-1]:
        s.wire((725, y + 40), (725, y + 66), net=SIG, w=1.8, arrow=True)
    yr, yt = ys[0] + 20, ys[3] + 20
    # into the receiver: J6-1 (optical), J2-3 (coax, proposed)
    xi, xo = 626, 612                 # receiver riser, transmitter fan-out
    s.wire((548, 156), (xi, 156), (xi, yr), (636, yr), net=SIG, w=1.8, arrow=True)
    s.el.append(f'<path d="M548,412 L{xi},412 L{xi},{yt + 6} a6,6 0 0 0 0,-12 '
                f'L{xi},{yr}" fill="none" stroke="{SIG}" stroke-width="1.8" '
                f'stroke-linejoin="round" stroke-linecap="round"/>')
    s.dot(xi, yr)
    s.lines(552, 146, ["spdif_in"], size=11.5, color=MUTED)
    s.lines(552, 402, ["coax in"], size=11.5, color=MUTED)
    # out of the transmitter: J6-4 and J2-9
    s.wire((640, yt), (xo, yt), (xo, 216), (552, 216), net=SIG, w=1.8, arrow=True)
    s.wire((xo, yt), (xo, 352), (552, 352), net=SIG, w=1.8, arrow=True)
    s.dot(xo, yt)
    s.lines(552, 206, ["spdif_opt"], size=11.5, color=MUTED)
    s.lines(552, 342, ["spdif_out"], size=11.5, color=MUTED)
    # clock from X101 (D3, CLK1p) to the transmitter and the PLL
    s.wire((548, 492), (725, 492), (725, ys[3] + 44), net=SIG, w=1.8, arrow=True)
    s.lines(735, 470, ["clock: output register", "and PLL (× 4)"], size=11.5,
            color=MUTED, step=14)
    y = s.para(24, 596, [
        "Clock plan (not built): X101 on D3, a dedicated clock input, times the "
        "S/PDIF output directly; the PLL makes the core clock from it (× 4 = "
        "98.304 MHz = 2048 × 48 kHz). Today everything runs from the board's 12 MHz "
        "through the PLL."], 852)
    legend(s, y + 8, [("fibre", "TOSLINK fibre"), ("coax", "coax (isolated)"),
                      ("wire", "short wire"), ("bus", "ribbon")])
    s.h = round(y + 30)
    s.save()


if __name__ == "__main__":
    for f in (mkr_header, mkr_carrier, pmod_header, optical_board, overview_test,
              overview_final, optical_in, optical_out, coax_out, coax_in):
        f()
    for p in sorted(OUT.glob("*.svg")):         # no stale drawing survives
        if p.name not in WRITTEN:
            p.unlink()
            print("deleted", p.name)
    print("wrote", ", ".join(sorted(WRITTEN)))
