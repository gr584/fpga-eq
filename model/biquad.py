"""Biquad filter design: the RBJ "Audio EQ Cookbook" in double precision.

Shared by both IIR EQ engines: the Cmod A7's (model/eq_iir.py, docs/eq-iir-design.md)
and the MAX1000's (model/eq_iir_m10.py, docs/max1000-eq-iir.md). Each engine has its
own coefficient format and quantizes these designs itself. The set of filter types is
the control API's (docs/control-design.md section 6).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

FS = 48000.0


@dataclass(frozen=True)
class Biquad:
    """Normalized biquad: H(z) = (b0 + b1 z^-1 + b2 z^-2) / (1 + a1 z^-1 + a2 z^-2)."""
    b0: float
    b1: float
    b2: float
    a1: float
    a2: float

    @property
    def b(self) -> tuple[float, float, float]:
        return (self.b0, self.b1, self.b2)

    @property
    def a(self) -> tuple[float, float, float]:
        return (1.0, self.a1, self.a2)


def _norm(b0, b1, b2, a0, a1, a2) -> Biquad:
    return Biquad(b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


def _w0(f: float, fs: float) -> float:
    if not 0.0 < f < fs / 2:
        raise ValueError(f"frequency {f} Hz outside (0, {fs / 2}) Hz")
    return 2.0 * math.pi * f / fs


def _alpha(w0: float, q: float) -> float:
    if not q > 0.0:
        raise ValueError(f"Q must be > 0, got {q}")
    return math.sin(w0) / (2.0 * q)


def peak(f: float, q: float, gain_db: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    A = 10.0 ** (gain_db / 40.0)
    c = math.cos(w0)
    return _norm(1 + al * A, -2 * c, 1 - al * A, 1 + al / A, -2 * c, 1 - al / A)


def low_shelf(f: float, q: float, gain_db: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    A = 10.0 ** (gain_db / 40.0)
    c = math.cos(w0)
    s = 2.0 * math.sqrt(A) * al
    return _norm(A * ((A + 1) - (A - 1) * c + s),
                 2 * A * ((A - 1) - (A + 1) * c),
                 A * ((A + 1) - (A - 1) * c - s),
                 (A + 1) + (A - 1) * c + s,
                 -2 * ((A - 1) + (A + 1) * c),
                 (A + 1) + (A - 1) * c - s)


def high_shelf(f: float, q: float, gain_db: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    A = 10.0 ** (gain_db / 40.0)
    c = math.cos(w0)
    s = 2.0 * math.sqrt(A) * al
    return _norm(A * ((A + 1) + (A - 1) * c + s),
                 -2 * A * ((A - 1) + (A + 1) * c),
                 A * ((A + 1) + (A - 1) * c - s),
                 (A + 1) - (A - 1) * c + s,
                 2 * ((A - 1) - (A + 1) * c),
                 (A + 1) - (A - 1) * c - s)


def low_pass(f: float, q: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    c = math.cos(w0)
    return _norm((1 - c) / 2, 1 - c, (1 - c) / 2, 1 + al, -2 * c, 1 - al)


def high_pass(f: float, q: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    c = math.cos(w0)
    return _norm((1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + al, -2 * c, 1 - al)


def notch(f: float, q: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    c = math.cos(w0)
    return _norm(1, -2 * c, 1, 1 + al, -2 * c, 1 - al)


def all_pass(f: float, q: float, fs: float = FS) -> Biquad:
    w0 = _w0(f, fs)
    al = _alpha(w0, q)
    c = math.cos(w0)
    return _norm(1 - al, -2 * c, 1 + al, 1 + al, -2 * c, 1 - al)


DESIGNERS = {
    "peak": peak, "low_shelf": low_shelf, "high_shelf": high_shelf,
    "low_pass": low_pass, "high_pass": high_pass, "notch": notch, "all_pass": all_pass,
}


def design(kind: str, f: float, q: float, gain_db: float = 0.0, fs: float = FS) -> Biquad:
    """One band of the control API's parametric list (docs/control-design.md section 6)."""
    fn = DESIGNERS[kind]
    if kind in ("peak", "low_shelf", "high_shelf"):
        return fn(f, q, gain_db, fs)
    return fn(f, q, fs)
