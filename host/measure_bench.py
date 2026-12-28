"""Bench test of the measurement tool (docs/fir-plan.md, step F3): it must find the filters that are
in the box, with the Juli@ as a perfect microphone.

    uv run python host/measure_bench.py             # a good minute, sweeps of 2.7 s
    uv run python host/measure_bench.py --full      # the default sequence, 8 s sweeps: about 4 minutes

Needs the coax output (J304) wired to the Juli@ on the test bed (host/juli.py), and the board on USB.
Every run is measure.record() and meas.process(), as in a real measurement; the results are compared
with the responses of the quantized filters that were loaded (model/fir_coef.py):

  * bypass:  level 1 and no phase, on A, B and both;
  * IIR:     an EQ like a room correction, another one on each channel;
  * FIR+IIR: a FIR with its main peak at 1,024 samples ahead of another EQ;
  * the IIR run again, resampled by +100 and -100 ppm in software (scipy's polyphase filter, not the
    tool's own interpolator), as by a microphone with that clock;
  * clock +100 and -100 ppm for real: the generator runs that much off the output's clock and goes
    through the box's resampler, so the recording's clock differs from the generator's.

Limits (fir-plan.md, step F3): 0.01 dB and 1 us of group delay, 20 Hz to 20 kHz; 10 us with a clock
error, which must be found within 0.1 ppm. Through the box's resampler 0.02 dB, because its own ripple
is in the result (+-0.0066 dB, docs/asrc-numerics.md). These hold for the whole deconvolution. The
impulse response is cut off 0.5 s before its time zero, and there the band's lower edge still rings a
little: it must keep the same level limit, and 10 us from 100 Hz up, 500 us (1 % of a period at 20 Hz)
below.

It leaves a flat EQ and the bypass on, as host/fir_bench.py does.
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from scipy import signal

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fir_load as fl  # noqa: E402
import juli  # noqa: E402
import measure as me  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import eq_iir as iir  # noqa: E402
from model import fdw  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model import meas as ms  # noqa: E402

FS = ms.FS
GRID = fdw.log_grid(20.0, 20000.0, 12)
DB, DB_RESAMPLER, US, US_CLOCK, US_IR, US_LOW, PPM = 0.01, 0.02, 1.0, 10.0, 10.0, 500.0, 0.1


# --- what is in the box ----------------------------------------------------------------------------

def room_eq(ch: int) -> iir.ChannelEq:
    """Modal cuts, a subsonic high-pass, a shelf and a broad peak: like a correction."""
    bands = (((31.0, 6.0, -9.0), (47.0, 8.0, -12.0), (112.0, 4.0, -6.0), (2500.0, 1.0, 2.0)),
             ((38.0, 7.0, -10.0), (63.0, 5.0, -7.0), (3150.0, 0.8, -2.5)))[ch]
    st = [iir.high_pass(18.0, 0.7071), *(iir.peak(*b) for b in bands), iir.low_shelf(100.0, 0.7, 4.0)]
    return iir.ChannelEq([iir.stage_words(b) for b in st], iir.gain_word_db(-6.0 - ch))


def expected(taps, eq: iir.ChannelEq | None):
    """f -> the response of the quantized filters on a channel, without a delay in front."""
    def h(f: np.ndarray) -> np.ndarray:
        x = np.ones(len(f)) if taps is None else fc.fir_response(taps, f)
        return x + 0j if eq is None else fc.chain_response(x, eq.stages, eq.gain, f)
    return h


def expected_delay(h, f: np.ndarray) -> np.ndarray:
    """Its group delay in seconds."""
    d = 1e-4 * f
    return -np.angle(h(f + d) / h(f - d)) / (2 * np.pi * 2 * d)


# --- measured against expected -----------------------------------------------------------------------

def errors(m: ms.Measurement, hs: list, free: bool = False) -> dict:
    """The largest differences between a measurement and the responses hs of A and B: `db` and `us` of
    the whole deconvolution, `ir_db`, `ir_us` (from 100 Hz) and `low_us` (below) of the impulse response,
    `frac` how far the common delay is from a whole sample, in us. One delay common to all channels is unknown (when
    the recording began); without `free` it must be a whole number of samples."""
    both = lambda f: hs[0](f) + hs[1](f)                                         # noqa: E731
    want = {ms.A: hs[0], ms.B: hs[1], ms.BOTH: both}
    n = m.seq.n_fft
    # the FFT's own points nearest to the grid: between them the band's edge would show
    mid = np.rint(GRID * n / FS).astype(int)
    span = np.maximum(np.rint(mid / 50).astype(int), 1)
    lo = np.maximum(mid - span, int(np.ceil(m.seq.f1 * n / FS)) + 1)
    hz = lambda k: k * FS / n                                                   # noqa: E731
    found, turns = [], []
    for s in m.segs:
        h = want[s.ch]
        # where two channels cancel each other, a level says little about the tool
        clear = np.abs(h(GRID)) > (0.1 * (np.abs(hs[0](GRID)) + np.abs(hs[1](GRID))) if s.ch == ms.BOTH else 0)
        db = 20 * np.log10(np.abs(s.spectrum[mid] / m.seq.edge(hz(mid)) / h(hz(mid))))
        turn = s.spectrum[mid + span] / h(hz(mid + span)) * np.conj(s.spectrum[lo] / h(hz(lo)))
        ir_db = 20 * np.log10(np.abs(fdw.response(s.ir, GRID, ms.PRE) / h(GRID)))
        ir_t = fdw.group_delay(s.ir, GRID, ms.PRE) - expected_delay(h, GRID)
        found.append((db[clear], ir_db[clear], ir_t[clear & (GRID >= 100)], ir_t[clear & (GRID < 100)]))
        turns.append((turn[clear], hz(mid + span - lo)[clear]))
    at = float(np.median(np.concatenate([x[2] for x in found])))
    frac = 0.0 if free else (at * FS + 0.5) % 1 - 0.5
    at -= frac / FS
    top = lambda i, c=0.0: max(float(np.abs(x[i] - c).max()) for x in found)       # noqa: E731
    # the group delay from the phase between two points, without the common delay (which would wrap)
    us = max(float(np.abs(np.angle(t * np.exp(2j * np.pi * df * at)) / df).max()) for t, df in turns)
    return {"db": top(0), "us": us / (2 * np.pi) * 1e6, "ir_db": top(1), "ir_us": top(2, at) * 1e6,
            "low_us": top(3, at) * 1e6,
            "frac": abs(frac) / FS * 1e6}


def drifted(y: np.ndarray, ppm: int) -> np.ndarray:
    """y as a recorder that runs `ppm` faster would have taken it (a multiple of 100 ppm)."""
    p, q = 10000 + ppm // 100, 10000
    half = 96
    h = signal.firwin(2 * half * max(p, q) + 1, 1 / max(p, q), window=("kaiser", 12.0))
    return signal.resample_poly(y, p, q, window=h)


# --- runs ---------------------------------------------------------------------------------------------------

class Bench:
    def __init__(self, link: stt.Link, rec: juli.JuliRec, seq: ms.Sequence, pool):
        self.link, self.rec, self.seq, self.pool = link, rec, seq, pool
        self.jobs: list = []            # (name, future of (measurement, errors), clock error, is there one, dB)

    def run(self, path: str = "chain", bypass: bool = True) -> np.ndarray:
        w = me.Wire(rec=self.rec)
        raw, _ = me.record(self.link, w, self.seq, path, bypass, None, say=lambda *_: None)
        self.rec.drop(self.rec.frames())
        return raw @ np.array(w.mix) / 2.0 ** 31

    def check(self, name: str, y: np.ndarray, hs: list, eps: float = 0.0, clock: bool = False,
              db: float = DB) -> None:
        """Evaluate beside the next run."""
        def job():
            m = ms.process(y, self.seq)
            return m, errors(m, hs, free=clock)
        self.jobs.append((name, self.pool.submit(job), eps, clock, db))

    def results(self) -> bool:
        good = True
        for name, job, eps, clock, db in self.jobs:
            m, e = job.result()
            us = US_CLOCK if clock else US
            off = (m.eps - eps) * 1e6
            ok = (max(e["db"], e["ir_db"]) <= db and max(e["us"], e["frac"]) <= us and e["ir_us"] <= US_IR
                  and e["low_us"] <= US_LOW
                  and abs(off) <= PPM and all(g.ok for g in m.gates()))
            good &= ok
            print(f"  {'ok  ' if ok else 'FAIL'} {name}: level within {e['db']:.4f} dB, group delay within "
                  f"{e['us']:.3f} us; impulse response {e['ir_db']:.4f} dB, {e['ir_us']:.3f} us from 100 Hz, "
                  f"{e['low_us']:.0f} us below; "
                  f"clock {m.eps * 1e6:+.4f} ppm ({off:+.4f} off)")
            for g in m.gates():
                if not g.ok:
                    print(f"         {g.text}")
        return good


def off_clock(link: stt.Link, ppm: float) -> float:
    """Set the generator's own clock to ppm against the output's; returns what the recording's clock is
    then against the generator's, minus 1."""
    div, unit = link.status.out_div, 128 * 2.0 ** 32
    inc = round(unit / div * (1 + ppm * 1e-6))
    link.send("R", 3)
    link.send("U", inc)
    link.pump(0.05)
    return unit / (div * inc) - 1


