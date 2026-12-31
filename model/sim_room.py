"""A synthetic living room, to test the filter design where the right answer is known.

Two loudspeakers of a known kind (a ported box as a 4th-order Butterworth high-pass, a crossover of
the Linkwitz-Riley kind, a few small faults of the drivers) stand in a rectangular room, computed by
mirror images: that gives real modes, reflections and a different response at every position. The
walls take away more of the high frequencies, as in a furnished room.

Not modelled: directivity, furniture, noise. So the design's success here shows that it does what it
is meant to do, not how good a real room will sound.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from model import biquad as bq

FS = 48000
C = 343.0
PRE = 4800                      # sample of time zero in an impulse response


@dataclass
class Speaker:
    pos: tuple[float, float, float]
    gain_db: float = 0.0
    port_hz: float = 40.0
    crossover_hz: float = 1800.0
    faults: list = field(default_factory=lambda: [(700.0, 1.5, 1.5), (3000.0, 2.0, 2.5), (7500.0, 1.5, -2.0)])
    inverted: bool = False

    def response(self, f: np.ndarray) -> np.ndarray:
        """Its anechoic response at f, without delay."""
        z = np.exp(-2j * np.pi * f / FS)
        h = np.full(len(f), 10 ** (self.gain_db / 20) * (-1 if self.inverted else 1), dtype=complex)
        for b in (bq.high_pass(self.port_hz, 0.5412), bq.high_pass(self.port_hz, 1.3066),
                  bq.all_pass(self.crossover_hz, np.sqrt(0.5)), *(bq.peak(*x) for x in self.faults)):
            h *= (b.b[0] + b.b[1] * z + b.b[2] * z * z) / (1 + b.a[1] * z + b.a[2] * z * z)
        return h


@dataclass
class Room:
    size: tuple[float, float, float] = (5.2, 4.1, 2.5)
    reflect: tuple[float, float] = (0.90, 0.66)     # of a wall, at low and at high frequencies
    turn_hz: float = 1500.0
    seconds: float = 0.45

    def ir(self, spk: Speaker, mic: tuple[float, float, float], n: int = 1 << 15) -> np.ndarray:
        """The impulse response; the first sound leaves the speaker at sample PRE."""
        far = C * self.seconds
        x = []                                      # per axis: distances and numbers of reflections
        for s, m, size in zip(spk.pos, mic, self.size):
            k = np.arange(-int(far / size / 2) - 1, int(far / size / 2) + 2)
            x.append((np.concatenate([2 * k * size + s - m, 2 * k * size - s - m]),
                      np.concatenate([np.abs(2 * k), np.abs(2 * k - 1)])))
        d2 = (x[0][0][:, None, None] ** 2 + x[1][0][None, :, None] ** 2 + x[2][0][None, None, :] ** 2).ravel()
        order = (x[0][1][:, None, None] + x[1][1][None, :, None] + x[2][1][None, None, :]).ravel()
        near = d2 < far * far
        d, order = np.sqrt(d2[near]), order[near]
        f = np.fft.rfftfreq(n, 1 / FS)
        wall = self.reflect[1] + (self.reflect[0] - self.reflect[1]) / (1 + (f / self.turn_hz) ** 2)
        over = 4                                    # finer than the samples: the images' times
        i, a = np.rint(d / C * FS * over).astype(int), 1 / d
        h = np.zeros(len(f), dtype=complex)
        for r in range(int(order.max()) + 1):
            k = order == r
            if wall.max() ** r < 1e-4 or not k.any():
                continue
            t = np.bincount(i[k], a[k], minlength=n * over)[:n * over]
            h += np.fft.rfft(t)[:len(f)] * wall ** r
        fade = 1 / (1 + (f / 22500) ** 60)
        out = np.fft.irfft(h * fade * spk.response(f) * np.exp(-2j * np.pi * f / FS * PRE), n)
        return out


def listening_room(positions: int = 9, seed: int = 1, **kw) -> tuple[Room, list[Speaker], list[tuple]]:
    """A room, a left and a right speaker that differ a little, and microphone positions: the main
    seat and others within 30 cm sideways and 10 cm in height."""
    room = Room(**kw)
    spk = [Speaker((0.9, 1.0, 1.0), 0.0, 40.0),
           Speaker((0.9, 3.0, 1.0), -0.8, 41.0,
                   faults=[(700.0, 1.5, 1.0), (3000.0, 2.0, 3.0), (7500.0, 1.5, -1.5)])]
    g = np.random.default_rng(seed)
    main = np.array([3.9, 2.03, 1.05])
    mics = [tuple(main)] + [tuple(main + g.uniform(-1, 1, 3) * (0.3, 0.3, 0.1)) for _ in range(positions - 1)]
    return room, spk, mics
