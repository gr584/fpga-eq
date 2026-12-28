"""model/meas.py on synthetic recordings: a room, noise, distortion and a microphone's clock. The clock
is made with scipy's polyphase filter, not with the interpolator under test."""

import copy
import dataclasses

import numpy as np
import pytest
from scipy import fft, signal

from model import biquad as bq
from model import fdw
from model import meas as ms
from model import testgen_model as tm

FS = ms.FS
SHORT = ms.Sequence.make(seconds=3.0, gap=1.0, segments=(ms.A, ms.B, ms.A))
LEAD = 30011                            # samples before the generator starts
FAR = 37.3                              # B's sound arrives so many samples after A's


def room(seed: int, delay: float, n: int = 20000) -> np.ndarray:
    """A direct sound, a mode at 42 Hz and a tail that decays by 60 dB in 0.25 s, all `delay` late."""
    t = np.arange(n) / FS
    late = np.random.default_rng(seed).standard_normal(n) * 10 ** (-3 * t / 0.25) * 0.01
    late[:150] = 0
    late += 0.01 * np.sin(2 * np.pi * 42 * t) * np.exp(-t / 0.05)
    f = np.arange((1 << 16) + 1) * FS / (1 << 17)
    h = (0.5 + fft.rfft(late, 1 << 17)) / np.sqrt(1 + (f / 19000) ** 8)
    return fft.irfft(h * np.exp(-2j * np.pi * f / FS * delay), 1 << 17)[:n + 400]


def play(seq: ms.Sequence, irs, ppm: float = 0.0, noise_db: float | None = None, bend=None) -> np.ndarray:
    """What a microphone whose clock is `ppm` fast (a multiple of 50) records."""
    x = seq.signal() / 2.0 ** 23
    if bend:
        x = bend(x)
    y = sum(signal.oaconvolve(x[c], irs[c]) for c in (0, 1))
    y = np.concatenate([np.zeros(LEAD), y, np.zeros(9000)])
    if ppm:
        p, q = 20000 + round(ppm / 50), 20000
        p, q = p // np.gcd(p, q), q // np.gcd(p, q)
        y = signal.resample_poly(y, p, q, window=signal.firwin(2 * 80 * max(p, q) + 1, 1 / max(p, q),
                                                               window=("kaiser", 12.0)))
    if noise_db is not None:
        y = y + 10 ** (noise_db / 20) * np.random.default_rng(5).standard_normal(len(y))
    return y


