"""Draw the daughter-board diagrams for docs/optical-board.md, docs/coax-board.md and
docs/daughter-board-port.md as SVG files.

Standard library only. Run from the repo root:

    uv run python docs/img/daughter-boards/make_svgs.py

Shared drawing kit: docs/img/svgkit.py (also used by docs/img/cmoda7-wiring/ and
docs/img/control-board/). Every drawing sits on a white card with rounded corners, so
it stays legible in dark-mode Markdown viewers. Colours: dark ink for symbols, blue for
signal nets, red for 3.3 V, grey for ground, amber only for "planned / unverified"
marks. Running the script rewrites every drawing and deletes any other .svg in this
folder, so no stale drawing survives a rename. Edit the script, not the SVGs.

Designators: the optical board and its cable are 2xx (W201, J201, U201, ...), the coax
board and its cable 3xx (W301, J301, T301, ...). (Until 2026-12-02 the coax parts were
1xx, on a carrier under the first host board; the old numbers are in git history.)

Host: the Digilent Cmod A7-35T (docs/cmoda7-wiring.md). The optical board is on Pmod
JA's upper row through W201: JA-1 spdif_in1 (G17), JA-3 spdif_out1 (N18), JA-5 GND,
JA-6 3.3 V; every JA signal pin passes a 200 ohm series resistor on the Cmod. The coax
board is on DIP pins 21 (spdif_in2, N1) and 22 (spdif_out2, N2), which have none,
through W301, whose host end is four single contacts in the breadboard: GND from the
rail fed by DIP pin 25, 3.3 V from the row of DIP pin 15 (fed from JA-12). Input 1 =
the optical board, input 2 = the coax board, input 3 = the internal test-signal
generator; both outputs always carry the same stream.

Drawings: optical-board, coax-board, optical-io, coax-out, coax-in.

Text is laid out for fonts as wide as Verdana / DejaVu Sans: long lines are wrapped by
para() and note(), and badges are sized generously.
"""

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import svgkit  # noqa: E402  (docs/img/svgkit.py: Sheet, colours, pads)
from svgkit import (BORDER, DNC, FILL, GND, INK, ISO, MUTED, PWR, SIG,  # noqa: E402
                    STUB, WARN, WARN_BG, Sheet)

svgkit.start(Path(__file__).resolve().parent)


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

    The stub label (e.g. "J301-3") is written on the stub, the name inside the
    box, and the grey line (e.g. "DIP 22 · N2") under the name; a tuple of grey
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


# ---------------------------------------------------------------------------
# Daughter boards: cables, pin mapping, layouts
# ---------------------------------------------------------------------------
NETCOL = {"sig": (SIG, "#ddf4ff"), "pwr": (PWR, "#ffebe9"), "gnd": (GND, "#eaeef2"),
          "free": (MUTED, "#ffffff")}
# port position -> kind (the same on J201 and on J301)
POS_KIND = {1: "sig", 3: "sig", 5: "gnd", 6: "pwr"}
# Pmod JA's upper row on the Cmod A7: position n = JA-n (FPGA ball; the signal pins
# pass a 200 ohm series resistor on the Cmod)
JA_FPGA = {1: "G17", 2: "G19", 3: "N18", 4: "L18"}
CMOD, CMOD_EDGE, CMOD_TEXT = "#eef6ee", "#8fb996", "#3d7a46"   # Cmod A7 PCB
BOARD, BOARD_EDGE, HOLE = "#f7f1e1", "#c9b98f", "#d8cba6"
KK_BODY, KK_WALL = "#2d333b", "#8c959f"   # KK 254 header body, friction-lock wall
# cable wire colours (our choice): pair A = position 1 yellow + 5 black,
# pair B = position 3 blue + 6 red
YEL, BLK, BLU, RED = "#f2c200", "#24292f", "#0969da", "#cf222e"
WIRE_COL = {1: YEL, 3: BLU, 5: BLK, 6: RED}
WIRE_NAME = {1: "yellow (A)", 3: "blue (B)", 5: "black (A)", 6: "red (B)"}
PAIRS = ((-4.5, YEL, BLK, 22), (4.5, BLU, RED, 30))     # (offset, a, b, lay)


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


def kk_side(s, ref, row_in):
    """The board end of the optical board's cable, side view: the KK housing on the
    board's vertical header (friction-lock wall), the board and its two modules."""
    s.rect(560, 266, 310, 10, rx=2, fill=HOLE, stroke="#b0a070", sw=1.2)
    for x in (640, 656, 672):
        s.wire((x, 236), (x, 252), net="#8c959f", w=2.5)
    s.rect(620, 252, 72, 14, rx=1, fill=KK_BODY, stroke=KK_BODY, sw=1)
    s.rect(620, 214, 7, 38, rx=1, fill=KK_BODY, stroke=KK_BODY, sw=1)
    s.rect(630, 206, 58, 38, rx=3, fill="#d0d7de", stroke=INK, sw=1.4)
    s.el.append(f'<path d="M630,218 L626,224 L630,230 z" fill="{INK}"/>')  # ramp
    s.text(659, 230, f"IN {row_in}", size=11.5, anchor="middle", weight="700")
    for x0 in (735, 800):
        s.rect(x0, 236, 52, 30, rx=3, fill="#eaeef2", stroke=INK, sw=1.4)
        s.rect(x0 + 52, 243, 10, 16, rx=2, fill="#d0d7de", stroke=INK, sw=1.2)
    s.text(800, 228, "U202, U201: ports face out →", size=12, anchor="middle",
           color=MUTED)
    s.lines(576, 294, [f"{ref}: Molex KK 254 header;",
                       f"housing labelled IN {row_in}:", "polarized, friction lock"],
            size=12, color=MUTED, step=15)
    s.lines(800, 294, ["daughter board", "(perfboard)"], size=12, color=MUTED,
            step=15)


