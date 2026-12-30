"""Preview of the web page (esp32/web) on this PC, without building or flashing the XIAO.

    uv run python esp32/host/preview.py                    http://127.0.0.1:8088
    uv run python esp32/host/preview.py --fake events --port 8089

The page's files come from the disk, so a reload shows the latest edit. GET and PUT /api/*
go to the real XIAO (--host; while it is away the page says so): the values are live, and
**the page's buttons act on the board**. POST (firmware update, raw commands) is not passed
on. Only this PC can open it.

--fake changes the status on its way to the page, to see what the board does not show now:
    events        one of each kind of event, and more lock losses than are kept
    unlocked      the FPGA stopped, its PLL without lock: old values, greyed out
    wire-fault    the FPGA runs, but the lock wire is off: no commands are sent
    not-seen      no record from the FPGA since the XIAO started
    unreachable   the first answer arrives, the later ones don't: the whole page greyed out
"""

from __future__ import annotations

import argparse
import http.server
import json
import re
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

ESP32 = Path(__file__).resolve().parents[1]
WEB = ESP32 / "web"
# The addresses at which the firmware serves index.html (FILES in main/web.c).
PAGES = set(re.findall(r'\{"(/[^"]*)", "text/html', (ESP32 / "main" / "web.c").read_text("utf-8")))
T0 = time.monotonic()


def loss(id_: int, ago_s: int, us: float, after_us=None, wd=0, test=False, gap_ms=None, wire_us=None,
         rails=(None, None, None)) -> dict:
    return dict(id=id_, ago_s=ago_s, uptime_s=9000 - ago_s, tick=id_ * 1000, after_previous_us=after_us,
                outage_cycles=round(us * 66), outage_us=us, watchdog_resets=wd, lock_test=test,
                gap_ms=gap_ms, wire_us=wire_us, rail_5v_min_v=rails[0], rail_3v3_min_v=rails[1],
                dip15_min_v=rails[2])


def event(ago_s: int, kind: str, v5: float, v33: float, dip15: float | None, wire_us=None, **kw):
    return dict(kind=kind, ago_s=ago_s, wire_us=wire_us, rail_5v_min_v=v5, rail_3v3_min_v=v33,
                dip15_min_v=dip15, **kw)


# As main/web.c writes GET /api/events, newest first; ago_s at the start of this script.
BURST = (4.66, 3.19, 3.214)
EVENTS = {
    "losses_total": 34,
    "losses": [
        loss(34, 12, 6.85, gap_ms=171, wire_us=6.86, rails=(4.71, 3.25, 3.276)),
        loss(33, 1510, 199957.3, wd=11, test=True, gap_ms=390, wire_us=200050.0,
             rails=(4.72, 3.24, 3.279)),
        loss(32, 5230, 48100.0, after_us=812.4, wd=3, gap_ms=260, wire_us=48200.0, rails=BURST),
        loss(31, 5230, 7.1, after_us=20.3, rails=BURST),
        loss(30, 5230, 6.85, rails=BURST),
    ] + [loss(n, 7000 + 10 * (29 - n), 6.85, after_us=1e7) for n in range(29, 2, -1)],
    "events_total": 5,
    "events": [
        event(95, "records_back", 4.74, 3.26, 3.281, gap_ms=2140),
        event(97, "records_stopped", 4.74, 3.26, None, state="no_records"),
        event(8000, "configured", 4.75, 3.27, 3.282, gap_ms=1890, wire_us=1850000.0,
              before=dict(build="0ec0e0e", uptime_s=93000, pll_lock_losses=5, watchdog_resets=2,
                          lock_tests=3, longest_outage_us=199957.3)),
        event(8002, "records_stopped", 4.75, 3.27, None, state="silent"),
        event(8900, "configured", 4.75, 3.27, 3.282, gap_ms=1890,
              before=dict(build=None, uptime_s=40, pll_lock_losses=0, watchdog_resets=0,
                          lock_tests=0, longest_outage_us=None)),
    ],
}


def fake_events() -> dict:
    """The answer to GET /api/events with --fake events."""
    up = int(time.monotonic() - T0)
    return EVENTS | {k: [dict(e, ago_s=e["ago_s"] + up) for e in EVENTS[k]] for k in ("losses", "events")}


def fake(kind: str, status: dict) -> None:
    """Change a status (GET /api/status, or the answer to a PUT) in place."""
    mon, link = status["monitor"], status["link"]
    if kind == "events":
        mon["events_total"] = EVENTS["events_total"]
        if status["fpga_sensors"]:
            status["fpga_sensors"]["pll_lock_losses"] = EVENTS["losses_total"]
    elif kind == "unlocked":
        mon.update(state="unlocked", uart_output_on=False)
        mon["lock_wire"].update(high=False, driven=True, steady_ms=None)
        link.update(stale=True, age_ms=int((time.monotonic() - T0) * 1000) + 1000)
    elif kind == "not-seen":
        mon.update(state="not_seen", uart_output_on=False)
        mon["lock_wire"].update(high=False, driven=False, steady_ms=None)
        link.update(stale=True, age_ms=None)
        status["fpga"] = status["fpga_sensors"] = None
    elif kind == "wire-fault":
        mon.update(state="wire_fault", uart_output_on=False)
        mon["lock_wire"].update(high=False, driven=False, steady_ms=None)


class Handler(http.server.SimpleHTTPRequestHandler):
    host = ""               # the XIAO, and its address once found: mDNS is slow
    address = None
    fake_kind = None        # --fake
    answered = 0            # status requests so far

    def __init__(self, *args):
        super().__init__(*args, directory=str(WEB))

    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.path.startswith("/api/"):
            return self.api("GET")
        if self.path in PAGES:
            self.path = "/index.html"
            Handler.answered = 0                # --fake unreachable: after a reload too
        super().do_GET()

    def do_PUT(self):
        self.api("PUT")

    def do_POST(self):
        self.api("POST")

    def api(self, method: str) -> None:
        if self.fake_kind == "unreachable" and self.path == "/api/status":
            Handler.answered += 1
            if Handler.answered > 1:
                self.close_connection = True
                self.connection.close()
                return
        if self.fake_kind == "events" and self.path == "/api/events":
            return self.answer(200, json.dumps(fake_events()).encode())
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n else None
        try:
            if not Handler.address:
                Handler.address = socket.gethostbyname(self.host)
            req = urllib.request.Request(f"http://{self.address}{self.path}", method=method,
                                         data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                code, body = r.status, r.read()
        except urllib.error.HTTPError as e:
            code, body = e.code, e.read()
        except OSError:
            Handler.address = None          # look for it again: it may come back elsewhere
            code, body = 502, b'{"error": "the preview cannot reach the XIAO"}'
        if self.fake_kind and code == 200:
            status = json.loads(body)
            if "monitor" in status:
                fake(self.fake_kind, status)
                body = json.dumps(status).encode()
        self.answer(code, body)

    def answer(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="eq.local", help="the XIAO (default: %(default)s)")
    ap.add_argument("--port", type=int, default=8088, help="on this PC (default: %(default)s)")
    ap.add_argument("--fake", choices=["events", "unlocked", "wire-fault", "not-seen", "unreachable"])
    args = ap.parse_args()
    Handler.host = args.host
    Handler.fake_kind = args.fake
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"http://127.0.0.1:{args.port}  (pages: {', '.join(sorted(PAGES))}; API from "
          f"{args.host}{', fake: ' + args.fake if args.fake else ''})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
