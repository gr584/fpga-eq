"""Is the TV's sound ahead of its picture, or behind? Test clips, and the answer from a phone's video.

    uv run python host/lipsync.py clips ~/Downloads                 # sync60_aac.mp4, sync24_aac.mp4
    uv run python host/lipsync.py clips ~/Downloads --fps 23.976 59.94 --audio alac
    uv run --with av python host/lipsync.py measure tv60.MOV tv24.MOV
    uv run --with av python host/lipsync.py reference laptop.MOV --log measurements/lipsync_ref_....json --top left

How to measure, and the results so far: docs/lip-sync.md. In short: play a clip on the TV, film it with a phone
at 240 fps (the original file, not an exported one), and give the files to `measure`. Minus = the sound comes
before the picture. Not for the clips themselves: a change is placed halfway between two frames, which is 2 ms at 240 fps
(and in the phone's offset too), but 21 ms at 24. The phone's own offset comes from filming host/lipsync_ref.py on a laptop: `reference`.

Needs ffmpeg. The phone's videos are HEVC, which Fedora's ffmpeg can't decode, so they go through PyAV, which
brings its own decoder (`--with av`; not in pyproject.toml, because nothing else needs it).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfilt, sosfiltfilt

FS = 48000
TONE = 1000             # Hz
BEEP_S = 0.08
AIR = 1000 / 343        # ms per metre
PAIR_S = 0.45           # a beep this close to a flash belongs to it; they come 2 s (clips) or 1 s apart
RATES = {"23.976": Fraction(24000, 1001), "29.97": Fraction(30000, 1001), "59.94": Fraction(60000, 1001)}
CELLS = (54, 96)        # the picture is reduced to these


class Failed(RuntimeError):
    """A file can't be made or evaluated."""


def ffmpeg(*args, data: bytes | None = None) -> bytes:
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", *map(str, args)], input=data, capture_output=True)
    except FileNotFoundError:
        raise Failed("ffmpeg is not installed") from None
    if r.returncode:
        raise Failed(f"ffmpeg: {r.stderr.decode(errors='replace').strip()[-400:]}")
    return r.stdout


# --- clips ------------------------------------------------------------------------------------------

def clip_events(rate: Fraction, seconds: float) -> tuple[np.ndarray, int, int, int]:
    """(the flashes' start times in s, frames between them, the first one's frame, frames per flash).
    Whole frames, so that at 23.976 fps too every beep starts with a frame."""
    period, first, length = round(2 * rate), round(rate), max(1, round(rate / 12))
    n = np.arange(first, int(seconds * rate), period)
    return n * float(1 / rate), period, first, length


def encoder() -> str:
    have = ffmpeg("-hide_banner", "-encoders").decode()
    for name in ("libx264", "libopenh264"):
        if f" {name} " in have:
            return name
    raise Failed("this ffmpeg has no H.264 encoder (libx264 or libopenh264)")


def make_clip(path: Path, fps: str, audio: str = "aac", seconds: float = 60, size: str = "1920x1080") -> None:
    rate = RATES.get(fps) or Fraction(fps)
    starts, period, first, length = clip_events(rate, seconds)
    x = np.zeros(int(seconds * FS), np.float32)
    tone = 0.5 * np.sin(2 * np.pi * TONE / FS * np.arange(int(BEEP_S * FS)))
    for s in starts:
        k = round(s * FS)
        x[k:k + len(tone)] = tone[:len(x) - k]
    flash = f"drawbox=color=white:t=fill:enable='lt(mod(n+{period - first},{period}),{length})'"
    ffmpeg("-y", "-f", "lavfi", "-i", f"color=black:s={size}:r={rate},{flash}",
           "-f", "f32le", "-ar", FS, "-ac", 2, "-i", "pipe:0", "-t", seconds, "-pix_fmt", "yuv420p",
           "-c:v", encoder(), "-b:v", "4M", "-c:a", audio, *(("-b:a", "256k") if audio == "aac" else ()),
           "-movflags", "+faststart", path, data=np.repeat(x, 2).tobytes())


# --- reading a recording ----------------------------------------------------------------------------