def cable_side_ja(s):
    """Section 1 of the optical board: the Cmod A7's Pmod JA -> W201's 1 x 6 crimp
    housing in the upper row -> two twisted pairs -> KK housing on J201, side view.
    JA's lower row carries only the wire on JA-12 (X501's 3.3 V tap)."""
    head(s, 98, "1. The cable, side view (not to scale)")
    s.rect(30, 196, 128, 10, rx=2, fill="#8fb996", stroke="#3d7a46", sw=1.2)
    s.rect(150, 156, 52, 40, rx=3, fill="#2d333b", stroke="#2d333b")
    s.text(166, 181, "JA", size=12, anchor="middle", color="#ffffff", weight="600")
    yu, yl = 168, 185                           # upper row (W201), lower row
    s.wire((184, yu), (206, yu), net="#8c959f", w=3)         # male pins in JA
    s.rect(204, yu - 8, 42, 16, rx=2, fill="#d0d7de", stroke=INK, sw=1.4)
    # lower row: a single contact on JA-12, its wire to X501 (the 3.3 V tap)
    s.wire((184, yl), (206, yl), net="#8c959f", w=3)
    s.rect(204, yl - 6, 12, 12, rx=2, fill="#d0d7de", stroke=INK, sw=1.2)
    s.wire((216, yl), (268, yl), net=PWR, w=2)
    s.wire((268, yl), (284, yl), net=PWR, w=2, dash="3 3")
    twisted_cable(s, [(246, yu), (300, yu), (300, 124), (656, 124), (656, 206)])
    kk_side(s, "J201", 1)
    s.text(320, 146, "W201: two twisted pairs, 100 mm (≤ 150 mm)", size=12.5,
           weight="600")
    for y, (ca, cb), txt in (
            (164, (YEL, BLK), "pair A: position 1 (spdif_in1) + 5 (GND)"),
            (181, (BLU, RED), "pair B: position 3 (spdif_out1) + 6 (3.3 V)")):
        cwire(s, [(320, y - 4), (334, y - 4)], ca, w=3)
        cwire(s, [(338, y - 4), (352, y - 4)], cb, w=3)
        s.text(360, y, txt, size=12, color=MUTED)
    s.text(320, 198, "pair the wires right at each housing", size=12, color=MUTED)
    s.lines(30, 240, ["Cmod A7,", "JA end"], size=12, color=MUTED, step=15)
    s.lines(126, 240, ["JA (female,", "2 rows)"], size=12, color=MUTED, step=15)
    s.text(206, 216, "upper row: W201 (optical board)", size=12, weight="600")
    s.text(206, 231, "lower row: only a wire on JA-12 (3.3 V to X501)", size=12,
           color=MUTED)
    s.lines(206, 262, ["1 × 6 crimp housing, male pins,",
                       "position 1 on JA-1 (marked)"], size=12, color=MUTED, step=15)


def kk_view(s, ref, sub, y0, cx=670):
    """The board's KK header seen from above, centred on cx."""
    dx = cx - 670
    s.text(cx, y0 + 32, f"{ref} seen from above", size=13, anchor="middle",
           weight="600")
    s.text(cx, y0 + 49, sub, size=12, anchor="middle", color=MUTED)
    s.rect(540 + dx, y0 + 64, 260, 80, rx=4, fill=KK_BODY, stroke=KK_BODY)
    s.rect(540 + dx, y0 + 132, 260, 12, rx=2, fill=KK_WALL, stroke=KK_WALL)
    for i in range(6):
        pos = 6 - i
        x, y = 560 + dx + i * 44, y0 + 102
        if pos in POS_KIND:
            col, bg = NETCOL[POS_KIND[pos]]
        else:                   # a real header pin, wired to nothing
            col, bg = INK, "#ffffff"
            s.text(x, y - 20, "n.c.", size=11, anchor="middle", color="#ffffff")
        if pos == 1:
            s.el.append(f'<rect x="{x - 13}" y="{y - 13}" width="26" height="26" '
                        f'rx="2" fill="{bg}" stroke="{col}" stroke-width="2.2"/>')
        else:
            s.el.append(f'<circle cx="{x}" cy="{y}" r="13" fill="{bg}" '
                        f'stroke="{col}" stroke-width="2.2"/>')
        s.text(x, y + 4.5, str(pos), size=12, anchor="middle", color=INK,
               weight="700")
    s.text(cx, y0 + 162, "grey: friction-lock wall, on the board-edge side",
           size=12, anchor="middle", color=MUTED)
    s.text(cx, y0 + 182, "the KK housing fits one way (its ramp against the wall)",
           size=12, anchor="middle", color=MUTED)
    s.text(cx, y0 + 199, f"{ref} pin n = position n; pin 1 square, at the right",
           size=12, anchor="middle", color=MUTED)


def legend_row(s, y, items, x=56):
    """Pad legend: (kind, text); kinds from NETCOL plus 'empty', 'nc', 'wire'."""
    for kind, t in items:
        if kind == "empty":
            s.el.append(f'<circle cx="{x + 9}" cy="{y}" r="8" fill="#ffffff" '
                        f'stroke="{MUTED}" stroke-width="1.4" stroke-dasharray="3 2"/>')
        elif kind == "nc":
            s.el.append(f'<circle cx="{x + 9}" cy="{y}" r="8" fill="#ffffff" '
                        f'stroke="{INK}" stroke-width="2.2"/>')
        else:
            col, bg = NETCOL[kind]
            s.el.append(f'<circle cx="{x + 9}" cy="{y}" r="8" fill="{bg}" '
                        f'stroke="{col}" stroke-width="2.2"/>')
        s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
        x += 40 + len(t) * 6.6


