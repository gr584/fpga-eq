"""lipsync.py on made-up recordings with a known offset, and on its own clips (no phone, no TV)."""

import numpy as np
import pytest

import lipsync as ls

FS = ls.FS


def sound(starts, seconds, rng, clicks=(), click=0.1):
    x = rng.normal(0, 2e-4, int(seconds * FS))
    tone = 0.03 * np.sin(2 * np.pi * ls.TONE / FS * np.arange(int(ls.BEEP_S * FS)))
    for s in starts:
        x[round(s * FS):][:len(tone)] += tone
    for s in clicks:
        x[round(s * FS):][:96] += click * rng.normal(size=96)
    return x


def picture(starts, seconds, rng, flicker=0.0, length=5 / 60, scan=0.0):
    """Frames at 240 fps, each the average over its own time, a sixth of them lost. `scan`: how long after the
    first column the last one lights up."""
    t = np.arange(int(seconds * 240)) / 240
    t = t[rng.random(len(t)) > 1 / 6]
    g = np.full((len(t), *ls.CELLS), 16.0, np.float32)
    late = scan * (np.arange(ls.CELLS[1]) + 0.5) / ls.CELLS[1]
    for s in starts:
        near = np.flatnonzero(np.abs(t - s) < 0.3)
        a, b = t[near, None], t[near, None] + 1 / 240
        part = np.clip((np.minimum(b, s + late + length) - np.maximum(a, s + late)) * 240, 0, 1)
        level = 160 * (1 - flicker * (np.round(t[near] * 240) % 2))
        g[near] += (part * level[:, None])[:, None, :].astype(np.float32)
    return t + 0.5 / 240, g         # a frame's time here: its middle


@pytest.mark.parametrize("ms", [-151.0, -80.0, 0.0, 72.0])
@pytest.mark.parametrize("flicker", [0.0, 0.4])
def test_finds_a_known_skew(ms, flicker):
    rng = np.random.default_rng(1)
    at = 1.2345 + 2.0 * np.arange(12)
    t, g = picture(at, 26, rng, flicker)
    late = at + ms / 1000
    r = ls.skew(t, g, sound(late, 26, rng, clicks=(0.3, 6.9, 10.1)))
    assert (r["n"], r["out"]) == (12, 0)
    assert r["ms"] == pytest.approx(ms, abs=2.0)
    assert r["sd"] < 2 and abs(r["slide"]) < 0.4


@pytest.mark.parametrize("click,out", [(0.02, 1), (0.2, 0)])       # a loud one is not taken for a beep at all
def test_click_just_before_a_beep(click, out):
    rng = np.random.default_rng(1)
    at = 1.2345 + 2.0 * np.arange(12)
    t, g = picture(at, 26, rng)
    r = ls.skew(t, g, sound(at - 0.08, 26, rng, clicks=(at[5] - 0.13,), click=click))
    assert (r["n"], r["out"]) == (11, out)
    assert r["ms"] == pytest.approx(-80, abs=2.0)


def test_sees_a_wrong_frame_rate():
    rng = np.random.default_rng(2)
    beep = 1.0 + 2.0 * np.arange(14)
    flash = beep * 1.001 + 0.05
    flash[7:] -= 1 / 60                 # the player drops a frame
    t, g = picture(flash, 30, rng)
    assert ls.skew(t, g, sound(beep, 30, rng))["slide"] == pytest.approx(-1, abs=0.5)


def test_leaves_out_a_beep_cut_by_the_start():
    rng = np.random.default_rng(7)
    at = 0.12 + 2.0 * np.arange(8)
    t, g = picture(at, 16, rng)
    x = sound(at + 0.1, 16.3, rng)[int(0.25 * FS):]         # 30 ms into the first beep
    assert len(ls.beeps(x)) == 7


def test_no_flash_or_no_beep():
    rng = np.random.default_rng(3)
    t, g = picture([1.0, 3.0, 5.0, 7.0], 8, rng)
    with pytest.raises(ls.Failed):
        ls.skew(t, g, rng.normal(0, 1e-4, 8 * FS))
    with pytest.raises(ls.Failed):
        ls.skew(t, np.full_like(g, 16.0), sound([1.0, 3.0, 5.0, 7.0], 8, rng))


