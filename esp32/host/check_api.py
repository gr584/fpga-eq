"""Check the XIAO's HTTP API and FPGA link over the network, against the Python reference
protocol (host/selftest_proto.py, docs/uart-link.md).

    uv run python esp32/host/check_api.py --host 192.168.6.10   (or eq.local)

Needs the firmware's debug API (Kconfig EQ_DEBUG_API). With the mock FPGA it checks:
- the latest record as received (hex, from the C encoder) parses with selftest_proto's
  Parser, and the firmware's decoding of it (C) matches field by field;
- the command frames the firmware sends equal selftest_proto.command();
- PUT /api/input, /api/bypass, /api/mute and /api/auto_idle take effect and refuse bad requests; the bypass
  can't go off before the first upload after a reset;
- the filter sets (host/sets.py): store, list, read back, play, which slot and FIR bank they go to, that nothing is
  sent twice, rename, delete, and what is refused; the settings: input, set and bypass, and what the FPGA has
  otherwise;
- EQ uploads through the raw command API: a whole bank with zlib's CRC-32 commits (the
  mock's CRC-32 matches zlib), a wrong CRC and a short upload are rejected;
- the XIAO's uptime, temperature and two supply rails are there; the FPGA's
  board sensors in units match selftest_proto.Sensors for the same record;
- the monitor: the FPGA runs, its lock wire, its supplies over the last second;
- GET /api/events: the FPGA's stored lock losses, all of them, in order, and the XIAO's events.
On the real FPGA (UART) the same checks apply, but they change its input, bypass, mute
and EQ.
The uploaded EQ is random numbers, which would be loud noise: it is uploaded with the bypass
on (its gain is 1). The test sets are harmless and quiet; they are deleted again. At the end, also after an error
or Ctrl+C, the input, set, bypass and mute from before are back. What was loaded into the FPGA without the
API is lost.
--lock-test also drops the PLL's lock on purpose (three times), which stops the audio and resets the
FPGA: it must be muted then until the XIAO has restored the settings.
--flash also saves settings and takes in backups, which replaces everything on the box. It exports a backup first and takes
that in again at the end.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import random
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "host"), str(ROOT)]

import numpy as np  # noqa: E402

import selftest_proto as sp  # noqa: E402
import sets  # noqa: E402
from model import eq_iir, fir_coef  # noqa: E402

failures = 0


def check(cond: bool, what: str) -> None:
    global failures
    print(("ok    " if cond else "FAIL  ") + what)
    if not cond:
        failures += 1


class Api:
    def __init__(self, host: str, timeout: float):
        self.base = f"http://{host}"
        self.timeout = timeout

    def call(self, method: str, path: str, body=None, raw: bytes | None = None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            # a backup is long, and the limit is for all of it
            with urllib.request.urlopen(req, timeout=max(self.timeout, 120.0) if path == "/api/backup" else self.timeout) as r:
                if r.headers.get_content_type() == "application/octet-stream":
                    return r.status, r.read()
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)


def compare_record(api: Api) -> None:
    code, rec = api.call("GET", "/api/debug/record")
    check(code == 200 and rec["packet"], "GET /api/debug/record has a record")
    parser = sp.Parser()
    out = parser.feed(bytes.fromhex(rec["packet"]))
    check(len(out) == 1 and parser.crc_errors == 0 and parser.skipped == 0,
          "selftest_proto.Parser takes the packet whole (sync, length, CRC-16)")
    if len(out) != 1:
        return
    s, d = out[0], rec["decoded"]
    pairs = {
        "seq": (s.seq, d["seq"]),
        "clock_hz": (s.clk_hz, d["clock_hz"]), "input": (s.input_sel, d["input"]),
        "activity": ([s.act1, s.act2], d["activity"]),
        "rx": ({"locked": s.rx_locked, "rate_hz": sp.RATE_HZ[s.rx_rate]}, d["rx"]),
        "tracker_locked": (s.track_locked, d["tracker_locked"]), "muted": (s.muted, d["muted"]),
        "mute": ({"on": s.mute, "fading": s.mute_fade, "by_reset": s.mute_reset}, d["mute"]),
        "toslink": ({"auto_idle": s.auto_idle, "idle": s.opt_off}, d["toslink"]),
        "generator": ({"on": s.src_on, "rate_hz": sp.RATE_HZ[s.src_rate]}, d["generator"]),
        "errors": ({"parity": s.parity_err, "coding": s.frame_err, "rx_unlocks": s.rx_unlocks,
                    "tracker_unlocks": s.track_unlocks}, d["errors"]),
        "commands": ({"accepted": s.cmd_ok, "rejected": s.cmd_bad, "frames_usb": s.frames_p1,
                      "frames_xiao": s.frames_p2}, d["commands"]),
        "path": ({"tap": ("chain", "dry", "fir", "unknown")[s.tap],
                  "source": ("unknown", "f0", "f1", "delay")[s.src], "delay": [s.d_a, s.d_b]}, d["path"]),
        "fir": ({"taps": s.fir_taps, "banks": [f"{c:08x}" if v else None
                                               for v, c in zip(s.fir_valid, s.fir_crc)],
                 "upload_open": s.fir_open}, d["fir"]),
        "eq": ({"kind": "Cmod A7" if s.eq_kind == sp.EQ_KIND_A7 else "unknown",
                "biquads": 1 << s.eq_stage_log2,
                "bank_words": sp.eq_bank_words(s.eq_kind, s.eq_stage_log2),
                "bypass": s.eq_bypass, "commits": s.eq_commits, "upload_open": s.eq_open,
                "change_running": s.eq_change}, d["eq"]),
        "slots": ((s.eq_bank, [f"{c:08x}" if c else None for c in s.slot_crc]), (d["slot"], [x["crc"] for x in d["slots"]])),
    }
    bad = [k for k, (py, c) in pairs.items() if py != c]
    check(not bad, "the firmware's decoding equals selftest_proto.Status"
          + (f" (differs: {bad})" if bad else ""))
    compare_sensors(s, rec["sensors"])
    x = s.sensors.loss if s.sensors else None
    check(rec["lock_loss"] == (x and dataclasses.asdict(x)), f"  and its stored lock loss: {x}")


def check_window(w, lo: float, hi: float, what: str) -> None:
    ok = isinstance(w, dict) and lo <= w["min"] <= w["avg"] <= w["max"] <= hi
    check(ok, f"{what}: " + (f"{w['avg']:.4f} V ({w['min']:.4f}..{w['max']:.4f})" if w else "none")
          + f" within {lo}..{hi} V")


def check_xiao(st: dict) -> None:
    x = st.get("xiao") or {}
    check(isinstance(x.get("uptime_s"), (int, float)) and x["uptime_s"] >= 0,
          f"XIAO uptime {x.get('uptime_s')} s, last reset: {x.get('last_reset')}")
    t = x.get("temperature_c")
    check(t is not None and 0 < t < 90, f"XIAO temperature {t} degC (0..90)")
    # the ADC's full range through the divider; outside the rail's own limits is only a note,
    # because without the dividers the pins float
    for key, name, lo, hi in (("rail_5v", "5 V rail (D1)", 4.5, 5.5),
                              ("rail_3v3", "3.3 V rail (D2)", 3.135, 3.465)):
        w, low = x.get(f"{key}_v"), x.get(f"{key}_lowest_v")
        check_window(w, 0, 7, f"XIAO {name}")
        if w:
            check(low is not None and low <= w["min"], f"  its lowest since the start: {low} V")
            if not (lo <= w["min"] and w["max"] <= hi):
                print(f"      note: {name} outside {lo}..{hi} V (dividers not fitted?)")


def check_wifi(api: Api, st: dict) -> None:
    w = st["wifi"]
    check(w["connected"] and isinstance(w["restarts"], int), f"Wi-Fi driver restarted {w['restarts']} times since the XIAO's start")
    check(api.call("PUT", "/api/debug/wifi", {"off": -1})[0] == 400, "a wrong request to leave the network is refused")


def check_monitor(st: dict) -> None:
    m, k = st["monitor"], st["link"]
    check(m["state"] == "running" and not k["stale"] and k["age_ms"] < 500 and m["uart_output_on"],
          f"the FPGA is {m['state']}, its record {k['age_ms']} ms old")
    w = m["lock_wire"]
    if k["transport"] == "uart":
        check((w["steady_ms"] or 0) >= 100, f"the lock wire is steady for {w['steady_ms']} ms")
        print(f"      lock wire {'high' if w['high'] else 'LOW'}, {w['dips']} dips, last "
              f"{w['last_us']} us, longest {w['longest_us']} us, cut off {w['cut_offs']} times"
              + ("" if w["driven"] else " (not connected)"))
        if w["driven"]:
            check(w["high"], "the lock wire is high")
    n = st["fpga_sensors"]
    if n:                                               # over the last second
        for key, lo, hi in (("dip15_v", 3.135, 3.465), ("vccint_v", 0.95, 1.05),
                            ("vccaux_v", 1.71, 1.89), ("vccbram_v", 0.95, 1.05)):
            check_window(n[key], lo, hi, f"FPGA {key[:-2]}, last second")
            low = n[key[:-2] + "_lowest_v"]
            check(low is not None and lo <= low <= n[key]["min"], f"  its lowest since the start: {low} V")


def check_events(api: Api) -> dict:
    """GET /api/events: complete, in order, and in step with the status."""
    code, ev = api.call("GET", "/api/events")
    check(code == 200, "GET /api/events")
    st = api.call("GET", "/api/status")[1]
    n, total = st["fpga_sensors"], ev["losses_total"]
    check(total == (n and n["pll_lock_losses"])
          and ev["events_total"] == st["monitor"]["events_total"], "  its totals are the status's")
    ids = [x["id"] for x in ev["losses"]]
    check(ids == list(range(total or 0, max(0, (total or 0) - 32), -1)),
          f"  {len(ids)} of {total} lock losses, newest first, none missing")
    check(len(ev["events"]) == min(ev["events_total"], 64), f"  {ev['events_total']} other events")
    for name in ("losses", "events"):
        ago = [x["ago_s"] for x in ev[name]]
        check(ago == sorted(ago) and all(a >= 0 for a in ago), f"  the {name}' times are in order")
        for e in ev[name][:12]:
            print(f"      {e}")
    up = ev["uptime_s"]
    check(abs(up - st["xiao"]["uptime_s"]) < 10, f"  given {up} s after the XIAO's start")
    for e in ev["events"]:
        if e["kind"] == "wifi_outage":
            check(0 < e["lasted_s"] <= up - e["ago_s"] + 0.01 and e["driver_restarts"] >= 0 and isinstance(e["test"], bool)
                  and e["cause"] in ("starting", "no_start", "refused", "no_answer", "not_joined", "no_address", "stuck"),
                  f"  without Wi-Fi for {e['lasted_s']} s: {e['cause']}, reason {e['reason']}")
    return ev


def check_gate(api: Api, hold_us: float) -> None:
    """Right after a lock test: the XIAO sends nothing until the lock wire has been high for
    100 ms, and then talks again."""
    t0, refused, sent = time.monotonic(), 0, 0
    while time.monotonic() - t0 < 5.0:
        code, ans = api.call("PUT", "/api/input", {"input": 1})     # what it is anyway
        if code == 200:
            break
        refused += code == 503
        sent += code != 503
    ms = (time.monotonic() - t0) * 1e3
    check(code == 200 and not sent, f"  commands go through again {ms:.0f} ms later, {refused} "
          "refused before (503)")
    if hold_us > 50_000:                # long enough for the network's delay
        check(refused > 0, "  none was sent while the lock was gone")
    m = api.call("GET", "/api/status")[1]["monitor"]
    check(m["uart_output_on"] and m["lock_wire"]["steady_ms"] >= 100, "  the lock is steady again")


def lock_test(api: Api, cycles: int, paused: bool, mute: bool) -> None:
    """Hold the PLL in reset for `cycles` of the watchdog's clock and check what the XIAO
    makes of it, on its own wire and from the records; and that it restores the settings, with
    `paused` only after the pause. mute: the user had muted the box."""
    code, a = api.call("GET", "/api/status")
    if not a["fpga_sensors"]["watchdog_clock_hz"]:
        time.sleep(2.0)
        a = api.call("GET", "/api/status")[1]
    first, want = (store(api, test_set(n, n)) for n in (1, 2))          # something to lose
    for n in (first, want):
        code, st = api.call("POST", f"/api/sets/{n}/play")
        check(code == 200 and plays(st, n), f"set {n} plays before the lock test")
    code, _ = api.call("PUT", "/api/mute", {"mute": mute})
    check(code == 200, f"mute {'on' if mute else 'off'} before the lock test")
    idle = not mute                     # auto idle: in one of the tests it is off
    code, _ = api.call("PUT", "/api/auto_idle", {"auto_idle": idle})
    check(code == 200, f"auto idle {'on' if idle else 'off'} before the lock test")
    api.call("PUT", "/api/settings/pause", {"seconds": 60 if paused else 0})
    restores = api.call("GET", "/api/status")[1]["settings"]["restores"]
    f = a["fpga_sensors"]["watchdog_clock_hz"]
    hold_us = cycles / f * 1e6
    uart = a["link"]["transport"] == "uart"
    # the reset takes the answer with it (a mock FPGA on the XIAO has no lock wire and answers)
    t0 = time.monotonic()
    code, ans = api.call("POST", "/api/debug/commands", {"commands": [["B", cycles]]})
    check(code == 502 or code == 200 and not uart, f"lock test of {hold_us:.1f} us sent: HTTP {code} "
          f"{ans.get('error', '')}")
    if uart:
        check_gate(api, hold_us)
    time.sleep(1.0)
    b = api.call("GET", "/api/status")[1]
    if not paused:
        for _ in range(20):             # the EQ's warm-up
            if b["settings"]["state"] == "idle" and b["settings"]["restores"] > restores:
                break
            time.sleep(0.25)
            b = api.call("GET", "/api/status")[1]
    w0, w1 = a["monitor"]["lock_wire"], b["monitor"]["lock_wire"]
    n = b["fpga_sensors"]["pll_lock_losses"]
    check(n == a["fpga_sensors"]["pll_lock_losses"] + 1, "  one loss counted")
    t1 = time.monotonic()
    e = next((e for e in api.call("GET", "/api/events")[1]["losses"] if e["id"] == n), None)
    t2 = time.monotonic()
    check(e is not None, "  the loss is in the event list")
    if e is None:
        return
    # the loss's time is good to about 1 s; a request may take seconds when the Wi-Fi is bad
    check(t1 - t0 - 1.5 <= e["ago_s"] <= t2 - t0 + 1.0, f"  {e['ago_s']} s ago; the command was sent "
          f"{t1 - t0:.1f} to {t2 - t0:.1f} s before the answer")
    print(f"      {e}")
    check(e["lock_test"] and e["watchdog_resets"] == b["fpga_sensors"]["watchdog_resets"]
          - a["fpga_sensors"]["watchdog_resets"], "  as a test, with its watchdog resets")
    check(e["rail_5v_min_v"] is not None and e["gap_ms"] is not None, "  seen by the XIAO as it happened")
    # in cycles: the clock drifts between two measurements of it
    check(e["outage_us"] is not None and cycles <= e["outage_cycles"],
          f"  unlocked for {e['outage_us']} us by the FPGA's count")
    if b["link"]["transport"] == "uart" and w0["driven"]:
        check(w1["dips"] == w0["dips"] + 1 and e["wire_us"] == w1["last_us"], "  one dip on the wire")
        # the FPGA's clock (CFGMCLK) was measured while the design ran; in the outage, with the
        # design standing still, it is 0.5 % faster (2026-12-28); its count is good to 3 cycles
        check(abs(w1["last_us"] - e["outage_us"]) <= 0.2 + 0.01 * e["outage_us"],
              f"  the wire's time agrees: {w1['last_us']} us")
    if paused:
        check(b["fpga"]["input"] == 1 and b["fpga"]["eq"]["commits"] == 0 and b["fpga"]["eq"]["bypass"]
              and [x["crc"] for x in b["fpga"]["slots"]] == [None, None]
              and b["fpga"]["mute"] == {"on": True, "fading": False, "by_reset": True}
              and b["fpga"]["toslink"] == {"auto_idle": False, "idle": False}
              and b["settings"]["state"] == "paused", "  the settings are the defaults, the output is muted")
        api.call("PUT", "/api/settings/pause", {"seconds": 0})
        for _ in range(20):
            time.sleep(0.25)
            b = api.call("GET", "/api/status")[1]
            if b["settings"]["restores"] > restores:
                break
    s = b["settings"]
    check(s["restores"] == restores + 1 and s["state"] == "idle" and s["error"] is None
          and not s["fpga_differs"], f"  the settings were restored in {s['last_restore_ms']} ms")
    check(plays(b, want), "  the FPGA plays the set again")
    for _ in range(20):                 # then the other one goes into the spare slot, unheard
        b = api.call("GET", "/api/status")[1]
        if first in [x["set"] for x in b["fpga"]["slots"]]:
            break
        time.sleep(0.25)
    check(slots(b) == (want, first) and plays(b, want), f"  and has the one before it ready: {b['fpga']['slots']}")
    m = b["fpga"]["mute"]
    check(m == {"on": mute, "fading": False, "by_reset": False}, f"  and the mute as it was: {m}")
    check(b["fpga"]["toslink"]["auto_idle"] == idle, f"  and auto idle: {b['fpga']['toslink']}")


def compare_sensors(s: sp.Status, d: dict | None) -> None:
    """The firmware's sensor values d against the reference decoding of the same record."""
    n, clk = s.sensors, s.clk_hz
    if n is None or d is None:
        check(n is None and d is None, "no board sensors in the record, none in the API")
        return
    py = {"build": n.build, "uptime_s": n.uptime_s, "since_reset_s": n.since_reset_s,
          "temperature_c": n.temp_c if n.xadc_ok else None,
          "dip16_v": n.dip16_v if n.xadc_ok else None,
          "dip15_full_scale": bool(n.readings and n.rail("dip15").full_scale),
          "ref_12mhz_hz": n.ref_hz(clk), "ref_12mhz_ppm": n.ref_ppm(clk),
          "watchdog_clock_hz": n.mon_hz(clk),
          "pll_lock_losses": n.pll_losses, "watchdog_resets": n.wd_resets,
          "lock_tests": n.lock_tests, "longest_outage_cycles": n.max_out}
    for name in sp.RAILS:
        r = n.rail(name)
        py[f"{name}_v"] = None if r is None else {"min": r.lo, "avg": r.avg, "max": r.hi}

    def same(a, b):
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
        if isinstance(a, float) and isinstance(b, (int, float)):
            return abs(a - b) <= 1e-9 * max(1.0, abs(a))
        return a == b

    bad = [k for k in py.keys() | d.keys() if k not in py or k not in d or not same(py[k], d[k])]
    check(not bad, "the firmware's sensor values equal selftest_proto.Sensors"
          + (f" (differs: {bad})" if bad else ""))
    print(f"      {n.line(clk)}")