def end_views_ja(s, y0=352):
    """Section 2 of the optical board: JA from outside with W201's housing in the
    upper row, and J201 from above."""
    head(s, y0, "2. End views: position 1 at the right, at both ends")
    s.text(230, y0 + 32, "JA seen from outside", size=13, anchor="middle",
           weight="600")
    s.text(230, y0 + 49, "(Cmod A7 component side up)", size=12, anchor="middle",
           color=MUTED)
    s.rect(96, y0 + 64, 280, 96, rx=6, fill="#2d333b", stroke="#2d333b")
    # upper row: W201's housing, positions 6 .. 1 on JA-6 .. JA-1
    y = y0 + 92
    s.rect(108, y - 17, 248, 34, rx=5, fill="#d0d7de", stroke="#ffffff", sw=2.2)
    for i in range(6):
        pos = 6 - i
        x = 130 + i * 41
        if pos in POS_KIND:
            col, bg = NETCOL[POS_KIND[pos]]
            s.el.append(f'<circle cx="{x}" cy="{y}" r="13" fill="{bg}" '
                        f'stroke="{col}" stroke-width="2.2"/>')
        else:
            s.el.append(f'<circle cx="{x}" cy="{y}" r="13" fill="#ffffff" '
                        f'stroke="{MUTED}" stroke-width="1.4" '
                        f'stroke-dasharray="3 2"/>')
        s.text(x, y + 4.5, str(pos), size=12, anchor="middle", color=INK,
               weight="700")
    s.el.append(f'<path d="M361,{y + 5} L371,{y + 5} L366,{y - 5} z" '
                f'fill="#ffffff"/>')
    s.text(88, y - 1, "upper row", size=12.5, anchor="end", weight="600")
    s.text(88, y + 14, "W201", size=11.5, anchor="end", color=MUTED)
    # lower row: JA-12 .. JA-7; only JA-12 carries a wire (X501's 3.3 V tap)
    y = y0 + 132
    for i in range(6):
        n = 12 - i
        x = 130 + i * 41
        if n == 12:
            s.el.append(f'<circle cx="{x}" cy="{y}" r="13" fill="#ffebe9" '
                        f'stroke="{PWR}" stroke-width="2.2"/>')
        else:
            s.el.append(f'<circle cx="{x}" cy="{y}" r="13" fill="#8c959f" '
                        f'stroke="#d0d7de" stroke-width="1.2" '
                        f'stroke-dasharray="4 3"/>')
        s.text(x, y + 4.5, str(n), size=12, anchor="middle", color=INK,
               weight="700")
    s.text(88, y - 1, "lower row", size=12.5, anchor="end", color=MUTED)
    s.text(88, y + 14, "JA-12 wire", size=11.5, anchor="end", color=MUTED)
    s.text(236, y0 + 182, "▲ = position 1 (JA-1); dashed = no contact (2, 4, 7–11)",
           size=12, anchor="middle", color=MUTED)
    s.text(236, y0 + 199, "mark position 1: nothing keys JA (pin 1 from Digilent's "
           "drawing)", size=12, anchor="middle", color=WARN)
    kk_view(s, "J201", "(ports away from you)", y0)
    legend_row(s, y0 + 232, (("sig", "S/PDIF in (1), out (3)"), ("gnd", "GND (5)"),
                             ("pwr", "3.3 V (6)"), ("empty", "housing: empty (2, 4)"),
                             ("nc", "header: n.c. (2, 4)")))


# The Cmod A7's left-hand DIP pins on the breadboard (top view, JA up), rows 14..24:
# (pin, label, kind); kind picks the strip's colour.
DIP_ROWS = [(14, "14", "free"), (15, "15 · AIN15: 3.3 V tap", "pwr"),
            (16, "16 · AIN16", "free"), (17, "17", "free"),
            (18, "18 · clk50m ← X501", "free"), (19, "19", "free"), (20, "20", "free"),
            (21, "21 · spdif_in2 (N1)", "sig"), (22, "22 · spdif_out2 (N2)", "sig"),
            (23, "23 · keep its row empty", "warn"), (24, "24 · VU, 5 V", "dnc")]
STRIP = {"free": (BORDER, "#f6f8fa"), "pwr": (PWR, "#ffebe9"), "sig": (SIG, "#ddf4ff"),
         "warn": (WARN, WARN_BG), "dnc": (DNC, "#fbefff")}


