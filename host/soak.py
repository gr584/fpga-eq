"""Stability soak of the running box (Cmod A7 + XIAO): hours of audio with every sample
checked, every status record on USB, the XIAO's status twice a second, the supply rails
and the PLL's lock.

    uv run python host/soak.py                  # 2 h: half steady, half under load
    uv run python host/soak.py --hours 0.1      # a short trial
    uv run python host/soak.py --wifi           # the same with no USB: the board on another supply
    uv run python host/soak.py --xiao-only      # over Wi-Fi alone, no audio, nothing changed
    uv run python host/soak.py --until 08:00 --alternate 1 --data soak_runs/x   # overnight

Needs the board on USB, the XIAO on Wi-Fi and the coax output on the test bed's Juli@
(docs/test-rig.md). It selects the generator (input 3) and uploads an EQ; a PLL lock loss
resets the design to its defaults, so the soak then logs it, sets everything up again and
goes on. At the end the EQ is flat and bypassed and the input is the one from the start.

Signal: the generator's dual sine at 44.1 kHz through the S/PDIF receiver, the ASRC and
the EQ (a cut on tone A; a shelf and a boost on tone B), recorded by the Juli@ on the
FPGA's own output clock. Source and output share the FPGA's clock, so each tone's
frequency per output sample is known exactly: a sine of that frequency is fitted to every
block of BLOCK_S seconds, one block right after the other. Checked per block and channel:
the largest single-sample error (clicks), the residual's RMS, the level, the phase
against the first block (a lost or repeated sample shows as a jump) and runs of zeros
(mutes). After a lock loss the audio since the last whole block is compared with the tone up
to the moment it stopped; the audio during a new set-up is not checked.

First half ("steady"): the status API polled twice a second, as an open web page does.
Second half ("load"), on top of it: two threads fetch the web page without pause (Wi-Fi
bursts, which pull current from VU), and every UPLOAD_S seconds the same EQ is uploaded
again and crossfaded in, in turn over USB and through the XIAO. The filters are
identical, so the audio must not show it.

--wifi: the commands and the status records go through the XIAO (selftest.WifiLink), which
shows some of the records, about four a second, instead of all; whether any was lost on the
UART comes
from the XIAO's counters. The audio check is the same. A Wi-Fi outage is a problem of its own
and does not stop the audio check.

--xiao-only: nothing is connected to the board but its supply; only the XIAO's status is
watched (the FPGA's state and events, the rails, the 12 MHz) and nothing is changed.

--alternate H: steady and load in turn, H hours each, instead of the two halves, so that the
load is not mixed up with the time of day.

--optical: as in use. The test bed's VT1708S plays into input 1, on a clock of its own, through a FIR of
8,192 taps and 32 biquads per channel. They are a filter set, stored in the XIAO and played from there, and
after a lock loss the XIAO restores it: the soak only waits for that. The tones' frequency and phase
are measured second by second, because the two clocks drift. The timing between them also moves a
little, up to 7 ns, which is no fault but shows as noise: the limits are wider (OPTICAL). The load is only
the web pages, without EQ uploads.

--data DIR: every reading with this PC's time (seconds since 1970), to look for connections
between them afterwards: log.txt (what is printed), records.csv (every status record),
api.csv (every poll of the XIAO), audio.csv (every block and channel) and audio_*.npz (the
recording around each lock loss and each bad block). The audio's times are those of the FPGA's
output, 22 ms after its input, accurate to a few hundredths of a second (the recording's delay
on its way here).

Every problem is printed when it happens, with the rails around it, and a progress line
every REPORT_S seconds. No problem ends the run: when USB goes away, the audio and the XIAO are
watched further and USB is opened again when it is back. Exit status 0 only if there was no
problem.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import csv
import ctypes
import datetime
import http.client
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
import serial

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fir_load as fl  # noqa: E402
import juli  # noqa: E402
import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
import sets  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model import eq_iir as iir  # noqa: E402
from model.eq_fir import CHAIN, F0  # noqa: E402

FS = juli.FS
BLOCK_S = 5
UPLOAD_S = 20
REPORT_S = 300
KEEP_S = 60                 # a generator command this often: it stops after 5.8 min without one
POLL_S = 0.5
RATE = 2                    # generator at 44.1 kHz
# Limits per block and channel (our choice). The board on 2026-12-24: error up to -98.8,
# residual up to -113.3 dBFS, level within 0.006 dB, no measurable shift
MAX_ERR_DB = -93.0          # largest single-sample error, dB re full scale
MAX_RMS_DB = -108.0         # residual RMS re full scale
MAX_LEVEL_DB = 0.02         # level against the EQ's computed response
MAX_SHIFT = 0.01            # phase against the first block, in samples
MAX_ZEROS = 2               # run of A = B = 0
# Limits of the slow readings: outside is a problem (reported on entering). The rails by
# their lowest and highest reading; ref: the USB chip's 12 MHz against X501, ppm. The 3.3 V rail: +-5 %, which the
# FPGA's I/O banks need (DS181), more than any other part on it (docs/cmoda7-wiring.md section 6); dip15 ends at 3.32 V,
# where the XADC does
LIMITS = {"dip15": (3.135, 3.315), "vu": (4.50, 5.25), "v33": (3.135, 3.465), "ref": (-50, 50),
          "temp": (5, 80)}
RESET_S = 2.0               # what else a reset disturbs (cut-off records) is seen within this
RAILS_N = 141               # records in the 3 s before a loss (one per 21.3 ms)
MAX_AGE_MS = 1000           # the XIAO's newest record from the FPGA (one comes per 21 ms)
NET_ERRORS = (OSError, http.client.HTTPException)
MAX_DUMPS = 300             # audio_*.npz files of a run (under 4 MB each)
RAIL3 = ("dip15", "vccint", "vccaux", "vccbram")
COLUMNS = {
    "records": ["t", "load", "seq", "uptime_s", "since_reset_s", "pll_losses", "wd_resets",
                "lock_tests", "max_out", "loss_id", "loss_uptime_s", "loss_tick", "loss_cycles",
                "loss_wd_resets", "loss_test", "input_sel", "rx_locked", "track_locked",
                "muted", "parity_err", "frame_err", "rx_unlocks", "track_unlocks", "cmd_bad",
                "eq_commits", "late", "out_sat", "node_sat", "in_peak_a", "in_peak_b",
                "out_peak_a", "out_peak_b", "period", "temp_c", "ref_count", "mon_count"]
               + [f"{r}_{x}" for r in RAIL3 for x in ("lo", "avg", "hi")],
    "api": ["t", "took_ms", "error", "uptime_s", "vu_lo", "vu_avg", "vu_hi", "v33_lo", "v33_avg",
            "v33_hi", "temp_c", "rssi", "state", "wire_high", "wire_driven", "dips", "last_us",
            "longest_us", "events_total", "records", "records_lost", "crc_errors", "age_ms"],
    "audio": ["t", "channel", "bad", "err_db", "err_t", "rms_db", "level_db", "shift", "zeros",
              "load"]}


class ToneCheck:
    """Consecutive blocks of one channel against a sine of exactly num / 2^51 cycles per
    sample (num = k * ui_inc * out_div)."""

    def __init__(self, num: int, level_db: float):
        self.num, self.level_db = num, level_db
        self.cyc = num / 2.0 ** 51
        self.n = 0                  # samples since the start
        self.ref: float | None = None
        self.c: np.ndarray | None = None    # the last block's fit

    def _basis(self, n: int) -> np.ndarray:
        start = (self.num * self.n) % (1 << 51) / 2.0 ** 51         # exact, in cycles
        w = 2 * np.pi * (start + self.cyc * np.arange(n))
        return np.column_stack([np.cos(w), np.sin(w), np.ones(n)])

    def good_until(self, x: np.ndarray) -> int:
        """Samples of x, which follows the last block, that still continue its tone."""
        if self.c is None:
            return 0
        bad = np.nonzero(np.abs(x - self._basis(len(x)) @ self.c)
                         > 2 ** 23 * 10 ** (MAX_ERR_DB / 20))[0]
        return int(bad[0]) if len(bad) else len(x)

    def block(self, x: np.ndarray) -> dict:
        m = self._basis(len(x))
        x = x.astype(float)
        c = self.c = np.linalg.solve(m.T @ m, m.T @ x)
        r = x - m @ c
        amp = float(np.hypot(c[0], c[1]))
        turn = float(np.arctan2(c[0], c[1]) / (2 * np.pi))          # x = amp sin(w + turn)
        if self.ref is None:
            self.ref = turn
        self.n += len(x)
        d = (turn - self.ref + 0.5) % 1 - 0.5
        return {
            "err_db": 20 * np.log10(max(float(np.max(np.abs(r))), 1e-3) / 2 ** 23),
            "err_at": int(np.argmax(np.abs(r))),
            "rms_db": 20 * np.log10(max(float(np.sqrt(np.mean(r * r))), 1e-3) / 2 ** 23),
            "level": 20 * np.log10(max(amp, 1e-3) / pr.SINE_AMP) - self.level_db,
            "shift": d / self.cyc}


class FreeTone:
    """Consecutive blocks of a tone whose source has a clock of its own: `f` Hz there, expected at
    level_db. Each second is fitted by itself: amplitude and phase may move slowly within it. shift: how
    far the phase of a second is from where the one before was heading, the largest of the block."""

    def __init__(self, f: float, level_db: float):
        self.f, self.level_db = f, level_db
        self.ppm = 0.0
        self.last: tuple | None = None          # (phase at a second's middle, its change per second)
        self.wave: np.ndarray | None = None     # the last second's fit, going on

    def _base(self) -> None:
        n = (np.arange(FS) - FS / 2) / FS
        self.w = 2 * np.pi * self.f * (1 + self.ppm * 1e-6)         # per second
        c, s = np.cos(self.w * n), np.sin(self.w * n)
        self.m = np.column_stack([c, s, n * c, n * s, n * n * c, n * n * s, np.ones(FS)])
        self.inv = np.linalg.pinv(self.m)

    def _fit(self, x: np.ndarray) -> tuple:
        """(residual, amplitude, phase in the middle, its change per second against self.w)"""
        k = self.inv @ x
        z, dz = k[0] - 1j * k[1], k[2] - 1j * k[3]
        return x - self.m @ k, abs(z), float(np.angle(z)), float((dz / z).imag) if z else 0.0

    def block(self, x: np.ndarray) -> dict:
        x = x.astype(float)
        out = {"err_db": -200.0, "err_at": 0, "rms_db": -200.0, "level": 0.0, "shift": 0.0,
               "tone_db": self.level_db}
        for i in range(0, len(x) - FS + 1, FS):
            y = x[i:i + FS]
            if self.last is None:               # how far apart the clocks are
                for _ in range(3):
                    self._base()
                    self.ppm += self._fit(y)[3] / self.w * 1e6
                self._base()
            r, amp, ph, dev = self._fit(y)
            if self.last is not None:
                p0, d0 = self.last
                d = (ph - p0 - self.w - (d0 + dev) / 2 + np.pi) % (2 * np.pi) - np.pi
                d *= FS / self.w
                out["shift"] = max(out["shift"], d, key=abs)
            self.last = ph, dev
            db = lambda v: 20 * np.log10(max(float(v), 1e-3) / 2 ** 23)             # noqa: E731
            j = int(np.argmax(np.abs(r)))
            if db(abs(r[j])) > out["err_db"]:
                out["err_db"], out["err_at"] = db(abs(r[j])), i + j
            out["rms_db"] = max(out["rms_db"], db(np.sqrt(np.mean(r * r))))
            out["level"] = max(out["level"], db(amp) - self.level_db, key=abs)
        self.amp = amp
        return out

    def good_until(self, x: np.ndarray) -> int:
        """Samples of x, which follows the last block, that still continue its tone (within -60 dBFS)."""
        if self.last is None:
            return 0
        t = 0.5 + np.arange(len(x)) / FS
        want = self.amp * np.cos((self.w + self.last[1]) * t + self.last[0])
        bad = np.nonzero(np.abs(x - want) > 2 ** 23 * 1e-3)[0]
        return int(bad[0]) if len(bad) else len(x)


NORMAL = (MAX_ERR_DB, MAX_RMS_DB, MAX_LEVEL_DB, MAX_SHIFT)
# With a source on another clock the first two are relative to the tone, because it is the timing that
# makes them. 2026-12-30, five hours: at worst -91.9 and -101.8 dB, 0.0066 dB and 0.0011 samples (our
# choice above that)
OPTICAL = (-87.0, -98.0, 0.05, 0.02)
OPT_TONES = ((997.0, -3.0), (1499.0, -3.0))     # A, B; whole numbers of periods in a second
OPT_SET = "soak"                                # the filter set's name
PLAIN = {"input": 1, "set": 0, "bypass": True}


def bad_block(m: dict, limits: tuple = NORMAL) -> bool:
    tone = m.get("tone_db", 0.0)
    return (m["err_db"] > limits[0] + tone or m["rms_db"] > limits[1] + tone
            or abs(m["level"]) > limits[2] or abs(m["shift"]) > limits[3])


def optical_tones() -> np.ndarray:
    """One second of the played signal; it repeats without a seam."""
    n = np.arange(FS)
    return np.rint(np.stack([2 ** 23 * 10 ** (db / 20) * np.sin(2 * np.pi * f * n / FS) for f, db in OPT_TONES],
                            axis=1)).astype(np.int32)


def optical_set() -> sets.FilterSet:
    """The filters of --optical: 8,192 taps and 32 biquads on each channel, all different."""
    def bands(k: int) -> list[dict]:
        f = 30.0 * (15000 / 30.0) ** (np.arange(32) / 31)
        return [{"type": "peak", "f": round(float(x), 1), "q": 2.0 + (i + k) % 3, "gain_db": (-1) ** (i + k) * 2.0}
                for i, x in enumerate(f)]
    g = np.random.default_rng(1)                # small taps all along, so that none is idle
    return sets.make(OPT_SET, [fc.example_filter(8192, d) + g.normal(0, 2e-4, 8192) for d in (1024, 1000)],
                     {"link": False, "channels": {"L": bands(0), "R": bands(1)}})[0]


def optical_levels(p: sets.FilterSet) -> list[float]:
    """The tones' expected levels at the output, dBFS."""
    return [db + 20 * float(np.log10(np.abs(fc.chain_response(fc.fir_response(t, [f]), e.stages, e.gain, [f]))[0]))
            for (f, db), t, e in zip(OPT_TONES, p.taps, p.eq)]


