"""Tables and per-rate defaults of the test-signal generator (rtl/testgen/testgen.vhd).

    uv run python -m model.testgen_tables      # (re)write rtl/testgen/testgen_tables_pkg.vhd

The generated VHDL package and the bit-exact model (model/testgen_model.py) use the same
numbers: the model calls the functions here, the hardware reads the package, and a test
(model/tests/test_testgen_model.py) checks that the checked-in package equals a fresh
generation. `rhu(x)` = floor(x + 0.5) (round half up).

    SINE_Q(j)   quarter-wave sine, -1 dBFS, round(SINE_AMP * sin(2*pi*(j + 0.5) / 4096)),
                j = 0..1023 (the old max1000 self-test table, unchanged)
    EXP2(k)     rhu(2^17 * 2^(k/512)), k = 0..511: mantissa table of the log sweep
    LEVEL_M/E   attenuation a dB = M(a) / 2^(16 + E(a)), a = 0..127
    PINK_*      Paul Kellet's refined pink-noise filter, coefficients in Q1.17
    defaults()  per rate code: dual-sine steps, 1 kHz sine increment, 20 Hz-20 kHz sweep
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
PKG_PATH = ROOT / "rtl" / "testgen" / "testgen_tables_pkg.vhd"

PHASE_BITS = 12                      # 4096 sine points per period
Q_DEPTH = 1 << (PHASE_BITS - 2)      # quarter-wave table entries
SINE_AMP = int(round(10 ** (-1 / 20) * 8388607))   # -1 dBFS of a 24-bit full scale: 7476354
EXP2_DEPTH = 512
LEVEL_N = 128

# Rate code -> sample rate (as selftest_pkg.code_fs: codes 0, 6, 7 use 44.1 kHz).
FS = {0: 44100, 1: 32000, 2: 44100, 3: 48000, 4: 88200, 5: 96000, 6: 44100, 7: 44100}

# Paul Kellet's refined pink filter ("pk3"): six one-pole sections b_k = a_k*b_k + c_k*w,
# plus 0.5362*w and the previous 0.115926*w (all on white noise w).
PINK_POLES = (0.99886, 0.99332, 0.96900, 0.86650, 0.55000, -0.7616)
PINK_GAINS = (0.0555179, 0.0750759, 0.1538520, 0.3104856, 0.5329522, -0.0168980)
PINK_C6_F, PINK_C7_F = 0.115926, 0.5362


def rhu(x: float) -> int:
    """Round half up."""
    return math.floor(x + 0.5)


def sine_q() -> list[int]:
    """Quarter-wave table SINE_Q(0..1023)."""
    j = np.arange(Q_DEPTH)
    return [int(v) for v in np.round(SINE_AMP * np.sin(2 * np.pi * (j + 0.5) / (1 << PHASE_BITS)))]


def full_wave() -> np.ndarray:
    """The 4096-point sine the hardware produces at integer table indices."""
    q = np.array(sine_q(), dtype=np.int64)
    i = np.arange(1 << PHASE_BITS)
    j = i & (Q_DEPTH - 1)
    j = np.where((i >> 10) & 1, Q_DEPTH - 1 - j, j)
    return np.where((i >> 11) & 1, -q[j], q[j])


def exp2() -> list[int]:
    """EXP2(k) = rhu(2^17 * 2^(k/512)); all in [2^17, 2^18)."""
    return [rhu(2 ** 17 * 2 ** (k / EXP2_DEPTH)) for k in range(EXP2_DEPTH)]


def _level(a: int) -> tuple[int, int]:
    g, e = 10 ** (-a / 20), 0
    while g * 2 ** e < 0.5:
        e += 1
    return rhu(2 ** (16 + e) * g), e


def level_m() -> list[int]:
    return [_level(a)[0] for a in range(LEVEL_N)]


def level_e() -> list[int]:
    return [_level(a)[1] for a in range(LEVEL_N)]


PINK_A = [rhu(x * 2 ** 17) for x in PINK_POLES]
PINK_B = [rhu(x * 2 ** 17) for x in PINK_GAINS]
PINK_C6 = rhu(PINK_C6_F * 2 ** 17)
PINK_C7 = rhu(PINK_C7_F * 2 ** 17)


def defaults(code: int) -> dict:
    """Generator settings loaded for rate code `code` (0..7) at reset and by 'R'."""
    fs = FS[code]
    f_hi = 15000 if fs == 32000 else 20000          # below the 16 kHz Nyquist at 32 kHz
    lo = rhu(math.log2(20 * 2 ** 32 / fs) * 2 ** 11)
    hi = rhu(math.log2(f_hi * 2 ** 32 / fs) * 2 ** 11)
    return dict(
        k_a=2 * ((997 * 4096) // (2 * fs)) + 1,     # odd step nearest below 997 Hz
        k_b=2 * ((1503 * 4096) // (2 * fs)) + 1,
        f_inc=(1000 * 2 ** 33 + fs) // (2 * fs),    # 1 kHz, rounded half up
        sw_lo=lo,
        sw_hi=hi,
        sw_step=((hi - lo) * 2 ** 25 + 5 * fs) // (10 * fs),   # a 5 s sweep
    )


# --------------------------------------------------------------------------------------
# VHDL writer


def _rows(vals, per_row=8, width=7) -> str:
    rows = []
    for k in range(0, len(vals), per_row):
        rows.append("    " + ", ".join(f"{int(v):{width}d}" for v in vals[k:k + per_row]))
    return ",\n".join(rows)


def _def_arr(name: str, key: str, comment: str) -> str:
    vals = [defaults(c)[key] for c in range(8)]
    return (f"  -- {comment}\n"
            f"  constant {name} : tg_nat_arr_t(0 to 7) :=\n"
            f"    ({', '.join(str(v) for v in vals)});\n")


def package_text() -> str:
    q, e2, lm, le = sine_q(), exp2(), level_m(), level_e()
    assert all(2 ** 17 <= v < 2 ** 18 for v in e2)
    return f"""-- GENERATED FILE - do not edit by hand.
