"""The box's latency from input to output, timed by the test bed PC's clock.

    uv run python host/latency_clock.py             # about a minute and a half; the cables as for latency.py

Wiring (docs/test-rig.md): VT1708S optical out -> U201 (input 1), J304 -> Juli@ coax in, USB.

Two sound cards share no start and no crystal, but they sit in one PC. While the VT1708S plays noise
and the Juli@ records it, latency_clock.c asks the kernel every 0.3 ms or so where each card's DMA
stands, and the kernel notes the time with it. So for a noise sample it is known when it left the PC's
audio controller for the VT1708S (its driver reads the position on the link to the codec), and when it was
in memory again after the box (the Juli@'s DMA, in bursts of 4 frames).

That time also holds the codec's delay and the Juli@'s receiver and FIFO. They can't be told apart from the
box, so the figure is the box's latency PLUS the cards' delays: an upper bound if the cards report their
positions truthfully. To see that the method measures the box at all, the filter delay is set to
several values; the figure must follow each by exactly that much.

It ends with bypass, delay 0, input 1, as latency.py.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fir_bench as fb  # noqa: E402
import juli  # noqa: E402
import latency as lt  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import eq_iir as iir  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model.eq_fir import D_FILTER, DLY, DRY  # noqa: E402

FS = juli.FS
SKIP_S = 1.5            # of the recording: lock and unmute
FIXED = 42              # samples of the box besides its delay (docs/test-rig.md, "Latency"), calculated
DELAYS = (0, D_FILTER, 4096)

BUILD = ("d=$(mktemp -d) && { cat > $d/a.c && gcc -O2 -Wall -o $d/a $d/a.c -lasound -lm && echo $d "
         "|| { rm -rf $d; exit 1; }; }")
# the Juli@ records S/PDIF only on its input's clock (docs/test-rig.md)
RUN = """\
restore() {{ amixer -c {card} -q cset name="Multi Track Internal Clock" 48000; }}
trap restore EXIT
amixer -c {card} -q cset name="Multi Track Internal Clock" "IEC958 In"
sleep 1
timeout {limit} {dir}/a hw:{vc},{vd} hw:{card},{dev} {seconds}
"""


def ssh(cmd: str, data: bytes = b"", timeout: float = 60.0) -> bytes:
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-l", juli.USER, juli.HOST, cmd],
                       input=data, capture_output=True, timeout=timeout)
    if r.returncode:
        raise lt.Failed(f"test bed: {r.stderr.decode(errors='replace').strip() or r.returncode}")
    return r.stdout


def parse(b: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(player's rows, recorder's rows [n, 4], recording [frames, 2])."""
    n0, n1, n = np.frombuffer(b, "<i8", 3)
    r = np.frombuffer(b, "<f8", 4 * (n0 + n1), 24).reshape(-1, 4)
    return r[:n0], r[n0:], np.frombuffer(b, "<i4", 2 * n, 24 + 32 * (n0 + n1)).reshape(-1, 2) >> 8


class Clock:
    """A card's position over the PC's time: a straight line. The driver's readings lag behind the
    DMA by up to one of its bursts, never lead it, so the line runs along the readings' upper edge;
    `spread` is how far the average reading lies below it, in samples."""

    def __init__(self, t: np.ndarray, pos: np.ndarray):
        self.t0 = t[0]
        x = t - self.t0
        self.rate, self.at0 = np.polyfit(x, pos, 1)
        e = pos - (self.rate * x + self.at0)
        for _ in range(3):              # the slope of the upper edge: the highest reading of each stretch
            k = [i[np.argmax(e[i])] for i in np.array_split(np.arange(len(x)), 40)]
            self.rate, self.at0 = np.polyfit(x[k], pos[k], 1)
            e = pos - (self.rate * x + self.at0)
        self.wobble = float(np.std(e[k]))
        self.spread = float(-np.mean(e))

    def time(self, frame: float) -> float:
        return self.t0 + (frame - self.at0) / self.rate