def last_commands(api: Api) -> list[str]:
    """The last command frames sent."""
    return api.call("GET", "/api/debug/record")[1]["commands"]


def check_input(api: Api) -> None:
    for n in (3, 1, 2):
        code, st = api.call("PUT", "/api/input", {"input": n})
        check(code == 200 and st["fpga"]["input"] == n, f"PUT /api/input {n}")
        cmds = last_commands(api)
        check(cmds[-2:] == [sp.command("I", n).hex(), sp.command("T").hex()],
              f"  frames sent equal selftest_proto.command('I', {n}), command('T')")
        if n == 3 and st["link"]["transport"] == "mock":
            f = st["fpga"]
            check(f["rx"]["locked"] and not f["muted"] and f["rx"]["rate_hz"] == 48000,
                  "  mock: the generator input locks at 48 kHz")
    for bad in (4, 0, "1", 1.5, None):
        code, ans = api.call("PUT", "/api/input", {"input": bad})
        check(code == 400 and "error" in ans, f"PUT /api/input {bad!r} refused (400)")
    code, _ = api.call("PUT", "/api/input", raw=b"{not json")
    check(code == 400, "PUT /api/input with broken JSON refused (400)")


TESTS = ("check-api-1", "check-api-2", "check-api-3")
RENAMED = "check-api-x"


