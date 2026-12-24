"""Check the XIAO's HTTP API and FPGA link over the network, against the Python reference
protocol (host/selftest_proto.py, docs/uart-link.md).

    uv run python esp32/host/check_api.py --host 192.168.6.10   (or eq.local)

Needs the firmware's debug API (Kconfig EQ_DEBUG_API). With the mock FPGA it checks:
- the latest record as received (hex, from the C encoder) parses with selftest_proto's
  Parser, and the firmware's decoding of it (C) matches field by field;
- the command frames the firmware sends equal selftest_proto.command();
- PUT /api/input and /api/bypass take effect and refuse bad requests;
- EQ uploads through the raw command API: a whole bank with zlib's CRC-32 commits (the
  mock's CRC-32 matches zlib), a wrong CRC and a short upload are rejected;
- the XIAO's uptime and temperature are there; the latest sensor packet as received
  parses with selftest_proto's Parser and the firmware's values in units match
  selftest_proto.Sensors.
On the real FPGA (UART) the same checks apply, but they change its input, bypass and EQ;
the input and bypass are restored at the end, the uploaded EQ bank is not.

Close the web page while this runs: every poll of the page may send a 'V' command,
which can land between an upload's counters and fail the count check.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host"))
import selftest_proto as sp  # noqa: E402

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
        "seq": (s.seq, d["seq"]), "format": (s.version, d["format"]),
        "clock_hz": (s.clk_hz, d["clock_hz"]), "input": (s.input_sel, d["input"]),
        "activity": ([s.act1, s.act2], d["activity"]),
        "rx": ({"locked": s.rx_locked, "rate_hz": sp.RATE_HZ[s.rx_rate]}, d["rx"]),
        "tracker_locked": (s.track_locked, d["tracker_locked"]), "muted": (s.muted, d["muted"]),
        "generator": ({"on": s.src_on, "rate_hz": sp.RATE_HZ[s.src_rate]}, d["generator"]),
        "errors": ({"parity": s.parity_err, "coding": s.frame_err, "rx_unlocks": s.rx_unlocks,
                    "tracker_unlocks": s.track_unlocks, "records_dropped": s.status_drops,
                    "fifo_overflows": s.fifo_ovf}, d["errors"]),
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
    check(s.version == sp.ST_VERSION, f"status format {s.version} == {sp.ST_VERSION}")


def compare_sensors(api: Api, st: dict) -> None:
    x = st.get("xiao") or {}
    check(isinstance(x.get("uptime_s"), (int, float)) and x["uptime_s"] >= 0,
          f"XIAO uptime {x.get('uptime_s')} s")
    t = x.get("temperature_c")
    check(t is not None and 0 < t < 90, f"XIAO temperature {t} degC (0..90)")

    a7 = st["fpga"]["eq"]["kind"] == "Cmod A7"
    api.call("GET", "/api/status")          # asks for a fresh packet
    _, rec = api.call("GET", "/api/debug/record")
    sens = rec.get("sensors")
    if not a7:
        check(sens is None and st.get("fpga_sensors") is None,
              "no sensor packet (EQ kind unknown: the firmware sends no 'V')")
        return
    check(sens is not None, "GET /api/debug/record has a sensor packet")
    if not sens:
        return
    parser = sp.Parser()
    parser.feed(bytes.fromhex(sens["packet"]))
    check(len(parser.sensors) == 1 and parser.crc_errors == 0 and parser.skipped == 0,
          "selftest_proto.Parser takes the sensor packet whole")
    if len(parser.sensors) != 1:
        return
    n, d = parser.sensors[0], sens["decoded"]
    clk = rec["decoded"]["clock_hz"]
    osc = n.osc_hz(clk) if n.osc_ok and n.osc_count else None
    ref = n.ref_hz(clk) if n.osc_ok and n.counts_ref and n.osc_count else None
    py = {"seq": n.seq, "format": n.version, "build": n.build, "xadc_valid": n.xadc_ok,
          "temperature_c": n.temp_c, "vccint_v": n.vccint, "vccaux_v": n.vccaux,
          "vccbram_v": n.vccbram, "dip15_v": n.dip_v(15), "dip16_v": n.dip_v(16),
          "dip15_full_scale": n.dip_full_scale(15), "dip16_full_scale": n.dip_full_scale(16),
          "count_valid": n.osc_ok, "oscillator_hz": osc,
          "oscillator_ppm": None if osc is None else (osc / sp.OSC_NOMINAL_HZ - 1) * 1e6,
          "ref_12mhz_hz": ref, "pll_locked": n.pll_locked,
          "pll_lock_losses": n.pll_losses, "watchdog_resets": n.wd_resets}
    if not n.xadc_ok:
        for k in ("temperature_c", "vccint_v", "vccaux_v", "vccbram_v", "dip15_v", "dip16_v"):
            py[k] = None

    def same(a, b):
        if isinstance(a, float) and isinstance(b, (int, float)):
            return abs(a - b) <= 1e-9 * max(1.0, abs(a))
        return a == b

    bad = [k for k in py if not same(py[k], d.get(k))]
    check(not bad, "the firmware's sensor values equal selftest_proto.Sensors"
          + (f" (differs: {bad})" if bad else ""))
    print(f"      {n.line(clk)}")


def last_commands(api: Api) -> list[str]:
    """The last command frames sent, without the 'V' requests of status polls."""
    v = sp.command("V").hex()
    return [c for c in api.call("GET", "/api/debug/record")[1]["commands"] if c != v]


def check_input(api: Api) -> int:
    _, st = api.call("GET", "/api/status")
    original = st["fpga"]["input"]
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
    return original


def check_bypass(api: Api) -> bool:
    _, st = api.call("GET", "/api/status")
    original = st["fpga"]["eq"]["bypass"]
    for on in (False, True, False):
        code, st = api.call("PUT", "/api/bypass", {"bypass": on})
        check(code == 200 and st["fpga"]["eq"]["bypass"] == on, f"PUT /api/bypass {on}")
    check(last_commands(api)[-2:] == [sp.command("Y", 0).hex(), sp.command("T").hex()],
          "  frames sent equal selftest_proto.command('Y', 0), command('T')")
    code, _ = api.call("PUT", "/api/bypass", {"bypass": 1})
    check(code == 400, "PUT /api/bypass 1 (not a boolean) refused (400)")
    return original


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
    rng = random.Random(1)
    words = [rng.getrandbits(32) for _ in range(n)]
    crc = sp.eq_crc(words)
    body = [("A", 0)] + [("D", w) for w in words]

    def counters(rec):
        return rec["commands"]["accepted"], rec["commands"]["rejected"], rec["eq"]["commits"]

    # Not GET /api/status: its 'V' would follow the record it answers with.
    _, before = upload(api, [("T", 0)])
    ok0, bad0, com0 = counters(before)
    code, rec = upload(api, body + [("X", crc)])
    check(code == 200, f"upload of a whole bank ({n} words) answered")
    if code == 200:
        ok1, bad1, com1 = counters(rec)
        check(rec["eq"]["crc"] == f"{crc:08x}" and (com1 - com0) % 256 == 1
              and rec["eq"]["bank"] != before["eq"]["bank"],
              f"  committed: active CRC {rec['eq']['crc']} = zlib {crc:08x}, bank switched")
        check((bad1 - bad0) % 256 == 0 and (ok1 - ok0) % 256 == (n + 3) % 256,
              f"  all {n + 3} commands accepted (A, {n} D, X, T)")

    code, rec = upload(api, body + [("X", crc ^ 1)])
    check(code == 200 and rec["eq"]["crc"] == f"{crc:08x}"
          and (rec["commands"]["rejected"] - bad1) % 256 == 1,
          "  a wrong CRC is rejected and the active bank stays")
    code, rec2 = upload(api, body[:11] + [("X", sp.eq_crc(words[:10]))])
    check(code == 200 and rec2["eq"]["crc"] == f"{crc:08x}" and not rec2["eq"]["upload_open"]
          and (rec2["commands"]["rejected"] - rec["commands"]["rejected"]) % 256 == 1,
          "  a short upload (10 words) is rejected and closed")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="eq.local")
    ap.add_argument("--timeout", type=float, default=10.0)
    args = ap.parse_args()
    api = Api(args.host, args.timeout)

    code, st = api.call("GET", "/api/status")
    check(code == 200 and st.get("fpga") is not None, "GET /api/status has an FPGA record")
    if code != 200 or not st.get("fpga"):
        return 1
    print(f"      firmware {st['firmware']}, link {st['link']['transport']}, "
          f"Wi-Fi {st['wifi']['rssi_dbm']} dBm, EQ {st['fpga']['eq']['kind']}")

    compare_record(api)
    compare_sensors(api, st)
    original_input = check_input(api)
    original_bypass = check_bypass(api)
    check_upload(api)
    compare_record(api)   # again, with non-zero counters, CRC and bank

    api.call("PUT", "/api/input", {"input": original_input})
    api.call("PUT", "/api/bypass", {"bypass": original_bypass})
    print(f"\n{'all checks passed' if not failures else f'{failures} check(s) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