def read_sound(path: Path) -> np.ndarray:
    """From time 0 of the file on, as the frames' times count: a sound track that starts later gets silence."""
    return np.frombuffer(ffmpeg("-copyts", "-i", path, "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0",
                                "-ac", 1, "-ar", FS, "-f", "f32le", "-"), "<f4")


def read_picture(path: Path, seconds: float, threads: int = 2) -> tuple[np.ndarray, np.ndarray]:
    """(the frames' times, their brightness [frames, *CELLS]). The times count: phones drop frames."""
    try:
        import av
    except ImportError:
        raise Failed("PyAV is missing: uv run --with av python host/lipsync.py ...") from None
    t, g = [], []
    with av.open(str(path)) as c:
        if not c.streams.video:
            raise Failed(f"{path.name}: no picture")
        s = c.streams.video[0]
        s.codec_context.thread_type = "AUTO"
        s.codec_context.thread_count = threads
        s.codec_context.options = {"skip_loop_filter": "all"}       # faster, and the averages don't change
        for f in c.decode(s):
            if f.time > seconds:
                break
            p = f.planes[0]
            deep = "10le" in f.format.name
            y = np.frombuffer(p, "<u2" if deep else np.uint8).reshape(p.height, -1)[:, :p.width]
            h, w = (p.height // CELLS[0]) * CELLS[0], (p.width // CELLS[1]) * CELLS[1]
            y = y[:h, :w].reshape(CELLS[0], h // CELLS[0], CELLS[1], w // CELLS[1])[:, ::2, :, ::2]
            t.append(f.time)
            g.append(y.mean((1, 3), dtype=np.float32) / (4 if deep else 1))
    if not t:
        raise Failed(f"{path.name}: no picture")
    return np.array(t), np.array(g)


# --- flashes and beeps ------------------------------------------------------------------------------

def beeps(x: np.ndarray) -> np.ndarray:
    """When each beep's first sample arrives, in s. In a room the tone may take 50 to 100 ms to build up, and
    falls and rises meanwhile, so what counts is the first rise out of the noise, not a share of the peak.
    Clicks and voices are left out: a beep is the tone, for about BEEP_S or longer (reverberation)."""
    band = sosfiltfilt(butter(2, [0.8 * TONE, 1.25 * TONE], "band", fs=FS, output="sos"), x)
    high = sosfilt(butter(2, 300, "high", fs=FS, output="sos"), x)
    n = int(0.005 * FS)
    env = np.sqrt(np.convolve(band ** 2, np.ones(n) / n, "same"))
    on = np.flatnonzero(env > max(8 * np.median(env), 0.04 * np.percentile(env, 99.5)))
    if not len(on):
        return np.array([])
    cut = np.flatnonzero(np.diff(on) > 0.1 * FS)            # quiet for 0.1 s: another sound
    hiss, out = np.median(np.abs(high)), []
    for a, b in zip(on[np.r_[0, cut + 1]], on[np.r_[cut, len(on) - 1]]):
        body = slice(a, a + int(BEEP_S * FS))
        if a < 0.02 * FS:                                   # began before the recording
            continue
        if b - a < 0.6 * BEEP_S * FS or np.sum(band[body] ** 2) < 0.5 * np.sum(high[body] ** 2):
            continue
        k = max(0, a - int(0.010 * FS))                     # the band filter smears by some ms
        loud = np.abs(high[k:b]) > max(10 * hiss, 0.05 * np.abs(high[a:b]).max())
        if loud.any():
            out.append((k + np.argmax(loud)) / FS)
    return np.array(out)


def flashes(t: np.ndarray, y: np.ndarray, part: float) -> np.ndarray:
    """When the brightness y passes `part` of each flash's level, in s, between two frames."""
    dark = np.median(y)
    lit = y[y > (dark + y.max()) / 2]
    if y.max() - dark < 10:
        raise Failed("no flash in the picture")
    limit = dark + part * (np.median(lit) - dark)
    out, last = [], -9.0
    for i in np.flatnonzero((y[1:] > limit) & (y[:-1] <= limit)) + 1:
        if t[i] - last > 0.5:           # black frame insertion makes a flash flicker
            out.append(t[i - 1] + (limit - y[i - 1]) / (y[i] - y[i - 1]) * (t[i] - t[i - 1]))
        last = t[i]
    return np.array(out)


def pair(b: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(the flashes that have a beep, beep minus flash in ms)."""
    if not len(b) or not len(f):
        raise Failed(f"{len(f)} flashes and {len(b)} beeps found")
    d = np.array([b[np.argmin(np.abs(b - x))] - x for x in f])
    k = np.abs(d) < PAIR_S
    if k.sum() < 3:
        raise Failed(f"only {k.sum()} flashes have a beep")
    return f[k], d[k] * 1000


def usual(d: np.ndarray) -> np.ndarray:
    """Which events to keep: not those far off the others, where a click came just before the beep."""
    off = np.abs(d - np.median(d))
    return off <= max(10.0, 5 * np.median(off))


def lit_cells(g: np.ndarray) -> np.ndarray:
    d = g.max(0) - np.median(g[::8], 0)         # dark most of the time, so a part of the frames will do
    if d.max() < 10:
        raise Failed("no flash in the picture")
    return d > 0.4 * d.max()


def skew(t: np.ndarray, g: np.ndarray, x: np.ndarray) -> dict:
    """The sound against the picture, in ms, minus = sound first. `slide`: how it moves within the run, in ms/s; a
    player that sends 59.94 for 60 fps gives -1, with a jump back of one frame now and then."""
    f, d = pair(beeps(x), flashes(t, g[:, lit_cells(g)].mean(1), 0.5))
    k = usual(d)
    f, d, out = f[k], d[k], int((~k).sum())
    return {"ms": float(d.mean()), "sd": float(d.std()), "out": out, "min": float(d.min()), "max": float(d.max()), "n": len(d),
            "slide": float(np.median((d[3:] - d[:-3]) / (f[3:] - f[:-3]))) if len(d) > 5 else 0.0}


# --- the phone's own offset -------------------------------------------------------------------------

def top_edge(t: np.ndarray, g: np.ndarray, top: str) -> np.ndarray:
    """When each flash starts at the top edge of an LCD that is drawn from top to bottom: the start (10 %)
    in ten strips, continued to the edge. `top`: where that edge is in the stored picture."""
    if top in ("left", "right"):
        g = g.transpose(0, 2, 1)
    if top in ("bottom", "right"):
        g = g[:, ::-1]
    m = lit_cells(g)
    rows = np.flatnonzero(m.mean(1) > 0.5)
    if len(rows) < 20:
        raise Failed("too little of the screen is in the picture")
    strips = np.array_split(rows, 10)
    at = np.array([r.mean() + 0.5 for r in strips]) - rows[0]
    each = [flashes(t, g[:, r][:, m[r]].mean(1), 0.1) for r in strips]
    when = np.array([[f[np.argmin(np.abs(f - s))] for f in each] for s in each[0]])
    when = when[np.ptp(when, 1) < 0.05]                     # a flash that all strips show, not a window
    if len(when) < 3:
        raise Failed("the strips of the screen show no common flashes")
    slope, edge = np.polyfit(at, when.T, 1)
    if np.median(slope) * len(rows) < 0.005:                # an LCD at 60 Hz takes about 16 ms from edge to edge
        raise Failed("the flash does not run down from that edge: try another --top")
    # A step seen through the frames' exposure, with straight lines between the frames, passes 10 % two thirds of a
    # frame too early on average. Lost frames make gaps, and a flash is more likely to fall into a long one.
    gap = np.diff(t)
    return edge + 0.66 * np.sum(gap ** 2) / np.sum(gap)


def log_offsets(b: np.ndarray, log: dict) -> np.ndarray:
    """For each recorded beep the log's beep minus flash in ms, NaN where the log has none. The gaps
    between the events vary, so only one position fits."""
    e = [(v["beep"], v["beep_minus_flash_ms"]) for v in log["events"] if v["beep_minus_flash_ms"] is not None]
    if not e:
        raise Failed("no event in the log has both its times")
    lb, lo = np.array(e).T
    best = np.full(len(b), np.nan)
    for start in (b[:, None] - lb[None]).ravel():
        d = np.abs(b[:, None] - lb[None] - start)
        k = np.where(d.min(1) < 0.010, lo[d.argmin(1)], np.nan)
        if np.isfinite(k).sum() > np.isfinite(best).sum():
            best = k
    if np.isfinite(best).sum() < max(3, 0.6 * len(lb)):
        raise Failed("the log does not belong to this recording")
    return best


def phone_offset(t: np.ndarray, g: np.ndarray, x: np.ndarray, log: dict, top: str, metres: float) -> dict:
    b = beeps(x)
    f, d = pair(b, top_edge(t, g, top))
    real = log_offsets(b, log)[[int(np.argmin(np.abs(b - v))) for v in f]]
    d = (d - real - metres * AIR)[np.isfinite(real)]
    d = d[usual(d)]
    return {"ms": float(d.mean()), "sd": float(d.std()), "n": len(d)}


# --- command line -----------------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("clips", help="make the test clips")
    p.add_argument("folder", type=Path)
    p.add_argument("--fps", nargs="+", default=["60", "24"], choices=["24", "25", "30", "50", "60", *RATES])
    p.add_argument("--audio", choices=["aac", "alac"], default="aac",
                   help="aac (default) plays everywhere, but has 21 ms of padding that the player must skip; alac has none")
    p = sub.add_parser("measure", help="the sound against the picture, from the phone's videos of the TV")
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--phone", type=float, default=0.0, metavar="MS", help="the phone's own offset, from `reference`")
    p.add_argument("--metres", type=float, default=0.0, help="from the speaker to the phone")
    p.add_argument("--seconds", type=float, default=45, help="how much of each file is used (default 45)")
    p = sub.add_parser("reference", help="the phone's own offset, from its video of host/lipsync_ref.py")
    p.add_argument("file", type=Path)
    p.add_argument("--log", type=Path, required=True, help="what lipsync_ref.py wrote during that video")
    p.add_argument("--top", choices=["left", "right", "top", "bottom"], required=True,
                   help="where the laptop screen's top edge is in the stored picture (a phone held upright stores it turned)")
    p.add_argument("--metres", type=float, default=0.3, help="from the laptop to the phone (default 0.3)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "clips":
            a.folder.mkdir(parents=True, exist_ok=True)
            for fps in a.fps:
                path = a.folder / f"sync{fps}_{a.audio}.mp4"
                make_clip(path, fps, a.audio)
                print(path)
            return 0
        if a.cmd == "reference":
            r = phone_offset(*read_picture(a.file, 1e9, os.cpu_count() or 2), read_sound(a.file),
                             json.loads(a.log.read_text()), a.top, a.metres)
            print(f"the phone's own offset: {r['ms']:+.1f} ms, standard deviation {r['sd']:.1f}, {r['n']} events "
                  f"(a screen's slow start makes it a few ms too low)")
            return 0
    except (Failed, OSError, ValueError) as e:
        print(f"FAIL: {e}")
        return 1

    def one(f: Path):
        try:
            return skew(*read_picture(f, a.seconds), read_sound(f)[:int(a.seconds * FS)])
        except (Failed, OSError, ValueError) as e:
            return e
    bad = 0
    print("sound against picture, minus = sound first" + (f"; corrected by {a.phone + a.metres * AIR:.1f} ms"
                                                          if a.phone or a.metres else ""))
    with ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        for f, r in zip(a.files, pool.map(one, a.files)):
            if isinstance(r, Exception):
                bad += 1
                print(f"{f.name}: FAIL: {r}")
                continue
            c = a.phone + a.metres * AIR
            print(f"{f.name}: {r['ms'] - c:+.1f} ms, standard deviation {r['sd']:.1f}, {r['min'] - c:+.1f} to {r['max'] - c:+.1f}, "
                  f"{r['n']} events" + (f", {r['out']} left out" if r["out"] else "") + (f"; slides by {r['slide']:+.2f} ms/s: the player's frame rate is not the clip's"
                                        if abs(r["slide"]) > 0.5 else ""), flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