def test_set(n: int, seed: int, gain_db: float = 3.0) -> sets.FilterSet:
    """A harmless set of its own: a unit tap at 1,024 and small random ones behind it, a peak at 1 kHz."""
    h = [np.concatenate([np.zeros(1024), [1.0], 1e-4 * np.random.default_rng(10 * seed + c).normal(size=3000)])
         for c in (0, 1)]
    band = lambda kind, f, q, g, on=True: {"type": kind, "f": f, "q": q, "gain_db": g, "on": on}    # noqa: E731
    eq = {"channels": {"L": [band("peak", 1000.0, 1.0, gain_db), band("low_shelf", 45.5, 0.7, -2.5, False)],
                       "R": [band("peak", 45.0, 8.0, -6.0)]}}
    return sets.make(TESTS[n - 1], h, eq, -abs(gain_db) - 3.0, (1024, 1026.5), f"fir-{seed}")[0]


def store(api: Api, s: sets.FilterSet) -> int:
    """Its number, or 0 if it is refused."""
    code, ans = api.call("POST", "/api/sets", raw=s.encode())
    if code != 200:
        check(False, f"{s.name} stored: {ans}")
    return ans["id"] if code == 200 else 0


def slots(st: dict) -> tuple:
    """(the active set, the one in the spare slot)"""
    f = st["fpga"]
    return f["slots"][f["slot"]]["set"], f["slots"][1 - f["slot"]]["set"]


