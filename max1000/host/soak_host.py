"""Soak test host: step the MAX1000's test generator (input 3) through a schedule while
dumping the raw UART stream to disk, for a comparison with a recording of the board's
S/PDIF output (soak_ana.py).

    uv run python max1000/host/soak_host.py OUTDIR                # full schedule, ~48 min
    uv run python max1000/host/soak_host.py OUTDIR --scale 0.1 --only 8    # short pilot

Writes OUTDIR/uart.raw (every byte received) and OUTDIR/commands.jsonl (each command
with the time and the number of stream bytes received when it was sent). A reader
thread does nothing but read the port into a 4 MB buffer and write it out, so the PC
keeps up with the 313 kB/s stream; parsing is left to soak_ana.py.

Whole test, with the Juli@ (coax in from J304) on the test bed:
    scp max1000/host/soak_juli_rec.sh user@192.168.3.54:
    ssh user@192.168.3.54 'tmux new -d -s soak "./soak_juli_rec.sh 3000 ~/soak_run"'
    uv run python max1000/host/soak_host.py RUN       # start within a few s; ends first
    # when the recording ends: copy juli.raw, mon.log, arecord.err from ~/soak_run to RUN
    uv run python max1000/host/soak_ana.py RUN
The recording must cover the whole schedule (start it first, make it ~2 min longer).
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

import serial

sys.path.insert(0, str(Path(__file__).resolve().parent))
import selftest_proto as pr  # noqa: E402
from selftest import find_port, ui_increment  # noqa: E402

CLK = 98307692          # 12 MHz * 213 / 26 (nominal; the status record's clk_hz)
FS_SRC = {"32k": 32000, "44.1k": 44100, "48k": 48000, "88.2k": 88200, "96k": 96000}
RATE_CODE = {"off": 0, "32k": 1, "44.1k": 2, "48k": 3, "88.2k": 4, "96k": 5}


def schedule():
    """List of (label, seconds, [(cmd, value), ...]). Source starts at 44.1k (R 2)."""
    S = []
    fs = 44100

    def seg(label, sec, *cmds):
        S.append((label, sec, list(cmds)))

    seg("init white L0 (align)", 60, ("I", 3), ("M", 0), ("R", 2), ("K", 3), ("L", 0), ("W", 3))
    seg("dual sine L0", 120, ("C", 0), ("W", 0))
    for L in (0, 10, 20, 40, 60, 80, 100, 120):
        seg(f"sine 1k L{L}", 20, ("F", pr.sine_inc(1000, fs)), ("L", L), ("W", 1))
    for f in (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 15000, 18000, 20000, 21000):
        seg(f"sine {f} L3", 15, ("L", 3), ("F", pr.sine_inc(f, fs)), ("W", 1))
    lo, hi = pr.sweep_q11(20, fs), pr.sweep_q11(20000, fs)
    seg("sweep 20-20k 5s L0", 180, ("L", 0), ("E", pr.edges(lo, hi)),
        ("S", pr.sweep_step(lo, hi, 5.0, fs)), ("W", 2))
    seg("sweep 20-20k 0.5s L0", 60, ("S", pr.sweep_step(lo, hi, 0.5, fs)), ("W", 2))
    seg("pink L0", 180, ("W", 4))
    seg("sine 1k L0 A only", 30, ("F", pr.sine_inc(1000, fs)), ("W", 1), ("K", 1))
    seg("sine 1k L0 B only", 30, ("K", 2))
    seg("silence", 60, ("K", 3), ("W", 5))
    for r in ("32k", "48k", "88.2k", "96k"):
        seg(f"white L0 src {r}", 90, ("R", RATE_CODE[r]), ("W", 3))
    seg("white L0 src 48k -500ppm", 90, ("U", ui_increment(48000, -500, CLK)), ("W", 3))
    seg("white L0 src 48k +500ppm", 90, ("U", ui_increment(48000, 500, CLK)), ("W", 3))
    seg("white L0 src 44.1k", 600, ("R", 2), ("W", 3))
    seg("dual sine L0 src 44.1k", 600, ("W", 0))
    seg("end: white L0 (align)", 60, ("W", 3))
    return S


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--scale", type=float, default=1.0, help="multiply segment lengths")
    ap.add_argument("--only", type=int, default=0, help="run only the first N segments")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    sched = schedule()
    if a.only:
        sched = sched[:a.only]
    total = sum(s[1] for s in sched) * a.scale
    print(f"{len(sched)} segments, {total / 60:.1f} min", flush=True)

    ser = serial.Serial(find_port(), 6_000_000, timeout=0.05)
    try:
        ser.set_buffer_size(rx_size=1 << 22, tx_size=4096)
    except (AttributeError, serial.SerialException):
        pass
    ser.reset_input_buffer()
    raw = open(a.out / "uart.raw", "wb")
    log = open(a.out / "commands.jsonl", "w")
    state = {"bytes": 0, "stop": False, "err": None}

    def reader():
        try:
            while not state["stop"]:
                n = ser.in_waiting
                d = ser.read(min(n, 1 << 18) if n else 1)
                if d:
                    raw.write(d)
                    state["bytes"] += len(d)
        except Exception as e:                       # noqa: BLE001
            state["err"] = repr(e)

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    t0 = time.time()
    log.write(json.dumps({"t": t0, "bytes": 0, "event": "start"}) + "\n")
    time.sleep(1.0)
    try:
        for i, (label, sec, cmds) in enumerate(sched):
            for c, v in cmds:
                ser.write(pr.command(c, v))
                ser.flush()
                log.write(json.dumps({"t": time.time(), "bytes": state["bytes"], "seg": i,
                                      "label": label, "cmd": c, "value": v}) + "\n")
                time.sleep(0.01)
            log.flush()
            print(f"{time.time() - t0:7.1f}s seg {i:2d} {label} ({sec * a.scale:.0f} s) "
                  f"{state['bytes'] / 1e6:.1f} MB", flush=True)
            end = time.time() + sec * a.scale
            while time.time() < end:
                time.sleep(0.2)
                if state["err"]:
                    raise RuntimeError(state["err"])
        log.write(json.dumps({"t": time.time(), "bytes": state["bytes"], "event": "end"}) + "\n")
    finally:
        time.sleep(1.0)
        state["stop"] = True
        th.join(2)
        raw.close()
        log.close()
        ser.close()
    el = time.time() - t0
    print(f"done: {el:.0f} s, {state['bytes'] / 1e6:.1f} MB ({state['bytes'] / el / 1e3:.1f} kB/s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