def true_ir(m: ms.Measurement, ch: int, h: np.ndarray, ppm: float) -> np.ndarray:
    """h as the measurement should show it: within its band and from its time zero."""
    n = m.seq.n_fft
    f = np.arange(n // 2 + 1) * FS / n
    zero = m.start / (1 + ppm * 1e-6) - LEAD - m.seq.starts[0]
    return fft.irfft(fft.rfft(h, n) * m.seq.edge(f) * np.exp(2j * np.pi * f / FS * (zero - ms.PRE)),
                     n)[:m.seq.gap]


@pytest.fixture(scope="module")
def rooms():
    return room(1, 200.0), room(2, 200.0 + FAR)


# --- the stimulus ---

@pytest.mark.parametrize("kw", [
    dict(lo=50000, hi=50120, step=(1 << 24) - 1, gap_units=3),              # shorter than the fade-in
    dict(lo=42000, hi=50300, step=(1 << 24) - 1, gap_units=2, segments=(3, 1), atten=6),
    dict(lo=42000, hi=50191, step=(1 << 24) - 1, gap_units=2, segments=(2,), atten=0),  # g = 8191
    dict(lo=50000, hi=50001, step=(1 << 24) - 1, gap_units=1),              # one step
    dict(lo=tm.SW_HI_MAX - 40, hi=tm.SW_HI_MAX, step=(1 << 24) - 1, gap_units=1),
    dict(lo=41689, hi=63231, step=9000000, gap_units=7, segments=(1, 2)),
])
def test_the_stimulus_is_the_generators_own(kw):
    q = ms.Sequence(**kw)
    g = tm.TestGen(3)
    assert all(g.command(*c) for c in q.commands())
    got = np.array([g.frame()[:2] for _ in range(q.length - 1)]).T
    assert g.wave == tm.SEQUENCE
    assert np.array_equal(got, q.signal()[:, :-1]) and g.frame()[:2] == (0, 0) and g.wave == tm.SILENCE


def test_default_sequence():
    q = ms.Sequence()
    assert q == ms.Sequence.make()
    assert (q.sweep_len, q.gap, q.commands()[5][1]) == (384257, 96000, tm.PATTERN_DEFAULT)
    assert abs(q.length / FS - 42.0) < 0.05 and q.peak_dbfs == -20
    assert abs(q.f1 - 15) < 0.01 and abs(q.f2 - 22000) < 10 and q.band[0] < 20.001 and q.band[1] > 20400
    q.check()


@pytest.mark.parametrize("kw", [dict(gap=0.5), dict(seconds=1.0), dict(seconds=100.0), dict(f1=2000.0),
                                dict(f2=9000.0)])
def test_sequences_that_cannot_be_evaluated(kw):
    with pytest.raises(ms.MeasError):
        ms.Sequence.make(**kw).check()


# --- the whole way ---

@pytest.mark.parametrize("ppm, noise", [(50, -90), (100, None), (-100, None)])
def test_a_room_with_another_clock(rooms, ppm, noise):
    """The plan's limits: impulse responses to -60 dB, the clock to 0.1 ppm, the time between the
    channels to 1 us, group delay to 10 us."""
    m = ms.process(play(SHORT, rooms, ppm, noise), SHORT)
    assert abs(m.eps * 1e6 - ppm) < 0.001
    f = fdw.log_grid(100, 20000, 6)
    for ch, h in ((ms.A, rooms[0]), (ms.B, rooms[1])):
        want = true_ir(m, ch, h, ppm)
        err = np.sum((m.ir(ch) - want)[ms.PRE - 4800:] ** 2) / np.sum(want ** 2)
        assert 10 * np.log10(err) < (-60 if noise else -110)
        # the direct sound's: in the reverberation's deep notches a group delay means nothing
        a = ms.PRE + m.arrival(ch)
        got, true = (fdw.group_delay(x[int(a) - 100:int(a) + 100], f, 100) for x in (m.ir(ch), want))
        assert np.abs(got - true).max() < 10e-6
    assert abs(m.between()[0] - FAR) / FS < (1e-7 if noise else 1e-8)
    assert abs(m.arrival(ms.A)) <= 0.51


def test_the_default_sequence_with_noise(rooms):
    m = ms.process(play(ms.Sequence(), rooms, 50, -85), ms.Sequence())
    assert abs(m.eps * 1e6 - 50) < 0.001
    for ch, h in ((ms.A, rooms[0]), (ms.B, rooms[1]), (ms.BOTH, rooms[0] + rooms[1])):
        want = true_ir(m, ch, h, 50)
        assert np.sum((m.ir(ch) - want)[ms.PRE - 4800:ms.PRE + 24000] ** 2) < 1e-6 * np.sum(want ** 2)
    assert all(g.ok for g in m.gates() if g.name != "level"), m.gates()


def test_a_known_clock_needs_no_bookends(rooms):
    q = ms.Sequence.make(seconds=3.0, gap=1.0, segments=(ms.A, ms.B))
    y = play(q, rooms, 100)
    with pytest.raises(ms.MeasError, match="twice"):
        ms.process(y, q)
    m = ms.process(y, q, eps=1e-4)
    assert abs(m.between()[0] - FAR) < 0.01


# --- noise and distortion ---

def test_noise_is_measured(rooms):
    """20 dB more noise is 20 dB less signal to noise, and the figure is the true ratio. (Lower down
    the room's own decay counts as noise in these short gaps.)"""
    clean = play(SHORT, rooms)
    snr = []
    for db in (-90, -70):
        y = clean + 10 ** (db / 20) * np.random.default_rng(3).standard_normal(len(clean))
        m = ms.process(y, SHORT)
        f, s = m.snr(m.segs[1])
        snr.append(s)
        only = ms.process(y, SHORT).segs[1].ir - ms.process(clean, SHORT, eps=m.eps).segs[1].ir
        n = m.windowed(ms.Segment(ms.B, only, {}, only))
        p, df = m._power(m.windowed(m.segs[1]))
        q, _ = m._power(n)
        true = [10 * np.log10(ms._band_mean(p, df, c / 1.12, c * 1.12) / ms._band_mean(q, df, c / 1.12, c * 1.12))
                for c in f]
        assert np.abs(s - true)[f > 1500].max() < 3
    assert np.abs(snr[0] - snr[1] - 20)[f > 1500].max() < 1
    assert not [g for g in m.gates() if g.name == "clock" and not g.ok]


def test_distortion_is_measured():
    """A speaker with 2 % of harmonic 2 and 0.5 % of harmonic 3 at the sweep's level."""
    amp = 10 ** (SHORT.peak_dbfs / 20)
    c2, c3 = 0.02 * 2 / amp, 0.005 * 4 / amp ** 2       # of x^2 and x^3
    one = np.zeros(400)
    one[200] = 1.0
    m = ms.process(play(SHORT, (one, one), 50, -110, lambda x: x + c2 * x ** 2 - c3 * x ** 3), SHORT)
    for k, share in ((2, 0.02), (3, 0.005)):
        # Up to 1.3 kHz: here (not in a speaker) harmonics past 24 kHz fold back, and from 4 to
        # 9 kHz they lie where the noise is measured. The cube takes 1.5 % off the fundamental.
        f, d, floor = m.distortion(m.segs[0], k, 30, 1300)
        assert np.nanmax(np.abs(d * 0.985 / share - 1)) < 0.05 and np.nanmax(floor) < 0.1 * share
        assert np.isnan(m.distortion(m.segs[0], k)[1][-1])          # beyond the band
    bad = {g.text.split(":")[1].split(" at")[0] for g in m.gates() if not g.ok}
    assert bad == {" H2"}                               # over 1 %; H2 + H3 is within its 5 %


def test_noise_is_not_taken_for_distortion():
    one = np.zeros(400)
    one[200] = 0.01
    m = ms.process(play(SHORT, (one, one), 0, -75), SHORT)
    f, d, floor = m.distortion(m.segs[0], 2, 200, 8000)
    assert np.median(d) < np.median(floor)


# --- what goes wrong ---

def test_a_change_between_the_bookends_shows(rooms):
    y = play(SHORT, rooms)
    y[LEAD + SHORT.starts[2] - 100:] *= 1.05            # +0.42 dB
    assert [g.name for g in ms.process(y, SHORT).gates() if not g.ok and g.name != "level"] == ["repeat"]


def test_lost_samples_show(rooms):
    y = play(SHORT, rooms)
    i = LEAD + SHORT.starts[1] + 60000
    m = ms.process(np.concatenate([y[:i], y[i + 480:]]), SHORT)     # 10 ms, within B's sweep
    assert not next(g for g in m.gates() if g.name == "clock").ok


FOUR = ms.Sequence.make(seconds=3.0, gap=1.0)


@pytest.mark.parametrize("after", [0, 1, 2])
@pytest.mark.parametrize("n", [2, 48])
def test_a_millisecond_lost_shows(rooms, after, n):
    """WASAPI loses samples without a word. So few look like a clock error; but then A+B does not fit
    A and B."""
    y = 0.05 * play(FOUR, rooms, 0, -80)
    i = LEAD + FOUR.starts[after] + FOUR.sweep_len + 20000
    m = ms.process(np.concatenate([y[:i], y[i + n:]]), FOUR)
    assert abs(m.eps) * 1e6 < 100
    assert [g.name for g in m.gates() if not g.ok] == ["sum"], m.sum_error()


def test_the_sum_of_a_good_recording(rooms):
    assert ms.process(play(FOUR, rooms, 50, -80), FOUR).sum_error() < -40
    assert ms.process(play(SHORT, rooms), SHORT).sum_error() is None


def test_an_inverted_speaker(rooms):
    m = ms.process(play(SHORT, (rooms[0], -rooms[1]), 50, -80), SHORT)
    d, inverted = m.between()
    assert inverted and abs(d - FAR) < 0.01
    assert not ms.process(play(SHORT, rooms), SHORT).between()[1]


@pytest.mark.parametrize("corner", [60.0, 150.0])
@pytest.mark.parametrize("noise", [None, -80])
def test_a_subwoofer_does_not_spoil_the_other_channel(rooms, corner, noise):
    low = bq.low_pass(corner, 0.7)
    sub = signal.lfilter(low.b, low.a, signal.lfilter(low.b, low.a, rooms[1]))
    m = ms.process(play(SHORT, (rooms[0], sub), 0, noise), SHORT)
    assert m.start == LEAD + SHORT.starts[0] + 200
    if noise:                           # (without any, its faint rest above 1 kHz is found)
        with pytest.raises(ms.NoArrival):
            m.between()


def test_no_channel_has_a_direct_sound():
    low = bq.low_pass(60.0, 0.7)
    x = np.zeros(20000)
    x[200] = 1.0
    sub = signal.lfilter(low.b, low.a, signal.lfilter(low.b, low.a, x))
    with pytest.raises(ms.MeasError):
        ms.process(play(SHORT, (sub, sub), 0, -80), SHORT)


@pytest.mark.parametrize("cut", [0.1, 0.2, 0.4])
def test_a_recording_that_lacks_an_end(rooms, cut):
    y = play(SHORT, rooms, 0, -80)
    n = int(cut * FS)
    for part in (y[LEAD + SHORT.starts[0] + n:], y[:LEAD + SHORT.starts[-1] + SHORT.sweep_len - n]):
        with pytest.raises(ms.MeasError, match="whole sequence|bookends|no sweep|direct sound"):
            ms.process(part, SHORT)


def test_a_channel_of_digital_zeros():
    one = np.zeros(400)
    one[200] = 1.0
    y = np.rint(play(SHORT, (one, 0 * one)) * 2 ** 23) / 2 ** 23
    bad = [g for g in ms.process(y, SHORT).gates() if not g.ok]
    assert any(g.name == "noise" and g.text.startswith("B:") for g in bad)


# --- the checks' limits (fir-plan.md, section 6.4) ---

@pytest.fixture(scope="module")
def clean():
    one = np.zeros(400)
    one[200] = 0.3
    return ms.process(play(FOUR, (one, one)), FOUR)


def _failed(m: ms.Measurement) -> list[str]:
    return [g.name for g in m.gates() if not g.ok]


def test_limits_of_clock_and_level(clean):
    assert _failed(clean) == []
    db = lambda x: 10 ** (x / 20)                                               # noqa: E731
    for change, bad in ((dict(peak=db(-6.1)), []), (dict(peak=db(-5.9)), ["level"]), (dict(eps=199e-6), []),
                        (dict(eps=201e-6), ["clock"]), (dict(eps=-201e-6), ["clock"])):
        assert _failed(dataclasses.replace(clean, **change)) == bad


def _at(m, monkeypatch, name, value, base):
    """Measurement.<name> gives `base` everywhere but `value(k, f)` where that is not None."""
    def fake(self, s, *a):
        k = a[0] if name == "distortion" else None
        f = self._bands(*(a[1:] if name == "distortion" else a) or (25.0, 16000.0))
        v = [value(k, x) for x in f]
        out = np.array([base if x is None else x for x in v], dtype=float)
        return (f, out, 0 * out) if name == "distortion" else (f, out)
    monkeypatch.setattr(ms.Measurement, name, fake)
    return _failed(m)


@pytest.mark.parametrize("hz", [31.6, 1000, 10000])
def test_limit_of_the_noise(clean, monkeypatch, hz):
    for v, bad in ((35.1, 0), (34.9, 4)):
        got = _at(clean, monkeypatch, "snr", lambda _, f: v if abs(f / hz - 1) < 0.05 else None, 80)
        assert got == ["noise"] * bad


@pytest.mark.parametrize("hz, h2, h3, bad", [
    (31.6, 0.049, 0, False), (31.6, 0.051, 0, True), (100, 0.0, 0.051, True), (50, 0.04, 0.04, True),
    (50, 0.03, 0.03, False), (126, 0.0099, 0, False), (126, 0.0101, 0, True), (5000, 0.0101, 0, True),
    (7943, 0.0101, 0, True), (1000, 0, 0.04, False)])
def test_limits_of_the_distortion(clean, monkeypatch, hz, h2, h3, bad):
    got = _at(clean, monkeypatch, "distortion",
              lambda k, f: {2: h2, 3: h3}[k] if abs(f / hz - 1) < 0.05 else None, 0.0)
    assert got == ["distortion"] * (4 * bad)


def _bump(ir: np.ndarray, f: float, db: float) -> np.ndarray:
    b = bq.peak(f, 1.0, db)
    return signal.lfilter(b.b, b.a, ir)


@pytest.mark.parametrize("hz, db, bad", [(125, 0.18, False), (125, 0.23, True), (4200, 0.18, False),
                                         (4200, 0.23, True), (20, 1.0, False), (18000, 1.0, False)])
def test_limit_of_the_repeat(clean, hz, db, bad):
    m = copy.deepcopy(clean)
    m.segs[3].ir = _bump(m.segs[3].ir, hz, db)
    assert _failed(m) == ["repeat"] * bad


def test_limit_of_the_comparison(clean):
    for db, bad in ((0.28, False), (0.33, True)):
        m = copy.deepcopy(clean)
        for s in m.segs:
            s.ir = _bump(s.ir, 1000, db)
        assert [g.ok for g in m.compare(clean)] == [not bad] * 3


def test_nothing_to_compare(rooms, clean):
    m = copy.deepcopy(clean)
    m.seq = ms.Sequence.make(segments=(ms.A, ms.A))
    n = copy.deepcopy(clean)
    n.seq = ms.Sequence.make(segments=(ms.B, ms.B))
    assert [g.ok for g in m.compare(n)] == [False]


def test_a_narrow_sweep_does_not_pass():
    one = np.zeros(400)
    one[200] = 0.3
    for kw in (dict(f1=40.0), dict(f2=11800.0)):
        q = ms.Sequence.make(seconds=4.0, gap=1.0, **kw)
        assert _failed(ms.process(play(q, (one, one)), q)) == ["range"]


def test_recordings_without_the_sequence(rooms):
    y = play(SHORT, rooms)
    noise = 0.01 * np.random.default_rng(1).standard_normal(len(y))
    for bad in (noise, 0 * y, y[:len(y) // 2], np.stack([y, y]), y * np.nan):
        with pytest.raises(ms.MeasError):
            ms.process(bad, SHORT)


def test_one_silent_channel_is_a_failed_check_not_a_crash(rooms):
    """B's speaker is off: its sweep is not found in the noise, the others still give the start."""
    m = ms.process(play(SHORT, (rooms[0], 0 * rooms[1]), 0, -80), SHORT)
    assert abs(m.start - LEAD - SHORT.starts[0] - 200) < 2
    assert [g.text[:2] for g in m.gates() if g.name == "noise" and not g.ok] == ["B:"]


def test_a_reflection_louder_than_the_direct_sound():
    h = np.zeros(2000)
    h[300], h[420] = 0.7, 1.0
    assert abs(ms.arrival(h) - 300) < 0.05


# --- calibration, files ---

CAL = "\n".join(['"Sens Factor =-1.234dB, SERNO: 7001234"', "10.0\t-3.0", "20\t-1.5", "1000.0\t0.0",
                 "10000\t1.0", "20000\t4.0"]) + "\n"


def test_the_microphones_response_is_taken_out(tmp_path, rooms):
    p = tmp_path / "7001234_90deg.txt"
    p.write_text(CAL)
    cal = ms.MicCal.read(p)
    assert (cal.serial, cal.sens_db, len(cal.f)) == ("7001234", -1.234, 5)
    n = 1 << 15
    mic = fft.irfft(cal.spectrum(n), n)[:4000]          # minimum phase: it begins at once
    y = play(SHORT, [signal.oaconvolve(h, mic) for h in rooms])
    m, raw = ms.process(y, SHORT, cal), ms.process(y, SHORT)
    f = fdw.log_grid(30, 19000, 6)
    want = 20 * np.log10(np.abs(fdw.response(rooms[0], f)))
    db = lambda x: 20 * np.log10(np.abs(fdw.response(x.ir(ms.A), f)))       # noqa: E731
    assert np.abs(db(m) - want).max() < 0.02
    assert np.abs(db(raw) - want - 20 * np.log10(cal.magnitude(f))).max() < 0.02
    assert abs(m.between()[0] - FAR) < 0.001


@pytest.mark.parametrize("text", ["", "no numbers\n", "100 1\n", "100 1\n50 2\n", "20 1\n30 x\n", "20 1\n30 99\n",
                                  "20 1\n30 nan\n"])
def test_bad_calibration_files(tmp_path, text):
    p = tmp_path / "x.txt"
    p.write_text(text)
    with pytest.raises(ms.MeasError):
        ms.MicCal.read(p)


@pytest.mark.parametrize("text", ["20 -1\n100 0\n", " 20,  -1.0, 0\n100, 0, 0\n", "* note\n20;-1\n100;0\n"])
def test_calibration_formats(text):
    c = ms.MicCal.parse(text, "x")
    assert c.f.tolist() == [20, 100] and c.db.tolist() == [-1, 0] and c.sens_db is None


def test_archive(tmp_path, rooms):
    y = play(SHORT, rooms, 50)
    x = np.stack([np.rint(y * 2.0 ** 27), np.full(len(y), 12345.0)], axis=1).astype(np.int32)
    cal = ms.MicCal.parse(CAL, "mic.txt")
    js = ms.save(tmp_path / "a" / "main_1", x, SHORT, [16.0, 0.0], cal, {"name": "main"})
    m = ms.load(js)
    ms.add_result(js, m)
    again = ms.load(js.with_suffix(".wav"))
    assert m.seq == SHORT and m.cal.serial == "7001234" and m.meta["name"] == "main"
    assert again.meta["result"]["eps_ppm"] == m.eps * 1e6 and np.array_equal(again.ir(ms.B), m.ir(ms.B))
    assert np.abs(m.ir(ms.A) - ms.process(y, SHORT, cal).ir(ms.A)).max() < 1e-6
    with pytest.raises(FileExistsError):
        ms.save(tmp_path / "a" / "main_1", x, SHORT, [1.0, 0.0], None, {})
    x[5000, 0] += 1
    js.with_suffix(".wav").write_bytes(b"")
    with pytest.raises(ms.MeasError, match="is not the recording"):
        ms.load(js)


def test_compare(rooms):
    a = ms.process(play(SHORT, rooms), SHORT)
    b = ms.process(1.05 * play(SHORT, rooms), SHORT)
    assert all(g.ok for g in a.compare(a)) and len(a.compare(a)) == 2
    assert not any(g.ok for g in b.compare(a))