def plays(st: dict, n: int) -> bool:
    return slots(st)[0] == n and st["settings"]["set"] == n and not st["fpga"]["eq"]["bypass"] \
        and st["settings"]["fpga_differs"] in ([], ["input"])


def listed(api: Api) -> dict:
    return {s["name"]: s for s in api.call("GET", "/api/sets")[1]["sets"]}


def forget_tests(api: Api) -> None:
    for name in (*TESTS, RENAMED):
        why = ""
        for _ in range(5):
            try:
                s = listed(api).get(name)
                code, ans = api.call("DELETE", f"/api/sets/{s['id']}") if s else (200, None)
                if code == 200:
                    break
                why = f"HTTP {code}: {ans.get('error')}"
            except (OSError, ValueError) as e:
                why = f"{type(e).__name__}: {e}"
            time.sleep(1.0)
        else:
            check(False, f"{name} is still on the box: {why}")


def check_sets(api: Api) -> None:
    code, ans = api.call("GET", "/api/sets")
    there = ans["sets"]
    check(code == 200 and there[0]["id"] == 0 and there[0]["builtin"] and [s["name"] for s in there[1:]] == sorted(s["name"] for s in there[1:]),
          f"GET /api/sets: {len(there) - 1} of {ans['max']} stored: {[s['name'] for s in there]}")
    if len(there) - 1 + 3 > ans["max"]:
        check(False, "not tested: no room for three more")
        return
    d = sets.make_flat("x", 0.0)
    code, one = api.call("GET", "/api/sets/0")
    img = d.images()
    check(code == 200 and one["eq"] == np.array(img[0], "<u4").tobytes().hex() and one["list"] == [[], []],
          '"Default" has the EQ that the model makes')
    code, fir = api.call("GET", "/api/sets/0/fir")
    check(code == 200 and fir == np.array(fir_coef.fir_image(*d.taps), "<u4").tobytes(), "  and its FIR")

    a, b = test_set(1, 1), test_set(2, 2)
    n = []
    for s in (a, b):
        data, t0 = s.encode(), time.monotonic()
        code, ans = api.call("POST", "/api/sets", raw=data)
        x = sets.decode(data)
        check(code == 200 and {k: v for k, v in ans.items() if k != "id"} == {
            "name": s.name, "builtin": False, "fir": s.fir, "bands": [1, 1], "delay": [1024, 1026.5], "preamp_db": -6,
            "in_use": False, "crc": f"{x['crc']:08x}"}, f"POST /api/sets, {len(data)} bytes in {time.monotonic() - t0:.1f} s: {ans}")
        n.append(ans.get("id"))
    code, one = api.call("GET", f"/api/sets/{n[0]}")
    check(one["eq"] == np.array(a.images()[0], "<u4").tobytes().hex() and one["list"] == a.bands, "GET gives its EQ and its bands")
    code, fir = api.call("GET", f"/api/sets/{n[0]}/fir")
    check(fir == np.array(fir_coef.fir_image(*a.taps), "<u4").tobytes(), "  and its FIR")
    code, ans = api.call("POST", "/api/sets", raw=a.encode())
    check(code == 200 and ans["id"] == n[0], "the same set again keeps its number")

    def play(number: int, what: str) -> dict:
        com = api.call("GET", "/api/status")[1]["fpga"]
        t0 = time.monotonic()
        code, st = api.call("POST", f"/api/sets/{number}/play")
        check(code == 200 and plays(st, number), f"set {number} plays, {what}: {time.monotonic() - t0:.2f} s")
        got = st["fpga"]
        st["new"] = [got["eq"]["commits"] - com["eq"]["commits"],
                     sum(x != y for x, y in zip(com["fir"]["banks"], got["fir"]["banks"]))]
        return st
    api.call("PUT", "/api/input", {"input": 2})
    st = play(n[0], "loaded")
    check(st["fpga"]["input"] == 2 and st["settings"]["unsaved_changes"], "  the input stays; unsaved changes")
    st = play(n[1], "loaded")
    k = [x["crc"] for x in st["fpga"]["slots"]][st["fpga"]["slot"]]
    banks = [f"{fir_coef.fir_crc(i, fir_coef.fir_image(*b.taps)):08x}" for i in (0, 1)]
    i = [x == y for x, y in zip(st["fpga"]["fir"]["banks"], banks)]
    check(sum(i) == 1 and k == f"{eq_iir.bank_crc(b.images()[i.index(True)]):08x}", f"  its FIR is in F{i.index(True) if any(i) else '?'}, and its EQ says so")
    for number in (n[0], n[1], n[0]):
        st = play(number, "switched to")
        check(st["new"] == [0, 0], "  nothing was sent")
    c = test_set(3, 1, -2.0)                                    # set 1's FIR with another EQ
    n.append(store(api, c))
    st = play(n[2], "its FIR is there already")
    check(st["new"] == [1, 0] and slots(st) == (n[2], n[0]), f"  only its EQ was sent: {st['new']}")
    api.call("PUT", "/api/bypass", {"bypass": True})
    settle(api)
    st = api.call("GET", "/api/status")[1]
    check(st["settings"]["bypass"] and st["settings"]["set"] == n[2] and not st["settings"]["fpga_differs"], "the bypass is a setting; the set stays")
    st = play(n[0], "out of the bypass")
    st = play(0, '"Default"')

    code, st = api.call("POST", f"/api/sets/{n[1]}/rename", {"name": TESTS[1]})
    check(code == 200, "renamed to its own name")
    code, _ = api.call("POST", f"/api/sets/{n[0]}/play")
    code, st = api.call("POST", f"/api/sets/{n[0]}/rename", {"name": RENAMED})
    after = listed(api)
    check(code == 200 and plays(st, n[0]) and after[RENAMED]["id"] == n[0] and TESTS[0] not in after, "the set that plays is renamed")
    for name, want in ((TESTS[1], 409), ("default", 400), ("two words", 400), ("x" * 25, 400), ("", 400), (None, 400)):
        code, ans = api.call("POST", f"/api/sets/{n[0]}/rename", {"name": name})
        check(code == want and "error" in ans, f"  to {name!r}: refused ({want}): {ans.get('error')}")
    api.call("POST", f"/api/sets/{n[0]}/rename", {"name": TESTS[0]})
    before = listed(api)
    code, ans = api.call("POST", "/api/sets", raw=test_set(1, 7).encode())
    check(code == 409, f"other contents for the set that plays: refused (409): {ans.get('error')}")
    for path, want in ((f"/api/sets/{n[0]}", 409), ("/api/sets/0", 409), ("/api/sets/9", 404), ("/api/sets/12", 404), ("/api/sets/", 404)):
        code, ans = api.call("DELETE", path)
        check(code == want and "error" in ans, f"DELETE {path}: refused ({want}): {ans.get('error')}")
    for path in ("/api/sets/9/play", "/api/sets/x/play", f"/api/sets/{n[0]}/stop", "/api/sets/0/rename/x"):
        check(api.call("POST", path)[0] == 404, f"POST {path}: 404")
    code, ans = api.call("POST", "/api/sets/0/rename", {"name": "mine"})
    check(code == 409, '"Default" can\'t be renamed (409)')

    # what is no set
    good = bytearray(test_set(2, 9).encode())
    import struct  # noqa: PLC0415
    import zlib  # noqa: PLC0415

    def damaged(at: int, value: bytes, mend: bool = True) -> bytes:
        x = bytearray(good)
        x[at:at + len(value)] = value
        if mend:                                    # with right checksums of head and body
            x[8:12] = struct.pack("<I", zlib.crc32(x[128:]))
            x[4:8] = struct.pack("<I", zlib.crc32(x[8:128]))
        return bytes(x)
    eq_at = 128 + 16 * 3
    word = lambda ch, stage, k, high: eq_at + 4 * (2 * eq_iir.coef_addr(0, ch, stage, k) + high)        # noqa: E731
    loud = test_set(2, 9)
    loud.taps = [[fir_coef.M_MAX] * 17, loud.taps[1]]
    wild = test_set(2, 9)
    off = eq_iir.ChannelEq(stages=[(eq_iir.ONE, 0, 0, 0, -eq_iir.ONE)])
    wild.images = lambda: [eq_iir.bank_image(off, wild.eq[1], path=(s, 0, 0)) for s in (1, 2)]
    path = test_set(2, 9)
    path.images = lambda: [eq_iir.bank_image(*path.eq, path=(s, 5, 0)) for s in (1, 2)]
    dry = test_set(2, 9)
    dry.eq[0].dry = eq_iir.UNITY_GAIN // 2
    bad = {"nothing": b"", "no set": b"x" * 42000, "a head alone": bytes(good[:128]), "one byte short": bytes(good[:-1]), "one word short": bytes(good[:-4]),
           "one word too long": bytes(good) + bytes(4), "too long for any set": bytes(43000),
           "a bit wrong in the head": damaged(40, b"\x01", False), "in the bands": damaged(132, b"\x01", False),
           "in the EQ": damaged(eq_at + 9, b"\x55", False), "in the FIR": damaged(len(good) - 9, b"\x55", False),
           "an EQ other than its checksum": damaged(eq_at + 9, b"\x55"), "a FIR other than its checksum": damaged(len(good) - 9, b"\x55"),
           "a band of an unknown type": damaged(128, b"\x09"), "a band that is no number": damaged(132, struct.pack("<f", float("nan"))),
           "33 bands": damaged(12, b"\x21"), "a name with a space": damaged(48, b"a b"), 'the name "DEFAULT"': damaged(48, b"DEFAULT".ljust(28, b"\0")),
           "a name without its end": damaged(48, b"x" * 28), "a warm-up too long": damaged(16, struct.pack("<I", 15001)),
           "a preamp that is no number": damaged(20, struct.pack("<f", float("nan"))), "a newer format": damaged(104, b"\x01"),
           "taps too large": loud.encode(), "a filter that runs away": wild.encode(), "another path": path.encode(), "another gain of the bypass": dry.encode()}
    assert word(0, 0, 0, 0) == eq_at
    for what, data in bad.items():
        code, ans = api.call("POST", "/api/sets", raw=data)
        check(code == 400 and "error" in ans, f"  refused: {what}: {ans.get('error')}")
    check(listed(api) == before, "  and the sets are the same as before")
    st = api.call("GET", "/api/status")[1]
    check(plays(st, n[0]), "  the sound too")
    st = play(n[1], "its file is as it was")

    # behind the settings' back
    code, st = api.call("PUT", "/api/input", {"input": 3})
    check(st["settings"]["input"] == 2 and st["settings"]["fpga_differs"] == ["input"],
          "input 3 is no setting: it stays 2, and the difference shows")
    code, st = api.call("POST", f"/api/sets/{n[0]}/play")
    check(code == 200 and st["fpga"]["input"] == 3 and plays(st, n[0]), "  a set plays from the test source, too")
    api.call("PUT", "/api/bypass", {"bypass": True})
    settle(api)
    upload(api, flat_eq())
    st0, st = settle(api), api.call("GET", "/api/status")[1]
    check(st["settings"]["fpga_differs"] == ["input", "set"] and slots(st)[0] is None, "an EQ through the debug API: no set of the box, and differs")
    st = play(n[1], "after that")
    api.call("PUT", "/api/input", {"input": 2})
    code, _ = api.call("PUT", "/api/settings/pause", {"seconds": -1})
    check(code == 400, "PUT /api/settings/pause -1 refused (400)")
    play(0, "the last one")
    code, ans = api.call("DELETE", f"/api/sets/{n[1]}")
    check(code == 200 and n[1] not in [s["id"] for s in ans["sets"]], "DELETE a set that does not play")
    st = api.call("GET", "/api/status")[1]
    check(slots(st) == (0, None) and st0 is not None, f"  its slot holds no set of the box any more: {st['fpga']['slots']}")


