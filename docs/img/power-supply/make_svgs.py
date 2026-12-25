"""Draw the supplies' diagram for docs/power-supply.md as an SVG file.

Standard library only. Run from the repo root:

    uv run python docs/img/power-supply/make_svgs.py

Shared drawing kit: docs/img/svgkit.py. The drawing sits on a white card with rounded
corners, so it stays legible in dark-mode Markdown viewers. Running the script rewrites
the drawing and deletes any other .svg in this folder. Edit the script, not the SVG.

The Cmod A7's supplies are from Digilent's schematic (docs/power-supply.md, "Sources").
Solid = built, dashed amber = planned: U501 on VU, which would replace the wire from
JA-12 to the breadboard's 3.3 V rail.

Drawings: supplies.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import svgkit  # noqa: E402  (docs/img/svgkit.py: Sheet, colours, blocks)
from svgkit import FILL, INK, MUTED, PWR, WARN, Sheet, box, chip  # noqa: E402

svgkit.start(Path(__file__).resolve().parent)


def plan_wire(s, *pts):
    """A planned supply wire: dashed amber, with an arrowhead at its end."""
    s.wire(*pts, net=WARN, dash="6 4")
    (x0, y0), (x, y) = pts[-2:]
    dx, dy = (x > x0) - (x < x0), (y > y0) - (y < y0)
    s.el.append(f'<path d="M{x},{y} L{x - 12 * dx - 6 * dy},{y - 12 * dy - 6 * dx} '
                f'L{x - 12 * dx + 6 * dy},{y - 12 * dy + 6 * dx} z" fill="{WARN}"/>')


def supplies():
    s = Sheet("supplies", 940, 600, "The supplies: today, and with U501",
              "Everything runs from the Cmod's USB. Dashed amber = planned, not built.")
    yv = 172                    # the VU line
    chip(s, 24, yv - 24, 96, 48, "PC USB", "5 V")
    box(s, 160, 84, 756, 250, "Cmod A7-35T", None, fill=FILL)
    # D1, the Schottky from USB to VU
    s.wire((120, yv), (206, yv), net=PWR)
    s.el.append(f'<path d="M206,{yv - 11} L206,{yv + 11} L226,{yv} z" fill="#ffffff" '
                f'stroke="{INK}" stroke-width="2" stroke-linejoin="round"/>')
    s.wire((221, yv - 7), (221, yv - 11), (226, yv - 11), (226, yv + 11),
           (231, yv + 11), (231, yv + 7), net=INK, w=2)
    s.text(216, yv - 20, "D1", anchor="middle", weight="600")
    s.text(216, yv + 29, "Schottky", size=12, anchor="middle", color=MUTED)
    s.wire((226, yv), (346, yv), net=PWR, arrow=True)
    s.dot(290, yv, PWR)
    s.label(290, yv - 12, "VU", net=PWR)
    chip(s, 348, yv - 40, 120, 80, "LTC3569", "buck regulator")
    # its three outputs
    for y, v, use in ((yv - 28, "1.0 V", "FPGA core, block RAM"),
                      (yv, "1.8 V", "FPGA auxiliary, XADC, USB chip's core"),
                      (yv + 28, "3.3 V", "")):
        s.wire((468, y), (562 if use else 700, y), net=PWR, arrow=True)
        s.label(500, y - 6, v, net=PWR)
        s.text(570, y + 4.5, use, size=12.5, color=MUTED)
    s.label(580, yv + 22, "VCC3V3", net=PWR)
    s.text(708, yv + 32.5, "FPGA I/O, SRAM, USB chip", size=12.5, color=MUTED)
    # the board's edge: DIP 24, JA-6, JA-12
    ye = 334

    def edge(x, name, w=76):
        s.rect(x - w / 2, ye - 26, w, 26, rx=0, fill="#2d333b", stroke="#2d333b", sw=1)
        s.text(x, ye - 8.5, name, size=12.5, anchor="middle", color="#ffffff",
               weight="700")

    for x, name in ((290, "DIP 24"), (640, "JA-12"), (800, "JA-6")):
        edge(x, name)
    s.wire((290, yv), (290, ye - 26), net=PWR)
    s.wire((640, yv + 28), (640, ye - 26), net=PWR)
    s.dot(640, yv + 28, PWR)
    s.wire((640, 262), (800, 262), (800, ye - 26), net=PWR)
    s.dot(640, 262, PWR)
    # loads outside the board
    chip(s, 60, 400, 150, 52, "XIAO ESP32C6", "5V pad")
    s.wire((290, ye), (290, 426), (212, 426), net=PWR, arrow=True)
    s.dot(290, 370, PWR)
    plan_wire(s, (290, 370), (400, 370), (400, 399))
    s.rect(326, 400, 148, 52, rx=7, fill="#ffffff", stroke=WARN, sw=1.6, dash="6 4")
    s.text(400, 423, "U501 (planned)", size=13, anchor="middle", weight="600",
           color=WARN)
    s.text(400, 440, "AMS1117-3.3", size=12, anchor="middle", color=MUTED)
    plan_wire(s, (474, 426), (549, 426))
    s.text(511, 416, "3.3 V", size=12.5, anchor="middle", color=WARN, weight="600")
    s.rect(550, 392, 180, 68, rx=7, fill="#ffffff", stroke=INK, sw=1.4)
    s.lines(640, 412, ["Breadboard 3.3 V"], anchor="middle", weight="600")
    s.lines(640, 430, ["row of DIP pin 15:", "X501, coax input (planned)"], size=12,
            anchor="middle", color=MUTED, step=16)
    s.wire((640, ye), (640, 390), net=PWR, arrow=True)
    s.text(650, 366, "today's wire", size=12, color=MUTED)
    s.rect(762, 400, 154, 52, rx=7, fill="#ffffff", stroke=WARN, sw=1.6, dash="6 4")
    s.text(839, 423, "Optical board", size=13, anchor="middle", weight="600",
           color=WARN)
    s.text(839, 440, "planned", size=12, anchor="middle", color=MUTED)
    plan_wire(s, (800, ye), (800, 399))
    y = s.note(24, 484, 892, [
        "One source at a time for the breadboard's 3.3 V: U501 replaces the wire from "
        "JA-12, it never runs beside it. JA-12 is then free for a display. The other "
        "parts U501 needs (R501, C502) are in section 5."])
    s.h = y + 16
    s.save()


if __name__ == "__main__":
    supplies()
    svgkit.finish()