def cable_breadboard(s):
    """Section 1 of the coax board: W301 from J301 to its four single contacts in
    the breadboard beside the Cmod A7's left-hand DIP pins (top view, not to scale).
    """
    head(s, 98, "1. The cable: J301 to the breadboard beside the Cmod A7 (top view, "
         "not to scale)")

    def ry(p):                                  # breadboard row of DIP pin p
        return 150 + (p - 14) * 20

    holes = (578, 596, 614, 632, 650)           # free holes; the Cmod's pin at 684
    xr = 548                                     # GND rail
    # Cmod A7 body, its left-hand pins and the row labels
    s.rect(684, 134, 196, 230, rx=8, fill=CMOD, stroke=CMOD_EDGE, sw=1.5)
    s.rect(xr - 7, 138, 14, 230, rx=3, fill="#eaeef2", stroke=GND, sw=1.2)
    for p, lab, kind in DIP_ROWS:
        y = ry(p)
        col, bg = STRIP[kind]
        s.rect(568, y - 6, 122, 12, rx=3, fill=bg, stroke=col, sw=1.1,
               dash="4 3" if kind == "warn" else None)
        for x in holes:
            s.el.append(f'<circle cx="{x}" cy="{y}" r="2.2" fill="{MUTED}"/>')
        s.el.append(f'<circle cx="{xr}" cy="{y}" r="2.2" fill="{MUTED}"/>')
        s.rect(679, y - 5, 10, 10, rx=1.5, fill="#ffffff", stroke=INK, sw=1.4)
        tc = {"free": CMOD_TEXT, "pwr": PWR, "sig": SIG, "warn": WARN,
              "dnc": DNC}[kind]
        s.text(696, y + 4.5, lab, size=11.5, color=tc,
               weight="normal" if kind == "free" else "600")
    # DIP pin 25 (GND) at the bottom of the right-hand side: it feeds the rail
    s.wire((xr, 368), (xr, 378), (888, 378), (888, 352), (880, 352), net=GND, w=2)
    s.text(872, 356, "25 · GND", size=11.5, anchor="end", color=GND, weight="600")
    s.text(xr - 12, 373, "GND rail", size=11.5, anchor="end", color=GND,
           weight="600")
    s.text(880, 396, "Cmod A7, top view (JA up): left-hand pins 14–24", size=12,
           anchor="end", color=CMOD_TEXT)
    # X501 (oscillator, cmoda7-wiring.md): pins 8 and 5 in rows 15 and 18, 1 and 4
    # in the rail
    s.rect(xr - 7, ry(15) - 9, 44, ry(18) - ry(15) + 18, rx=3, fill="none",
           stroke=MUTED, sw=1.2, dash="4 3")
    s.text(xr - 12, (ry(15) + ry(18)) / 2 + 4, "X501", size=11, anchor="end",
           color=MUTED, weight="600")
    # the JA-12 wire into row 15 (the 3.3 V tap)
    s.wire((650, 118), (650, ry(15)), net=PWR, w=2)
    s.dot(650, ry(15), PWR)
    s.text(656, 124, "from JA-12 (3.3 V)", size=11.5, color=PWR)

    # left: the coax board, the cable, and notes
    s.rect(30, 226, 200, 68, rx=8, fill=FILL, stroke=INK, sw=1.4)
    s.text(44, 250, "coax board", size=13, weight="600")
    s.text(44, 268, "J301: KK 254 housing", size=12, color=MUTED)
    s.text(44, 284, "labelled IN 2", size=12, color=MUTED)
    s.text(30, 140, "W301: two twisted pairs, 100 mm (≤ 150 mm)", size=12.5,
           weight="600")
    for y, (ca, cb), txt in (
            (160, (YEL, BLK), "pair A: position 1 (spdif_in2) + 5 (GND)"),
            (178, (BLU, RED), "pair B: position 3 (spdif_out2) + 6 (3.3 V)")):
        cwire(s, [(30, y - 4), (44, y - 4)], ca, w=3)
        cwire(s, [(48, y - 4), (62, y - 4)], cb, w=3)
        s.text(70, y, txt, size=12, color=MUTED)
    s.text(30, 196, "the pairs stay twisted up to the breadboard", size=12,
           color=MUTED)
    yc = 260
    pairs = ((-4.5, BLU, RED, 30), (4.5, BLK, YEL, 22))
    twisted_cable(s, [(230, yc), (470, yc)], pairs, lead=14)
    # fan-out to the four contacts (one crossing: blue over yellow, hopped)
    yr_, yb_, yy_, yk_ = yc - 6.7, yc - 2.3, yc + 2.3, yc + 6.7
    cwire(s, [(470, yr_), (480, yr_), (480, 132), (614, 132), (614, ry(15))], RED)
    cwire(s, [(470, yk_), (490, yk_), (490, 330), (xr, 330)], BLK)
    cwire(s, [(470, yy_), (500, yy_), (500, ry(21))], YEL)
    for col, w in ((SIG, 3.6), (YEL, 1.8)):    # yellow hops blue and the rail
        hop_rail(s, ry(21), 500, 614, [510, xr], col, r=4, w=w)
    cwire(s, [(470, yb_), (510, yb_), (510, ry(22))], BLU)
    hop_rail(s, ry(22), 510, 614, [xr], BLU, r=4, w=1.8)
    for x, y in ((614, ry(15)), (614, ry(21)), (614, ry(22)), (xr, 330)):
        s.rect(x - 5, y - 5, 10, 10, rx=1.5, fill="#2d333b", stroke="#2d333b", sw=1)
    s.lines(30, 322, ["W301's host end: four single contacts in the",
                      "breadboard (planned: 1 × 1 housings;",
                      "cmoda7-wiring.md, section 4). Row 23 stays",
                      "empty: it lies between the output (22) and",
                      "VU (24, 5 V)."], size=12, color=MUTED, step=15)


def coax_ends(s, y0):
    """Section 2 of the coax board: where each position lands, and J301 from
    above."""
    head(s, y0, "2. The ends: W301's contacts and J301")
    s.text(230, y0 + 32, "W301's host end (breadboard)", size=13, anchor="middle",
           weight="600")
    s.text(230, y0 + 49, "one single contact per wire", size=12, anchor="middle",
           color=MUTED)
    rows = ((1, "row of DIP pin 21: spdif_in2"), (3, "row of DIP pin 22: spdif_out2"),
            (5, "GND rail (fed from DIP pin 25)"),
            (6, "row of DIP pin 15: 3.3 V (JA-12)"))
    for k, (pos, t) in enumerate(rows):
        y = y0 + 82 + k * 24
        cwire(s, [(56, y - 4), (76, y - 4)], WIRE_COL[pos], w=3)
        col = NETCOL[POS_KIND[pos]][0]
        s.text(84, y, f"{pos} →", size=12.5, color=col, weight="600")
        s.text(116, y, t, size=12.5, color=INK)
    s.text(56, y0 + 82 + 4 * 24, "positions 2 and 4: no wire, no contact", size=12,
           color=MUTED)
    s.text(56, y0 + 199, "check every contact's row before power", size=12,
           color=WARN)
    kk_view(s, "J301", "(terminals away from you)", y0)
    legend_row(s, y0 + 232, (("sig", "S/PDIF in (1), out (3)"), ("gnd", "GND (5)"),
                             ("pwr", "3.3 V (6)"), ("nc", "header: n.c. (2, 4)")))


def map_table(s, x0, y0, ref, host_title, host, uses, foot, w=852):
    """Position-to-pin table for one board. host: {position: text}. Returns the
    bottom y."""
    cols = [x0 + d for d in (0, 52, 262, 396, 482)]
    idx = len(s.el)
    for x, t in zip(cols, ("pos.", host_title, "wire", ref, "use")):
        s.text(x, y0, t, size=12.5, weight="600")
    for k in range(1, 7):
        y = y0 + 22 + (k - 1) * 21
        kind = POS_KIND.get(k, "free")
        col = NETCOL[kind][0]
        bold = "600" if kind != "free" else "normal"
        s.text(cols[0], y, str(k), size=12, color=col, weight=bold)
        s.text(cols[1], y, host[k], size=12, color=col, weight=bold)
        if k in WIRE_COL:
            cwire(s, [(cols[2], y - 4), (cols[2] + 18, y - 4)], WIRE_COL[k], w=3)
            s.text(cols[2] + 26, y, WIRE_NAME[k], size=12, color=MUTED)
        else:
            s.text(cols[2], y, "– (no contact)", size=12, color=MUTED)
        s.text(cols[3], y, f"{ref}-{k}", size=12, color=col, weight=bold)
        s.text(cols[4], y, uses[k], size=12, color=col if kind != "free" else MUTED)
    end = s.para(x0, y0 + 22 + 6 * 21 + 6, foot, w - 28, size=12, step=16)
    bottom = end - 16 + 14
    s.el.insert(idx, f'<rect x="{x0 - 12}" y="{y0 - 26}" width="{w}" '
                     f'height="{bottom - y0 + 26}" rx="8" fill="{FILL}" '
                     f'stroke="{BORDER}" stroke-width="1"/>')
    return bottom


