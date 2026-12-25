"""Draw the control module's diagram for docs/control-board.md as an SVG file.

Standard library only. Run from the repo root:

    uv run python docs/img/control-board/make_svgs.py

Shared drawing kit: docs/img/svgkit.py (also used by docs/img/cmoda7-wiring/ and
docs/img/daughter-boards/). The drawing sits on a white card with rounded corners, so
it stays legible in dark-mode Markdown viewers. Running the script rewrites the
drawing and deletes any other .svg in this folder. Edit the script, not the SVG.

The XIAO ESP32C6 (U401) sits on the breadboard with the Cmod A7 since 2026-12-14: its
UART1 on D10 (RX, from ctl_txd on DIP pin 4 through R402) and D9 (TX, to ctl_rxd on
DIP pin 5 through R401), the PLL's lock on D8 (from DIP pin 6 through R407; wire not
fitted yet, 2026-12-24), its 5V pad on the Cmod's VU (DIP pin 24) with its own USB-C
unplugged, GND on DIP pin 25 (docs/control-board.md, "On the Cmod A7").

Drawings: xiao-top.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import svgkit  # noqa: E402  (docs/img/svgkit.py: Sheet, colours, pads)
from svgkit import BORDER, INK, KINDS, MUTED, SIG, WARN, Sheet, pad  # noqa: E402

svgkit.start(Path(__file__).resolve().parent)

PITCH = 2.54                    # pad pitch, mm

# XIAO ESP32C6 (U401), top view. Pad pitch, row spacing and the first pad's
# distance from the USB edge from Seeed's KiCad footprint XIAO-ESP32-C6-SMD; pad order
# and the other parts' positions read off Seeed's front pinout drawing (approximate).
XIAO_W, XIAO_L = 17.8, 21.0
XIAO_ROWS = (0.835, 17.0)       # pad centres across the board, from the left edge
XIAO_FIRST = 2.88               # first pad centre from the USB edge
# (pad, GPIO (Seeed's label), use, kind), USB end first
XIAO_LEFT = [("D0", "GPIO0 (A0)", "tied to GND: never drive it", "gnd"),
             ("D1", "GPIO1 (A1)", "5 V rail: VU, 10k/10k divider", "sig"),
             ("D2", "GPIO2 (A2)", "3.3 V rail, 10k/10k divider", "sig"),
             ("D3", "GPIO21", "free", "free"),
             ("D4", "GPIO22 (SDA)", "free (the UART until 2026-12-14)", "free"),
             ("D5", "GPIO23 (SCL)", "free (the UART until 2026-12-14)", "free"),
             ("D6", "GPIO16 (TX)", "UART0 TX, boot log: not used", "dnc")]
XIAO_RIGHT = [("5V", "VBUS", "← Cmod A7 VU (DIP 24); USB-C unplugged", "pwr"),
              ("GND", "", "GND → Cmod A7 GND (DIP 25)", "gnd"),
              ("3V3", "3V3_OUT", "regulator output: leave unwired", "pwr"),
              ("D10", "GPIO18 (MOSI)", "UART1 RX ← R402 ← DIP 4 ctl_txd", "sig"),
              ("D9", "GPIO20 (MISO)", "UART1 TX → R401 → DIP 5 ctl_rxd", "sig"),
              ("D8", "GPIO19 (SCK)", "PLL lock ← R407 ← DIP 6 pll_lock_o", "sig"),
              ("D7", "GPIO17 (RX)", "UART0 RX: not used", "dnc")]


def xiao_top():
    S = 14                      # px per mm
    x0, y0 = 440, 160           # board corner: USB end, left side
    s = Sheet("xiao-top", 1110, 900, "XIAO ESP32C6 (U401): what goes where",
              "Top view (component side), USB-C up. The UART to the FPGA is on D9 "
              "and D10 (since 2026-12-14), not on the pads Seeed labels TX / RX.")
    s.text(24, 84, "Pad order from Seeed's pinout drawing; other parts placed roughly "
           "from the same drawing: check against your board.", size=12.5, color=WARN)

    def bx(mm):
        return round(x0 + mm * S, 1)

    def by(mm):
        return round(y0 + mm * S, 1)

    def pady(k):
        return by(XIAO_FIRST + k * PITCH)

    xl, xr = bx(XIAO_ROWS[0]), bx(XIAO_ROWS[1])
    # the two UART pads (D10, D9: the right edge's 4th and 5th): highlight band
    s.rect(xr - 14, pady(3) - 17, 1090 - (xr - 14), pady(4) - pady(3) + 34, rx=8,
           fill="#ddf4ff", stroke=SIG, sw=1.2, dash="5 3")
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
    s.text(bx(XIAO_W / 2), by(XIAO_L) + 38, "↓ antenna end: away from the FPGA board",
           size=12, anchor="middle", color="#3d7a46")

    def use_color(kind):
        return MUTED if kind == "free" else KINDS[kind][0]

    for k, (name, gpio, use, kind) in enumerate(XIAO_LEFT):
        cy = pady(k)
        s.wire((xl - 10, cy), (xl - 22, cy), net=BORDER, w=1.2)
        pad(s, xl, cy, kind, False, r=10)
        s.text(xl - 28, cy + 4.5, name, size=13, anchor="end",
               color=KINDS[kind][0], weight="600")
        s.text(xl - 66, cy + 4.5, gpio, size=12, anchor="end", color=MUTED)
        s.text(xl - 166, cy + 4.5, use, size=12.5, anchor="end",
               color=use_color(kind), weight="600" if kind == "sig" else "normal")
    for k, (name, gpio, use, kind) in enumerate(XIAO_RIGHT):
        cy = pady(k)
        s.wire((xr + 10, cy), (xr + 22, cy), net=BORDER, w=1.2)
        pad(s, xr, cy, kind, False, r=10)
        s.text(xr + 28, cy + 4.5, name, size=13, color=KINDS[kind][0], weight="600")
        s.text(xr + 66, cy + 4.5, gpio, size=12, color=MUTED)
        s.text(xr + 166, cy + 4.5, use, size=12.5, color=use_color(kind),
               weight="600" if kind == "sig" else "normal")
    y = by(XIAO_L) + 80
    x = 30
    for kind, t in (("sig", "UART and lock from the FPGA; the rails' dividers"), ("gnd", "GND"),
                    ("pwr", "power: 5V from the Cmod's VU, 3V3 unwired"),
                    ("dnc", "UART0: not used"), ("free", "free")):
        pad(s, x + 9, y, kind, False, r=8)
        s.text(x + 24, y + 4.5, t, size=12.5, color=MUTED)
        x += 50 + len(t) * 7.4
    y = s.para(30, y + 36, [
        "D6 / D7 (Seeed's TX / RX) are the ESP32-C6's UART0, which prints the boot "
        "log after every reset; the firmware routes UART1 to D9 / D10 instead (D4 / D5 "
        "until 2026-12-14). R401, R402 and R407 (1 kΩ) sit at the XIAO, so the host gets only "
        "wires: on the Cmod A7, DIP pins 4 (ctl_txd), 5 (ctl_rxd) and 6 (pll_lock_o, the "
        "PLL's lock; its wire is not fitted yet, 2026-12-24), with 5V from VU "
        "(pin 24) and GND (pin 25). The XIAO's USB-C stays unplugged while VU feeds it.",
        "Back side (not drawn, nothing used): the battery pads BAT− (towards D8) and "
        "BAT+ (towards D5) at the antenna end, and eight pads near the USB end: "
        "MTDO, MTDI, GND, EN, MTCK, MTMS, 3V3, BOOT (GPIO9).",
        "Geometry: board 21 × 17.8 mm; pads 2.54 mm apart, rows 16.17 mm apart "
        "(centres), first pad 2.88 mm from the USB edge (Seeed's KiCad footprint). "
        "Antenna switch: GPIO3 low enables it, then GPIO14 low = ceramic antenna "
        "(default), high = U.FL."], 1040)
    s.h = round(y + 2)
    s.save()


if __name__ == "__main__":
    xiao_top()
    svgkit.finish()