def flat_eq(n: int = 1024) -> list:
    """The commands that load a flat EQ on the delayed input, with clear."""
    img = eq_iir.bank_image(eq_iir.ChannelEq(), eq_iir.ChannelEq(), n.bit_length() - 6, (sp.SRC_DLY, 0, 0))
    return [("A", 1)] + [("D", w) for w in img] + [("X", sp.eq_crc(img))]


def check_backup(api: Api) -> None:
    """Save, Restore, Export and Import. What was on the box is taken in again at the end."""
    file = Path(tempfile.gettempdir()) / "fpga-eq-before-the-test.eqb"
    if file.exists():
        check(False, f"not tested: {file} is there, the box's own sets from a run that was cut off. Take it in again "
                     "(host/sets.py import) if the box doesn't have them, then delete it")
        return
    code, kept = api.call("GET", "/api/backup")
    check(code == 200, f"GET /api/backup: {len(kept)} bytes" if code == 200 else f"GET /api/backup: {kept}")
    if code != 200:
        print("      not tested: what is on the box could not be kept")
        return
    sets.decode_backup(kept)                    # also that the box would take it in again
    file.write_bytes(kept)
    try:
        code, ans = api.call("PUT", "/api/backup", raw=sets.encode_backup({}))
        check(code == 200 and len(listed(api)) == 1 and ans["settings"]["set"] == 0, "an empty backup: only \"Default\" is left")
        n = store(api, test_set(1, 1))
        api.call("PUT", "/api/input", {"input": 2})
        api.call("POST", f"/api/sets/{n}/play")
        api.call("PUT", "/api/auto_idle", {"auto_idle": True})
        code, st = api.call("POST", "/api/settings/save")
        check(code == 200 and st["settings"]["saved"] and not st["settings"]["unsaved_changes"], "saved")
        code, st = api.call("PUT", "/api/auto_idle", {"auto_idle": False})
        check(st["settings"]["unsaved_changes"], "auto idle alone is an unsaved change")
        api.call("POST", "/api/sets/0/play")
        code, st = api.call("PUT", "/api/input", {"input": 1})
        check(st["settings"]["unsaved_changes"], "other settings: unsaved changes")
        check(api.call("DELETE", f"/api/sets/{n}")[0] == 409, "the saved set can't be deleted (409)")
        code, st = api.call("POST", "/api/settings/restore")
        check(code == 200 and plays(st, n) and st["fpga"]["input"] == 2 and st["fpga"]["toslink"]["auto_idle"] and not st["settings"]["unsaved_changes"], "restored")
        code, out = api.call("GET", "/api/backup")
        got, saved = sets.decode_backup(out)
        check(got == {n: test_set(1, 1).encode()} and saved == (2, n, 0, 1), "the backup has the set as it came, and what is saved")

        # the largest one: 8 sets, all with FIRs of their own, over 8 others
        for seed in (1, 20):
            full = {}
            for k in range(1, 9):
                s = test_set(1, seed + k)
                s.name = f"full-{seed}-{k}"
                s.bands = [(s.bands[0] * 16), (s.bands[1] * 32)]
                full[k] = s.encode()
            data, t0 = sets.encode_backup(full, (1, 5, seed == 1, seed == 20)), time.monotonic()
            code, st = api.call("PUT", "/api/backup", raw=data)
            now = listed(api)
            check(code == 200 and [now[f"full-{seed}-{k}"]["id"] for k in range(1, 9)] == list(range(1, 9)) and len(now) == 9,
                  f"PUT /api/backup, {len(data)} bytes: 8 sets over {'one' if seed == 1 else '8 others'} in {time.monotonic() - t0:.1f} s"
                  + ("" if code == 200 else f": {st}"))
            check(code == 200 and st["settings"]["set"] == 5 and slots(st)[0] == 5 and st["settings"]["bypass"] == (seed == 1)
                  and st["fpga"]["toslink"]["auto_idle"] == st["settings"]["auto_idle"] == (seed == 20)
                  and st["settings"]["saved"] and not st["settings"]["unsaved_changes"] and st["settings"]["error"] is None, "  its set plays, and it is saved")
        code, ans = api.call("POST", "/api/sets", raw=test_set(1, 1).encode())
        check(code == 409, f"a ninth set is refused (409): {ans.get('error')}")
        check(api.call("GET", "/api/backup")[1] == data, "and Export gives the same file back")
        for _ in range(20):
            st = api.call("GET", "/api/status")[1]
            if slots(st)[1] == 0:
                break
            time.sleep(0.25)
        check(slots(st) == (5, 0), f'"Default" is ready beside it: {st["fpga"]["slots"]}')

        # what is no backup
        x = lambda sets_, saved=(1, 0, 0): sets.encode_backup(sets_, saved)     # noqa: E731
        twice = data[:20] + data[20:20 + 8 + len(full[1])] * 2
        import struct  # noqa: PLC0415
        import zlib  # noqa: PLC0415
        twice = struct.pack("<4s4I", b"EQB1", 2, 1, 0, 0) + twice[20:]
        twice += struct.pack("<I", zlib.crc32(twice))
        wrong = bytearray(data)
        wrong[100000] ^= 1
        sick = bytearray(full[2])
        sick[5000] ^= 1
        bad = {"nothing": b"", "something else": b"{}" * 500, "a set": full[1], "cut off": data[:-5000], "without its end": data[:-4],
               "too long": data + bytes(4), "one bit wrong": bytes(wrong), "a damaged set in a good backup": x({1: full[1], 2: bytes(sick)}),
               "a number twice": twice, "a name twice": x({1: full[1], 2: full[1]}), "the number 9": x({9: full[1]}), "the number 0": x({0: full[1]}),
               "a saved set that it does not have": x({1: full[1]}, (1, 2, 0)), "the input 3": x({1: full[1]}, (3, 1, 0)), "an unknown switch": x({1: full[1]}, (1, 1, 0, 0, 1)),
               "one byte more": data + b"x"}
        for what, raw in bad.items():
            code, ans = api.call("PUT", "/api/backup", raw=raw)
            check(code == 400 and "error" in ans, f"  refused: {what}: {ans.get('error')}")
        check(listed(api) == now and api.call("GET", "/api/backup")[1] == data, "  and nothing has changed")
    finally:
        done = False
        for _ in range(6):
            try:
                done = api.call("PUT", "/api/backup", raw=kept)[0] == 200
            except (OSError, ValueError):
                pass
            if done:
                break
            time.sleep(2.0)
        if done:
            file.unlink()
        check(done, "the box has its own sets and saved settings again" if done else
              f"NOT back: the box's own sets and saved settings; they are in {file} (host/sets.py import)")


