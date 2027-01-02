"""Preview of the web page (esp32/web) on this PC, without building or flashing the XIAO.

    uv run python esp32/host/preview.py                    http://127.0.0.1:8088
    uv run python esp32/host/preview.py --fake events --port 8089

The page's files come from the disk, so a reload shows the latest edit. Every request to /api/*
goes to the real XIAO (--host; while it is away the page says so): the values are live, and
**the page's buttons act on the board**, Save and Delete too. Only this PC can open it.

--fake changes the status on its way to the page, to see what the board does not show now:
    events        one of each kind of event, and more lock losses than are kept
    unlocked      the FPGA stopped, its PLL without lock: old values, greyed out
    wire-fault    the FPGA runs, but the lock wire is off: no commands are sent
    not-seen      no record from the FPGA since the XIAO started
    sets          the filter sets of docs/filter-sets.md, which the firmware doesn't have yet, kept in the
                  preview: every button works, and nothing is changed on the board
    unreachable   the first answer arrives, the later ones don't: the whole page greyed out
"""

from __future__ import annotations

import argparse
import http.server
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

ESP32 = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ESP32.parent))

import numpy as np  # noqa: E402
from scipy.interpolate import PchipInterpolator  # noqa: E402

from model import eq_coef, eq_iir, fir_coef  # noqa: E402
from model.eq_fir import F0, N_TAPS  # noqa: E402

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


