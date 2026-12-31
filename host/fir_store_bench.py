"""Bench test of the filters that the XIAO keeps (docs/control-design.md, "Stored FIRs"): after a
loss of the PLL's lock it must bring back the FIR and the EQ so that the sound is right bit for bit.

    uv run python host/fir_store_bench.py               # half a minute
    uv run python host/fir_store_bench.py --keep        # and leave them applied and saved
    uv run python host/fir_store_bench.py --only-check  # after --keep and a restart of the XIAO

Needs the board on USB, the XIAO on Wi-Fi and the coax output on the Juli@ (host/juli.py).

It stores two filters, applies one after the other (they take turns in the FPGA's two banks), drops the
lock ('B'), which empties both banks and mutes the box, and waits until the XIAO has restored
everything. Then impulses go past the resampler through FIR, EQ and gain, and every recorded sample
is compared with the model. At the end the settings from before are back and the filters deleted.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fir_bench as fb  # noqa: E402
import fir_load as fl  # noqa: E402
import juli  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model import testgen_model as tm  # noqa: E402
from model.eq_fast import FastChain  # noqa: E402
from model.eq_fir import CHAIN, F0  # noqa: E402

FS = 48000
NAMES = ("bench-a", "bench-b")
PERIOD = 129 * tm.GAP_UNIT          # of the impulses: longer than the filter
AMPLITUDE = 1 << 22


def plans() -> list[fl.Plan]:
    band = lambda kind, f, q, g: {"type": kind, "f": f, "q": q, "gain_db": g, "on": True}   # noqa: E731
    s = [{"link": False, "channels": {"L": [band("peak", 63.0, 4.0, -8.0), band("high_shelf", 6000.0, 0.7, -3.0)],
                                      "R": [band("peak", 2500.0, 2.0, 4.0)]}},
         {"link": True, "channels": {"L": [band("low_shelf", 120.0, 0.7, 4.0)], "R": []}}]
    return [fl.plan([fc.example_filter(8192, 1024), fc.example_filter(2048, 700)], s[0]),
            fl.plan([fc.example_filter(4096, 300), fc.example_filter(8000, 1000)], s[1])]


def expected(p: fl.Plan, n: int) -> np.ndarray:
    """n samples of the output from the first impulse on, [n, 2]."""
    c = FastChain()
    c.run_fast(*np.zeros((2, 4), int))
    for cmds in (fb.fir_cmds(0, *p.taps), fb.eq_cmds(*p.eq, (F0, *p.delays), fade=0), [("Y", fc.tap_data(CHAIN))]):
        for x in cmds:
            if not c.command(*x):
                raise AssertionError(f"the model refuses {x}")
        c.run_fast(*np.zeros((2, 4096), int))
    x = np.zeros((2, n), int)
    x[:, ::PERIOD] = AMPLITUDE
    return np.array(c.run_fast(*x)).T


def lose_lock(link: stt.Link, host: str) -> float:
    """A lock loss, and the time in ms until the XIAO says that all is back."""
    before = fl.xiao(host, "GET", "/api/status")["settings"]["restores"]
    link.send("B", 1000)
    for _ in range(40):
        time.sleep(0.25)
        s = fl.xiao(host, "GET", "/api/status")["settings"]
        if s["restores"] > before and s["state"] == "idle":
            return s["last_restore_ms"]
    raise fl.LoadError(f"nothing restored within 10 s: {s}")


def listen(link: stt.Link, p: fl.Plan) -> tuple[bool, str]:
    """Impulses through the box as it is, against the model."""
    link.pump(0.3)
    link.send("I", pr.INPUT_GEN_BYPASS)
    for c in (("L", 0), ("K", 3), ("P", 129)):
        link.send(*c)
    st = link.wait_status(lambda s: s.asrc_byp and s.rx_locked and s.track_locked and not s.muted, 5.0)
    if st is None or st.mute or st.tap != CHAIN:
        return False, f"it does not play ({link.status.line()})"
    rec = juli.JuliRec()
    try:
        f0 = rec.frames()
        link.pump(0.2)
        link.send("W", pr.WAVE_IMPULSES)
        link.pump(3 * PERIOD / FS + 0.6)
        a, b = rec.get(f0, rec.frames())
        link.send("W", pr.WAVE_SILENCE)
    finally:
        rec.close()
    n, bad, _ = stt.exact_match(a, b, expected(p, 3 * PERIOD))
    peak = max(np.abs(a).max(), np.abs(b).max())
    return n == 3 * PERIOD and bad == 0, f"{n} samples, {bad} differ from the model (peak {pr.dbfs(int(peak)):.1f} dBFS)"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="eq.local", help="the XIAO")
    ap.add_argument("--port", help="serial port (default: found by the board's number)")
    ap.add_argument("--keep", action="store_true", help="save the settings with the filter, and leave them")
    ap.add_argument("--only-check", action="store_true", help="store nothing: what --keep left must come back")
    args = ap.parse_args()
    ok = True

    def chk(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok  ' if cond else 'FAIL'} {what}", flush=True)
        ok &= bool(cond)

    link = stt.Link(args.port or stt.find_port(), pr.BAUD, verbose=False)
    if link.wait_status(lambda s: True, 2.0) is None:
        print("FAIL: no status record from the board")
        return 2
    x = lambda *a: fl.xiao(args.host, *a)                                       # noqa: E731
    before = x("GET", "/api/settings")
    there = [f["name"] for f in x("GET", "/api/firs")["firs"]]
    ps = plans()
    try:
        if args.only_check:
            chk((before["fir"] or {}).get("name") == NAMES[1], f"the XIAO's settings after its restart have {before['fir']}")
        for name, p in zip(NAMES, ps):
            if not args.only_check:
                st = fl.store(args.host, name, p, save=args.keep)
                chk(st["settings"]["fir"] == name, f"{name} is stored and plays from {st['fpga']['path']['source'].upper()}")
            elif name == NAMES[0]:
                continue
            ms = lose_lock(link, args.host)
            chk(True, f"the lock lost; everything back after {ms} ms")
            good, text = listen(link, p)
            chk(good, f"{name} after it: {text}")
            link.send("I", before["input"])
            link.pump(0.05)
    except (fl.LoadError, juli.JuliError, OSError) as e:
        chk(False, str(e))
    finally:
        link.send("P", pr.GAP_DEFAULT)
        if args.keep or args.only_check:
            link.send("W", pr.WAVE_SILENCE)
        else:
            fb.finish(link)                     # flat and bypassed: no test filter stays behind it
        link.send("I", before["input"])
        link.pump(0.05)
        used = (before["fir"] or {}).get("name")
        if not args.keep and not args.only_check:
            steps = [("PUT", "/api/settings", before)]
            steps += [("DELETE", f"/api/firs/{name}") for name in NAMES if name not in (used, *there)]
            for s in steps:
                why = ""
                for _ in range(4):
                    try:
                        x(*s)
                        break
                    except fl.LoadError as e:       # refused: another try changes nothing
                        why = str(e)
                        break
                    except (OSError, ValueError) as e:
                        why = f"{type(e).__name__}: {e}"
                        time.sleep(1.0)
                if why and "there is no stored" not in why:
                    chk(False, f"clean-up, {s[0]} {s[1]}: {why}")
    print(f"== stored FIRs {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