def optical_board():
    s = Sheet("optical-board", 900, 1600,
              "Optical daughter board on the Cmod A7's Pmod JA (upper row)",
              "U201 (optical in) and U202 (optical out) on a small perfboard, joined "
              "to JA's upper row by the 6-way cable W201 (two twisted pairs).")
    cable_side_ja(s)
    end_views_ja(s)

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
    # modules (drawn under the wires): U201 FCR684205R and U202 FCR684205T share one
    # footprint (Cliff's datasheets, pp. 3 and 7). Pin row at PY; body 11.50 x 12.00,
    # its front 8.50 in front of the pins; snout 9.50 x 2.30; three 2.0 mm peg holes:
    # one 3.90 in front of the middle pin, two 2.10 behind the pin row, 9.20 apart
    PY = 24.13
    for cx in (8.89, 26.67):
        brect(cx - 5.75, PY - 3.5, cx + 5.75, PY + 8.5, rx=3, fill="#eaeef2",
              stroke=INK, sw=1.4)
        brect(cx - 4.75, PY + 8.5, cx + 4.75, PY + 10.8, rx=2, fill="#d0d7de",
              stroke=INK, sw=1.2)
        hole(cx, PY + 3.9, 2.0)
        for dx in (-4.6, 4.6):
            hole(cx + dx, PY - 2.1, 2.0)
    # fibres
    x, y = B(26.67, PY + 10.8)
    s.fibre((x, y - 44), (x, y - 4))
    s.text(x + 14, y - 26, "optical in", size=12, color=MUTED)
    x, y = B(8.89, PY + 10.8)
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
    w((6.35, 8.89), (6.35, PY), net=GND)                         # C203 -, U202
    w((26.67, 11.43), (26.67, PY), net=GND)
    # C203 + to J201-6; U202 supply from J201-6; U201 supply from J201-6 along
    # the board edge under J201 (solder side), up the right of J201 to L201
    # and on to U201 Vcc
    w((6.35, 6.35), (11.43, 6.35), net=PWR)
    w((11.43, 6.35), (8.89, 8.89), (8.89, PY), net=PWR)
    w((11.43, 6.35), (11.43, 1.27), (27.94, 1.27), (27.94, 12.74), (29.21, 13.97),
      net=PWR)
    w((29.21, 19.05), (29.21, PY), net=PWR)
    # spdif_out: J201-3 -> R201 -> U202 Vin; spdif_in: U201 Vout -> R202 -> J201-1
    w((19.05, 6.35), (19.05, 16.51), (11.43, 16.51), net=SIG)
    w((11.43, 19.05), (11.43, PY), net=SIG)
    w((24.13, 6.35), (24.13, 16.51), net=SIG)
    w((24.13, 19.05), (24.13, PY), net=SIG)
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
    for (x, y0, y1), ref in (((11.43, 16.51, 19.05), "R201"),
                             ((24.13, 16.51, 19.05), "R202")):
        brect(x - 0.8, y0 + 0.4, x + 0.8, y1 - 0.4, rx=2, fill="#ffffff", stroke=INK,
              sw=1.4)
        left = ref == "R202"                  # clear of U201's GND wire
        tx, ty = B(x - 1.3 if left else x + 1.3, (y0 + y1) / 2)
        s.text(tx, ty + 4, ref, size=11, weight="600", halo=BOARD,
               anchor="end" if left else "start")
    w((29.21, 13.97), (29.21, 19.05), net=PWR)                      # L201 leads
    brect(28.11, 14.44, 30.31, 18.58, rx=2, fill="#ffffff", stroke=INK, sw=1.4)
    tx, ty = B(30.7, 16.51)
    s.text(tx, ty + 4, "L201", size=11, weight="600", halo=BOARD)
    for (xa, xb, y), ref, dy in (((6.35, 8.89, PY), "C202", -12),
                                 ((24.13, 26.67, PY), "C204", -12),
                                 ((26.67, 29.21, PY), "C201", -12)):
        brect(xa + 0.4, y - 0.7, xb - 0.4, y + 0.7, rx=1, fill="none", stroke=INK,
              sw=1.3, dash="3 2")
        tx, ty = B((xa + xb) / 2, y)
        s.text(tx, ty + dy, ref, size=10.5, anchor="middle", weight="600",
               halo="#eaeef2")
    for (x, y), name, net in (((6.35, PY), "GND", GND), ((8.89, PY), "Vcc", PWR),
                              ((11.43, PY), "Vin", SIG), ((24.13, PY), "Vout", SIG),
                              ((26.67, PY), "GND", GND), ((29.21, PY), "Vcc", PWR)):
        cx, cy = B(x, y)
        s.el.append(f'<circle cx="{cx}" cy="{cy}" r="5" fill="#ffffff" '
                    f'stroke="{net}" stroke-width="2"/>')
        s.text(cx, cy + 17, name, size=9.5, anchor="middle", color=net,
               halo="#eaeef2")
    for cx, ref, name in ((8.89, "U202", "FCR684205T"), (26.67, "U201", "FCR684205R")):
        x, y = B(cx, 31.3)
        s.text(x, y, ref, size=12, anchor="middle", weight="600", halo="#eaeef2")
        s.text(x, y + 14, name, size=11, anchor="middle", color=MUTED, halo="#eaeef2")
    x, y = B(17.78, 0)
    s.text(x, y + 20, "about 36 × 30 mm (14 × 12 holes); wires on the solder side",
           size=12, anchor="middle", color=MUTED)
    s.text(x, y + 36, "dashed circles: drill (three M3 holes 3.2 mm, six "
           "peg holes 2.0 mm)", size=12, anchor="middle", color=MUTED)
    s.text(x, y + 52, "C201, C202, C204 on the solder side; J201 body approximate (check "
           "the part)", size=12, anchor="middle", color=WARN)
    s.text(x, y + 68, "the modules fit each other's holes: never swap them", size=12, anchor="middle",
           color=WARN)
    s.note(500, 690, 376, [
        "J201: 1 × 6 Molex KK 254 header (22-23-2061) at the cable edge, pins at "
        "y 6.35 mm; pin 1 (square) at the right; friction-lock wall (grey) towards "
        "the board edge.",
        "U201 (FCR684205R, receiver, black shutter) and U202 (FCR684205T, "
        "transmitter, grey shutter) have the same body, pins and pegs, but not the "
        "same pin functions: the middle pin is GND on U201 and Vcc on U202. Swapped, "
        "both get their supply on the wrong pins. Mark the board before soldering.",
        "J201-1 → R202 47 Ω → U201 Vout. J201-3 → R201 → U202 Vin (220 Ω drawn; "
        "its value on the Cmod A7 depends on U202's input current: "
        "optical-board.md). J201-5 GND; J201-6 3.3 V (through L201 to U201, straight "
        "to U202 Vcc). Pins "
        "2 and 4 stay unconnected, and no wire runs over them.",
        "C203 10 µF (suggested, dashed) next to J201: + to J201-6, − to the GND "
        "rail. It damps the cable's supply loop, as C306 on the coax board."],
        size=12, step=17)

    # ---- 4. mapping table ---------------------------------------------------------
    y = oy + 114
    head(s, y, "4. Pin mapping: J201 pin n = position n = JA-n")
    bot = map_table(s, 36, y + 40, "J201", "Cmod A7 (JA · FPGA ball)",
                    {k: (f"JA-{k} · {JA_FPGA[k]}" if k in JA_FPGA
                         else ("JA-5 · GND" if k == 5 else "JA-6 · 3.3 V"))
                     for k in range(1, 7)},
                    {1: "spdif_in1 ← R202 ← U201", 2: "n.c. (JA-2 unused)",
                     3: "spdif_out1 → R201 → U202", 4: "n.c. (JA-4 unused)",
                     5: "GND", 6: "3.3 V"},
                    ["J201 pin n = position n = JA-n, JA's upper row. JA-1 to JA-4 "
                     "each pass a 200 Ω series resistor on the Cmod. The optical "
                     "board is input 1."])

    y = s.note(24, bot + 24, 852, [
        "Misplugging: nothing keys JA. Every JA signal pin has the Cmod's 200 Ω in "
        "series, which limits the FPGA pin's current in any placement; a housing "
        "turned round and shifted can still push current through U202's input "
        "clamp, or (four positions hanging past JA-6) reverse the board's supply "
        "(cmoda7-wiring.md, section 5). Check that all six positions sit inside "
        "JA's upper row before power.",
        "Signal integrity (our estimate): the 200 Ω on JA-3 is a source termination "
        "for the cable (about 220 Ω against the pair's ≈ 108 Ω), so U202's Vin "
        "climbs to about 3.3 V without overshoot, and it slows the edge into the "
        "cable, which also lowers the crosstalk into the input. The FPGA input has "
        "no hysteresis (VIL 0.8 V, VIH 2.0 V): keep the housing short, take the "
        "wires out of it straight and pair 1 with 5 and 3 with 6 right there.",
        "Connect and disconnect the board only with USB unplugged, at the KK end; "
        "W201's housing stays in JA (position 1 on JA-1, marked).",
        "Drawn from the component side. Never mount J201 on the solder side: the KK "
        "housing would then fit only with position n on pin 7 − n, and nothing "
        "works."])
    s.h = round(y + 16)
    s.save()