-- Generator: model/testgen_tables.py   Regenerate: uv run python -m model.testgen_tables
-- Tables and per-rate defaults of the test-signal generator (rtl/testgen/testgen.vhd).
-- The bit-exact model model/testgen_model.py uses the same numbers.
package testgen_tables_pkg is
  type tg_nat_arr_t is array (natural range <>) of natural;
  type tg_int_arr_t is array (natural range <>) of integer;

  -- Quarter-wave sine, -1 dBFS (amplitude {SINE_AMP}):
  -- TG_SINE_Q(j) = round(TG_SINE_AMP * sin(2*pi*(j + 0.5) / 4096)), j = 0..{Q_DEPTH - 1}.
  constant TG_SINE_AMP : natural := {SINE_AMP};
  constant TG_SINE_Q : tg_nat_arr_t(0 to {Q_DEPTH - 1}) := (
{_rows(q)}
  );

  -- Sweep mantissas: TG_EXP2(k) = round(2^17 * 2^(k/512)), k = 0..511 (all in [2^17, 2^18)).
  constant TG_EXP2 : tg_nat_arr_t(0 to {EXP2_DEPTH - 1}) := (
{_rows(e2)}
  );

  -- Attenuation a dB (a = 0..127) = TG_LEVEL_M(a) / 2^(16 + TG_LEVEL_E(a)).
  constant TG_LEVEL_M : tg_nat_arr_t(0 to {LEVEL_N - 1}) := (
{_rows(lm)}
  );
  constant TG_LEVEL_E : tg_nat_arr_t(0 to {LEVEL_N - 1}) := (
{_rows(le, 16, 2)}
  );

  -- Paul Kellet's refined pink filter in Q1.17: poles TG_PINK_A, input gains TG_PINK_B,
  -- delayed direct term TG_PINK_C6, direct term TG_PINK_C7.
  constant TG_PINK_A : tg_int_arr_t(0 to 5) := ({', '.join(str(v) for v in PINK_A)});
  constant TG_PINK_B : tg_int_arr_t(0 to 5) := ({', '.join(str(v) for v in PINK_B)});
  constant TG_PINK_C6 : integer := {PINK_C6};
  constant TG_PINK_C7 : integer := {PINK_C7};

  -- Per-rate defaults, index = rate code (0, 6, 7 = 44.1 kHz values).
{_def_arr("TG_DEF_KA", "k_a", "dual sine channel A step: tone = k * fs / 4096 (997 Hz)")}\
{_def_arr("TG_DEF_KB", "k_b", "dual sine channel B step (1503 Hz)")}\
{_def_arr("TG_DEF_FINC", "f_inc", "sine phase increment for 1 kHz")}\
{_def_arr("TG_DEF_SWLO", "sw_lo", "sweep start, log2(20 Hz * 2^32 / fs) in Q5.11")}\
{_def_arr("TG_DEF_SWHI", "sw_hi", "sweep end (20 kHz; 15 kHz at 32 kHz) in Q5.11")}\
{_def_arr("TG_DEF_SWSTEP", "sw_step", "sweep step for a 5 s sweep, 2^-35 octave per frame")}\
end package;
"""


def main() -> None:
    PKG_PATH.parent.mkdir(parents=True, exist_ok=True)
    PKG_PATH.write_text(package_text(), newline="\n")
    print(f"wrote {PKG_PATH}")


if __name__ == "__main__":
    main()
