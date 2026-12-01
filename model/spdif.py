"""S/PDIF (IEC 60958 consumer) bit-level reference model.

Works at unit-interval (UI) resolution: a stream is a sequence of line levels, one per
UI (128 UI per stereo frame, 64 per subframe).  Biphase-mark coding: a transition at
the start of every 2-UI bit cell, plus a mid-cell transition for a ``1``.  Preambles
(first 8 UI of a subframe) are described by the UI positions at which the line toggles:

    Z (B, block start, channel A): toggles at 0,3,4,5  -> edge intervals 3,1,1,3
    X (M, channel A):              toggles at 0,3,6,7  -> 3,3,1,1
    Y (W, channel B):              toggles at 0,3,5,6  -> 3,2,1,2

Subframe slots 4..27 carry a 24-bit sample LSB first, 28 = V, 29 = U, 30 = C,
31 = P (even parity over slots 4..31).

Used by the spdif_tx testbench (sim/tb/spdif) as an independent encoder/decoder.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

UI_PER_SUBFRAME = 64
UI_PER_FRAME = 128
FRAMES_PER_BLOCK = 192

PREAMBLE_TOGGLES = {"Z": (0, 3, 4, 5), "X": (0, 3, 6, 7), "Y": (0, 3, 5, 6)}


def subframe_slots(sample: int, v: int = 0, u: int = 0, c: int = 0) -> list[int]:
    """Bits of slots 4..31 (28 values) for one subframe, parity included."""
    s = int(sample) & 0xFFFFFF
    bits = [(s >> k) & 1 for k in range(24)] + [v & 1, u & 1, c & 1]
    bits.append(sum(bits) & 1)  # even parity over slots 4..31
    return bits


def subframe_toggles(preamble: str, sample: int, v: int = 0, u: int = 0, c: int = 0) -> np.ndarray:
    """64 booleans: does the line toggle at the start of each UI of this subframe."""
    t = np.zeros(UI_PER_SUBFRAME, dtype=bool)
    t[list(PREAMBLE_TOGGLES[preamble])] = True
    for k, b in enumerate(subframe_slots(sample, v, u, c)):
        slot = 4 + k
        t[2 * slot] = True
        t[2 * slot + 1] = bool(b)
    return t


def cs_bit(cs: int, frame_in_block: int) -> int:
    """Channel-status bit for a frame of the block; ``cs`` is an int, bit k = CS bit k."""
    return (int(cs) >> frame_in_block) & 1 if frame_in_block < 192 else 0


def encode(samples_a, samples_b, cs: int = 0, first_frame: int = 0, level: int = 0,
           v=None, u=None) -> np.ndarray:
    """Encode frames into UI levels (uint8 0/1).

    samples_a/b: sequences of ints (24-bit two's complement or signed).
    cs: channel-status bits as an int (bit k = CS bit k), sent on both channels.
    first_frame: frame number of the first frame (0 = block start, Z preamble).
    level: line level before the first UI.  v, u: optional per-frame (va, vb) / (ua, ub).
    """
    n = len(samples_a)
    assert len(samples_b) == n
    toggles = np.zeros(n * UI_PER_FRAME, dtype=bool)
    for i in range(n):
        f = (first_frame + i) % FRAMES_PER_BLOCK
        c = cs_bit(cs, f)
        va, vb = v[i] if v is not None else (0, 0)
        ua, ub = u[i] if u is not None else (0, 0)
        base = i * UI_PER_FRAME
        toggles[base:base + 64] = subframe_toggles("Z" if f == 0 else "X", samples_a[i], va, ua, c)
        toggles[base + 64:base + 128] = subframe_toggles("Y", samples_b[i], vb, ub, c)
    levels = (np.cumsum(toggles) + level) & 1
    return levels.astype(np.uint8)


@dataclass
class Subframe:
    ui: int          # UI index of the preamble's first UI
    preamble: str    # "Z", "X" or "Y"
    sample: int      # signed 24-bit
    v: int
    u: int
    c: int
    p: int
    parity_ok: bool


def _to_signed24(x: int) -> int:
    return x - (1 << 24) if x & 0x800000 else x


def decode(levels, level_before: int | None = None) -> list[Subframe]:
    """Decode UI levels into subframes.

    Finds the first preamble, then requires a preamble every 64 UI and valid
    biphase-mark cells in between; raises ValueError on any coding violation.
    A trailing incomplete subframe is ignored.
    """
    lv = np.asarray(levels, dtype=np.int8)
    prev = lv[0] if level_before is None else level_before
    tog = np.empty(len(lv), dtype=bool)
    tog[0] = lv[0] != prev
    tog[1:] = lv[1:] != lv[:-1]
    patterns = {}
    for name, pos in PREAMBLE_TOGGLES.items():
        p = np.zeros(8, dtype=bool)
        p[list(pos)] = True
        patterns[name] = p

    def preamble_at(i: int) -> str | None:
        w = tog[i:i + 8]
        if len(w) < 8:
            return None
        for name, p in patterns.items():
            if np.array_equal(w, p):
                return name
        return None

    start = None
    for i in range(len(lv) - 8):
        if preamble_at(i) is not None:
            start = i
            break
    if start is None:
        return []
    out = []
    i = start
    while i + UI_PER_SUBFRAME <= len(lv):
        name = preamble_at(i)
        if name is None:
            raise ValueError(f"no preamble at UI {i}")
        bits = []
        for slot in range(4, 32):
            a, b = tog[i + 2 * slot], tog[i + 2 * slot + 1]
            if not a:
                raise ValueError(f"missing cell-boundary transition at UI {i + 2 * slot}")
            bits.append(int(b))
        s = sum(b << k for k, b in enumerate(bits[:24]))
        out.append(Subframe(i, name, _to_signed24(s), bits[24], bits[25], bits[26], bits[27],
                            sum(bits) % 2 == 0))
        i += UI_PER_SUBFRAME
    return out


def edge_intervals(levels) -> np.ndarray:
    """Edge-to-edge intervals in UI of a level stream (debug helper)."""
    lv = np.asarray(levels, dtype=np.int8)
    idx = np.flatnonzero(lv[1:] != lv[:-1]) + 1
    return np.diff(idx)