def wifi(ago_s: int, lasted_s: float, cause: str, reason=None, reason_text="", error=None, restarts=0, test=False) -> dict:
    return dict(kind="wifi_outage", ago_s=ago_s, lasted_s=lasted_s, cause=cause, reason=reason, reason_text=reason_text, error=error,
                driver_restarts=restarts, test=test)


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
    "events_total": 10,
    "events": [
        wifi(40, 11.3, "not_joined", 200, "lost the access point: signal too weak?"),
        event(95, "records_back", 4.74, 3.26, 3.281, gap_ms=2140),
        event(97, "records_stopped", 4.74, 3.26, None, state="no_records"),
        wifi(600, 366.1, "not_joined", 8, restarts=6, test=True),
        wifi(1400, 95000.0, "not_joined", 201, "network not found: name wrong, out of range, or 5 GHz only?", restarts=1580),
        wifi(3000, 75.0, "no_start", error="ESP_ERR_NO_MEM", restarts=1),
        wifi(5200, 130.0, "no_address", restarts=2),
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
    up = round(time.monotonic() - T0, 3)
    return EVENTS | {"uptime_s": 99000 + up} | {k: [dict(e, ago_s=e["ago_s"] + up) for e in EVENTS[k]] for k in ("losses", "events")}


def band(type_: str, f: float, q: float, gain_db: float | None = None, on: bool = True) -> dict:
    return {"type": type_, "f": f, "q": q, "on": on} | ({} if gain_db is None else {"gain_db": gain_db})


ROOM = ([band("high_pass", 22.0, 0.71), band("peak", 38.4, 4.2, -7.5), band("peak", 61.0, 5.6, -4.1),
         band("peak", 118.0, 3.1, -3.2), band("low_shelf", 180.0, 0.7, 1.5), band("high_shelf", 6500.0, 0.7, -1.0)],
        [band("high_pass", 22.0, 0.71), band("peak", 41.2, 3.8, -9.0), band("peak", 74.5, 6.0, -3.4),
         band("low_shelf", 180.0, 0.7, 1.5), band("high_shelf", 6500.0, 0.7, -1.0)])
TONE = [band("low_shelf", 110.0, 0.7, -2.5), band("peak", 2800.0, 1.0, -0.8, on=False)]
MAX_SETS = 8


def room_fir(seed: int, peak: float, linear: bool) -> np.ndarray:
    """A made-up correction above 200 Hz: smooth ups and downs, its peak at `peak`. Minimum phase; or linear
    phase that also takes back the delays of a bass reflex port (45 Hz) and a crossover (2.2 kHz)."""
    n = 1 << 15
    f = np.fft.rfftfreq(n, 1 / 48000)
    at = np.geomspace(200, 20000, 14)
    db = np.concatenate([[0], np.random.default_rng(seed).uniform(-2.5, 2.5, 12), [0]])
    mag = PchipInterpolator(np.log(at), db)(np.log(np.clip(f, 200, 20000))) * np.log(10) / 20
    c = np.fft.irfft(mag, n)                    # the cepstrum; folded: minimum phase
    c[1:n // 2] *= 2
    c[n // 2 + 1:] = 0
    h = np.exp(mag) if linear else np.exp(np.fft.rfft(c))
    if linear:
        for f0, q in ((45.0, 0.7), (2200.0, 0.7)):      # the all-pass filters, backwards in time
            x = f / f0
            h = h * (1 - x * x + 1j * x / q) / (1 - x * x - 1j * x / q)
    return np.fft.irfft(h * np.exp(-2j * np.pi * f / 48000 * peak), n)[:N_TAPS]


def made_up(id_: int, name: str, fir: str, taps: list, bands: tuple, preamp: float, delay=(1024.0, 1024.0)) -> dict:
    """One set as GET /api/sets/<id> answers, without in_use; and "taps", the body of .../fir."""
    eqs, m = [], []
    for h, x in zip(taps, bands):
        s = fir_coef.scale(h)
        m.append(fir_coef.quantize(h, s))
        eqs.append(eq_iir.ChannelEq([eq_coef.band_words(b, "a7") for b in x if b["on"]],
                                    fir_coef.gain_words(10 ** (preamp / 20), s)[0], eq_iir.UNITY_GAIN))
    return dict(id=id_, name=name, builtin=id_ == 0, fir=fir, bands=[sum(b["on"] for b in x) for x in bands],
                preamp_db=preamp, delay=list(delay), list=list(bands),
                eq=eq_coef.image_hex(eq_iir.bank_image(*eqs, path=(F0, 0, 0))),
                taps=np.array(fir_coef.fir_image(*m), dtype="<u4").tobytes().hex())


class Box:
    """--fake sets: the box of docs/filter-sets.md, as far as the page sees it."""
    FLAT = [np.eye(1, N_TAPS, 1024)[0]] * 2
    DEFAULT = made_up(0, "Default", "flat", FLAT, ([], []), 0.0)

    def __init__(self):
        at = (1024.0, 1027.2)
        phase, mag = ([room_fir(c, p, linear) for c, p in enumerate(at, 1)] for linear in (True, False))
        made = [made_up(1, "room-B", "room-B", phase, ROOM, -6.5, at),
                made_up(2, "room-B-less-bass", "room-B", phase, (ROOM[0] + TONE, ROOM[1] + TONE), -6.5, at),
                made_up(3, "magnitude-only", "room-min", mag, ROOM, -6.5, at),
                made_up(4, "flat-like-room-B", "flat", self.FLAT, ([], []), -6.5)]
        self.sets = {s["id"]: s for s in made}         # by number; 0 is "Default"
        self.now = {"input": 1, "set": 1, "bypass": False, "auto_idle": False}      # what was chosen
        self.saved = None
        self.slots, self.slot = [1, 0], 0
        self.crcs = {n: self.crc(n) for n in self.slots}        # also of a set that has been deleted since
        self.input, self.mute, self.commits = 1, False, 2

    def find(self, n: int) -> dict | None:
        return self.DEFAULT if n == 0 else self.sets.get(n)

    def crc(self, n: int) -> str:
        s = self.find(n)
        return f"{zlib.crc32((s['fir'] + s['eq'] + str(s['preamp_db'])).encode()):08x}"

    def in_use(self, n: int) -> bool:
        return n in (self.now["set"], (self.saved or {}).get("set"))

    def status(self, st: dict) -> None:
        for k in ("fir", "eq_crc"):
            st["settings"].pop(k, None)
        st["settings"].update(self.now, state="idle", error=None, load_error=None, saved=self.saved is not None,
                              unsaved_changes=self.saved != self.now, fpga_differs=[])
        if st["fpga"]:
            st["fpga"].update(input=self.input, slot=self.slot,
                              slots=[{"set": n if self.find(n) else None, "crc": None if n is None else self.crcs[n]} for n in self.slots])
            st["fpga"]["eq"].update(bypass=self.now["bypass"], commits=self.commits)
            st["fpga"]["mute"].update(on=self.mute, by_reset=False)
            idle = self.now["auto_idle"] and not st["fpga"]["rx"]["locked"]     # at once, not after a minute
            st["fpga"]["toslink"] = {"auto_idle": self.now["auto_idle"], "idle": idle}

    def load(self, n: int) -> None:
        """Into the spare slot, unless it is there, and switch."""
        if n not in self.slots:
            firs = [s["fir"] for s in map(self.find, self.slots) if s]
            time.sleep(0.5 if self.find(n)["fir"] in firs else 1.2)
            self.slots[1 - self.slot], self.crcs[n] = n, self.crc(n)
            self.commits += 1
        self.slot = self.slots.index(n)

    def apply(self, what: dict) -> None:
        self.load(what["set"])
        self.now, self.input = dict(what), what["input"]

    def backup(self, data: bytes) -> dict:
        """The contents of a backup; ValueError: not valid. (The preview's own format, not the real one.)"""
        if data[:4] != b"EQB1":
            raise ValueError("this is no backup of the box")
        if len(data) < 8 or zlib.crc32(data[:-4]) != int.from_bytes(data[-4:], "little"):
            raise ValueError("the file is damaged or not complete")
        return json.loads(data[4:-4])

    def request(self, method: str, path: str, data: bytes | None) -> tuple[int, dict | bytes] | None:
        """(code, answer); None: not for us; a code of 0: the board's status, changed."""
        kind, _, rest = path.removeprefix("/api/").partition("/")
        no, _, do = rest.partition("/")
        if (method, kind) == ("GET", "sets") and not no:
            return 200, {"sets": [{k: v for k, v in s.items() if k not in ("list", "eq", "taps")} | {"in_use": self.in_use(s["id"]),
                                                                                                  "crc": self.crc(s["id"])}
                                  for s in (self.DEFAULT, *sorted(self.sets.values(), key=lambda s: s["name"]))],
                         "max": MAX_SETS}
        if kind == "sets":
            n = int(no) if no.isdigit() else -1
            s = self.find(n)
            if not s:
                return 404, {"error": "there is no such set"}
            if method == "GET" and do == "fir":
                return 200, bytes.fromhex(s["taps"])
            if method == "GET":
                return 200, {k: v for k, v in s.items() if k != "taps"} | {"in_use": self.in_use(n)}
            if method == "POST" and do == "play":
                self.apply(self.now | {"set": n, "bypass": False, "input": self.input if self.input < 3 else 3})
                self.now["input"] = self.input if self.input < 3 else 1
                return 0, {}
            if method == "POST" and do == "rename" and not s["builtin"]:
                new = json.loads(data)["name"]
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", new) or new.lower() == "default":
                    return 400, {"error": "a name has 1 to 24 letters, digits, - and _, and \"Default\" is taken"}
                if any(x["name"] == new for x in self.sets.values()):
                    return 409, {"error": f'there is a set "{new}" already'}
                s["name"] = new
                return 0, {}
            if method == "DELETE" and not s["builtin"] and not self.in_use(n):
                del self.sets[n]
                return 200, {}
            return 409, {"error": "this set can't be changed now"}
        if (method, kind) == ("GET", "backup"):
            body = b"EQB1" + json.dumps({"saved": self.saved, "sets": self.sets}).encode()
            return 200, body + zlib.crc32(body).to_bytes(4, "little")
        if (method, kind) == ("PUT", "backup"):
            try:
                new = self.backup(data or b"")
            except ValueError as e:
                return 400, {"error": str(e)}
            self.sets, self.saved = {int(n): s for n, s in new["sets"].items()}, new["saved"]
            self.slots = [None, None]
            self.apply(self.saved or {"input": 1, "set": 0, "bypass": False, "auto_idle": False})
            if 0 not in self.slots:
                self.slots[1 - self.slot], self.crcs[0] = 0, self.crc(0)
            return 0, {}
        if method == "GET":
            return None
        if kind in ("bypass", "mute", "input", "auto_idle"):
            value = json.loads(data)[kind]
            if kind == "mute":
                self.mute = value
            elif kind != "input":
                self.now[kind] = value
            else:
                self.input = value
                if value < 3:
                    self.now["input"] = value
            return 0, {}
        if (kind, rest) == ("settings", "save"):
            self.saved = dict(self.now)
            return 0, {}
        if (kind, rest) == ("settings", "restore"):
            if not self.saved:
                return 409, {"error": "nothing is saved"}
            self.apply(self.saved)
            return 0, {}
        return 409, {"error": "the preview with made-up sets changes nothing on the board"}


BOX = Box()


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
    elif kind == "sets":
        BOX.status(status)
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
        if self.path.partition("?")[0] in PAGES:
            self.path = "/index.html"
            Handler.answered = 0                # --fake unreachable: after a reload too
        super().do_GET()

    def do_PUT(self):
        self.api("PUT")

    def do_POST(self):
        self.api("POST")

    def do_DELETE(self):
        self.api("DELETE")

    def api(self, method: str) -> None:
        if self.fake_kind == "unreachable" and self.path == "/api/status":
            Handler.answered += 1
            if Handler.answered > 1:
                self.close_connection = True
                self.connection.close()
                return
        if self.fake_kind == "events" and self.path == "/api/events":
            return self.answer(200, json.dumps(fake_events()).encode())
        path = self.path
        if self.fake_kind == "sets":
            n = int(self.headers.get("Content-Length") or 0)
            made = BOX.request(method, path, self.rfile.read(n) if n else None)
            if made and made[0]:
                return self.answer(made[0], made[1] if isinstance(made[1], bytes) else json.dumps(made[1]).encode())
            if made:
                method, path = "GET", "/api/status"
                del self.headers["Content-Length"]
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n else None
        try:
            if not Handler.address:
                Handler.address = socket.gethostbyname(self.host)
            req = urllib.request.Request(f"http://{self.address}{path}", method=method,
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
    ap.add_argument("--fake", choices=["events", "unlocked", "wire-fault", "not-seen", "sets", "unreachable"])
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
