"""Clock plan for the Cmod A7-35T: 7-series MMCM/PLL settings for the S/PDIF core.

The design needs a clock that is an exact whole multiple of the S/PDIF UI rate
(128 UI per frame, so 6.144 MHz at 48 kHz): the transmitter's edges sit on clock
edges, and a clock that is not a whole multiple would put up to one clock period of
jitter on them. 48 kHz exactly needs 2048 x 48 kHz = 98.304 MHz (16 clocks per UI);
the ratio from 50 MHz is 6144/3125 = 2^11 * 3 / 5^5, and no single clock tile can
divide by 5^5, so every setting is a near miss. This module finds the near misses
and checks the planned settings (docs/cmoda7-board.md, section "Clock").

Limits (speed grade -1) from AMD DS181 v1.27.1: MMCM input >= 10 MHz, phase
detector 10..450 MHz, VCO 600..1200 MHz; PLL input and phase detector >= 19 MHz,
VCO 800..1600 MHz; global clock (BUFG) <= 464 MHz.
Divider ranges from AMD UG472, quoted from memory (unverified; confirm with
Vivado's clocking wizard): MMCM D 1..106, M 2..64 in 1/8 steps, CLKOUT0 1..128 in
1/8 steps (fractional only from 2.0), CLKOUT1..6 integer 1..128; PLL D 1..56,
M 2..64, O 1..128, all integer.

Frequencies are exact fractions in kHz.  Run `uv run python -m model.clock_plan`
for the plans and the searches behind them (`--cascade` adds the two-tile search,
about a minute).
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from fractions import Fraction as F

UI_RATE = F(6_144)            # kHz: 128 UI per frame at 48 kHz
FS = F(48)                    # kHz
BUFG_MAX = F(464_000)         # kHz, DS181 FMAX_BUFG, speed grade -1


@dataclass(frozen=True)
class Tile:
    name: str
    d_max: int
    fin_min: int              # kHz
    pfd_min: int
    pfd_max: int
    vco_min: int
    vco_max: int
    frac: bool                # M and CLKOUT0 in 1/8 steps


MMCM = Tile("mmcm", 106, 10_000, 10_000, 450_000, 600_000, 1_200_000, True)
PLL = Tile("pll", 56, 19_000, 19_000, 450_000, 800_000, 1_600_000, False)
TILES = {"mmcm": MMCM, "pll": PLL}


def ppm(f: F, target: F) -> float:
    return float((f - target) / target * 1_000_000)


def m_values(tile: Tile):
    step = 8 if tile.frac else 1
    return [F(k, step) for k in range(2 * step, 64 * step + 1)]


def o_valid(tile: Tile, o: F, output: int) -> bool:
    """Is o a legal divider for output `output` (0 = CLKOUT0) of this tile?"""
    if not 1 <= o <= 128:
        return False
    if o.denominator == 1:
        return True
    return tile.frac and output == 0 and o >= 2 and (o * 8).denominator == 1


@dataclass(frozen=True)
class Setting:
    """One clock tile: input fin, divider D, multiplier M, output dividers {out: O}."""
    tile: Tile
    fin: F
    d: int
    m: F
    outs: tuple                # ((output index, O), ...)

    @property
    def pfd(self) -> F:
        return self.fin / self.d

    @property
    def vco(self) -> F:
        return self.pfd * self.m

    def fout(self, output: int) -> F:
        return self.vco / dict(self.outs)[output]

    @property
    def fractional(self) -> bool:
        return self.m.denominator != 1 or any(o.denominator != 1 for _, o in self.outs)

    def problems(self) -> list[str]:
        t, p = self.tile, []
        if self.fin < t.fin_min:
            p.append(f"input {self.fin} kHz below {t.fin_min}")
        if not 1 <= self.d <= t.d_max:
            p.append(f"D={self.d} out of range")
        if not t.pfd_min <= self.pfd <= t.pfd_max:
            p.append(f"phase detector {float(self.pfd):.1f} kHz out of range")
        if self.m not in m_values(t):
            p.append(f"M={self.m} not allowed")
        if not t.vco_min <= self.vco <= t.vco_max:
            p.append(f"VCO {float(self.vco):.1f} kHz out of range")
        for out, o in self.outs:
            if not o_valid(t, o, out):
                p.append(f"CLKOUT{out} divider {o} not allowed")
            elif self.vco / o > BUFG_MAX:
                p.append(f"CLKOUT{out} {float(self.vco / o):.1f} kHz above the BUFG limit")
        return p

    def describe(self) -> str:
        outs = ", ".join(f"O{n}={float(o):g} -> {float(self.vco / o) / 1000:.6f} MHz"
                         for n, o in self.outs)
        return (f"{self.tile.name.upper()} from {float(self.fin) / 1000:g} MHz: D={self.d} "
                f"M={float(self.m):g} (phase detector {float(self.pfd) / 1000:.3f} MHz, "
                f"VCO {float(self.vco) / 1000:.3f} MHz); {outs}")


@dataclass(frozen=True)
class Plan:
    """A clock plan: core clock, optional serializer clock, clocks per output sample."""
    name: str
    setting: Setting
    core_out: int              # CLKOUT index of the core clock
    out_div: int               # core clocks per output sample (OUT_DIV)
    ser_out: int | None = None # CLKOUT index of the serializer clock (4 x core)

    @property
    def core(self) -> F:
        return self.setting.fout(self.core_out)

    @property
    def fs_out(self) -> F:
        return self.core / self.out_div

    @property
    def fs_ppm(self) -> float:
        return ppm(self.fs_out, FS)

    def problems(self) -> list[str]:
        p = self.setting.problems()
        if self.out_div % 128 and self.ser_out is None:
            p.append("OUT_DIV is not a multiple of 128: the UI is not a whole number of clocks")
        if self.ser_out is not None:
            ser = self.setting.fout(self.ser_out)
            if ser != 4 * self.core:
                p.append("serializer clock is not exactly 4 x core")
            if (self.out_div * 4) % 128:
                p.append("serializer bits per frame not a multiple of 128")
        return p


# The plan (docs/cmoda7-board.md, "Clock"). Step 1 was the Cmod A7's bring-up clock
# (2026-12-06 to 2026-12-12): the board's 12 MHz through the MMCM to 98.3077 MHz for the
# RTL before plan D (2048 clocks per output sample). Step 2 was skipped: clock plan D
# (step 3) went in directly on 2026-12-12 and is the design's clock.
STEP1 = Plan("Step 1: bring-up, 12 MHz, OUT_DIV 2048",
             Setting(MMCM, F(12_000), 1, F(213, 4), ((0, F(13, 2)),)), 0, 2048)
STEP2 = Plan("Step 2 (skipped): D's RTL on the 12 MHz",
             Setting(MMCM, F(12_000), 1, F(483, 8), ((0, F(2)), (1, F(8)))), 1, 1888, 0)
STEP3 = Plan("Step 3 (D): 50 MHz oscillator",
             Setting(PLL, F(50_000), 1, F(29), ((0, F(4)), (1, F(16)))), 1, 1888, 0)
OPTION_A = Plan("Option A (not chosen): 50 MHz, one clock domain",
                Setting(PLL, F(50_000), 2, F(59), ((0, F(15)),)), 0, 2048)
PLANS = (STEP1, STEP2, STEP3, OPTION_A)


def single(fin: F, target: F, tile: Tile, *, frac: bool = True):
    """All one-output settings of `tile` from `fin` near `target`, as Settings.

    frac=False keeps M and O whole numbers. Only the two dividers next to the ideal
    O are tried for each (D, M)."""
    if fin < tile.fin_min:
        return
    ms = [m for m in m_values(tile) if frac or m.denominator == 1]
    for d in range(1, tile.d_max + 1):
        pfd = fin / d
        if pfd < tile.pfd_min:
            break
        if pfd > tile.pfd_max:
            continue
        for m in ms:
            vco = pfd * m
            if not tile.vco_min <= vco <= tile.vco_max:
                continue
            step = 8 if (frac and tile.frac) else 1
            c = math.floor(vco / target * step)
            for k in (c, c + 1):
                o = F(k, step)
                if o_valid(tile, o, 0) and vco / o <= BUFG_MAX:
                    yield Setting(tile, fin, d, m, ((0, o),))


def best_single(fin: F, target: F, *, frac: bool):
    """Closest single-output setting over both tile kinds (ties: higher PFD, VCO)."""
    cands = [s for t in TILES.values() for s in single(fin, target, t, frac=frac)]
    return min(cands, key=lambda s: (round(abs(ppm(s.fout(0), target)), 6),
                                     -s.pfd, -s.vco))


def best_per_multiple(fin: F, k_range, *, frac: bool = False):
    """For each k: the closest setting to k x 6.144 MHz (k clocks per UI)."""
    return {k: best_single(fin, k * UI_RATE, frac=frac) for k in k_range
            if k * UI_RATE <= BUFG_MAX}


def best_pair(fin: F, core_target: F, ratio: int = 4):
    """Closest MMCM/PLL setting with a core output and a serializer output exactly
    `ratio` x faster (serializer on CLKOUT0, core on CLKOUT1, same VCO)."""
    best = None
    for tile in TILES.values():
        if fin < tile.fin_min:
            continue
        for d in range(1, tile.d_max + 1):
            pfd = fin / d
            if pfd < tile.pfd_min:
                break
            for m in m_values(tile):
                vco = pfd * m
                if not tile.vco_min <= vco <= tile.vco_max:
                    continue
                c = math.floor(vco / core_target)
                for oc in (c, c + 1):
                    os_ = F(oc, ratio)
                    if oc < 1 or not o_valid(tile, F(oc), 1) or not o_valid(tile, os_, 0):
                        continue
                    s = Setting(tile, fin, d, m, ((0, os_), (1, F(oc))))
                    if s.problems():
                        continue
                    key = (round(abs(ppm(s.fout(1), core_target)), 6), -s.pfd, -s.vco)
                    if best is None or key < best[0]:
                        best = (key, s)
    return best[1]


def cascades(fin: F, target: F, tol_ppm: float = 1.0):
    """Two whole-number tiles in a row (tile 1, any output -> tile 2) within tol_ppm."""
    firsts = {}
    for tile in TILES.values():
        for d in range(1, tile.d_max + 1):
            pfd = fin / d
            if pfd < tile.pfd_min:
                break
            for m in range(2, 65):
                vco = pfd * m
                if not tile.vco_min <= vco <= tile.vco_max:
                    continue
                for o in range(1, 129):
                    f1 = vco / o
                    if 10_000 <= f1 <= BUFG_MAX and (f1 not in firsts or pfd > firsts[f1].pfd):
                        firsts[f1] = Setting(tile, fin, d, F(m), ((0, F(o)),))
    hits = []
    for f1, s1 in firsts.items():
        for tile in TILES.values():
            for s2 in single(f1, target, tile, frac=False):
                e = ppm(s2.fout(0), target)
                if abs(e) <= tol_ppm:
                    hits.append((abs(e), -min(s1.pfd, s2.pfd), e, s1, s2))
    hits.sort(key=lambda h: h[:2])
    return [(e, s1, s2) for _, _, e, s1, s2 in hits]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cascade", action="store_true", help="also search two tiles in a row (slow)")
    args = ap.parse_args()

    print("Plans:")
    for p in PLANS:
        bad = p.problems()
        print(f"  {p.name}\n    {p.setting.describe()}\n    core {float(p.core) / 1000:.6f} MHz,"
              f" OUT_DIV {p.out_div}: output {float(p.fs_out) * 1000:.3f} Hz ({p.fs_ppm:+.2f} ppm)"
              f"{'; PROBLEMS: ' + '; '.join(bad) if bad else ''}")

    fin = F(50_000)
    print("\nFrom 50 MHz, closest to 98.304 MHz (16 clocks per UI):")
    for frac in (False, True):
        s = best_single(fin, 16 * UI_RATE, frac=frac)
        print(f"  {'fractional' if frac else 'whole-number'}: {ppm(s.fout(0), 16 * UI_RATE):+.2f} ppm"
              f"  {s.describe()}")

    print("\nFrom 50 MHz, whole-number dividers, each k x 6.144 MHz up to the 464 MHz BUFG limit:")
    for k, s in best_per_multiple(fin, range(16, 76)).items():
        e = ppm(s.fout(0), k * UI_RATE)
        print(f"  k={k:2d} {float(k * UI_RATE) / 1000:8.3f} MHz: {e:+9.2f} ppm"
              f"{'  <=' if abs(e) < 200 else ''}  {s.describe()}")

    s = best_pair(F(12_000), 1888 * FS)
    print(f"\nFrom 12 MHz, best core + 4x serializer pair for OUT_DIV 1888: "
          f"{ppm(s.fout(1) / 1888, FS):+.2f} ppm\n  {s.describe()}")

    if args.cascade:
        print("\nTwo whole-number tiles in a row from 50 MHz to 98.304 MHz, within 1 ppm:")
        for e, s1, s2 in cascades(fin, 16 * UI_RATE)[:8]:
            print(f"  {e:+.4f} ppm\n    {s1.describe()}\n    -> {s2.describe()}")


if __name__ == "__main__":
    main()