class Range:
    """Smallest and largest value seen."""

    def __init__(self):
        self.lo, self.hi, self.n = float("inf"), float("-inf"), 0

    def add(self, v) -> None:
        if v is not None:
            self.lo, self.hi, self.n = min(self.lo, v), max(self.hi, v), self.n + 1

    def text(self, fmt: str) -> str:
        return f"{self.lo:{fmt}}..{self.hi:{fmt}}" if self.n else "-"


class Data:
    """The files of --data. Each CSV is written by one thread only."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=False)      # a run never writes into another's
        self.dir, self.dumps = folder, 0
        self.csv = {}
        for name, cols in COLUMNS.items():
            f = open(folder / f"{name}.csv", "w", newline="", buffering=1, encoding="utf-8")
            self.csv[name] = csv.DictWriter(f, cols)
            self.csv[name].writeheader()

    def row(self, name: str, **values) -> None:
        self.csv[name].writerow(values)

    def record(self, s: pr.Status, load: bool) -> None:
        n = s.sensors
        v = {k: getattr(s, k) for k in ("seq", "input_sel", "parity_err", "frame_err",
                                        "rx_unlocks", "track_unlocks", "cmd_bad", "eq_commits",
                                        "out_sat", "node_sat", "period")}
        v |= {k: int(getattr(s, k)) for k in ("rx_locked", "track_locked", "muted", "late")}
        v |= {f"{k}_{c}": x for k in ("in_peak", "out_peak") for c, x in zip("ab", getattr(s, k))}
        if n is not None:
            v |= {k: getattr(n, k) for k in ("uptime_s", "since_reset_s", "pll_losses",
                                             "wd_resets", "lock_tests", "max_out")}
            if n.loss is not None:
                v |= {f"loss_{k}": int(getattr(n.loss, k)) for k in
                      ("id", "uptime_s", "tick", "cycles", "wd_resets", "test")}
            if n.count_ok:
                v |= {"ref_count": n.ref_count, "mon_count": n.mon_count}
            if n.xadc_ok:
                v["temp_c"] = f"{n.temp_c:.3f}"
            for name in RAIL3:
                r = n.rail(name)
                if r is not None:
                    v |= {f"{name}_lo": f"{r.lo:.5f}", f"{name}_avg": f"{r.avg:.6f}",
                          f"{name}_hi": f"{r.hi:.5f}"}
        self.row("records", t=f"{time.time():.3f}", load=int(load), **v)

    def answer(self, t: float, took: float, a) -> None:
        """A poll of the XIAO: its status, or the error."""
        v = {"t": f"{t:.3f}", "took_ms": round(took * 1e3)}
        if isinstance(a, Exception):
            self.row("api", error=f"{type(a).__name__}: {a}", **v)
            return
        x, m, k = a["xiao"], a["monitor"], a["link"]
        w = m["lock_wire"]
        for name, key in (("vu", "rail_5v_v"), ("v33", "rail_3v3_v")):
            if x[key]:
                v |= {f"{name}_{c}": f"{x[key][j]:.4f}"
                      for c, j in (("lo", "min"), ("avg", "avg"), ("hi", "max"))}
        v |= {f: k[f] for f in ("records", "records_lost", "crc_errors", "age_ms")}
        self.row("api", uptime_s=x["uptime_s"], temp_c=x["temperature_c"],
                 rssi=a["wifi"]["rssi_dbm"], state=m["state"], wire_high=int(w["high"]),
                 wire_driven=int(w["driven"]), dips=w["dips"], last_us=w["last_us"],
                 longest_us=w["longest_us"], events_total=m["events_total"], **v)

    def dump(self, why: str, t: float, a: np.ndarray, b: np.ndarray, start: int) -> str:
        """The recording from frame `start` on, whose first sample was taken at time t."""
        if self.dumps >= MAX_DUMPS:
            return "not saved, too many"
        self.dumps += 1
        name = f"audio_{time.strftime('%H%M%S', time.localtime(t))}_{self.dumps:03d}_{why}.npz"
        np.savez_compressed(self.dir / name, t=t, fs=FS, start=start, a=a, b=b)
        return name


class Log:
    def __init__(self, path: Path | None = None):
        self.file = open(path, "w", buffering=1, encoding="utf-8") if path else None
        self.t0 = time.monotonic()
        self.problems: collections.Counter = collections.Counter()

    def line(self, text: str) -> None:
        s = int(time.monotonic() - self.t0)
        text = f"{time.strftime('%H:%M:%S')} +{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d} {text}"
        print(text, flush=True)
        if self.file:
            self.file.write(text + "\n")

    def problem(self, kind: str, text: str) -> None:
        self.problems[kind] += 1
        if self.problems[kind] <= 100:          # then only counted
            self.line(f"PROBLEM {kind}: {text}")


class Xiao(threading.Thread):
    """Polls GET /api/status; main() reads the results through take()."""

    def __init__(self, host: str, data: Data | None = None):
        super().__init__(daemon=True)
        self.data = data
        self.host, self.lock, self.stop = host, threading.Lock(), False
        self.new: list = []
        self.recent: collections.deque = collections.deque(maxlen=8)
        self.totals, self.fetch = None, 0   # the numbers of events, and polls left to fetch them

    def get(self, path: str, body=None, timeout: float = 8.0) -> bytes:
        data = None if body is None else json.dumps(body).encode()
        rq = urllib.request.Request(f"http://{self.host}{path}", data=data,
                                    headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            return r.read()

    def run(self) -> None:
        while not self.stop:
            t, wall = time.monotonic(), time.time()
            try:
                item = json.loads(self.get("/api/status"))
                x = item["xiao"]
                self.recent.append((t, *((x[k] or {}).get("min")
                                         for k in ("rail_5v_v", "rail_3v3_v"))))
                now = (item["monitor"]["events_total"],
                       (item["fpga_sensors"] or {}).get("pll_lock_losses"))
                if now != self.totals:      # the FPGA's losses arrive one by one, within 0.7 s
                    self.totals, self.fetch = now, 4
                if self.fetch:
                    item["events"] = json.loads(self.get("/api/events"))
                    self.fetch -= 1
            except Exception as e:  # noqa: BLE001  (reported as a problem by on_api)
                item = e
            if self.data:
                self.data.answer(wall, time.monotonic() - t, item)
            with self.lock:
                self.new.append(item)
            time.sleep(max(0.0, POLL_S - (time.monotonic() - t)))

    def take(self) -> list:
        with self.lock:
            out, self.new = self.new, []
        return out


class Load:
    """Two threads fetching the web page without pause."""

    def __init__(self, xiao: Xiao):
        self.xiao, self.on, self.bytes, self.errors = xiao, True, 0, 0
        for _ in range(2):
            threading.Thread(target=self.run, daemon=True).start()

    def run(self) -> None:
        while self.on:
            for path in ("/", "/app.js", "/style.css"):
                try:
                    self.bytes += len(self.xiao.get(path))
                except NET_ERRORS:
                    self.errors += 1
                    time.sleep(0.5)


class Soak:
    data: Data | None = None
    optical, limits = False, NORMAL
    src: juli.VtPlay | None = None          # --optical
    restores: int | None = None             # the XIAO's count, when last asked
    load: Load | None = None
    usb_down = False                        # the serial port failed and is not open again yet
    usb_gap = False                         # it was: the next record does not follow the last

    def __init__(self, args):
        self.data = Data(args.data) if args.data else None
        self.args, self.log = args, Log(args.data / "log.txt" if args.data else None)
        self.link = (None if args.xiao_only else stt.WifiLink(args.host, False) if args.wifi
                     else stt.Link(args.port or stt.find_port(), pr.BAUD, False))
        self.offline = False                # --wifi: the last fetch failed
        self.xiao = Xiao(args.host, self.data)
        self.rec: juli.JuliRec | None = None
        self.optical = args.optical
        self.limits = OPTICAL if args.optical else NORMAL
        self.last: pr.Status | None = None
        self.last_t = 0.0
        self.crc = self.garbage = 0
        self.expect_ok = False              # records must show lock and no mute
        self.reset_seen = False
        self.reset_t = float("-inf")        # when a reset was last reported
        self.n_rec = 0
        self.rails: collections.deque = collections.deque(maxlen=RAILS_N)   # DIP 15
        self.losses = pr.LossLog()          # from the status records
        self.api_losses: set = set()        # the numbers of those the XIAO has shown, and how
        self.api_events: int | None = None  # many events of its own; None: no list yet
        self.api_up: int | None = None      # the FPGA's uptime as the XIAO gave it
        self.api_last: dict | None = None
        self.api_t = time.monotonic()
        self.outside: set = set()
        self.ref_runs: bool | None = None
        self.n_api = self.n_blocks = self.n_uploads = 0
        self.r = {k: Range() for k in ("dip15", "ref", "temp", "vu", "v33", "rssi",
                                       "err", "rms", "level", "shift")}

    def value(self, name: str, v) -> None:
        """A slow reading (or its lowest and highest): into its range, and a problem when it
        leaves its limits."""
        vs = v if isinstance(v, tuple) else (v,)
        for x in vs:
            self.r[name].add(x)
        lo, hi = LIMITS[name]
        if all(x is not None and lo <= x <= hi for x in vs):
            self.outside.discard(name)
        elif name not in self.outside:
            self.outside.add(name)
            self.log.problem("reading", f"{name} = {v} (limits {lo}..{hi})")

    # --- status records (over USB, or some of them through the XIAO) --------------------------------------------------------
    def on_record(self, s: pr.Status) -> None:
        now, p, n = time.monotonic(), self.last, s.sensors
        self.last, self.last_t, t_prev = s, now, self.last_t
        self.n_rec += 1
        if self.data:
            self.data.record(s, self.load is not None)
        gap, self.usb_gap = self.usb_gap, False
        if n is None:
            self.log.problem("sensors", "a record without board sensors")
            return
        dip = n.rail("dip15")
        self.value("dip15", (dip.lo, dip.hi) if dip else None)
        self.value("temp", n.temp_c if n.xadc_ok else None)
        if n.since_reset_s >= 3:            # the count needs one gate (0.74 s) after a reset
            self.value("ref", n.ref_ppm(s.clk_hz))
        rails = list(self.rails)
        self.rails.append(dip)
        self.on_loss(s, p)
        if p is None or p.sensors is None:
            return
        q = p.sensors
        if n.uptime_s < q.uptime_s or n.pll_losses != q.pll_losses or n.wd_resets != q.wd_resets \
                or n.since_reset_s < q.since_reset_s:
            self.reset_seen, self.expect_ok = True, False
            self.reset_t = now
            f = q.mon_hz(p.clk_hz) or n.mon_hz(s.clk_hz)
            x = n.loss if n.loss and n.loss.id == n.pll_losses else None
            out = ("an unknown time" if x is None else f"{x.cycles / f * 1e3:.4g} ms" if f
                   else f"{x.cycles} clock cycles")
            what = "FPGA configured again" if n.uptime_s < q.uptime_s else "PLL lock lost"
            v = [x for x in rails if x is not None]
            api = ", ".join(f"-{now - t:.1f} s: {vu or 0:.3f}/{v3 or 0:.3f}"
                            for t, vu, v3 in list(self.xiao.recent)[-5:])
            self.log.problem("fpga reset", f"{what}: lock losses {q.pll_losses} -> {n.pll_losses}, "
                             f"watchdog {q.wd_resets} -> {n.wd_resets}, lock tests "
                             f"{q.lock_tests} -> {n.lock_tests}, unlocked for {out}, uptime "
                             f"{n.uptime_s} s, "
                             f"{q.since_reset_s} s after the reset before; {now - t_prev:.2f} s between "
                             f"records; DIP 15 in the 3 s before "
                             + (f"{min(x.lo for x in v):.4f}..{max(x.hi for x in v):.4f} V, around "
                                f"the reset {dip.lo:.4f}..{dip.hi:.4f} V" if v and dip else "unknown")
                             + f"; XIAO VU/3.3 V: {api}")
            return
        lost = 0 if self.args.wifi or gap else (s.seq - p.seq - 1) % 256
        if lost:
            self.log.problem("usb records lost", f"{lost}")
        if self.expect_ok:
            if s.muted or not (s.rx_locked and s.track_locked):
                self.log.problem("muted or unlocked", s.line())
            if self.optical and not self.plays_filter(s):
                self.log.problem("path", s.line())
            for f in ("parity_err", "frame_err", "rx_unlocks", "track_unlocks", "cmd_bad", "late",
                      "out_sat", "node_sat"):
                if getattr(s, f) != getattr(p, f):
                    self.log.problem("fpga counters",
                                     f"{f} {getattr(p, f)} -> {getattr(s, f)}")

    def on_loss(self, s: pr.Status, p: pr.Status | None) -> None:
        """The stored lock loss in a record: each is written once, also those from before the start
        and those that came too fast for a record of their own."""
        n = s.sensors
        if p is not None and p.sensors is not None and (
                n.uptime_s < p.sensors.uptime_s or n.pll_losses < p.sensors.pll_losses):
            self.losses.clear()
        try:
            x = self.losses.add(n)
        except ValueError:                  # configured again, unnoticed
            self.losses.clear()
            x = self.losses.add(n)
        if x is not None:
            f = n.mon_hz(s.clk_hz)
            self.log.line(f"  stored lock loss {x.id} of {n.pll_losses}: at {x.uptime_s} s, tick "
                          f"{x.tick}, unlocked for {x.cycles} cycles"
                          + (f" ({x.cycles / f * 1e6:.4g} us)" if f else "")
                          + f", {x.wd_resets} watchdog resets{', a lock test' if x.test else ''}")

    def fetch(self, seconds: float) -> None:
        """--wifi: one record after `seconds`, so that the steady half stays quiet."""
        time.sleep(seconds)
        try:
            self.link.poll()
            self.offline = False
        except (*NET_ERRORS, ValueError) as e:
            self.last_t = time.monotonic()
            if not self.offline:
                self.log.problem("wifi", f"no record: {type(e).__name__}: {e}")
            self.offline = True

    def usb_lost(self, e: Exception) -> None:
        self.log.problem("usb", f"the serial port failed: {type(e).__name__}: {e}")
        self.usb_down, self.usb_t = True, time.monotonic()
        try:
            self.link.ser.close()
        except (OSError, serial.SerialException):
            pass

    def usb_open(self) -> None:
        """Without USB: open the port again if it is back."""
        try:
            self.link.open(self.args.port or stt.find_port(), pr.BAUD)
        except (SystemExit, OSError, serial.SerialException):
            return
        self.link.parser, self.crc = pr.Parser(), 0
        self.usb_down, self.usb_gap, self.last_t = False, True, time.monotonic()
        self.log.line(f"  USB is back after {self.last_t - self.usb_t:.1f} s")

    def pump(self, seconds: float) -> None:
        if self.args.wifi:
            self.fetch(seconds)
        elif self.usb_down:
            time.sleep(max(seconds, 0.5))
            self.last_t = time.monotonic()
            self.usb_open()
        else:
            try:
                self.link.pump(seconds)
            except serial.SerialException as e:
                self.usb_lost(e)
        ps = self.link.parser
        if ps.crc_errors != self.crc:
            text = f"{self.crc} -> {ps.crc_errors}"
            if time.monotonic() - self.reset_t < RESET_S:
                self.log.line(f"  usb crc errors {text}: the record the reset cut off")
            else:
                self.log.problem("usb crc errors", text)
            self.crc = ps.crc_errors
        silent = 5.0 if self.args.wifi else 1.0
        if time.monotonic() - self.last_t > silent:
            self.log.problem("no records", f"no new status record for {silent:g} s")
            self.last_t = time.monotonic()
        for a in self.xiao.take():
            self.api_t = time.monotonic()
            self.on_api(a)
        if self.xiao.ident and time.monotonic() - self.api_t > 20.0:
            self.log.problem("xiao no answer", "no poll finished for 20 s")
            self.api_t = time.monotonic()

    # --- the XIAO's view -----------------------------------------------------------------
    def on_api(self, a) -> None:
        self.n_api += 1
        if isinstance(a, Exception):
            self.log.problem("xiao no answer", f"{type(a).__name__}: {a}")
            return
        x, k, p, m = a["xiao"], a["link"], self.api_last, a["monitor"]
        self.api_last = a
        for name, key in (("vu", "rail_5v_v"), ("v33", "rail_3v3_v")):
            self.value(name, (x[key]["min"], x[key]["max"]) if x[key] else None)
        if k["age_ms"] is not None and k["age_ms"] <= MAX_AGE_MS:
            self.outside.discard("age")
        elif "age" not in self.outside:
            self.outside.add("age")
            self.log.problem("xiao uart", f"its newest FPGA record is {k['age_ms']} ms old "
                             f"({m['state']})")
        self.r["rssi"].add(a["wifi"]["rssi_dbm"])
        if self.link is None and a["fpga_sensors"] and not k["stale"]:
            self.on_api_sensors(a["fpga_sensors"])
        ev = a.get("events")
        up = (a["fpga_sensors"] or {}).get("uptime_s")
        if up is not None:
            if self.api_up is not None and up < self.api_up:
                self.api_losses = set()                 # configured again: numbered from 1 again
            self.api_up = up
        if self.api_events is None and ev:              # from before the start
            self.api_events = ev["events_total"]
            self.api_losses = set(range(1, (ev["losses_total"] or 0) + 1))
        if p is None:
            return
        if x["uptime_s"] < p["xiao"]["uptime_s"]:
            self.log.problem("xiao restarted", f"uptime {p['xiao']['uptime_s']} -> "
                             f"{x['uptime_s']} s, reason: {x['last_reset']}")
            self.api_events = 0
            return
        new = []
        if ev:
            new = ev["events"][:ev["events_total"] - self.api_events][::-1]
            self.api_events = ev["events_total"]
            if any(e["kind"] == "configured" for e in new):
                self.api_losses, self.api_up = set(), None
            lost = [e for e in ev["losses"] if e["id"] not in self.api_losses]
            self.api_losses |= {e["id"] for e in lost}
            new += [{"kind": "lock_lost"} | e for e in lost[::-1]]
        for e in new:
            if e["kind"] == "wifi_outage":     # the requests without an answer have been reported
                self.log.line(f"  the XIAO was without Wi-Fi for {e['lasted_s']:.0f} s: {e['cause']}, reason {e['reason']}")
                continue
            text = ", ".join(f"{a_} {b_}" for a_, b_ in e.items() if b_ is not None)
            if e["kind"] in ("lock_lost", "configured"):
                self.reset_t = time.monotonic()
                if self.link is not None:   # reported from the USB records
                    self.log.line(f"  the XIAO's view: {text}")
                    continue
                self.reset_seen = True
            self.log.problem("fpga event", text)
        for f in ("crc_errors", "bytes_skipped", "wrong_format", "records_lost"):
            if k[f] != p["link"][f]:
                text = f"{f} {p['link'][f]} -> {k[f]}"
                if time.monotonic() - self.reset_t < RESET_S:
                    self.log.line(f"  xiao uart: {text}: the record the reset cut off")
                else:
                    self.log.problem("xiao uart", text)

    def on_api_sensors(self, n: dict) -> None:
        """--xiao-only: the FPGA's sensors as the XIAO gives them."""
        d = n["dip15_v"]
        self.value("dip15", (d["min"], d["max"]) if d else None)
        self.value("temp", n["temperature_c"])
        self.r["ref"].add(n["ref_12mhz_ppm"])
        runs = None if n["ref_12mhz_hz"] is None else n["ref_12mhz_ppm"] is not None
        if runs is not None and runs != self.ref_runs:
            self.log.line(f"the USB chip's 12 MHz {'runs' if runs else 'does NOT run'}")
            self.ref_runs = runs

    # --- set-up --------------------------------------------------------------------------
    def plays_filter(self, s: pr.Status) -> bool:
        """--optical: the record shows input 1, sounding, through the soak's own FIR and EQ."""
        k = s.src - F0
        return (s.input_sel == 1 and s.tap == CHAIN and not s.mute and k in (0, 1) and s.fir_valid[k]
                and (s.fir_crc[k], s.eq_crc) == self.crcs[k])

    def apply_filter(self) -> bool:
        """Wait until the XIAO has restored its settings, and set what is not as it should be."""
        host, get = self.args.host, lambda path: fl.xiao(self.args.host, "GET", path, timeout=5.0)
        try:
            for _ in range(20):
                s = get("/api/status")["settings"]
                if s["state"] == "idle":
                    break
                self.pump(0.5)
            self.pump(0.1)
            st = self.link.wait_status(lambda s: True, 1.0)
            if s["restores"] != self.restores:
                if self.restores is not None:
                    self.log.line(f"  the XIAO has restored its settings, {s['last_restore_ms']} ms")
                self.restores = s["restores"]
            if st and st.mute:
                self.log.line("  the box is muted: unmuted for the soak")
                fl.xiao(host, "PUT", "/api/mute", {"mute": False}, 5.0)
                self.pump(0.2)
                st = self.link.wait_status(lambda s: True, 1.0)
            if st is None or not self.plays_filter(st):
                if self.n_blocks:
                    self.log.problem("settings", f"not what they were: {s}")
                old = {x["name"]: x["id"] for x in sets.listing(host)}.get(OPT_SET)
                if old is not None and s["set"] == old and not self.n_blocks:   # an older soak's, perhaps another filter
                    sets.play(host, 0)
                n = sets.put(host, self.set)
                fl.xiao(host, "PUT", "/api/input", {"input": 1}, 5.0)
                sets.play(host, n)
        except (fl.LoadError, *NET_ERRORS, ValueError) as e:
            self.log.problem("set-up", f"through the XIAO: {type(e).__name__}: {e}")
            return False
        return True

    def configure_optical(self) -> bool:
        """--optical: the source plays, and the XIAO has its settings with the filter in the FPGA."""
        self.expect_ok = self.reset_seen = False
        ln = self.link
        if self.src is None or self.src.problem() or self.src.p.poll() is not None:
            if self.src is not None:
                self.src.close()
                self.log.line("  the source is started again")
            self.src = juli.VtPlay(optical_tones(), loop=True)
        # The XIAO is asked only if the FPGA does not play the filter already: a gap in the recording must
        # not wait for the Wi-Fi.
        st = None if self.usb_down else ln.wait_status(lambda s: True, 1.0)
        if not self.usb_down and not (st and self.plays_filter(st)) and not self.apply_filter():
            return False
        if not self.usb_down:
            st = ln.wait_status(lambda s: self.plays_filter(s) and s.rx_locked and s.track_locked
                                and not s.muted, 8.0)
            if st is None:
                self.log.problem("set-up", f"it does not play: {self.last.line()}; source: {self.src.problem() or 'plays'}")
                return False
        return self.start_audio([FreeTone(f, lv) for (f, _), lv in zip(OPT_TONES, optical_levels(self.set))])

    def configure(self) -> bool:
        """Generator, EQ and a fresh start of the audio checks; False if it failed."""
        if self.optical:
            return self.configure_optical()
        self.expect_ok = self.reset_seen = False
        ln = self.link
        for c, v in (("I", 3), ("R", RATE), ("W", pr.WAVE_DUAL), ("L", 0), ("K", 3),
                     ("M", pr.mute_data(False))):
            ln.send(c, v)
        st = ln.wait_status(lambda s: s.input_sel == 3 and s.src_rate == RATE and s.rx_locked
                            and s.track_locked and not s.muted, 5.0)
        if st is None:
            self.log.problem("set-up", "no lock on the generator")
            return False
        st = stt.eq_wait(ln)
        if st is None or self.reset_seen:
            self.log.problem("set-up", "no answer to 'T', or another reset")
            return False
        self.eq = stt.EqBoard(st)
        m = self.eq.m
        num = [k * st.ui_inc * st.out_div for k in (st.k_a, st.k_b)]
        f_a, f_b = (FS * n / 2.0 ** 51 for n in num)
        self.ch = (m.ChannelEq([m.stage_words(m.peak(f_a, 2.0, -6.0))], m.gain_word_db(-2.0)),
                   m.ChannelEq([m.stage_words(m.low_shelf(300.0, 0.7, 4.0)),
                                m.stage_words(m.peak(f_b, 1.0, 3.0))], m.gain_word_db(-4.0)))
        crc, _ = stt.eq_upload(ln, self.eq, *self.ch, clear=True)
        st = stt.eq_bypass(ln, False)           # refused after a reset until the upload is live
        if st is None or st.eq_crc != crc or st.eq_bypass:
            self.log.problem("set-up", "the EQ upload was not taken")
            return False
        levels = [stt._eq_db(self.eq, c, f) for c, f in zip(self.ch, (f_a, f_b))]
        return self.start_audio([ToneCheck(n, lv) for n, lv in zip(num, levels)])

    def start_audio(self, tones: list) -> bool:
        """The recording and the checks from here on."""
        self.pump(2.0)                          # the tracker's narrow gears, the EQ's tail
        if not self.usb_down:
            self.link.send("C")
        self.pump(0.3)
        if self.rec is None or self.rec.eof:
            if self.rec is not None:
                self.rec.close()
                time.sleep(2.0)
            try:
                self.rec = juli.JuliRec(max_seconds=int(self.args.hours * 3600) + 3600)
            except juli.JuliError as e:
                self.rec = None
                self.log.problem("recording", str(e))
                return False
        self.pump(0.3)
        self.pos = self.rec.frames()
        self.rec.drop(self.pos)
        self.seen, self.seen_t = self.pos, time.monotonic()
        self.prev = None                        # the last whole block, for the saved audio
        self.tone = tones
        self.expect_ok = not self.reset_seen
        return self.expect_ok

    # --- audio ---------------------------------------------------------------------------
    def audio(self) -> bool:
        """Check the complete blocks that have arrived; False: start again."""
        n = self.rec.frames()
        now, wall = time.monotonic(), time.time()
        if n > self.seen:
            self.seen, self.seen_t = n, now
        if self.rec.eof or now - self.seen_t > 3.0:
            self.log.problem("recording", "stopped: " + (self.rec.stderr() or "no more audio"))
            self.tail()
            self.rec.close()
            self.rec.eof = True
            return False
        if self.src is not None and self.src.p.poll() is not None:
            self.log.problem("source", self.src.problem() or "it ended")
            return False
        good = True
        while n - self.pos >= BLOCK_S * FS:
            a, b = self.rec.get(self.pos, self.pos + BLOCK_S * FS)
            t = f"{(n - self.pos) / FS:.1f} s ago"
            at, ok = wall - (n - self.pos) / FS, True
            self.pos += BLOCK_S * FS
            self.rec.drop(self.pos)
            self.n_blocks += 1
            z = juli.max_zero_run(a, b)
            if z > MAX_ZEROS:
                self.log.problem("audio", f"{z} samples of zeros in the block started {t}")
                ok = False
            for name, x, tone in (("A", a, self.tone[0]), ("B", b, self.tone[1])):
                m = tone.block(x)
                if self.data:
                    self.data.row("audio", t=f"{at:.3f}", channel=name, bad=int(bad_block(m, self.limits)),
                                  err_db=f"{m['err_db']:.2f}", err_t=f"{at + m['err_at'] / FS:.4f}",
                                  rms_db=f"{m['rms_db']:.2f}", level_db=f"{m['level']:.6f}",
                                  shift=f"{m['shift']:.6f}", zeros=z,
                                  load=int(self.load is not None))
                if bad_block(m, self.limits):
                    self.log.problem("audio", f"{name}, block started {t}: largest error "
                                     f"{m['err_db']:.1f} dBFS at sample {m['err_at']}, residual "
                                     f"{m['rms_db']:.1f} dBFS, level {m['level']:+.4f} dB, shift "
                                     f"{m['shift']:+.4f} samples")
                    ok = False
                else:
                    for k, v in (("err", m["err_db"]), ("rms", m["rms_db"]), ("level", m["level"]),
                                 ("shift", m["shift"])):
                        self.r[k].add(v)
            if not ok:
                self.save("bad_block", a, b, at)
            good, self.prev = good and ok, (a, b)
        return good

    def save(self, why: str, a: np.ndarray, b: np.ndarray, t: float) -> None:
        """--data: this audio, which began at time t, and the whole block before it."""
        if self.data:
            start = 0
            if self.prev is not None:
                start = -len(self.prev[0])
                a, b = (np.concatenate([p, x]) for p, x in zip(self.prev, (a, b)))
            self.log.line("  audio saved: " + self.data.dump(why, t + start / FS, a, b, start))

    def tail(self) -> None:
        """After a reset or the recorder's end: whether the audio was still right up to the moment it stopped."""
        n, wall = self.rec.frames(), time.time()
        a, b = self.rec.get(self.pos, n)
        ga, gb = (t.good_until(x) for t, x in zip(self.tone, (a, b)))
        rest = juli.max_zero_run(a[min(ga, gb):], b[min(ga, gb):])
        self.log.line(f"  audio since the last whole block: A right for {ga / FS:.4f} s, B for "
                      f"{gb / FS:.4f} s of {len(a) / FS:.4f} s, then up to {rest / FS:.4f} s of zeros")
        self.save("stop", a, b, wall - len(a) / FS)

    # --- load ----------------------------------------------------------------------------
    def keep_alive(self) -> bool:
        """The level again, which changes nothing: without a command the generator goes to
        silence after 5.8 minutes. Without USB through the XIAO. False: not sent, to be tried
        again."""
        if self.optical:
            return True
        try:
            if self.usb_down:
                self.xiao.get("/api/debug/commands", {"commands": [["L", 0]]})
            else:
                self.link.send("L", 0)
        except (*NET_ERRORS, ValueError, RuntimeError):
            return False
        return True

    def upload(self) -> None:
        """The same EQ again, with a crossfade: over USB and through the XIAO in turn."""
        before = stt.eq_wait(self.link)
        img = self.eq.m.bank_image(*self.ch, self.eq.sl)
        start = self.eq.m.start_data(clear=False, fade=self.eq.CHANGE_FADE)
        via = "USB" if self.n_uploads % 2 == 0 and not self.args.wifi else "the XIAO"
        self.n_uploads += 1
        if via == "USB":
            self.link.send_raw(pr.eq_upload(img, start, self.eq.nw))
            self.pump(self.eq.nw * 7 * 10 / pr.BAUD + 0.05)
        else:
            cmds = [["A", start]] + [["D", w] for w in img] + [["X", pr.eq_crc(img)]]
            try:
                self.xiao.get("/api/debug/commands", {"commands": cmds})
            except NET_ERRORS as e:
                self.log.problem("upload", f"through the XIAO: {type(e).__name__}: {e}")
        st = stt.eq_wait(self.link)
        if self.reset_seen:
            return
        if before is None or st is None or st.eq_commits - before.eq_commits != 1 \
                or st.eq_bank == before.eq_bank:
            self.log.problem("upload", f"through {via}: not committed")

    # --- the run -------------------------------------------------------------------------
    def report(self, phase: str) -> None:
        r = self.r
        if self.link is None:
            n = (self.api_last or {}).get("fpga_sensors") or {}
            self.log.line(f"{phase}: {self.n_api} polls; losses {n.get('pll_lock_losses')}, FPGA up "
                          f"{n.get('uptime_s')} s; problems {dict(self.log.problems) or 'none'}")
            self.log.line(
                f"  VU {r['vu'].text('.3f')} V, 3.3 V rail XIAO {r['v33'].text('.3f')} / DIP 15 "
                f"{r['dip15'].text('.4f')} V, 12 MHz {r['ref'].text('+.2f')} ppm against X501, FPGA "
                f"{r['temp'].text('.1f')} C, Wi-Fi {r['rssi'].text('.0f')} dBm")
            return
        s = self.last.sensors or self.first.sensors
        self.log.line(
            f"{phase}: {self.n_blocks * BLOCK_S} s of audio checked, {self.n_rec} records, "
            f"{self.n_api} polls, {self.n_uploads} uploads; losses {s.pll_losses}, since reset "
            f"{s.since_reset_s} s; problems {dict(self.log.problems) or 'none'}")
        self.log.line(
            f"  VU {r['vu'].text('.3f')} V, 3.3 V rail XIAO {r['v33'].text('.3f')} / DIP 15 "
            f"{r['dip15'].text('.4f')} V, 12 MHz {r['ref'].text('+.2f')} ppm against X501, FPGA "
            f"{r['temp'].text('.1f')} C, Wi-Fi {r['rssi'].text('.0f')} dBm; error "
            f"{r['err'].text('.1f')} dBFS, residual {r['rms'].text('.1f')} dBFS, level "
            f"{r['level'].text('+.5f')} dB, shift {r['shift'].text('+.5f')} samples")

    def run_xiao_only(self) -> int:
        self.xiao.start()
        total, t_rep = self.args.hours * 3600, 0.0
        self.log.line(f"watching {self.args.host} for {self.args.hours:g} h")
        try:
            while (t := time.monotonic() - self.log.t0) < total:
                time.sleep(0.2)
                for a in self.xiao.take():
                    self.api_t = time.monotonic()
                    self.on_api(a)
                if time.monotonic() - self.api_t > 20.0:
                    self.log.problem("xiao no answer", "no poll finished for 20 s")
                    self.api_t = time.monotonic()
                if t - t_rep >= REPORT_S:
                    t_rep = t
                    self.report("watching")
        finally:
            self.xiao.stop = True
            self.report("END")
        return self.verdict()

    def verdict(self) -> int:
        if not self.log.problems and self.api_last is None:
            self.log.problem("xiao no answer", "never")
        self.log.line("== soak " + ("FAIL: " + str(dict(self.log.problems)) if self.log.problems
                                    else "PASS: no problem"))
        return 1 if self.log.problems else 0

    def end_optical(self, before: dict, mute: bool) -> None:
        """Input, set, bypass and mute from before, and the test's set deleted."""
        host = self.args.host

        def delete() -> None:
            for s in sets.listing(host):
                if s["name"] == OPT_SET:
                    fl.xiao(host, "DELETE", f"/api/sets/{s['id']}")
        for what, do in (("the set from before", lambda: sets.put_back(host, before)),
                         ("the mute", lambda: fl.xiao(host, "PUT", "/api/mute", {"mute": mute})),
                         ("the soak's set", delete)):
            end = time.monotonic() + 90
            while True:
                try:
                    do()
                    break
                except (fl.LoadError, *NET_ERRORS, ValueError) as e:
                    if time.monotonic() > end:
                        self.log.problem("clean-up", f"{what}: {type(e).__name__}: {e}")
                        return              # what follows would fail too
                    time.sleep(3.0)

    def run(self) -> int:
        if self.link is None:
            return self.run_xiao_only()
        self.link.status_sink = self.on_record
        self.last_t = time.monotonic()
        self.link.pump(0.5)
        first = self.first = self.link.status
        if first is None or first.sensors is None:
            print("no status records with board sensors: is the board's bitstream current?")
            return 1
        total = self.args.hours * 3600
        # the soak sets up by itself, except with --optical
        pause = contextlib.nullcontext() if self.optical else stt.NoRestoring(self.args.host, self.log.line)
        if self.optical:
            self.set = optical_set()
            w, img = fc.fir_image(*self.set.taps), self.set.images()
            self.crcs = [(fc.fir_crc(k, w), iir.bank_crc(img[k])) for k in (0, 1)]
            for i in range(10):
                try:
                    before = sets.state(self.args.host, 5.0)
                    used = next((x["name"] for x in sets.listing(self.args.host) if x["id"] == before["set"]), None)
                    break
                except (fl.LoadError, *NET_ERRORS, ValueError) as e:
                    self.log.line(f"  the XIAO does not answer: {type(e).__name__}: {e}")
                    time.sleep(5.0)
            else:
                self.log.problem("set-up", "the XIAO does not answer: no soak")
                return 1
            if used == OPT_SET:
                self.log.line("  the settings are those of a soak that was cut off: at the end the plain input")
                before = PLAIN
            if self.data:
                (self.data.dir / "settings_before.json").write_text(json.dumps(before), "utf-8")
        self.xiao.start()
        s = first.sensors
        self.log.line(f"FPGA build {s.build}, up {s.uptime_s} s, {s.pll_losses} lock losses, "
                      f"input {first.input_sel}; {self.args.hours:g} h")
        loads: list[Load] = []
        ready, t_rep, t_up, t_keep = False, 0.0, 0.0, 0.0
        pause.__enter__()
        try:
            while (t := time.monotonic() - self.log.t0) < total:
                want = (int(t / 3600 / self.args.alternate) % 2 == 1 if self.args.alternate
                        else t > total / 2)
                if want != (self.load is not None):
                    self.report("load part done" if self.load else "steady part done")
                    if self.load:
                        self.load.on, self.load = False, None
                    else:
                        self.load = Load(self.xiao)
                        loads.append(self.load)
                if t - t_rep >= REPORT_S:
                    t_rep = t
                    self.report("load" if self.load else "steady")
                try:
                    if not ready:
                        if self.rec:                # not checked: don't pile it up
                            self.rec.drop(self.rec.frames())
                        if self.usb_down and not self.optical:
                            self.pump(1.0)
                            continue
                        ready = self.configure()
                        if ready:
                            self.log.line("running")
                        else:
                            self.pump(5.0)
                        continue
                    if self.load and not self.usb_down and not self.optical and t - t_up >= UPLOAD_S:
                        t_up = t
                        self.upload()
                    if t - t_keep >= KEEP_S and self.keep_alive():
                        t_keep = t
                    self.pump(0.2)
                    if self.reset_seen:
                        self.pump(0.5)
                        self.tail()
                    ready = not self.reset_seen and self.audio()
                except serial.SerialException as e:
                    self.usb_lost(e)
                except Exception as e:  # noqa: BLE001  (hours unattended: log it, set up again)
                    self.log.problem("soak error", f"{type(e).__name__}: {e}")
                    ready = False
                    self.pump(1.0)
        finally:
            self.expect_ok = False
            if self.load:
                self.load.on = False
            self.xiao.stop = True
            try:
                if self.rec:
                    self.rec.close()
                if self.src:
                    self.src.close()
                if self.optical:                # needs no USB
                    self.end_optical(before, first.mute)
                self.link.pump(0.5)
                if not self.optical:
                    stt.eq_reset(self.link, stt.EqBoard(self.link.status))
                self.link.send("I", first.input_sel)
                self.link.pump(0.1)
            except serial.SerialException as e:
                self.log.problem("usb", f"the end state is not set: {e}")
            finally:
                pause.__exit__(None, None, None)
                self.report("END")
                if self.optical:
                    self.log.line(f"  {time.monotonic() - self.log.t0 - self.n_blocks * BLOCK_S:.0f} s of the run without "
                                  "an audio check (set-up, breaks, the end)")
                if loads:
                    self.log.line(f"  load: {sum(x.bytes for x in loads) / 1e6:.0f} MB fetched, "
                                  f"{sum(x.errors for x in loads)} failed requests")
        return self.verdict()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=float, default=2.0)
    ap.add_argument("--host", default="eq.local", help="the XIAO")
    ap.add_argument("--wifi", action="store_true",
                    help="no USB: commands and status records through the XIAO, audio as always")
    ap.add_argument("--xiao-only", action="store_true",
                    help="watch the XIAO's status over Wi-Fi alone: no USB, no audio")
    ap.add_argument("--optical", action="store_true",
                    help="the test bed's VT1708S on input 1, through a FIR and an EQ that the XIAO keeps")
    ap.add_argument("--port", help="serial port (default: found by the board's FTDI serial)")
    ap.add_argument("--until", type=datetime.time.fromisoformat, metavar="HH:MM",
                    help="run until the next such time instead of --hours")
    ap.add_argument("--alternate", type=float, metavar="H",
                    help="steady and load in turn, H hours each, instead of half and half")
    ap.add_argument("--data", type=Path, metavar="DIR",
                    help="save every reading with its time, and the audio around problems, in "
                         "this new folder")
    args = ap.parse_args()
    if args.optical and (args.wifi or args.xiao_only):
        ap.error("--optical needs USB")
    if args.until:
        now = datetime.datetime.now()
        end = datetime.datetime.combine(now.date(), args.until)
        if end <= now:
            end += datetime.timedelta(days=1)
        args.hours = (end - now).total_seconds() / 3600
    if sys.platform == "win32":     # keep this PC awake while the soak runs
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    return Soak(args).run()


if __name__ == "__main__":
    sys.exit(main())
