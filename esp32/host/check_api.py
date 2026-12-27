"""Check the XIAO's HTTP API and FPGA link over the network, against the Python reference
protocol (host/selftest_proto.py, docs/uart-link.md).

    uv run python esp32/host/check_api.py --host 192.168.6.10   (or eq.local)

Needs the firmware's debug API (Kconfig EQ_DEBUG_API). With the mock FPGA it checks:
- the latest record as received (hex, from the C encoder) parses with selftest_proto's
  Parser, and the firmware's decoding of it (C) matches field by field;
- the command frames the firmware sends equal selftest_proto.command();
- PUT /api/input, /api/bypass and /api/mute take effect and refuse bad requests; the bypass
  can't go off before the first upload after a reset;
- EQ uploads through the raw command API: a whole bank with zlib's CRC-32 commits (the
  mock's CRC-32 matches zlib), a wrong CRC and a short upload are rejected;
- the XIAO's uptime, temperature and two supply rails are there; the FPGA's
  board sensors in units match selftest_proto.Sensors for the same record;
- the monitor: the FPGA runs, its lock wire, its supplies over the last second;
- GET /api/events: the FPGA's stored lock losses, all of them, in order, and the XIAO's events.
On the real FPGA (UART) the same checks apply, but they change its input, bypass, mute
and EQ.
The uploaded EQ is random numbers, which would be loud noise: it is uploaded with the bypass
on (its gain is 1), and at the end, also after an error or Ctrl+C, a flat EQ is loaded and the input,
bypass and mute are set back. The EQ from before the run is lost (the FPGA can't be asked for it), and a
FIR that played is switched out.
--lock-test also drops the PLL's lock on purpose (three times), which stops the audio and
resets every setting but the mute, which must stay on through it.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import random
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "host"), str(ROOT)]
import selftest_proto as sp  # noqa: E402
from model import eq_iir  # noqa: E402
from model.eq_fir import D_RESET  # noqa: E402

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
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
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
        "mute": ({"on": s.mute, "fading": s.mute_fade}, d["mute"]),
        "generator": ({"on": s.src_on, "rate_hz": sp.RATE_HZ[s.src_rate]}, d["generator"]),
        "errors": ({"parity": s.parity_err, "coding": s.frame_err, "rx_unlocks": s.rx_unlocks,
                    "tracker_unlocks": s.track_unlocks}, d["errors"]),
        "commands": ({"accepted": s.cmd_ok, "rejected": s.cmd_bad, "frames_usb": s.frames_p1,
                      "frames_xiao": s.frames_p2}, d["commands"]),
        "eq": ({"kind": "Cmod A7" if s.eq_kind == sp.EQ_KIND_A7 else "unknown",
                "biquads": 1 << s.eq_stage_log2,
                "bank_words": sp.eq_bank_words(s.eq_kind, s.eq_stage_log2),
                "bypass": s.eq_bypass, "bank": s.eq_bank, "crc": f"{s.eq_crc:08x}",
                "commits": s.eq_commits, "upload_open": s.eq_open,
                "change_running": s.eq_change}, d["eq"]),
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
    return ev


def check_gate(api: Api, hold_us: float) -> None:
    """Right after a lock test: the XIAO sends nothing until the lock wire has been high for
    100 ms, and then talks again."""
    t0, refused, sent = time.monotonic(), 0, 0
    while time.monotonic() - t0 < 2.0:
        code, ans = api.call("PUT", "/api/bypass", {"bypass": True})    # the default anyway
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


def lock_test(api: Api, cycles: int) -> None:
    """Hold the PLL in reset for `cycles` of the watchdog's clock and check what the XIAO
    makes of it, on its own wire and from the records."""
    code, a = api.call("GET", "/api/status")
    if not a["fpga_sensors"]["watchdog_clock_hz"]:
        time.sleep(2.0)
        a = api.call("GET", "/api/status")[1]
    code, _ = api.call("PUT", "/api/input", {"input": 3})               # something to lose
    check(code == 200, "input 3 before the lock test")
    code, _ = api.call("PUT", "/api/mute", {"mute": True})               # and one to keep
    check(code == 200, "mute on before the lock test")
    f = a["fpga_sensors"]["watchdog_clock_hz"]
    hold_us = cycles / f * 1e6
    uart = a["link"]["transport"] == "uart"
    # the reset takes the answer with it (the mock FPGA has no lock wire and answers)
    t0 = time.monotonic()
    code, ans = api.call("POST", "/api/debug/commands", {"commands": [["B", cycles]]})
    check(code == (502 if uart else 200), f"lock test of {hold_us:.1f} us sent: HTTP {code} "
          f"{ans.get('error', '')}")
    if uart:
        check_gate(api, hold_us)
    time.sleep(1.0)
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
    # whole seconds, rounded down; a request may take seconds when the Wi-Fi is bad
    check(t1 - t0 - 1.5 <= e["ago_s"] <= t2 - t0, f"  {e['ago_s']} s ago; the command was sent "
          f"{t1 - t0:.1f} to {t2 - t0:.1f} s before the answer")
    print(f"      {e}")
    check(e["lock_test"] and e["watchdog_resets"] == b["fpga_sensors"]["watchdog_resets"]
          - a["fpga_sensors"]["watchdog_resets"], "  as a test, with its watchdog resets")
    check(e["rail_5v_min_v"] is not None and e["gap_ms"] is not None, "  seen by the XIAO as it happened")
    check(e["outage_us"] is not None and hold_us - 1 <= e["outage_us"],
          f"  unlocked for {e['outage_us']} us by the FPGA's count")
    if b["link"]["transport"] == "uart" and w0["driven"]:
        check(w1["dips"] == w0["dips"] + 1 and e["wire_us"] == w1["last_us"], "  one dip on the wire")
        # the FPGA's clock is known to about 0.1 % (it drifts); its count is good to 3 cycles
        check(abs(w1["last_us"] - e["outage_us"]) <= 0.2 + 0.005 * e["outage_us"],
              f"  the wire's time agrees: {w1['last_us']} us")
    check(b["fpga"]["input"] == 1 and b["fpga"]["eq"]["commits"] == 0,
          "  the settings are the defaults again")
    check(b["fpga"]["mute"]["on"], "  but the mute stayed on")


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


def flat_eq(n: int) -> tuple[list, str]:
    """The commands that load a flat EQ (n words) with clear, and its CRC. Its source is the
    delayed input: a FIR that plays would be too loud with the unity gain."""
    img = eq_iir.bank_image(eq_iir.ChannelEq(), eq_iir.ChannelEq(), n.bit_length() - 6,
                            (sp.SRC_DLY, D_RESET, D_RESET))
    crc = sp.eq_crc(img)                                                # n = 2^(stages + 5)
    return [("A", 1)] + [("D", w) for w in img] + [("X", crc)], f"{crc:08x}"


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
        check(code == 409 and "no EQ" in ans["error"],
              f"PUT /api/bypass False before the first upload refused (409): {ans.get('error')}")
        check(settle(api)["eq"]["bypass"], "  and the bypass is still on")
    if eq["bank_words"]:
        cmds, crc = flat_eq(eq["bank_words"])
        upload(api, cmds)
        check(settle(api)["eq"]["crc"] == crc, "a flat EQ is loaded")
    for on in (False, True, False):
        settle(api)
        code, st = api.call("PUT", "/api/bypass", {"bypass": on})
        check(code == 200 and st["fpga"]["eq"]["bypass"] == on, f"PUT /api/bypass {on}")
    check(last_commands(api)[-2:] == [sp.command("Y", 0).hex(), sp.command("T").hex()],
          "  frames sent equal selftest_proto.command('Y', 0), command('T')")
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
    check(st["mute"] == {"on": True, "fading": False}, f"  0.1 s later the fade is over: {st['mute']}")
    code, _ = api.call("PUT", "/api/mute", {"mute": "on"})
    check(code == 400, "PUT /api/mute 'on' (not a boolean) refused (400)")
    code, st = api.call("PUT", "/api/mute", {"mute": False})
    check(code == 200 and not st["fpga"]["mute"]["on"], "PUT /api/mute False")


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
        check(rec["eq"]["crc"] == f"{crc:08x}" and com1 - com0 == 1
              and rec["eq"]["bank"] != before["eq"]["bank"],
              f"  committed: active CRC {rec['eq']['crc']} = zlib {crc:08x}, bank switched")
        check(bad1 == bad0 and ok1 - ok0 == n + 3,
              f"  all {n + 3} commands accepted (A, {n} D, X, T)")

    settle(api)
    code, rec = upload(api, body + [("X", crc ^ 1)])
    check(code == 200 and rec["eq"]["crc"] == f"{crc:08x}"
          and rec["commands"]["rejected"] - bad1 == 1,
          "  a wrong CRC is rejected and the active bank stays")
    code, rec2 = upload(api, body[:11] + [("X", sp.eq_crc(words[:10]))])
    check(code == 200 and rec2["eq"]["crc"] == f"{crc:08x}" and not rec2["eq"]["upload_open"]
          and rec2["commands"]["rejected"] - rec["commands"]["rejected"] == 1,
          "  a short upload (10 words) is rejected and closed")


def restore(api: Api, before: dict) -> None:
    """A flat EQ, then the input, the bypass and the mute from `before` (a status's `fpga`). Every step is
    tried again for a while: the run may have ended because the network failed."""
    def step(what: str, method: str, path: str, body: dict, done) -> bool:
        why = ""
        for _ in range(6):
            try:
                code, ans = api.call(method, path, body)
                if code == 200 and done(api.call("GET", "/api/status")[1]["fpga"]):
                    check(True, f"restored: {what}")
                    return True
                why = f"HTTP {code}: {ans.get('error', 'not taken over')}"
            except (OSError, ValueError, TypeError) as e:   # network, half an answer, no record
                why = f"{type(e).__name__}: {e}"
            time.sleep(1.0)
        check(False, f"NOT restored: {what} ({why})")
        return False

    n = before["eq"]["bank_words"]
    flat = True
    if n:
        step("bypass on", "PUT", "/api/bypass", {"bypass": True}, lambda f: f["eq"]["bypass"])
        cmds, crc = flat_eq(n)
        flat = step("a flat EQ", "POST", "/api/debug/commands", {"commands": cmds},
                    lambda f: f["eq"]["crc"] == crc)
    step(f"input {before['input']}", "PUT", "/api/input", {"input": before["input"]},
         lambda f: f["input"] == before["input"])
    if not flat:
        print("      The EQ may hold random numbers: leave the bypass on until another EQ is "
              "loaded or the FPGA restarted.")
    elif not before["eq"]["bypass"]:
        step("bypass off", "PUT", "/api/bypass", {"bypass": False},
             lambda f: not f["eq"]["bypass"])
    mute = before["mute"]["on"]
    step(f"mute {'on' if mute else 'off'}", "PUT", "/api/mute", {"mute": mute},
         lambda f: f["mute"]["on"] == mute)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="eq.local")
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--lock-test", action="store_true",
                    help="also drop the PLL's lock (100, 100,000 and 7,000,000 cycles)")
    args = ap.parse_args()
    api = Api(args.host, args.timeout)

    code, st = api.call("GET", "/api/status")
    check(code == 200 and st.get("fpga") is not None, "GET /api/status has an FPGA record")
    if code != 200 or not st.get("fpga"):
        return 1
    print(f"      firmware {st['firmware']}, link {st['link']['transport']}, "
          f"Wi-Fi {st['wifi']['rssi_dbm']} dBm, EQ {st['fpga']['eq']['kind']}")

    compare_record(api)
    check_xiao(st)
    check_monitor(st)
    check_events(api)
    try:
        check_input(api)
        check_bypass(api)
        check_mute(api)
        check_upload(api)
        compare_record(api)   # again, with non-zero counters, CRC and bank
        if args.lock_test:
            for cycles in (100, 100_000, 7_000_000):
                lock_test(api, cycles)
                time.sleep(2.0)     # the watchdog clock's count needs 0.74 s
            check_events(api)
    finally:
        restore(api, st["fpga"])
    print(f"\n{'all checks passed' if not failures else f'{failures} check(s) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
