"""Shared drawing kit for the diagrams under docs/img/ (cmoda7-wiring, daughter-boards,
control-board, power-supply, system: each folder's make_svgs.py).

Standard library only. A folder's script sets the output folder with start(), draws
its sheets with Sheet, and calls finish(), which deletes any other .svg in that
folder so no stale drawing survives a rename. Colours: dark ink for symbols, blue
for signal nets, red for supplies, grey for ground, amber only for "planned /
unverified" marks. Every sheet sits on a white card with rounded corners, so it
stays legible in dark-mode Markdown viewers.
"""

import re
import textwrap
from pathlib import Path
from xml.sax.saxutils import escape

OUT = None           # set by start()
WRITTEN = set()      # names of the SVGs written by this run


def start(folder):
    global OUT
    OUT = Path(folder).resolve()


def finish():
    for p in sorted(OUT.glob("*.svg")):         # no stale drawing survives
        if p.name not in WRITTEN:
            p.unlink()
            print("deleted", p.name)
    print("wrote", ", ".join(sorted(WRITTEN)))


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


# Pads: header pins and module pads, coloured by kind
DNC = "#8250df"      # do not connect
# kind: (stroke / text colour, pad fill)
KINDS = {"sig": (SIG, "#ddf4ff"), "pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
         "self": (INK, INK), "prop": (WARN, WARN_BG),
         "dnc": (DNC, "#fbefff"), "free": (MUTED, "#ffffff")}


def pad(s, cx, cy, kind, square, r=9, num=None, size=10):
    c, bg = KINDS[kind]
    if square:
        s.rect(cx - r, cy - r, 2 * r, 2 * r, rx=1.5, fill=bg, stroke=c, sw=2)
    else:
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{bg}" stroke="{c}" '
                    f'stroke-width="2"/>')
    if num is not None:
        s.text(cx, cy + size * 0.36, str(num), size=size, anchor="middle",
               weight="700", color="#ffffff" if kind == "self" else INK)


# Block diagrams: a container with its title at the top left, and a small block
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