def reference(offset, top, rng):
    """A phone that gets the sound `offset` s late films lipsync_ref.py from 0.3 m."""
    at = 100 + np.cumsum(1 + 0.4 * rng.random(15))
    real = rng.normal(0, 2e-4, 15)
    log = {"events": [{"flash": f, "beep": f + d, "beep_minus_flash_ms": d * 1000} for f, d in zip(at, real)]}
    log["events"][4] = {"flash": None, "beep": at[4], "beep_minus_flash_ms": None}
    t, g = picture(at - 99, 25, rng, scan=1 / 60)
    g = {"left": g, "right": g[:, :, ::-1]}[top]
    return t, g, sound(at - 99 + real + offset + 0.3 * ls.AIR / 1000, 25, rng), log


@pytest.mark.parametrize("top,ms", [("left", -10.0), ("right", 0.0), ("left", 25.0)])
def test_phone_offset(ms, top):
    r = []
    for seed in range(3):
        t, g, x, log = reference(ms / 1000, top, np.random.default_rng(seed))
        r.append(ls.phone_offset(t, g, x, log, top, 0.3))
    assert [v["n"] for v in r] == [14] * 3
    assert np.mean([v["ms"] for v in r]) == pytest.approx(ms, abs=1.5)
    for wrong in {"left", "right", "top", "bottom"} - {top}:
        with pytest.raises(ls.Failed, match="--top"):
            ls.phone_offset(t, g, x, log, wrong, 0.3)


@pytest.mark.parametrize("top", ["top", "bottom"])
def test_screen_upright_in_the_picture(top):
    at = 1.0 + 1.3 * np.arange(8)
    t, g = picture(at, 12, np.random.default_rng(8), scan=1 / 60)
    g = g.transpose(0, 2, 1)                                # 96 rows, drawn from the first one on
    g = np.repeat(g, 2, 2)[:, :, :96]
    edge = ls.top_edge(t, g if top == "top" else g[:, ::-1], top)
    assert np.mean(edge - at) == pytest.approx(0, abs=0.0015)


def test_refuses_another_runs_log():
    t, g, x, _ = reference(0.0, "left", np.random.default_rng(5))
    other = reference(0.0, "left", np.random.default_rng(6))[3]
    with pytest.raises(ls.Failed, match="log"):
        ls.phone_offset(t, g, x, other, "left", 0.3)


@pytest.mark.parametrize("fps,audio", [("60", "aac"), ("24", "alac"), ("23.976", "aac")])
def test_clips_are_in_sync(tmp_path, fps, audio):
    try:
        ls.encoder()
    except ls.Failed as e:
        pytest.skip(str(e))
    path = tmp_path / "c.mp4"
    ls.make_clip(path, fps, audio, seconds=10, size="192x108")
    rate = ls.RATES.get(fps) or ls.Fraction(fps)
    y = np.frombuffer(ls.ffmpeg("-i", path, "-pix_fmt", "gray", "-f", "rawvideo", "-"), np.uint8).reshape(-1, 192 * 108).mean(1)
    on = y > 128
    first = (np.flatnonzero(on[1:] & ~on[:-1]) + 1) / float(rate)
    b = ls.beeps(ls.read_sound(path))
    assert len(first) == len(b) == len(ls.clip_events(rate, 10)[0])
    assert np.abs(b - first).max() < 0.0005


def test_sound_track_that_starts_later(tmp_path):
    """The sound keeps its place on the picture's time axis."""
    try:
        ls.make_clip(tmp_path / "a.mp4", "60", "alac", seconds=6, size="192x108")
    except ls.Failed as e:
        pytest.skip(str(e))
    ls.ffmpeg("-i", tmp_path / "a.mp4", "-itsoffset", 0.2, "-i", tmp_path / "a.mp4", "-map", "0:v", "-map", "1:a", "-c", "copy", tmp_path / "b.mp4")
    a, b = (ls.beeps(ls.read_sound(tmp_path / f)) for f in ("a.mp4", "b.mp4"))
    assert b - a == pytest.approx(0.2, abs=0.0005)
