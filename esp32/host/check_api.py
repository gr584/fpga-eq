"""Check the XIAO's HTTP API and FPGA link over the network, against the Python reference
protocol (host/selftest_proto.py, docs/uart-link.md).

    uv run python esp32/host/check_api.py --host 192.168.6.10   (or eq.local)

Needs the firmware's debug API (Kconfig EQ_DEBUG_API). With the mock FPGA it checks:
- the latest record as received (hex, from the C encoder) parses with selftest_proto's
  Parser, and the firmware's decoding of it (C) matches field by field;
- the command frames the firmware sends equal selftest_proto.command();
- PUT /api/input, /api/bypass and /api/mute take effect and refuse bad requests; the bypass
  can't go off before the first upload after a reset;
- the settings: import, export, the EQ alone, what is refused, what the FPGA has otherwise;
- the stored FIRs: store, read back, use in the settings with the FPGA's bank chosen by the XIAO,
  what is refused (too large, too short, one that is used), delete;
- EQ uploads through the raw command API: a whole bank with zlib's CRC-32 commits (the
  mock's CRC-32 matches zlib), a wrong CRC and a short upload are rejected;
- the XIAO's uptime, temperature and two supply rails are there; the FPGA's
  board sensors in units match selftest_proto.Sensors for the same record;
- the monitor: the FPGA runs, its lock wire, its supplies over the last second;
- GET /api/events: the FPGA's stored lock losses, all of them, in order, and the XIAO's events.
On the real FPGA (UART) the same checks apply, but they change its input, bypass, mute
and EQ.
The uploaded EQ is random numbers, which would be loud noise: it is uploaded with the bypass
on (its gain is 1), and at the end, also after an error or Ctrl+C, a flat EQ is loaded and the
applied settings, the input, bypass and mute are set back. An EQ that was not applied through
the API is lost (the FPGA can't be asked for it), and a FIR that played is switched out.
--lock-test also drops the PLL's lock on purpose (three times), which stops the audio and resets the
FPGA: it must be muted then until the XIAO has restored the settings.
--flash also saves settings (with a FIR), restores and deletes them; the ones saved before are saved again.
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
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "host"), str(ROOT)]

import numpy as np  # noqa: E402

import selftest_proto as sp  # noqa: E402
from model import eq_coef, eq_iir  # noqa: E402
from model import fir_coef  # noqa: E402
from model.eq_fir import D_RESET, N_TAPS  # noqa: E402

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
        "mute": ({"on": s.mute, "fading": s.mute_fade, "by_reset": s.mute_reset}, d["mute"]),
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
    code, ref = store(api, TESTS[0], test_fir(1))
    want = example(3.0, fir={k: ref[k] for k in ("name", "crc")})
    code, _ = api.call("PUT", "/api/settings", want)                    # something to lose
    check(code == 200, "settings with a FIR and an EQ before the lock test")
    code, _ = api.call("PUT", "/api/mute", {"mute": mute})
    check(code == 200, f"mute {'on' if mute else 'off'} before the lock test")
    api.call("PUT", "/api/settings/pause", {"seconds": 60 if paused else 0})
    restores = api.call("GET", "/api/status")[1]["settings"]["restores"]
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
    # whole seconds, rounded down; a request may take seconds when the Wi-Fi is bad
    check(t1 - t0 - 1.5 <= e["ago_s"] <= t2 - t0, f"  {e['ago_s']} s ago; the command was sent "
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
              and b["fpga"]["mute"] == {"on": True, "fading": False, "by_reset": True}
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
    check(plays(b["fpga"], want), "  the FPGA has them: input, bypass, EQ")
    time.sleep(0.1)
    m = api.call("GET", "/api/status")[1]["fpga"]["mute"]
    check(m == {"on": mute, "fading": False, "by_reset": False}, f"  and the mute as it was: {m}")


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


def example(gain_db: float, bypass: bool = False, input_: int = 1, fir: dict | None = None) -> dict:
    """Settings with a small EQ of its own (gain_db: a peak at 1 kHz, below a preamp). fir: {"name",
    "crc"} of a stored one, whose scaled peak gain is 1."""
    ch = eq_iir.ChannelEq([eq_iir.stage_words(eq_iir.peak(1000.0, 1.0, gain_db)),
                           eq_iir.stage_words(eq_iir.peak(45.0, 8.0, -6.0))],
                          eq_iir.gain_word_db(-abs(gain_db) - 1.0))
    img = eq_iir.bank_image(ch, ch, path=(sp.SRC_F0 if fir else sp.SRC_DLY, D_RESET, D_RESET))
    return {"format": 2, "input": input_, "bypass": bypass, "fir": fir,
            "eq": {"crc": f"{sp.eq_crc(img):08x}", "warmup": eq_iir.warm_code(ch.stages, db=90.0),
                   "image": eq_coef.image_hex(img)}}


FIRS: dict[str, list[int]] = {}      # the words of the filters this run has stored, by checksum


def plays(fpga: dict, s: dict) -> bool:
    if fpga["input"] != s["input"] or fpga["eq"]["bypass"] != s["bypass"]:
        return False
    if s["eq"] is None:                     # the plain input: as after a reset, or a flat EQ
        return (fpga["path"] == {"tap": "dry", "source": "delay", "delay": [D_RESET, D_RESET]}
                and fpga["eq"]["crc"] in ("00000000", flat_eq(1024)[1]))
    if s["fir"] is None:
        return fpga["path"]["source"] == "delay" and fpga["eq"]["crc"] == s["eq"]["crc"]
    # the XIAO chooses the bank, and changes the EQ's source to match
    if fpga["path"]["source"] not in ("f0", "f1"):
        return False
    k = int(fpga["path"]["source"][1])
    img = eq_coef.image_from_hex(s["eq"]["image"])
    img[12] = img[12] & ~(3 << 16) | (sp.SRC_F0 + k) << 16
    words = FIRS.get(s["fir"]["crc"])       # None: stored before, so its bank's checksum is not known
    return (fpga["eq"]["crc"] == f"{sp.eq_crc(img):08x}" and fpga["fir"]["banks"][k] is not None
            and (words is None or fpga["fir"]["banks"][k] == f"{fir_coef.fir_crc(k, words):08x}"))


def test_fir(seed: int) -> bytes:
    """The words of a harmless filter: a unit tap at 1,024 and small random ones behind it."""
    h = [np.concatenate([np.zeros(D_RESET), [1.0], 1e-4 * np.random.default_rng(seed + c).normal(size=3000)])
         for c in (0, 1)]
    words = fir_coef.fir_image(*(fir_coef.quantize(x, fir_coef.scale(x)) for x in h))
    FIRS[f"{fir_coef.words_crc(words):08x}"] = words
    return b"".join(w.to_bytes(4, "little") for w in words)


def store(api: "Api", name: str, data: bytes) -> tuple[int, dict]:
    return api.call("PUT", f"/api/firs/{name}", raw=data)


TESTS = ("check-api-1", "check-api-2")


def forget_tests(api: "Api") -> None:
    """The presets first: they hold the filters."""
    for name, kind in [(n, k) for k in ("presets", "firs") for n in (*TESTS, "check-api-3")]:
        why = ""
        for _ in range(5):
            try:
                code, ans = api.call("DELETE", f"/api/{kind}/{name}")
                if code in (200, 404):
                    break
                why = f"HTTP {code}: {ans.get('error')}"
            except (OSError, ValueError) as e:
                why = f"{type(e).__name__}: {e}"
            time.sleep(1.0)
        else:
            check(False, f"{name} is still in the XIAO's {kind}: {why}")


def check_firs(api: "Api") -> None:
    names = lambda: [x["name"] for x in api.call("GET", "/api/firs")[1]["firs"]]    # noqa: E731
    code, ans = api.call("GET", "/api/firs")
    check(code == 200, f"GET /api/firs: {len(ans['firs'])} of {ans['max']} stored: {ans['firs']}")
    if len(ans["firs"]) + 3 > ans["max"]:
        check(False, "not tested: no room for three more")
        return
    forget_tests(api)
    one, two = test_fir(1), test_fir(2)
    refs = []
    for name, data in zip(TESTS, (one, two)):
        t = time.monotonic()
        code, ans = store(api, name, data)
        crc = f"{zlib.crc32(data):08x}"
        check(code == 200 and ans == {"name": name, "crc": crc, "in_use": False, "presets": []},
              f"PUT /api/firs/{name} in {time.monotonic() - t:.1f} s: {ans}")
        refs.append({"name": name, "crc": crc})
    check(set(TESTS) <= set(names()), "  both are in the list")
    with urllib.request.urlopen(f"{api.base}/api/firs/{TESTS[0]}", timeout=api.timeout) as r:
        check(r.read() == one, "  GET gives the same bytes back")

    a, b = example(3.0, fir=refs[0]), example(-4.0, fir=refs[1])
    code, st = api.call("PUT", "/api/settings", a)
    check(code == 200 and plays(st["fpga"], a) and st["settings"]["fir"] == TESTS[0]
          and st["settings"]["fpga_differs"] == [], f"settings with a FIR: {code} {st.get('error', '')}")
    if code != 200:
        return
    check(api.call("GET", "/api/settings")[1] == a, "  GET /api/settings gives the same file")
    first = st["fpga"]["path"]["source"]
    code, st = api.call("PUT", "/api/settings", b)
    check(code == 200 and plays(st["fpga"], b) and st["fpga"]["path"]["source"] != first,
          "another FIR goes into the other bank")
    seals = st["fpga"]["commands"]["accepted"]
    code, st = api.call("PUT", "/api/settings", a)
    sent = st["fpga"]["commands"]["accepted"] - seals
    check(code == 200 and plays(st["fpga"], a) and sent < 2000, f"back to the first, which is still there: {sent} commands")
    code, st = api.call("PUT", "/api/eq", example(-2.0, fir=refs[0])["eq"])
    check(code == 200 and plays(st["fpga"], example(-2.0, fir=refs[0])), "PUT /api/eq keeps the FIR")
    code, ans = api.call("PUT", "/api/eq", example(-2.0)["eq"])
    check(code == 409, f"  and refuses an EQ made without one (409): {ans.get('error')}")
    code, ans = api.call("DELETE", f"/api/firs/{TESTS[0]}")
    check(code == 409, f"  it can't be deleted while it is used (409): {ans.get('error')}")
    code, ans = store(api, TESTS[0], two)
    check(code == 409, f"  nor replaced by another one (409): {ans.get('error')}")
    check(store(api, TESTS[0], one)[0] == 200, "  the same one again is no change")

    loud = fir_coef.pack(([fir_coef.M_MAX] * 17 + [0] * (N_TAPS - 17)) * 2)
    for what, name, data in (("a word too short", "check-api-3", one[:-4]), ("empty", "check-api-3", b""),
                             ("a word too long", "check-api-3", one + b"\0" * 4),
                             ("taps too large", "check-api-3", b"".join(w.to_bytes(4, "little") for w in loud)),
                             ("a name with a dot", "a.b", one), ("a name too long", "x" * 25, one)):
        code, ans = store(api, name, data)
        check(code == 400 and "error" in ans, f"  refused: {what}: {ans.get('error')}")
    check("check-api-3" not in names(), "  and nothing of them is stored")
    for what, body in {"a FIR that is not there": a | {"fir": {"name": "check-api-3", "crc": refs[0]["crc"]}},
                       "a FIR with another checksum": a | {"fir": refs[0] | {"crc": refs[1]["crc"]}},
                       "a FIR without an EQ": a | {"eq": None, "bypass": True},
                       "a FIR and an EQ made without one": a | {"eq": example(3.0)["eq"]},
                       "an EQ made for a FIR, without it": a | {"fir": None},
                       "no fir": {k: v for k, v in a.items() if k != "fir"}}.items():
        code, ans = api.call("PUT", "/api/settings", body)
        check(code == 400 and "error" in ans, f"  refused: {what}: {ans.get('error')}")
    none = {"format": 2, "input": 1, "bypass": True, "fir": None, "eq": None}
    code, st = api.call("PUT", "/api/settings", none)
    check(code == 200 and plays(st["fpga"], none) and st["fpga"]["eq"]["crc"] == flat_eq(1024)[1]
          and st["settings"]["fpga_differs"] == [], "settings without an EQ: the plain input, nothing left of the filter")
    code, st = api.call("PUT", "/api/settings", example(3.0))
    check(code == 200 and plays(st["fpga"], example(3.0)) and st["settings"]["fir"] is None, "settings without a FIR again")
    code, ans = api.call("DELETE", f"/api/firs/{TESTS[1]}")
    check(code == 200 and TESTS[1] not in names(), "deleted, now that it is not used")
    code, _ = api.call("GET", f"/api/firs/{TESTS[1]}")
    check(code == 404, "  and gone (404)")


def check_presets(api: "Api") -> None:
    code, ans = api.call("GET", "/api/presets")
    check(code == 200, f"GET /api/presets: {len(ans['presets'])} of {ans['max']} stored: {ans['presets']}")
    if len(ans["presets"]) + 2 > ans["max"] or len(api.call("GET", "/api/firs")[1]["firs"]) + 1 > 16:
        check(False, "not tested: no room for two presets and a FIR")
        return
    before = ans["presets"]
    get = lambda: [p for p in api.call("GET", "/api/presets")[1]["presets"] if p not in before]    # noqa: E731
    forget_tests(api)
    one, two = TESTS
    data = test_fir(3)
    code, ref = store(api, one, data)
    ref = {k: ref[k] for k in ("name", "crc")}
    a, b = example(3.0, fir=ref), example(-4.0)
    code, st = api.call("PUT", "/api/settings", a)
    saved = st["settings"]["saved"], api.call("GET", "/api/settings")[1]
    code, ans = api.call("POST", f"/api/presets/{one}/store")
    info = {"name": one, "fir": one, "eq_crc": a["eq"]["crc"]}
    check(code == 200 and get() == [info], f"the applied FIR and EQ stored as a preset: {code} {get()}")
    code, ans = api.call("PUT", f"/api/presets/{two}", b)
    check(code == 200 and get() == [info, {"name": two, "fir": None, "eq_crc": b["eq"]["crc"]}],
          "another one from a file, an EQ alone")
    check((api.call("GET", "/api/status")[1]["settings"]["saved"], api.call("GET", "/api/settings")[1]) == saved,
          "  what plays and what is saved stay as they were")
    check(api.call("GET", f"/api/presets/{one}")[1] == a, "  GET gives the first one as a settings file")

    for name, want in ((two, b), (one, a), (two, b)):
        t = time.monotonic()
        code, st = api.call("POST", f"/api/presets/{name}/apply")
        check(code == 200 and plays(st["fpga"], want) and st["settings"]["fpga_differs"] == [],
              f"played: {name}, in {time.monotonic() - t:.2f} s {st.get('error', '')}")
    api.call("PUT", "/api/bypass", {"bypass": True})
    settle(api)
    api.call("PUT", "/api/input", {"input": 3})
    api.call("PUT", "/api/mute", {"mute": True})
    code, st = api.call("POST", f"/api/presets/{one}/apply")
    check(code == 200 and plays(st["fpga"], a | {"input": 3}) and st["settings"]["input"] == 1
          and st["fpga"]["mute"]["on"], "  one switches the bypass off, and leaves the input and the mute alone")
    api.call("PUT", "/api/mute", {"mute": False})
    settle(api)

    code, st = api.call("POST", f"/api/presets/{two}/apply")     # so that only the preset holds the FIR
    for method, raw, what in (("DELETE", None, "deleted"), ("PUT", test_fir(4), "replaced")):
        code, ans = api.call(method, f"/api/firs/{one}", raw=raw)
        check(code == 409 and one in ans["error"], f"  a preset's FIR can't be {what} (409): {ans.get('error')}")
    firs = {x["name"]: x for x in api.call("GET", "/api/firs")[1]["firs"]}
    check(firs[one]["presets"] == [one] and not firs[one]["in_use"], "  and its list says why")
    code, ans = api.call("PUT", f"/api/presets/{one}", b)
    check(code == 200 and get()[0] == {"name": one, "fir": None, "eq_crc": b["eq"]["crc"]}, "a preset replaced")
    check(api.call("DELETE", f"/api/firs/{one}")[0] == 200, "  and its FIR is free again")

    for what, method, path, body, codes in (
            ("a name with a dot", "PUT", "a.b", b, (400,)), ("a name too long", "PUT", "x" * 25, b, (400,)),
            ("a FIR that is not there", "PUT", "check-api-3", a, (400,)), ("no settings", "PUT", "check-api-3", {}, (400,)),
            ("the plain input", "PUT", "check-api-3", b | {"eq": None, "bypass": True}, (409,)),
            ("one that is not there, played", "POST", "check-api-3/apply", None, (404,)),
            ("another word", "POST", f"{one}/play", None, (404,)), ("no name", "POST", "/apply", None, (404,)),
            ("one that is not there, deleted", "DELETE", "check-api-3", None, (404,)),
            ("one that is not there, read", "GET", "check-api-3", None, (404,))):
        code, ans = api.call(method, f"/api/presets/{path}", body)
        check(code in codes and "error" in ans, f"  refused: {what}: {code} {ans.get('error')}")
    check(len(get()) == 2, "  and nothing of it is stored")
    for name in TESTS:
        check(api.call("DELETE", f"/api/presets/{name}")[0] == 200, f"  {name} deleted")
    check(get() == [], "  the presets are as before")


def check_settings(api: Api) -> None:
    one, two = example(3.0), example(-4.0, input_=2)
    code, st = api.call("PUT", "/api/settings", one)
    check(code == 200 and plays(st["fpga"], one), "PUT /api/settings: input, bypass and EQ are in the FPGA")
    check(code == 200 and st["settings"]["fpga_differs"] == [] and not st["fpga"]["eq"]["change_running"]
          and st["settings"]["eq_crc"] == one["eq"]["crc"], "  and nothing differs")
    code, ex = api.call("GET", "/api/settings")
    check(code == 200 and ex == one, "GET /api/settings gives the same file")
    code, st = api.call("PUT", "/api/eq", two["eq"])
    check(code == 200 and plays(st["fpga"], one | {"eq": two["eq"]}), "PUT /api/eq changes only the EQ")
    code, _ = api.call("PUT", "/api/input", {"input": 3})
    code, st = api.call("PUT", "/api/eq", one["eq"])
    check(code == 200 and plays(st["fpga"], one | {"input": 3}), "  also while the test source plays")
    code, st = api.call("PUT", "/api/settings", two)
    check(code == 200 and plays(st["fpga"], two), "PUT /api/settings with another input")

    word = lambda i, w: two["eq"]["image"][:8 * i] + w.to_bytes(4, "little").hex() \
        + two["eq"]["image"][8 * i + 8:]                                        # noqa: E731

    def eq(image: str, **kw) -> dict:                                       # with the right CRC
        return two | {"eq": two["eq"] | {"image": image, "crc": f"{sp.eq_crc(eq_coef.image_from_hex(image)):08x}"} | kw}
    pole = 2 * eq_iir.coef_addr(0, 1, 3, 4) + 1         # channel B, stage 3, -a2: the high word
    bad = {"format 1": two | {"format": 1}, "input 3": two | {"input": 3}, "input true": two | {"input": True},
           "bypass 1": two | {"bypass": 1}, "no eq": {k: v for k, v in two.items() if k != "eq"},
           "the bypass off without an EQ": two | {"eq": None},
           "a wrong CRC": two | {"eq": two["eq"] | {"crc": "12345678"}},
           "a CRC that is no hex": two | {"eq": two["eq"] | {"crc": "-1234567"}},
           "a short image": two | {"eq": two["eq"] | {"image": two["eq"]["image"][8:]}},
           "a digit that is none": two | {"eq": two["eq"] | {"image": "g" + two["eq"]["image"][1:]}},
           "a warm-up too long": two | {"eq": two["eq"] | {"warmup": 15001}},
           "the source F0": eq(word(12, sp.SRC_F0 << 16 | 1024)),
           "a delay too long": eq(word(12 + 512, 8192)),
           "a filter that runs away": eq(word(pole, 0xFFFF0000 | 0xF000 - 0x1))}
    for what, body in bad.items():
        code, ans = api.call("PUT", "/api/settings", body)
        check(code == 400 and "error" in ans, f"  refused: {what}: {ans.get('error')}")
    check(api.call("GET", "/api/settings")[1] == two, "  and the applied settings are the same as before")

    for on in (True, False):
        api.call("PUT", "/api/bypass", {"bypass": on})
        check(api.call("GET", "/api/settings")[1] == two | {"bypass": on}, f"PUT /api/bypass {on} is a setting")
        settle(api)
    code, st = api.call("PUT", "/api/input", {"input": 3})
    check(st["settings"]["input"] == 2 and st["settings"]["fpga_differs"] == ["input"],
          "input 3 is none: the setting stays 2, and the difference shows")
    cmds, crc = flat_eq(st["fpga"]["eq"]["bank_words"])
    upload(api, cmds)                                   # behind the settings' back
    settle(api)
    st = api.call("GET", "/api/status")[1]
    check(st["settings"]["fpga_differs"] == ["input", "eq"], "an EQ through the debug API differs too")
    code, st = api.call("PUT", "/api/settings", two)
    check(code == 200 and st["settings"]["fpga_differs"] == [], "the settings applied again")
    code, _ = api.call("PUT", "/api/settings/pause", {"seconds": -1})
    check(code == 400, "PUT /api/settings/pause -1 refused (400)")


def check_flash(api: Api) -> None:
    """Save, Restore and Delete, with the settings saved before kept."""
    before = api.call("GET", "/api/status")[1]["settings"]
    had, kept = before["saved"], None
    if before["load_error"] is not None:
        check(False, f"not tested: the saved settings can't be read ({before['load_error']})")
        return
    backup = Path(tempfile.gettempdir()) / "fpga-eq-saved-settings.json"
    if had:
        code, st = api.call("POST", "/api/settings/restore")
        if code != 200 or st["settings"]["unsaved_changes"]:
            check(False, "not tested: the saved settings could not be applied, to keep them")
            return
        kept = api.call("GET", "/api/settings")[1]
        backup.write_text(json.dumps(kept))
    data = test_fir(1)
    code, ref = store(api, TESTS[0], data)
    check(code == 200, "a FIR for the settings to be saved")
    one, two = example(3.0, input_=2, fir={k: ref[k] for k in ("name", "crc")}), example(-4.0)
    try:
        api.call("PUT", "/api/settings", one)
        code, st = api.call("POST", "/api/settings/save")
        check(code == 200 and st["settings"]["saved"] and not st["settings"]["unsaved_changes"], "saved")
        code, st = api.call("PUT", "/api/settings", two)
        check(code == 200 and st["settings"]["unsaved_changes"], "other settings: unsaved changes")
        code, ans = api.call("DELETE", f"/api/firs/{TESTS[0]}")
        check(code == 409, "the saved settings' FIR can't be deleted either (409)")
        code, st = api.call("POST", "/api/settings/restore")
        check(code == 200 and plays(st["fpga"], one) and not st["settings"]["unsaved_changes"]
              and api.call("GET", "/api/settings")[1] == one, "restored, whole")
        code, st = api.call("DELETE", "/api/settings")
        check(code == 200 and not st["settings"]["saved"], "deleted")
        code, ans = api.call("POST", "/api/settings/restore")
        check(code == 409, f"nothing to restore then (409): {ans.get('error')}")
    finally:
        done = False
        for _ in range(6):
            try:
                done = (api.call("PUT", "/api/settings", kept)[0] == 200
                        and api.call("POST", "/api/settings/save")[0] == 200) if had else \
                    api.call("DELETE", "/api/settings")[0] == 200
            except (OSError, ValueError):
                pass
            if done:
                break
            time.sleep(2.0)
        check(done, ("the settings saved before are saved again" if had else "nothing is saved, as before") if done
              else f"the settings saved before are NOT saved again; they are in {backup}" if had else
              "the test's settings are still saved in the XIAO")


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
    check(st["mute"] == {"on": True, "fading": False, "by_reset": False}, f"  0.1 s later the fade is over: {st['mute']}")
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


def restore(api: Api, before: dict, settings: dict) -> None:
    """A flat EQ, the applied settings from before, then the input, the bypass and the mute from
    `before` (a status's `fpga`), where they were different. Every step is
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
    step("no pause", "PUT", "/api/settings/pause", {"seconds": 0}, lambda f: True)
    same = step("the applied settings", "PUT", "/api/settings", settings, lambda f: plays(f, settings))
    if before["input"] != settings["input"]:
        step(f"input {before['input']}", "PUT", "/api/input", {"input": before["input"]},
             lambda f: f["input"] == before["input"])
    if not flat and (settings["eq"] is None or not same):
        print("      The EQ may hold random numbers: leave the bypass on until another EQ is "
              "loaded or the FPGA restarted.")
    elif not before["eq"]["bypass"] and settings["bypass"]:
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
    ap.add_argument("--flash", action="store_true", help="also save, restore and delete settings")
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
    check_monitor(st)
    check_events(api)
    applied = api.call("GET", "/api/settings")[1]
    try:
        check_input(api)
        check_bypass(api)
        check_mute(api)
        check_upload(api)
        compare_record(api)   # again, with non-zero counters, CRC and bank
        check_settings(api)
        check_firs(api)
        check_presets(api)
        if args.flash:
            check_flash(api)
        if args.lock_test:
            for cycles, paused, mute in ((100, True, False), (100_000, False, True), (7_000_000, False, False)):
                lock_test(api, cycles, paused, mute)
                time.sleep(2.0)     # the watchdog clock's count needs 0.74 s
            check_events(api)
    finally:
        restore(api, st["fpga"], applied)
        forget_tests(api)
    print(f"\n{'all checks passed' if not failures else f'{failures} check(s) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
