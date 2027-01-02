"""Tries the XIAO's way back to the network on the box itself (main/wifi.c, main/online.c), over Wi-Fi alone.

    uv run python esp32/host/wifi_bench.py                 # 10 restarts of the Wi-Fi driver, one after the other
    uv run python esp32/host/wifi_bench.py --minute        # off for a minute, until the driver's restart
    uv run python esp32/host/wifi_bench.py --long          # off for 6 minutes: the XIAO must not restart (only an update on trial is undone after 5)

The box can't be reached meanwhile, but plays on: the FPGA must come out of it as it went in. Needs the debug API
(PUT /api/debug/wifi). If something is wrong with the firmware, only a power cut brings the box back."""

from __future__ import annotations

import argparse
import sys
import time

from check_api import Api, check
import check_api


def status(api: Api) -> dict | None:
    try:
        code, st = api.call("GET", "/api/status")
        return st if code == 200 else None
    except (OSError, ValueError):
        return None


def kept(st: dict) -> dict:
    """What must not change: the FPGA plays on, and nobody has sent it anything."""
    f = st["fpga"]
    return {"accepted": f["commands"]["accepted"], "input": f["input"], "slot": f["slot"], "slots": [s["crc"] for s in f["slots"]], "tap": f["path"]["tap"],
            "mute": f["mute"]["on"], "commits": f["eq"]["commits"],
            "losses": st["fpga_sensors"]["pll_lock_losses"]}


def outage(api: Api) -> dict | None:
    """The latest in the box's list of events."""
    time.sleep(1.0)                     # it is listed up to 250 ms after the box has its address
    return next((e for e in api.call("GET", "/api/events")[1]["events"] if e["kind"] == "wifi_outage"), None)


def go(api: Api, off: int, least: float, most: float) -> tuple[dict, dict, float]:
    """Off until the driver's restart number `off`; the status before and after, and how long it was away."""
    before = status(api)
    if before is None:
        raise SystemExit("the box does not answer")
    code, _ = api.call("PUT", "/api/debug/wifi", {"off": off})
    t0 = time.monotonic()
    assert code == 200, code
    time.sleep(1.0)                     # it leaves after half a second
    while time.monotonic() - t0 < most + 30:
        st = status(api)
        if st and (st["wifi"]["restarts"] != before["wifi"]["restarts"] or st["xiao"]["uptime_s"] < before["xiao"]["uptime_s"]):
            break
        time.sleep(0.5)
    else:
        raise SystemExit(f"FAIL  the box has not come back after {most + 30:.0f} s")
    dt = time.monotonic() - t0
    check(least <= dt <= most, f"back after {dt:.1f} s ({least:.0f} to {most:.0f})")
    check(kept(st) == kept(before), f"the FPGA is as before, {kept(st)['accepted']} commands")
    return before, st, dt


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="eq.local")
    ap.add_argument("-n", type=int, default=10, help="restarts of the driver")
    ap.add_argument("--minute", action="store_true")
    ap.add_argument("--long", action="store_true")
    args = ap.parse_args()
    st = status(Api(args.host, 10.0))
    if st is None:
        raise SystemExit("the box does not answer")
    api = Api(st["wifi"]["ip"], 3.0)    # by its address: after minutes without the box, the PC may take long to find its name again
    if args.minute:
        b, st, dt = go(api, 1, 55, 90)
        x = outage(api)
        check(st["wifi"]["restarts"] == b["wifi"]["restarts"] + 1 and st["xiao"]["uptime_s"] > b["xiao"]["uptime_s"], "the driver was restarted, the XIAO was not")
        check(bool(x) and x["test"] and x["driver_restarts"] == 1 and abs(x["lasted_s"] - dt) < 10, f"its event: {x}")
    elif args.long:
        b, st, dt = go(api, 6, 350, 420)
        x = outage(api)
        check(st["wifi"]["restarts"] == b["wifi"]["restarts"] + 6 and st["xiao"]["uptime_s"] > b["xiao"]["uptime_s"], "the driver was restarted six times, the XIAO was not")
        check(bool(x) and x["test"] and x["driver_restarts"] == 6 and abs(x["lasted_s"] - dt) < 10, f"its event: {x}")
    else:
        away, heap = [], []
        for _ in range(args.n):
            _, st, dt = go(api, 0, 0, 45)
            away.append(dt)
            heap.append(st["xiao"]["heap"]["free"])
            time.sleep(1.0)
        check(max(heap[1:] or heap) - min(heap[1:] or heap) < 8192, f"no memory is lost: {heap}")
        print(f"      away {min(away):.1f} to {max(away):.1f} s")
    print("all checks passed" if not check_api.failures else f"{check_api.failures} check(s) FAILED")
    return 1 if check_api.failures else 0


if __name__ == "__main__":
    sys.exit(main())