def coax_board():
    s = Sheet("coax-board", 900, 2400,
              "Coax daughter board on the Cmod A7's DIP pins 21 and 22",
              "Isolated coax output (T301) and input (T302, U301) on one perfboard, "
              "joined to the breadboard beside the Cmod A7 by the 6-way cable W301.")
    cable_breadboard(s)
    coax_ends(s, 404)
    DY = 50                                   # sections 3 and 4 moved down by DY

    # ---- 3. layout, to scale ------------------------------------------------------
    head(s, 640 + DY, "3. Coax board, top view (to scale)")
    K = 12.0                                  # px per mm
    ox, oy = 84, 1400 + DY                    # board corner (0, 0): bottom left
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
    for x0, ref in ((4.39, "T301"), (47.57, "T302")):
        # Murata DA101C: 9.00 x 9.52 mm body, pin rows 10.16 mm apart just outside it
        brect(x0, 24.45, x0 + 9.0, 33.97, rx=3, fill="#eaeef2", stroke=INK, sw=1.4)
        tx, ty = B(x0 + 4.5, 27.9)
        s.text(tx, ty, ref, size=12, anchor="middle", weight="600")
        s.text(tx, ty + 14, "DA101C", size=10.5, anchor="middle", color=MUTED)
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
    s.lines(tx, ty, ["R308", "47/150 Ω"], size=11.5, weight="600", step=14)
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
        yr = 690 + DY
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
    head(s, y, "4. Pin mapping: J301 pin n = position n")
    bot = map_table(s, 36, y + 40, "J301", "Cmod A7 (breadboard · FPGA ball)",
                    {1: "DIP 21 row · N1", 2: "–", 3: "DIP 22 row · N2", 4: "–",
                     5: "GND rail (DIP 25)", 6: "DIP 15 row (JA-12)"},
                    {1: "spdif_in2 ← R308 ← U301", 2: "n.c.",
                     3: "spdif_out2 → R301", 4: "n.c.", 5: "GND", 6: "3.3 V"},
                    ["J301 pin n = position n. DIP pins 21 and 22 have no series "
                     "resistors (unlike JA's 200 Ω), so the output network works as "
                     "built. The coax board is input 2."])
    parts = [("J301", "1 × 6 Molex KK 254 header (22-23-2061)"),
             ("R301", "220 Ω 1 %"), ("C301", "100 nF X7R"), ("R302", "110 Ω 1 %"),
             ("T301", "Murata DA101C 1:1 (mandatory)"),
             ("J302 / J303", "2-way screw terminal, 5.08 mm"),
             ("J304 / J305", "panel RCA, insulated (off board)"),
             ("T302", "Murata DA101C 1:1 (mandatory)"), ("R303", "75 Ω 1 %"),
             ("C302", "100 nF"), ("R304", "10 kΩ"), ("R305, R307", "10 kΩ 1 %"),
             ("R306", "120 Ω 1 %"), ("C303, C304, C305", "100 nF X7R"),
             ("U301", "TLV3501 on SOT-23-6 adapter"),
             ("R308", "47 Ω; 150 Ω recommended (Cmod A7)"),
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
        "R308: source termination for the cable and the only "
        "current limit between U301 and DIP pin 21, which has no series resistor. "
        "Through 47 Ω U301's 1.5 ns edges reached about 3.6–3.8 V at a bare FPGA "
        "pin in our earlier cable model, at the Cmod's 3.75 V absolute maximum; "
        "150 Ω gave about 3.3 V (4–5 ns edge): recommended on the Cmod A7 (our "
        "estimate, not decided). C306 at J301 damps the supply loop against C305 "
        "(our estimate).",
        "Drawn from the component side. Never mount J301 on the solder side: the KK "
        "housing would then fit only with position n on pin 7 − n. Connect and "
        "disconnect the board only with USB unplugged, at the KK end; W301's four "
        "contacts stay in their breadboard rows."])
    s.h = round(y + 16)
    s.save()



