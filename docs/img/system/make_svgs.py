"""Draw the block diagrams of the design as SVG files: the signal chain
(docs/rx-asrc-design.md), the board core (docs/uart-link.md), the EQ's control
(docs/control-design.md) and the planned FIR with the IIR (docs/eq-fir-design.md).

Standard library only. Run from the repo root:

    uv run python docs/img/system/make_svgs.py

Shared drawing kit: docs/img/svgkit.py. Every drawing sits on a white card with rounded
corners, so it stays legible in dark-mode Markdown viewers. Blue = audio and its signals,
grey = timing, control and status. Running the script rewrites the drawings and deletes
any other .svg in this folder. Edit the script, not the SVGs.

The blocks and signal names are the RTL's: rtl/system/eq_rx_asrc.vhd (signal-chain) and
rtl/system/eq_board_core.vhd with cmoda7/rtl/cmoda7_top.vhd (board-core).

Drawings: signal-chain, board-core, control-overview, fir-chain.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import svgkit  # noqa: E402  (docs/img/svgkit.py: Sheet, colours, blocks)
from svgkit import FILL, GND, INK, MUTED, SIG, Sheet, box, chip  # noqa: E402

svgkit.start(Path(__file__).resolve().parent)

CTL = GND                       # timing, control, status


def pin(s, x, y, name, sub=None, side="l"):
    """A pin on the drawing's edge: its name, the FPGA pin's place under it, and a
    small square at x. side: l = an input on the left, r = an output on the right."""
    s.rect(x - 5, y - 5, 10, 10, rx=1.5, fill=INK, stroke=INK, sw=1)
    d, anchor = (-12, "end") if side == "l" else (12, "start")
    s.text(x + d, y + (4.5 if sub is None else -1), name, size=13, anchor=anchor,
           weight="600")
    s.text(x + d, y + 14, sub, size=12, anchor=anchor, color=MUTED)


def tag(s, x, y, items, anchor="start", color=MUTED):
    s.lines(x, y, items, size=12, anchor=anchor, color=color, step=15)


# ---------------------------------------------------------------------------
# The signal chain (docs/rx-asrc-design.md): eq_rx_asrc
# ---------------------------------------------------------------------------
def signal_chain():
    s = Sheet("signal-chain", 1000, 520, "Signal chain: S/PDIF in, resampled, EQ, S/PDIF out",
              "eq_rx_asrc, one clock domain (clk, 90.625 MHz on the Cmod A7). Blue = audio, "
              "grey = timing and control.")
    ya, h = 150, 64
    pin(s, 90, ya, "spdif_in")
    pin(s, 910, ya, "spdif_out", side="r")
    chip(s, 130, ya - h / 2, 130, h, "spdif_rx", "receiver")
    chip(s, 390, ya - h / 2, 170, h, "asrc_datapath", "buffer, interpolator")
    chip(s, 612, ya - h / 2, 80, h, "FIR, IIR", "eq_block")
    chip(s, 712, ya - h / 2, 86, h, "soft_mute", "on request")
    chip(s, 818, ya - h / 2, 80, h, "spdif_tx", "transmitter")
    s.wire((95, ya), (128, ya), arrow=True)
    s.wire((260, ya), (388, ya), arrow=True)
    tag(s, 324, ya - 26, ["samples, rate,", "frame_time"], "middle")
    s.wire((560, ya), (610, ya), arrow=True)
    tag(s, 586, ya - 26, ["48 kHz", "stereo"], "middle")
    s.wire((692, ya), (710, ya), arrow=True)
    s.wire((798, ya), (816, ya), arrow=True)
    s.wire((898, ya), (905, ya))
    # second row: mute and enable, and the tracker
    y2 = 320
    chip(s, 130, y2 - h / 2, 130, h, "control", "enable, mute")
    chip(s, 390, y2 - h / 2, 170, h, "asrc_track", "rate and phase tracker")
    s.wire((195, ya + h / 2), (195, y2 - h / 2 - 2), net=CTL, arrow=True)
    tag(s, 203, 203, ["locked,", "rate"])
    s.wire((260, y2 - 12), (388, y2 - 12), net=CTL, arrow=True)
    s.text(324, y2 - 19, "enable", size=12, anchor="middle", color=MUTED)
    s.wire((390, y2 + 14), (262, y2 + 14), net=CTL, arrow=True)
    s.text(324, y2 + 31, "locked", size=12, anchor="middle", color=MUTED)
    s.wire((235, y2 - h / 2), (235, 232), (410, 232), (410, ya + h / 2 + 2), net=CTL,
           arrow=True)
    s.text(330, 225, "mute", size=12, anchor="middle", color=MUTED)
    s.wire((450, ya + h / 2), (450, y2 - h / 2 - 2), net=CTL, arrow=True)
    tag(s, 440, 246, ["s_valid", "s_time", "s_idx"], "end")
    s.wire((520, y2 - h / 2), (520, ya + h / 2 + 2), net=CTL, arrow=True)
    tag(s, 529, 222, ["rd_valid", "rd_idx", "rd_frac"])
    # third row: the time base
    y3 = 430
    chip(s, 390, y3 - 26, 340, 52, "time base", "32-bit clock counter, output dividers")
    s.wire((430, y3 - 26), (430, y2 + h / 2 + 2), net=CTL, arrow=True)
    s.text(422, 382, "timebase", size=12, anchor="end", color=MUTED)
    s.wire((520, y3 - 26), (520, y2 + h / 2 + 2), net=CTL, arrow=True)
    s.text(529, 382, "out_tick (48 kHz)", size=12, color=MUTED)
    s.wire((390, y3), (60, y3), (60, ya + 66), (150, ya + 66), (150, ya + h / 2 + 2),
           net=CTL, arrow=True)
    s.text(225, y3 - 8, "timebase", size=12, anchor="middle", color=MUTED)
    s.wire((730, y3), (858, y3), (858, ya + h / 2 + 2), net=CTL, arrow=True)
    tag(s, 867, 290, ["ui_tick", "(128 × 48 kHz)"])
    y = s.note(24, 476, 952, [
        "88.2 and 96 kHz inputs first pass a 2:1 half-band decimator inside asrc_datapath. "
        "The tracker turns the samples' time stamps (s_time) into the read position for "
        "every output sample (rd_idx, rd_frac). The output is muted until receiver and "
        "tracker are locked, and while the input is not linear PCM; soft_mute silences it on "
        "request, with a short fade."])
    s.h = y + 16
    s.save()


# ---------------------------------------------------------------------------
# The board core (docs/uart-link.md): eq_board_core
# ---------------------------------------------------------------------------
def board_core():
    s = Sheet("board-core", 1000, 640, "The board core: inputs, test source, commands, status",
              "eq_board_core and the Cmod A7's top level. Blue = S/PDIF, grey = control and "
              "status.")
    y1, y2, y3 = 130, 190, 262  # the three inputs
    pin(s, 110, y1, "spdif_in1", "DIP 36")
    pin(s, 110, y2, "spdif_in2", "DIP 21")
    for y in (y1, y2):
        s.wire((115, y), (158, y), arrow=True)
        chip(s, 160, y - 17, 70, 34, "2 FF")
        s.wire((230, y), (378, y), arrow=True)
    chip(s, 60, y3 - 30, 240, 60, "internal source", "testgen → spdif_tx, NCO clock")
    s.wire((300, y3), (378, y3), arrow=True)
    s.rect(380, 104, 130, 188, rx=7, fill="#ffffff", stroke=INK, sw=1.4)
    for y, n in ((y1, "1"), (y2, "2"), (y3, "3")):
        s.text(392, y + 4.5, n, size=13, weight="600", color=SIG)
    s.lines(455, 192, ["input", "selector"], anchor="middle", weight="600", step=17)
    s.text(455, 226, "gap on a switch", size=11, anchor="middle", color=MUTED)
    # the audio path and the outputs
    s.wire((510, y2), (578, y2), arrow=True)
    s.text(543, y2 - 8, "rx_line", size=12, anchor="middle", color=MUTED)
    s.rect(580, 150, 150, 80, rx=7, fill="#ffffff", stroke=INK, sw=1.4)
    s.text(655, 179, "eq_rx_asrc", anchor="middle", weight="600")
    s.lines(655, 197, ["receiver, ASRC, EQ,", "transmitter"], size=12, anchor="middle",
            color=MUTED, step=15)
    s.wire((730, y2), (778, y2), arrow=True)
    chip(s, 780, y2 - 28, 84, 56, "OSERDES", "one per pin")
    s.wire((864, y2 - 14), (884, y2 - 14), (884, 160), (900, 160))
    s.wire((864, y2 + 14), (884, y2 + 14), (884, 220), (900, 220))
    pin(s, 900, 160, "spdif_out1", "DIP 39", side="r")
    pin(s, 900, 220, "spdif_out2", "DIP 43", side="r")
    # commands
    c1, c2 = 400, 460
    pin(s, 110, c1, "uart_rxd", "USB")
    pin(s, 110, c2, "ctl_rxd", "XIAO, DIP 5")
    for y, n in ((c1, "1"), (c2, "2")):
        s.wire((115, y), (158, y), net=CTL, arrow=True)
        chip(s, 160, y - 20, 130, 40, f"command port {n}")
    s.wire((290, c1), (322, c1), (322, 422), (338, 422), net=CTL, arrow=True)
    s.wire((290, c2), (322, c2), (322, 438), (338, 438), net=CTL, arrow=True)
    chip(s, 340, 404, 80, 52, "arbiter")
    s.wire((420, 430), (458, 430), net=CTL, arrow=True)
    chip(s, 460, 404, 100, 52, "decoder")
    s.wire((500, 404), (500, 294), net=CTL, arrow=True)
    s.text(509, 316, "input select", size=12, color=MUTED)
    s.wire((478, 404), (478, 345), (180, 345), (180, 294), net=CTL, arrow=True)
    s.text(320, 338, "source and generator commands", size=12, anchor="middle",
           color=MUTED)
    s.wire((540, 404), (540, 345), (655, 345), (655, 232), net=CTL, arrow=True)
    s.text(664, 284, "EQ commands A D X Y H J Z", size=12, color=MUTED)
    # status
    s.wire((560, 430), (598, 430), net=CTL, arrow=True)
    chip(s, 600, 404, 120, 52, "status record", "from every block")
    s.wire((720, 430), (758, 430), net=CTL, arrow=True)
    chip(s, 760, 404, 104, 52, "transmitter", "one for both")
    s.wire((864, 420), (884, 420), (884, c1), (900, c1), net=CTL)
    s.wire((864, 440), (884, 440), (884, c2), (900, c2), net=CTL)
    pin(s, 900, c1, "uart_txd", "USB", side="r")
    pin(s, 900, c2, "ctl_txd", "XIAO, DIP 4", side="r")
    y = s.note(24, 510, 952, [
        "The internal source runs all the time, whatever input is selected. Both "
        "S/PDIF outputs carry the same 48 kHz stream, both UART outputs the same status "
        "records. The status record also shows whether each external input has edges, "
        "selected or not. BTN0 changes the input too; held for a second it selects the dry tap."])
    s.h = y + 16
    s.save()


# ---------------------------------------------------------------------------
# The EQ's control (docs/control-design.md)
# ---------------------------------------------------------------------------
def control_overview():
    s = Sheet("control-overview", 900, 420, "EQ control: who talks to whom",
              "The whole design; what is built so far is in the status at the top of the "
              "document.")
    box(s, 24, 90, 200, 104, "Browser, phone", "the web page:", fill=FILL)
    tag(s, 38, 147, ["bands, response plot,", "presets"])
    box(s, 24, 240, 200, 104, "PC", "REW, Python scripts", fill=FILL)
    s.text(38, 299, "debug and tests over USB", size=12, color=MUTED)
    box(s, 350, 90, 200, 254, "XIAO ESP32C6", "U401", fill=FILL)
    for i, t in enumerate(("web server", "JSON API", "presets", "filter design")):
        chip(s, 366, 146 + i * 48, 168, 38, t)
    box(s, 676, 90, 200, 254, "FPGA", "Cmod A7", fill=FILL)
    chip(s, 692, 142, 168, 42, "command port 2")
    chip(s, 692, 208, 168, 54, "coefficient banks", "shadow and active")
    chip(s, 692, 286, 168, 42, "EQ")
    s.wire((776, 184), (776, 206), arrow=True)
    s.wire((776, 262), (776, 284), arrow=True)
    s.wire((224, 142), (346, 142), arrow=True)
    s.label(287, 132, "Wi-Fi, HTTP")
    s.wire((224, 270), (346, 270), arrow=True)
    s.label(287, 260, "HTTP")
    s.text(287, 288, "the same API", size=12, anchor="middle", color=MUTED)
    s.wire((550, 158), (672, 158), arrow=True)
    s.label(613, 148, "UART")
    s.text(613, 176, "commands", size=12, anchor="middle", color=MUTED)
    s.wire((676, 210), (554, 210), net=CTL, arrow=True)
    s.text(613, 228, "status records", size=12, anchor="middle", color=MUTED)
    s.wire((124, 344), (124, 376), (776, 376), (776, 344), net=GND, w=2.5)
    s.text(450, 368, "USB UART (FT2232HQ): stays the PC's debug and test link", size=12,
           anchor="middle", color=MUTED)
    s.h = 400
    s.save()


# ---------------------------------------------------------------------------
# The FIR and IIR path (docs/eq-fir-design.md)
# ---------------------------------------------------------------------------
def fir_chain():
    s = Sheet("fir-chain", 1080, 520, "FIR and IIR: two banks each, one crossfade",
              "eq_block. Blue = audio, grey = control. Both channels run the same way.")
    h = 56
    pin(s, 90, 150, "ASRC")
    pin(s, 90, 310, "receiver", "ASRC bypass")
    chip(s, 130, 202, 110, h, "input", "taken at T_IN")
    s.wire((95, 150), (185, 150), (185, 200), arrow=True)
    s.wire((95, 310), (185, 310), (185, 260), arrow=True)
    chip(s, 280, 202, 110, h, "history", "8,192 samples")
    s.wire((240, 230), (278, 230), arrow=True)
    # readers of the history
    for y, a, b in ((130, "FIR bank F0", "8,192 taps"), (230, "FIR bank F1", "8,192 taps"),
                    (330, "delay taps", "x[n - D]")):
        chip(s, 440, y - h / 2, 130, h, a, b)
    s.wire((390, 230), (438, 230), arrow=True)
    s.wire((415, 230), (415, 130), (438, 130), arrow=True)
    s.wire((415, 230), (415, 330), (438, 330), arrow=True)
    s.dot(415, 230)
    # each reader's bus, with a tap into both source selectors (at y 160 and 300)
    for x, y, d in ((588, 130, -16), (603, 230, 0), (618, 330, 16)):
        ys = (y, 160 + d, 300 + d)
        s.wire((570, y), (x, y))
        s.wire((x, min(ys)), (x, max(ys)))
        for yy in ys[1:]:
            s.wire((x, yy), (648, yy), arrow=True)
            s.dot(x, yy)
    for y, n in ((160, "0"), (300, "1")):
        chip(s, 650, y - 32, 74, 64, "source", "of bank " + n)
        chip(s, 758, y - 32, 124, 64, "IIR bank " + n, "32 biquads, gain")
        s.wire((724, y), (756, y), arrow=True)
    chip(s, 906, 202, 140, h, "tap, crossfade", "rounding to 24 bits")
    s.wire((882, 160), (976, 160), (976, 200), arrow=True)
    s.wire((882, 300), (976, 300), (976, 260), arrow=True)
    s.wire((1046, 230), (1068, 230), arrow=True)
    tag(s, 1064, 276, ["to the mute", "and S/PDIF"], "end")
    # control
    chip(s, 650, 404, 232, 50, "path control", "source, D, tap; changes at T_IN")
    s.wire((687, 404), (687, 334), net=CTL, arrow=True)
    s.wire((650, 429), (505, 429), (505, 360), net=CTL, arrow=True)
    s.text(515, 421, "D_A, D_B per bank", size=12, color=MUTED)
    s.wire((882, 429), (926, 429), (926, 260), net=CTL, arrow=True)
    y = s.note(24, 476, 1032, [
        "Every IIR bank has a source (F0, F1 or the delay) and delays of its own, so one commit "
        "replaces the FIR, the IIR, the gain and the latency together. The taps are chain (after "
        "the IIR), dry (the input, delayed by D) and FIR only (before the IIR)."])
    s.h = y + 16
    s.save()


if __name__ == "__main__":
    for f in (signal_chain, board_core, control_overview, fir_chain):
        f()
    svgkit.finish()
