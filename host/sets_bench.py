"""Bench test of the filter sets (docs/filter-sets.md): that the box plays them bit for bit, after loading,
after switching and after a loss of the PLL's lock.

    uv run python host/sets_bench.py               # half a minute
    uv run python host/sets_bench.py --keep        # and leave the second one playing and saved
    uv run python host/sets_bench.py --only-check  # after --keep and a restart of the XIAO

Needs the board on USB, the XIAO on Wi-Fi and the coax output on the Juli@ (host/juli.py).

It stores two sets and plays them in turn: both are loaded, then it switches between them, which must send
nothing to the FPGA. Then it drops the lock ('B'), which empties both slots and mutes the box, and waits until the
XIAO has restored the one that played, and the other into the spare slot. After each step impulses go past the
resampler through FIR, EQ and gain, and every recorded sample is compared with the model. At the end the set
from before plays again and the two are deleted.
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
import sets  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model import testgen_model as tm  # noqa: E402
from model.eq_fast import FastChain  # noqa: E402
from model.eq_fir import CHAIN, F0  # noqa: E402

FS = 48000
NAMES = ("bench-a", "bench-b")
PERIOD = 129 * tm.GAP_UNIT          # of the impulses: longer than the filter
AMPLITUDE = 1 << 22


def test_sets() -> list[sets.FilterSet]:
    band = lambda kind, f, q, g: {"type": kind, "f": f, "q": q, "gain_db": g, "on": True}   # noqa: E731
    s = [{"link": False, "channels": {"L": [band("peak", 63.0, 4.0, -8.0), band("high_shelf", 6000.0, 0.7, -3.0)],
                                      "R": [band("peak", 2500.0, 2.0, 4.0)]}},
         {"link": True, "channels": {"L": [band("low_shelf", 120.0, 0.7, 4.0)], "R": []}}]
    h = [[fc.example_filter(8192, 1024), fc.example_filter(2048, 700)],
         [fc.example_filter(4096, 300), fc.example_filter(8000, 1000)]]
    return [sets.make(*x)[0] for x in zip(NAMES, h, s)]


def expected(p: sets.FilterSet, n: int) -> np.ndarray:
    """n samples of the output from the first impulse on, [n, 2]."""
    c = FastChain()
    c.run_fast(*np.zeros((2, 4), int))
    for cmds in (fb.fir_cmds(0, *p.taps), fb.eq_cmds(*p.eq, (F0, 0, 0), fade=0), [("Y", fc.tap_data(CHAIN))]):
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


def listen(link: stt.Link, p: sets.FilterSet) -> tuple[bool, str]:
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
    ap.add_argument("--keep", action="store_true", help="save the second set, and leave it playing")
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
    host = args.host
    before, there = sets.state(host), {s["name"] for s in sets.listing(host)}
    ps, ids, done = test_sets(), {}, False

    def heard(k: int, what: str) -> None:
        good, text = listen(link, ps[k])
        chk(good, f"{NAMES[k]}, {what}: {text}")
        link.send("I", before["input"])
        link.pump(0.05)

    def play(k: int, loaded: bool) -> None:
        n = link.wait_status(lambda s: True, 1.0).eq_commits
        t0 = time.monotonic()
        sets.play(host, ids[NAMES[k]])
        dt = time.monotonic() - t0
        link.pump(0.1)
        n = link.status.eq_commits - n
        chk(n == loaded, f"{NAMES[k]} plays after {dt:.2f} s, {n} EQs sent")
        heard(k, "loaded" if loaded else "switched to")
    try:
        if args.only_check:
            chk(before["set"] == sets.find(host, NAMES[1])["id"], f"the XIAO's settings after its restart: {before}")
            heard(1, "after the XIAO's restart")
        else:
            for s in ps:
                ids[s.name] = sets.put(host, s)
            sets.play(host, 0)                  # nothing of an earlier run in the slots
            fb.finish(link)
            play(0, True)
            play(1, True)
            play(0, False)
        ms = lose_lock(link, host)
        chk(True, f"the lock lost; the set is back after {ms} ms")
        last = 1 if args.only_check else 0
        heard(last, "after the lock loss")
        if not args.only_check:
            for _ in range(20):                             # the other one goes into the spare slot by itself
                f = fl.xiao(host, "GET", "/api/status")["fpga"]
                if f["slots"][1 - f["slot"]]["set"] == ids[NAMES[1]]:
                    break
                time.sleep(0.25)
            play(1, False)
            if args.keep:
                sets.play(host, ids[NAMES[1]], save=True)
        done = True
    except (fl.LoadError, sets.SetError, juli.JuliError, OSError, AttributeError) as e:
        chk(False, f"{type(e).__name__}: {e}")
    finally:
        try:
            link.send("P", pr.GAP_DEFAULT)
            link.send("W", pr.WAVE_SILENCE)
            link.send("I", before["input"])
            link.pump(0.05)
        except OSError as e:                    # no USB any more; the rest goes over Wi-Fi
            chk(False, f"clean-up, the generator: {e}")
        if not args.only_check and not (args.keep and done):
            steps = [("the set from before", lambda: sets.put_back(host, before))]
            steps += [(f"{n} deleted", lambda i=i: fl.xiao(host, "DELETE", f"/api/sets/{i}"))
                      for n, i in ids.items() if n not in there]
            for what, do in steps:
                why = ""
                for _ in range(15):                 # perhaps the FPGA is just being restored
                    try:
                        do()
                        why = ""
                        break
                    except (OSError, ValueError) as e:      # (LoadError too)
                        why = f"{type(e).__name__}: {e}"
                        time.sleep(1.0)
                if why:
                    chk(False, f"clean-up, {what}: {why}")
    print(f"== filter sets {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