def settle(api: Api) -> dict:
    """Wait for the end of a change, which refuses the next one; returns the status's `fpga`."""
    for _ in range(20):
        fpga = api.call("GET", "/api/status")[1]["fpga"]
        if not fpga["eq"]["change_running"]:
            break
        time.sleep(0.05)
    return fpga


def check_bypass(api: Api) -> None:
    eq = settle(api)["eq"]
    if eq["commits"] == 0:
        code, ans = api.call("PUT", "/api/bypass", {"bypass": False})
        check(code == 409 and "no filter set" in ans["error"],
              f"PUT /api/bypass False before the first upload refused (409): {ans.get('error')}")
        check(settle(api)["eq"]["bypass"], "  and the bypass is still on")
    upload(api, flat_eq())
    check(settle(api)["path"]["source"] == "delay", "a flat EQ is loaded")
    for on in (False, True, False):
        settle(api)
        code, st = api.call("PUT", "/api/bypass", {"bypass": on})
        check(code == 200 and st["fpga"]["eq"]["bypass"] == on, f"PUT /api/bypass {on}")
    check(last_commands(api)[-2:] == [sp.command("Y", 10 << 4).hex(), sp.command("T").hex()],
          "  frames sent equal selftest_proto.command('Y', 0xA0), command('T')")
    code, _ = api.call("PUT", "/api/bypass", {"bypass": 1})
    check(code == 400, "PUT /api/bypass 1 (not a boolean) refused (400)")