def bench(link: stt.Link, rec: juli.JuliRec, seq: ms.Sequence) -> bool:
    plan = fl.plan([fc.example_filter(4096, 1024), fc.example_filter(2048, 1000)],
                   {"channels": {"L": [{"type": "peak", "f": 42.0, "q": 6.0, "gain_db": -8.0}],
                                 "R": [{"type": "peak", "f": 800.0, "q": 1.0, "gain_db": -4.0}]}})
    print(f"== measurement tool: {len(seq.segments)} sweeps of {seq.sweep_len / FS:.1f} s at {seq.peak_dbfs} "
          "dBFS per run, against the filters in the box")
    with ThreadPoolExecutor(2) as pool:
        b = Bench(link, rec, seq, pool)
        board = stt.EqBoard(link.status)
        flat = [expected(None, None)] * 2
        if not stt.eq_reset(link, board):
            return False
        b.check("bypass", b.run("dry"), flat)

        eq = [room_eq(0), room_eq(1)]
        crc, st = stt.eq_upload(link, board, *eq, clear=True)
        if st is None or st.eq_crc != crc:
            raise me.MeasureError("the EQ was not taken")
        y = b.run()
        hs = [expected(None, e) for e in eq]
        b.check("IIR", y, hs)
        for ppm in (100, -100):
            b.check(f"IIR, resampled {ppm:+d} ppm in software", drifted(y, ppm), hs, ppm * 1e-6, True)

        fl.load(link, plan)
        b.check("FIR and IIR", b.run(), [expected(t, e) for t, e in zip(plan.taps, plan.eq)])

        stt.eq_reset(link, board)
        for ppm in (100, -100):
            eps = off_clock(link, -ppm)
            b.check(f"the generator's clock {-ppm:+d} ppm off, through the resampler", b.run("dry", False),
                    flat, eps, True, DB_RESAMPLER)
        return b.results()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--full", action="store_true", help="the default sequence: 8 s sweeps on A, B, both, A")
    ap.add_argument("--port", default=None, help="serial port (default: found by the board's number)")
    args = ap.parse_args()
    # -13 dBFS: both channels added up stay below the -6 dBFS that a recording may have
    seq = ms.Sequence(atten=12) if args.full else ms.Sequence.make(seconds=2.7, gap=1.0, atten=12)
    link = stt.Link(args.port or stt.find_port(), pr.BAUD, verbose=False)
    first = link.wait_status(lambda s: True, 2.0)
    if first is None:
        print("FAIL: no status record within 2 s")
        return 2
    try:
        rec = juli.JuliRec()                    # before the box is touched
    except (juli.JuliError, OSError) as e:
        print(f"FAIL: {e}")
        return 2
    try:
        link.send("M", pr.mute_data(False))
        link.pump(0.1)
        ok = bench(link, rec, seq)
        ok &= not rec.problems()
        print(f"== summary: measurement tool {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    except (me.MeasureError, ms.MeasError, fl.LoadError, OSError) as e:
        print(f"FAIL: {e}")
        return 2
    finally:
        rec.close()
        link.send("W", pr.WAVE_SILENCE)
        link.send("R", first.src_rate)
        link.send("U", first.ui_inc)
        stt.eq_wait(link, 5.0)
        stt.eq_reset(link, stt.EqBoard(link.status))
        link.send("I", pr.INPUT_GEN_BYPASS if first.asrc_byp else first.input_sel)
        link.send("M", pr.mute_data(first.mute))
        link.pump(0.1)


if __name__ == "__main__":
    sys.exit(main())
