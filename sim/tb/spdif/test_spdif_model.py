"""pytest for model/spdif.py (the reference used by the spdif_tx testbench).

Run: uv run pytest sim/tb/spdif/test_spdif_model.py
"""

import numpy as np
import pytest

from model import spdif


def _frames(n, seed=0):
    rng = np.random.default_rng(seed)
    a = rng.integers(-(1 << 23), 1 << 23, n).tolist()
    b = rng.integers(-(1 << 23), 1 << 23, n).tolist()
    a[0], b[1] = (1 << 23) - 1, -(1 << 23)
    return a, b


def test_roundtrip():
    a, b = _frames(400)
    cs = 0xA53C0F96C1
    lv = spdif.encode(a, b, cs=cs)
    sub = spdif.decode(lv, level_before=0)
    assert len(sub) == 800
    for f in range(400):
        sa, sb = sub[2 * f], sub[2 * f + 1]
        fib = f % 192
        assert sa.preamble == ("Z" if fib == 0 else "X") and sb.preamble == "Y"
        assert (sa.sample, sb.sample) == (a[f], b[f])
        assert sa.parity_ok and sb.parity_ok
        assert sa.c == sb.c == (spdif.cs_bit(cs, fib) if fib < 40 else 0)


def test_preamble_intervals_and_polarity():
    a, b = _frames(3)
    lv = spdif.encode(a, b)
    iv = spdif.edge_intervals(np.concatenate([[0], lv]))
    # Z at frame 0: 3,1,1,3; later every preamble starts with a 3-UI interval.
    assert list(iv[:4]) == [3, 1, 1, 3]
    assert set(iv.tolist()) <= {1, 2, 3}
    # Even parity: every subframe starts at the same line level (preamble edge direction).
    starts = lv[::64]
    assert np.all(starts == starts[0])
    # Inverted stream decodes the same.
    sub = spdif.decode(1 - lv, level_before=1)
    assert [s.sample for s in sub[::2]] == a


def test_decode_rejects_coding_violation():
    a, b = _frames(2)
    lv = spdif.encode(a, b).copy()
    lv[20:] ^= 1      # removes the cell-boundary transition at UI 20
    with pytest.raises(ValueError):
        spdif.decode(lv, level_before=0)