def check_mute(api: Api) -> None:
    for on in (True, False, True):
        code, st = api.call("PUT", "/api/mute", {"mute": on})
        check(code == 200 and st["fpga"]["mute"]["on"] == on, f"PUT /api/mute {on}")
    check(last_commands(api)[-2:] == [sp.command("M", sp.mute_data(True)).hex(),
                                      sp.command("T").hex()],
          "  frames sent equal selftest_proto.command('M', mute_data(True)), command('T')")
    time.sleep(0.1)
    st = api.call("GET", "/api/status")[1]["fpga"]
    check(st["mute"] == {"on": True, "fading": False, "by_reset": False}, f"  0.1 s later the fade is over: {st['mute']}")
    code, _ = api.call("PUT", "/api/mute", {"mute": "on"})
    check(code == 400, "PUT /api/mute 'on' (not a boolean) refused (400)")
    code, st = api.call("PUT", "/api/mute", {"mute": False})
    check(code == 200 and not st["fpga"]["mute"]["on"], "PUT /api/mute False")


def check_auto_idle(api: Api) -> None:
    for on in (True, False, True):
        code, st = api.call("PUT", "/api/auto_idle", {"auto_idle": on})
        check(code == 200 and st["fpga"]["toslink"]["auto_idle"] == on and (on or not st["fpga"]["toslink"]["idle"]) and st["settings"]["auto_idle"] == on
              and "auto_idle" not in st["settings"]["fpga_differs"], f"PUT /api/auto_idle {on}")
    check(last_commands(api)[-2:] == [sp.command("i", 1).hex(), sp.command("T").hex()],
          "  frames sent equal selftest_proto.command('i', 1), command('T')")
    code, _ = api.call("PUT", "/api/auto_idle", {"auto_idle": 1})
    check(code == 400, "PUT /api/auto_idle 1 (not a boolean) refused (400)")
    _, ans = upload(api, [("i", 0)])
    st = api.call("GET", "/api/status")[1]
    check(not st["fpga"]["toslink"]["auto_idle"] and st["settings"]["auto_idle"] and "auto_idle" in st["settings"]["fpga_differs"],
          "  switched off behind the XIAO's back: it shows as a difference")
    code, st = api.call("POST", f"/api/sets/{st['settings']['set']}/play")
    check(code == 200 and not st["fpga"]["toslink"]["auto_idle"], "  which choosing a set leaves alone, as the input")
    code, st = api.call("PUT", "/api/auto_idle", {"auto_idle": False})
    check(code == 200 and not st["settings"]["auto_idle"], "PUT /api/auto_idle False")


def upload(api: Api, cmds):
    code, ans = api.call("POST", "/api/debug/commands",
                         {"commands": [[c, v] for c, v in cmds]})
    return code, ans.get("record")