# ---------------------------------------------------------------------------
# Optical board schematic: input (U201) and output (U202) with their shared supply
# ---------------------------------------------------------------------------
def optical_io():
    s = Sheet("optical-io", 900, 900,
              "Optical board schematic: FCR684205R receiver, FCR684205T transmitter",
              "In: U201 → R202 → J201-1 → JA-1 → G17 (spdif_in1, input 1). "
              "Out: N18 (spdif_out1) → JA-3 → J201-3 → R201 → U202.")
    # rows: input signal, 3.3 V, GND (shared), then U202's GND, Vcc and Vin
    y_in, y_33, y_gnd, y_g2, y_v2, y_out = 160, 270, 350, 442, 522, 602
    j = hdr(s, 40, 84, 170, 570,
            [(y_in, "J201-1", "spdif_in1", ("JA-1 → 200 Ω", "→ G17 (Cmod A7)")),
             (y_33, "J201-6", "3.3 V", "JA-6"),
             (y_gnd, "J201-5", "GND", "JA-5"),
             (y_out, "J201-3", "spdif_out1", ("JA-3 ← 200 Ω", "← N18 (Cmod A7)"))],
            title=("J201", "to Pmod JA", "via W201"))
    u1 = s.block(600, 84, 170, 296,
                 [("l", y_in, "1", "Vout", SIG), ("l", y_33, "3", "Vcc", PWR),
                  ("l", y_gnd, "2", "GND", GND)],
                 title=("U201", "FCR684205R", "optical receiver"))
    u2 = s.block(600, 404, 170, 250,
                 [("l", y_g2, "1", "GND", GND), ("l", y_v2, "2", "Vcc", PWR),
                  ("l", y_out, "3", "Vin", SIG)],
                 title=("U202", "FCR684205T", "optical transmitter"), title_y=470)
    # shared 3.3 V: C203 at J201, then L201 to U201 only, and a trunk to U202
    xc, xt, xg, xd = 262, 370, 470, 500
    s.wire(j["J201-6"], (390, y_33), net=PWR)
    s.dot(xc, y_33, PWR)
    s.wire((xc, y_33), (xc, y_33 + 20), net=PWR)
    s.capacitor(xc, y_33 + 20, "C203", "10 µF", v=True, net=GND)
    s.text(xc - 13, y_33 + 34, "+", size=13, anchor="middle", weight="700", color=PWR)
    s.wire((xc, y_33 + 60), (xc, y_gnd), net=GND)
    s.dot(xc, y_gnd, GND)
    s.text(xc + 19, y_33 + 71, "(suggested)", size=12, color=WARN)
    s.label(310, y_33 - 8, "3.3 V", net=PWR)
    s.dot(xt, y_33, PWR)
    s.inductor(390, y_33, "L201", "47 µH")
    s.wire((450, y_33), u1["3"], net=PWR)
    s.wire((xt, y_33), (xt, y_v2), u2["2"], net=PWR)
    # shared GND: J201-5 to U201, hopping over the trunk, with a branch to U202
    hop_rail(s, y_gnd, j["J201-5"][0], u1["2"][0], [xt], GND, w=2.0)
    s.label(310, y_gnd + 18, "GND", net=GND)
    s.dot(xg, y_gnd, GND)
    s.wire((xg, y_gnd), (xg, y_g2), u2["1"], net=GND)
    # decoupling at each module
    s.dot(xd, y_33, PWR)
    s.wire((xd, y_33), (xd, y_33 + 20), net=PWR)
    s.capacitor(xd, y_33 + 20, "C201", "100 nF", v=True, net=GND)
    s.wire((xd, y_33 + 60), (xd, y_gnd), net=GND)
    s.dot(xd, y_gnd, GND)
    s.dot(xd, y_g2, GND)
    s.wire((xd, y_g2), (xd, y_g2 + 20), net=GND)
    s.capacitor(xd, y_g2 + 20, "C202", "100 nF", v=True, net=GND)
    s.wire((xd, y_g2 + 60), (xd, y_v2), net=PWR)
    s.dot(xd, y_v2, PWR)
    s.lines(358, 430, ["U202: straight from", "J201-6, not", "through L201"], size=12,
            anchor="end", color=MUTED, step=15)
    # signals
    s.wire(u1["1"], (480, y_in))
    s.resistor(420, y_in, "R202", "47 Ω")
    s.wire((420, y_in), j["J201-1"])
    s.dot(530, y_in)
    s.wire((530, y_in), (530, y_in + 14))
    s.capacitor(530, y_in + 14, "C204", "30 pF", v=True, net=GND)
    s.ground(530, y_in + 54)
    arrow_on(s, 330, y_in, "left")
    s.label(330, y_in - 10, "spdif_in1")
    s.wire(j["J201-3"], (460, y_out))
    s.resistor(460, y_out, "R201", "220 Ω")
    s.wire((520, y_out), u2["3"])
    arrow_on(s, 330, y_out, "right")
    s.label(330, y_out - 10, "spdif_out1")
    s.lines(490, y_out + 46, ["220 Ω drawn; the value depends", "on U202's input current"],
            size=12, anchor="middle", color=WARN, step=15)
    # fibres
    pe = s.port(770, 232)
    s.fibre((880, 232), (pe[0] + 4, 232))
    s.text(880, 191, "TOSLINK in", size=12.5, anchor="end", color=MUTED)
    s.lines(880, 277, ["Juli@ or", "VT1708S", "optical out"], size=12.5, anchor="end",
            color=MUTED)
    pe = s.port(770, 529)
    s.fibre((pe[0], 529), (880, 529))
    s.text(880, 488, "TOSLINK out", size=12.5, anchor="end", color=MUTED)
    s.lines(880, 574, ["back to U201", "(loopback), or", "soundbar / AVR"], size=12.5,
            anchor="end", color=MUTED)
    y = s.para(24, 690, [
        "Supply: C203 (10 µF, our suggestion) at J201 serves both modules and damps "
        "the cable's supply loop. C201 and C202 (100 nF, Cliff's datasheets) within "
        "7 mm of their modules. L201 (our choice, optional) with C201 keeps the "
        "rail's noise, U202's switching current included, out of U201. Always 3.3 V, "
        "never 5 V: U201's output goes to an FPGA pin.",
        "Signals: every JA signal pin passes 200 Ω on the Cmod. C204 (30 pF from Vout "
        "to GND) is asked for by U201's datasheet. R202 (our suggestion; anything from "
        "a wire link to 220 Ω works) limits U201's current if the cable is shorted. "
        "R201 (our suggestion) right at Vin limits U202's input clamp current in a "
        "misplug; its value is set from U202's measured input current "
        "(optical-board.md).",
        "Pins: looking into the port with the pins down, both modules are numbered "
        "3, 2, 1 from the left: U201 Vcc, GND, Vout; U202 Vin, Vcc, GND. The two fit "
        "each other's holes, so check which is which (U201 black shutter, U202 grey) "
        "before soldering."],
        852, step=20)
    s.h = y + 2
    s.save()


