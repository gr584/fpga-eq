"""Generate max1000/rtl/selftest_sine_pkg.vhd: the self-test source's sine table.

    uv run python max1000/host/gen_sine_pkg.py

Quarter wave of a -1 dBFS sine, 1024 entries, sampled half a step off zero so the four
quadrants are mirror images without a 1025th entry:

    SINE_Q(j) = round(SINE_AMP * sin(2*pi*(j + 0.5) / 4096)),  j = 0..1023

The full-wave value at phase index i (12 bits) is +/-SINE_Q(j) with j = i(9:0), mirrored
(1023 - j) in quadrants 1 and 3 and negated in quadrants 2 and 3 (selftest_core).
"""

from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "max1000" / "rtl" / "selftest_sine_pkg.vhd"

PHASE_BITS = 12
Q_DEPTH = 1 << (PHASE_BITS - 2)
AMP = int(round(10 ** (-1 / 20) * 8388607))   # -1 dBFS of a 24-bit full scale


def table() -> np.ndarray:
    j = np.arange(Q_DEPTH)
    return np.round(AMP * np.sin(2 * np.pi * (j + 0.5) / (1 << PHASE_BITS))).astype(np.int64)


def full_wave() -> np.ndarray:
    """The 4096-point sine the hardware produces (for tests)."""
    q = table()
    i = np.arange(1 << PHASE_BITS)
    j = i & (Q_DEPTH - 1)
    j = np.where((i >> 10) & 1, Q_DEPTH - 1 - j, j)
    return np.where((i >> 11) & 1, -q[j], q[j])


def main() -> None:
    q = table()
    rows = []
    for k in range(0, Q_DEPTH, 8):
        rows.append("    " + ", ".join(f"{int(v):7d}" for v in q[k:k + 8]))
    text = f"""-- GENERATED FILE - do not edit by hand.
-- Generator: max1000/host/gen_sine_pkg.py   Regenerate: uv run python max1000/host/gen_sine_pkg.py
-- Quarter-wave sine table of the MAX1000 self-test source: -1 dBFS (amplitude {AMP}),
-- SINE_Q(j) = round(SINE_AMP * sin(2*pi*(j + 0.5) / 4096)), j = 0..{Q_DEPTH - 1}.
package selftest_sine_pkg is
  constant SINE_PH_W  : natural := {PHASE_BITS};     -- phase index bits (4096 points per period)
  constant SINE_Q_N   : natural := {Q_DEPTH};
  constant SINE_W     : natural := 23;     -- table values are 0 .. 2^23 - 1
  constant SINE_AMP   : natural := {AMP};
  type sine_q_t is array (0 to SINE_Q_N - 1) of natural;
  constant SINE_Q : sine_q_t := (
{(','+chr(10)).join(rows)}
  );
end package;
"""
    OUT.write_text(text, newline="\n")
    print(f"wrote {OUT} (amplitude {AMP}, max {q.max()})")


if __name__ == "__main__":
    main()