def check_upload(api: Api) -> None:
    _, st = api.call("GET", "/api/status")
    eq = st["fpga"]["eq"]
    n = eq["bank_words"]
    check(n > 0, f"EQ kind {eq['kind']}: {n} words per bank upload")
    if n == 0:
        return          # not a Cmod A7: no upload goes to it
    settle(api)
    code, st = api.call("PUT", "/api/bypass", {"bypass": True})
    if code != 200 or not st["fpga"]["eq"]["bypass"]:
        check(False, "bypass on before the random EQ: not set, so no upload")
        return
    rng = random.Random(1)
    words = [rng.getrandbits(32) for _ in range(n)]
    for ch in (0, 1):       # not random: keep the source and the delays, unity gain in the bypass
        i = 2 * eq_iir.coef_addr(0, ch, 0, eq_iir.K_PATH, n.bit_length() - 6)
        words[i:i + 4] = [0, 0, eq_iir.UNITY_GAIN & 0xFFFFFFFF, eq_iir.UNITY_GAIN >> 32]
    crc = sp.eq_crc(words)
    body = [("A", 1)] + [("D", w) for w in words]       # with clear: it may be the first one

    def counters(rec):
        return rec["commands"]["accepted"], rec["commands"]["rejected"], rec["eq"]["commits"]

    time.sleep(0.3)         # a record newer than every command so far (one comes per 21 ms)
    before = settle(api)
    ok0, bad0, com0 = counters(before)
    code, rec = upload(api, body + [("X", crc)])
    check(code == 200, f"upload of a whole bank ({n} words) answered")
    if code == 200:
        ok1, bad1, com1 = counters(rec)
        new = 1 - before["slot"]
        check(rec["slots"][new] == {"set": None, "crc": f"{crc:08x}"} and com1 - com0 == 1,
              f"  committed: slot {new} has the CRC {rec['slots'][new]['crc']} = zlib {crc:08x}")
        check(bad1 == bad0 and ok1 - ok0 == n + 3,
              f"  all {n + 3} commands accepted (A, {n} D, X, T)")

    settle(api)
    code, rec = upload(api, body + [("X", crc ^ 1)])
    check(code == 200 and rec["slot"] == new and rec["slots"][new]["crc"] == f"{crc:08x}" and rec["slots"][1 - new]["crc"] is None
          and rec["commands"]["rejected"] - bad1 == 1,
          "  a wrong CRC is rejected: the active slot stays, the spare one is empty")
    code, rec2 = upload(api, body[:11] + [("X", sp.eq_crc(words[:10]))])
    check(code == 200 and rec2["slots"][new]["crc"] == f"{crc:08x}" and not rec2["eq"]["upload_open"]
          and rec2["commands"]["rejected"] - rec["commands"]["rejected"] == 1,
          "  a short upload (10 words) is rejected and closed")


def restore(api: Api, before: dict) -> None:
    """Input, set, bypass, auto idle and mute from `before` (a status). Every step is tried again for a while: the run may have
    ended because the network failed."""
    def step(what: str, method: str, path: str, body, done) -> None:
        why = ""
        for _ in range(6):
            try:
                code, ans = api.call(method, path, body)
                if code == 200 and done(api.call("GET", "/api/status")[1]):
                    check(True, f"restored: {what}")
                    return
                why = f"HTTP {code}: {ans.get('error', 'not taken over')}"
            except (OSError, ValueError, TypeError) as e:   # network, half an answer, no record
                why = f"{type(e).__name__}: {e}"
            time.sleep(1.0)
        check(False, f"NOT restored: {what} ({why})")

    s, f = before["settings"], before["fpga"]
    step("no pause", "PUT", "/api/settings/pause", {"seconds": 0}, lambda st: True)
    step(f"set {s['set']}", "POST", f"/api/sets/{s['set']}/play", None, lambda st: plays(st, s["set"]))
    if s["bypass"]:
        step("bypass on", "PUT", "/api/bypass", {"bypass": True}, lambda st: st["fpga"]["eq"]["bypass"])
    for n in dict.fromkeys((s["input"], f["input"])):           # the setting, then perhaps the test source
        step(f"input {n}", "PUT", "/api/input", {"input": n}, lambda st: st["fpga"]["input"] == n)
    step(f"auto idle {'on' if s['auto_idle'] else 'off'}", "PUT", "/api/auto_idle", {"auto_idle": s["auto_idle"]},
         lambda st: st["fpga"]["toslink"]["auto_idle"] == s["auto_idle"])
    mute = f["mute"]["on"]
    step(f"mute {'on' if mute else 'off'}", "PUT", "/api/mute", {"mute": mute},
         lambda st: st["fpga"]["mute"]["on"] == mute)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="eq.local")
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--lock-test", action="store_true",
                    help="also drop the PLL's lock (100, 100,000 and 7,000,000 cycles)")
    ap.add_argument("--flash", action="store_true", help="also save settings and take in backups (the box's own is put back)")
    args = ap.parse_args()
    api = Api(args.host, args.timeout)

    code, st = api.call("GET", "/api/status")
    check(code == 200 and st.get("fpga") is not None, "GET /api/status has an FPGA record")
    if code != 200 or not st.get("fpga"):
        return 1
    for _ in range(40):
        if not st["fpga"]["mute"]["by_reset"]:
            break
        time.sleep(0.25)                # the XIAO is restoring its settings
        st = api.call("GET", "/api/status")[1]
    if st["fpga"]["mute"]["by_reset"] or st["settings"]["state"] != "idle":
        check(False, f"the FPGA's settings are not back after a reset ({st['settings']}): nothing tested")
        return 1
    print(f"      firmware {st['firmware']}, link {st['link']['transport']}, "
          f"Wi-Fi {st['wifi']['rssi_dbm']} dBm, EQ {st['fpga']['eq']['kind']}")

    compare_record(api)
    check_xiao(st)
    check_wifi(api, st)
    check_monitor(st)
    check_events(api)
    try:
        check_input(api)
        check_bypass(api)
        check_mute(api)
        check_auto_idle(api)
        check_upload(api)
        compare_record(api)   # again, with non-zero counters, CRC and bank
        check_sets(api)
        if args.flash:
            check_backup(api)
        if args.lock_test:
            for cycles, paused, mute in ((100, True, False), (100_000, False, True), (7_000_000, False, False)):
                lock_test(api, cycles, paused, mute)
                time.sleep(2.0)     # the watchdog clock's count needs 0.74 s
            check_events(api)
    finally:
        restore(api, st)
        forget_tests(api)
    print(f"\n{'all checks passed' if not failures else f'{failures} check(s) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