# ---------------------------------------------------------------------------
# Coax output: resistor network and isolating transformer
# ---------------------------------------------------------------------------
def coax_out():
    s = Sheet("coax-out", 900, 520, "Coax output: isolated, screw terminal, panel RCA",
              "spdif_out2 (DIP pin 22, N2, no series resistor) → W301 → J301-3 → "
              "75 Ω, 0.5 Vpp S/PDIF, isolated by T301.")
    j = hdr(s, 30, 80, 140, 270,
            [(170, "J301-3", "spdif_out2", ("DIP 22 · N2", "no series R")),
             (300, "J301-5", "GND", "GND rail (DIP 25)")],
            title=("J301", "to Cmod A7", "via W301"), title_y=104)
    s.lines(100, 240, ["pin ≈ 14–24 Ω (IBIS),", "100 mm twisted pair"], size=12,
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
    pt, pb, st, sb = transformer(s, 430, 235, "T301", "DA101C 1:1", nums=("1", "3", "6", "4"),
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
        "Source ≈ 75 Ω · 0.52 Vpp into 75 Ω at 3.3 V, 0.48–0.55 Vpp over the "
        "Artix-7 pin's IBIS corners of supply, temperature and process (spec "
        "0.4–0.6; our estimate). Same with T301: its 1:1 ratio passes level and "
        "impedance through. The cable changes nothing here (our estimate): 100 mm "
        "of pair B adds about 0.05 µH and 5 pF, a few ohms at 6 MHz against the "
        "≈ 240 Ω arm. The line rings at R301's input (a resistor, no rating issue); "
        "C301, R302 and T301's leakage filter it.",
        "R301 right at J301-3 (within about 10 mm), so the cable ends in R301. C301 "
        "blocks DC (pin current ≈ ±5.8 mA). T301 (mandatory): 2000 Vrms; its "
        "1.00–2.06 mH on the ≈ 38 Ω node gives a 2.9–6.0 kHz corner (at most 1.8 % "
        "droop at 48 kHz). Dots: pins 1 and 6. No resistor on the secondary; never bond J304's sleeve to the "
        "chassis or the board ground."])
    s.h = y + 16
    s.save()


# ---------------------------------------------------------------------------
# Coax input: isolated, screw terminal, on position 1 like the optical board
# ---------------------------------------------------------------------------
def coax_in():
    s = Sheet("coax-in", 940, 680, "Coax input: isolated, screw terminal",
              "Panel RCA J305 → J303 → T302 (isolation) → comparator U301 → R308 → "
              "J301-1 → W301 → DIP pin 21 (spdif_in2, N1; no series resistor).")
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
    pt, pb, st, sb = transformer(s, 186, 240, "T302", "1:1, as T301", nums=("1", "3", "6", "4"),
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
            [(230, "J301-1", "spdif_in2", ("DIP 21 · N1", "no series R")),
             (340, "J301-6", "3.3 V", "DIP 15 row (JA-12)"),
             (410, "J301-5", "GND", "GND rail (DIP 25)")],
            title=("J301", "to Cmod A7", "via W301"), title_y=292, side="l")
    s.text(670, 218, "5 OUT", size=12, color=MUTED)
    s.wire((xa, 230), (696, 230))
    s.resistor(696, 230, "R308", "47 Ω", side="below")
    s.text(726, 274, "150 Ω recommended", size=11.5, anchor="middle", color=WARN)
    s.text(726, 289, "on the Cmod A7", size=11.5, anchor="middle", color=WARN)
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
        "damps the supply loop through the cable and the breadboard (our "
        "estimate).",
        "R308: source termination for the cable and the only "
        "current limit between U301 and DIP pin 21, which has no series resistor. "
        "In our earlier cable model U301's 1.5 ns edges reached about 3.6–3.8 V at "
        "a bare FPGA pin through 47 Ω (50–150 mm), at the Cmod's 3.75 V absolute "
        "maximum, and about 3.3 V through 150 Ω (4–5 ns edge, nothing against the "
        "163 ns cell): 150 Ω recommended (our estimate, not decided). Our own "
        "design, planned, not tested."])
    s.h = y + 16
    s.save()


if __name__ == "__main__":
    for f in (optical_board, coax_board, optical_io, coax_out, coax_in):
        f()
    svgkit.finish()