def total(play: np.ndarray, rec: np.ndarray, y: np.ndarray, x: np.ndarray) -> dict:
    """x as played (floats) and the measured rows: the time between the cards' positions, in samples."""
    late = SKIP_S / 2
    a, b = (Clock(r[r[:, 0] > r[0, 0] + late, 0], r[r[:, 0] > r[0, 0] + late, 1]) for r in (play, rec))
    if max(a.wobble, b.wobble) > 1.0:       # seen in the first 0.1 s only, which is skipped
        raise lt.Failed(f"a card stalled: its position is off a straight line by {a.wobble:.1f} / {b.wobble:.1f}")
    out = []
    for f in range(int(SKIP_S * FS), len(y) - 8192, FS // 2):
        v = y[f:f + 8192].astype(float)
        i = lt.find(x[:, 0], v[:, 0])
        both = [lt.lag(x[i:i + lt.WINDOW, c], v[:lt.WINDOW, c]) for c in (0, 1)]
        if max(r for _, r in both) > -10.0:     # 100 ppm between the clocks leave -22 dB, other noise 0
            raise lt.Failed("the recording is not the noise that was played")
        d = np.mean([v for v, _ in both])
        out.append(b.time(f + lt.WINDOW / 2) - a.time(i + lt.WINDOW / 2 - d))
    s = np.array(out) * FS
    return {"samples": float(np.mean(s)), "wander": float(np.ptp(s)), "n": len(s),
            "ppm": ((a.rate / FS - 1) * 1e6, (b.rate / FS - 1) * 1e6),
            "spread": (a.spread, b.spread), "wobble": (a.wobble, b.wobble),
            "extra": (float(np.mean(play[:, 2])), float(np.mean(rec[:, 2])))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repeats", type=int, default=4, help="runs per delay, each a new start of both cards")
    ap.add_argument("--seconds", type=float, default=3.5)
    ap.add_argument("--save", help="folder for the raw results")
    ap.add_argument("--port")
    args = ap.parse_args(argv)
    link = stt.Link(args.port or stt.find_port(), pr.BAUD, verbose=False)
    if link.wait_status(lambda s: True, 2.0) is None:
        print("FAIL: no status record from the board")
        return 1
    x = lt.noise(args.seconds + 2, FS)
    data, xf = (x << 8).astype("<i4").tobytes(), x.astype(float)
    flat, res, where = iir.ChannelEq(), {d: [] for d in DELAYS}, None
    try:
        where = ssh(BUILD, (HERE / "latency_clock.c").read_bytes()).decode().strip()
        for c in (("I", lt.ON_IN), ("M", pr.mute_data(False)), ("Y", fc.tap_data(DRY))):
            link.send(*c)
        for k in range(args.repeats):
            for d in DELAYS:            # in turn, so that a slow change would not look like a delay's effect
                link.send_raw(fb.frames(fb.eq_cmds(flat, flat, (DLY, d, d))))
                link.pump(0.1)
                st = stt.eq_wait(link, 5.0)
                if st is None or st.eq_change:
                    raise lt.Failed("the board doesn't take the delay")
                raw = ssh(RUN.format(card=juli.CARD, dev=juli.DEVICE, vc=juli.VT_CARD, vd=juli.VT_DEVICE,
                                     dir=where, seconds=args.seconds, limit=int(args.seconds) + 15), data)
                if args.save:
                    Path(args.save).mkdir(parents=True, exist_ok=True)
                    (Path(args.save) / f"d{d}_{k}.bin").write_bytes(raw)
                link.pump(0.05)
                r = total(*parse(raw), xf)
                res[d].append(r["samples"])
                print(f"  delay {d:5d}: {r['samples']:8.1f} samples = {r['samples'] / FS * 1e3:6.3f} ms, "
                      f"less the delay {r['samples'] - d:6.1f}; within the run {r['wander']:.2f}; clocks "
                      f"{r['ppm'][0]:+.1f} / {r['ppm'][1]:+.1f} ppm; readings below the edge "
                      f"{r['spread'][0]:.1f} / {r['spread'][1]:.1f}, edge +-{r['wobble'][0]:.1f} / "
                      f"{r['wobble'][1]:.1f}; drivers' extra {r['extra'][0]:.0f} / {r['extra'][1]:.0f}",
                      flush=True)
    except (lt.Failed, RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"FAIL: {e}")
        return 1
    finally:
        lt.tidy(link)
        if where:
            try:
                ssh(f"rm -rf {where}")
            except (lt.Failed, subprocess.TimeoutExpired) as e:
                print(f"left behind on the test bed: {where} ({e})")
    rest = np.array([np.array(v) - d for d, v in res.items()])
    print("besides the delay: " + ", ".join(f"{d}: {np.mean(v):.1f} ({np.min(v):.1f} .. {np.max(v):.1f})"
                                            for d, v in zip(res, rest)))
    m = float(np.mean(rest))
    print(f"== with the default delay of {D_FILTER}: box and both cards {D_FILTER + m:.0f} samples = "
          f"{(D_FILTER + m) / FS * 1e3:.2f} ms (calculated for the box alone: {D_FILTER + FIXED} = "
          f"{(D_FILTER + FIXED) / FS * 1e3:.2f} ms)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
