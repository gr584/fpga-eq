"""VUnit configuration for tb_selftest (the board core rtl/system/eq_board_core.vhd:
input selector, test generator, receiver + ASRC + EQ, both UART command ports, status
records).

The parts it depends on (common, spdif, asrc, track, eq, system, testgen) are added
here when EQ_PARTS left them out. The post_check decodes uart.txt with the host's own
parser (host/selftest_proto.py) and reads audio.txt (the core's 48 kHz output, one line
per output sample, written by the testbench from inside the core), and checks:

  * every byte belongs to a status record with a good CRC (the stream starts at reset),
    consecutive sequence numbers, at least two records, format version 10, the FIR's size and
    the chain's latency, no late sample, nothing saturated, and the board
    sensor bytes of every record = the core's `sens` port (the testbench's pattern, and
    the count of `snap` strobes, one per record);
  * final status: receiver and tracker locked, unmuted, rx rate = source rate,
    received channel-status fs code = the source's, no parity/coding errors, tracker
    period within 100 ppm of the NCO's exact period, command and per-port frame
    counters, selected input;
  * audio: the longest unmuted stereo run is the source sine: frequency = 48000 * k *
    ui_inc / 2^40 (+/-50 ppm), level within 0.2 dB, sine-fit residual below -80 dBFS;
  * `inputs`: status records per input window, activity bits, unlocks, each input's tone;
  * `generator`: commanded sine (frequency, level), routing, silence, sweep-start flags
    and the sweep counter, white noise level, final generator settings;
  * `optical`: with auto idle alone the optical output goes off after the set time without lock, not after a shorter
    outage, and comes back with the lock; its record bit; the coax output runs all the time;
  * `records`: two 'T's that arrive while a periodic record is being sent are answered by
    one flagged record right after it, taken after both; a 'T' on an idle line at once;
  * `bypass`: 'I' 16#13#: white noise past the resampler, dry and through the EQ, equal to
    the models bit for bit; then the resampler again;
  * `mute`: 'M' fades the output to exact zeros and back in 2^code samples each, along a
    straight line (model.analysis.fade_check), with the status bits `mute` and `mute_fade`,
    while the receiver and the tracker stay locked and the automatic mute stays off;
  * `ports`: commands from both ports (simultaneous, interleaved, a bad checksum on
    port 2) all applied, counters per port, the records sent for 'T' (flagged, soon
    after the command, and no other record flagged).
  * `eq` (the EQ here with 8 biquads per channel, so the upload is 256 words, committed
    with clear and a 256-sample crossfade): the bypass can't be switched off before the first
    commit; an EQ upload over the UART (a peak on tone A, a shelf and a peak on B, output
    gains) goes live: the EQ fields of the record answering 'T' (the upload's CRC, one
    commit, still bank 0 with the change running), then bank 1; the incomplete upload after
    it rejected (already its start, as the change still runs); the EQ kind (1) and size in
    every record; with the bypass off each tone's level = the quantized EQ's response at its
    frequency times the gain word, then with bypass on the dry gain word alone;
  * `fir`: a FIR and an EQ behind it uploaded over the UART; white noise past the resampler
    through both equals the models bit for bit, also while a long press of the button fades to
    the dry tap (another delay on each channel) during an upload into the other FIR bank, which
    must come out valid. Two configurations: the press comes during a fade to the FIR alone and
    waits for its end, or it becomes due while an upload word is in work. It counts as no
    command and leaves the input alone; the path and FIR fields of the last record, the peaks
    at the EQ's input and output;
  * `measure`: 'I' 16#13# silences the generator; a measurement sequence and impulses equal the
    model bit for bit; what is refused during a sequence, its fields in the records, an 'I'
    that ends one;
  * `saturate`: an EQ whose output saturates and one with a saturated node: both counters equal
    the model's; a late sample (forced) sets its flag; 'C' clears all three.

All configurations run the board core with the EQ in the path (on its dry tap except in `eq`,
`bypass` and `fir`), 2^G_EQ_STAGE_LOG2 biquads per channel (the testbench's default 5, as
built) behind a FIR of 2 x 32 taps, D = 16; `default` at clock plan D has the board's own
8 x 1,024 taps, D = 0. An output belongs to the input D outputs before (Out).
"""

import copy
import sys
from pathlib import Path

import numpy as np

from model import analysis as an
from model import eq_iir
from model import fir_coef as fc
from model.eq_fir import CHAIN, DRY, F0, FIR_ONLY, Chain

FS_OUT = 48000.0
CLK_HZ = 98_304_000
SETTLE = 32            # outputs skipped at the start of a run
RESID_MAX = 2.0 ** 23 * 10 ** (-80 / 20)
STATUS_OUTS = 2 ** 7  # outputs per periodic status record (tb_selftest's G_STATUS_LOG2)
DELAY_US = 2500       # 'generator': window start after a command
WHITE_DBFS = -10.79   # white noise RMS at 0 dB attenuation
D_SMALL = 16          # tb_selftest's G_FIR_D, its other FIR generics below
SMALL_FIR = dict(G_FIR_SEG_LOG2=5, G_FIR_SEGS=2, G_FIR_D=D_SMALL)
FULL_FIR = dict(G_FIR_SEG_LOG2=10, G_FIR_SEGS=8, G_FIR_D=0)
RATE_FS = {1: 32000, 2: 44100, 3: 48000, 4: 88200, 5: 96000}


def _proto(root: Path):
    host = str(root / "host")
    if host not in sys.path:
        sys.path.insert(0, host)
    import selftest_proto  # noqa: PLC0415
    return selftest_proto


def _nco_inc(fs: int, ppm: int) -> int:
    """selftest_pkg.nco_inc(128 * fs, ppm, CLK_HZ): floor(128 fs (1 + ppm 1e-6) / clk * 2^32)."""
    return ((128 * fs * (1_000_000 + ppm)) << 32) // (CLK_HZ * 1_000_000)


class Out:
    """The core's output samples from audio.txt: "A B flags" per output (output n since
    reset = line n); flags b0 muted, b1 rx locked, b2 tracker locked, b3 source on, b4
    sweep started since the previous output, b6..5 selected input. Index n here is an input's:
    a[n], b[n] is the output `delay` lines later, the flags those of line n."""

    def __init__(self, path: Path, delay: int):
        d = np.loadtxt(path, dtype=np.int64, ndmin=2) if path.stat().st_size else \
            np.zeros((0, 3), dtype=np.int64)
        self.a, self.b, fl = d[delay:, 0], d[delay:, 1], d[:max(len(d) - delay, 0), 2]
        self.muted = (fl & 1) != 0
        self.locked = ((fl & 2) != 0) & ((fl & 4) != 0)
        self.sweep = (fl & 16) != 0
        self.sel = (fl >> 5) & 3
        self.good = ~self.muted & self.locked        # unmuted and both locked

    def runs(self, sel: int | None = None) -> list[tuple[int, int]]:
        """(start, end) of the runs of good outputs (with input `sel`, if given)."""
        m = self.good if sel is None else self.good & (self.sel == sel)
        e = np.diff(np.concatenate([[0], m.astype(np.int8), [0]]))
        return list(zip(np.nonzero(e == 1)[0], np.nonzero(e == -1)[0]))

    def longest(self, sel: int | None = None) -> tuple[np.ndarray, np.ndarray]:
        r = self.runs(sel)
        if not r:
            return np.zeros(0), np.zeros(0)
        i0, i1 = max(r, key=lambda x: x[1] - x[0])
        return self.a[i0:i1], self.b[i0:i1]

    def summary(self) -> str:
        r = [(int(self.sel[i0]), int(i1 - i0)) for i0, i1 in self.runs()]
        return (f"audio: {len(self.a)} outputs, {int(np.count_nonzero(~self.good))} muted or "
                f"unlocked, good runs (input, length) {r}")


def _load(root: Path, output_path: str, clk_hz: int = CLK_HZ, fir: dict = SMALL_FIR,
          paths: tuple = (), clean: bool = True, seq: bool = False, unmute: bool = True):
    """paths: delays (D_A, D_B) that the records may show besides the reset's; clean: no record
    may show a late sample or saturation; seq: the generator's 'P', 'O' and sequence may differ
    from their defaults; unmute: the run began with 'M' 0, which is checked here and left out of
    the records' counts of commands and frames."""
    pr = _proto(root)
    data = bytes(int(t) for t in (Path(output_path) / "uart.txt").read_text().split())
    p = pr.Parser()
    st = p.feed(data)
    print(f"{len(data)} bytes, {len(st)} status records, crc errors {p.crc_errors}, "
          f"bytes skipped {p.skipped}, left over {len(p.buf)}")
    ok = (p.crc_errors == 0 and p.skipped == 0 and len(p.buf) < pr.LEN_STATUS + 7 and len(st) >= 2
          and p.wrong_format == 0 and all(s.clk_hz == clk_hz for s in st)
          and [s.seq for s in st] == [i % 256 for i in range(len(st))])
    # tb_selftest's sens port: SENS_TB, bytes 6 and 7 = the snap strobes before this record
    pat = [(37 * i + 139) % 256 for i in range(pr.LEN_STATUS - 138)]
    want = [pr.Status.parse(0, bytes([pr.ST_VERSION]) + bytes(137) + bytes(pat[:6])
                            + n.to_bytes(2, "little") + bytes(pat[8:])).sensors
            for n in range(len(st))]
    if None in want or [s.sensors for s in st] != want:
        print("  FAILED: the records' sensor bytes are not the sens port's")
        ok = False
    if unmute:
        ok &= _report({"unmuted by the first command": all(
            s.cmd_ok >= 1 and s.frames_p1 >= 1 and not s.mute_reset for s in st)})
        for s in st:
            s.cmd_ok -= 1
            s.frames_p1 -= 1
    for s in st:
        print("  " + s.line())
    size = (fir["G_FIR_SEGS"] << fir["G_FIR_SEG_LOG2"], fir["G_FIR_D"])
    ok &= _report({"every record: the FIR's size, D, latency; no late sample, nothing saturated, "
                   "no measurement sequence": all(
        s.fir_taps == size[0] and (s.d_a, s.d_b) in ((size[1],) * 2, *paths)
        and s.latency == (2 if size[0] > 64 else 1)
        and (not clean or not s.late and s.out_sat == s.node_sat == 0)
        and (seq or (s.gen_gap, s.seq_seg, s.seq_run, s.seq_loud, s.seq_count, s.seq_pattern)
             == (1500, 0, False, False, 0, 0x79))
        for s in st)})
    out = Out(Path(output_path) / "audio.txt", fir["G_FIR_D"])
    print(out.summary())
    # a record is due every STATUS_OUTS outputs, and at most one record in progress delays
    # it; checked for those that had time to arrive before the run ended
    rec_outs = int((pr.LEN_STATUS + 7) * 10e-6 * FS_OUT) + 3
    due = range(STATUS_OUTS, len(out.a) - 2 * rec_outs, STATUS_OUTS)
    late = [n for n in due if not any(n <= s.out_count <= n + rec_outs for s in st)]
    if late or not due:
        print(f"  FAILED: no status record for the ones due at outputs {late}")
        ok = False
    return pr, st, out, ok


def _tone_ok(pr, x: np.ndarray, cyc: float, ch: str, gain_db: float = 0.0,
             settle: int = SETTLE, min_n: int = 120) -> bool:
    """x is a sine of `cyc` cycles per output sample at gain_db re -1 dBFS."""
    x = x[settle:].astype(float)
    if len(x) < min_n:
        print(f"  {ch}: only {len(x)} samples")
        return False
    f_exp = FS_OUT * cyc
    f, amp, _, dc, res = an.sine_fit(x, FS_OUT, f0=f_exp)
    ppm = (f / f_exp - 1) * 1e6
    gain = 20 * np.log10(amp / pr.SINE_AMP)
    resid = float(np.max(np.abs(res)))
    ok = abs(ppm) <= 50 and abs(gain - gain_db) <= 0.2 and resid <= RESID_MAX
    print(f"  {'ok' if ok else 'FAILED'}: {ch}: {len(x)} samples, {f:.4f} Hz (expected "
          f"{f_exp:.4f}, {ppm:+.1f} ppm), level {gain:+.4f} dB re -1 dBFS (expected "
          f"{gain_db:+.2f}), dc {dc:.1f}, max residual {resid:.0f} LSB")
    return ok


def _report(checks: dict) -> bool:
    ok = True
    for name, c in checks.items():
        print(f"  {'ok' if c else 'FAILED'}: {name}")
        ok &= bool(c)
    return ok


def _check(root: Path, code: int, n_cmd_ok: int, n_cmd_bad: int, n_frames: int,
           clk_hz: int = CLK_HZ, fir: dict = SMALL_FIR, w0_us: int = 0):
    """'default' and 'commands': the final status and the dual sine. w0_us: 'W' 0 came so late;
    before it 'I' 3 had silenced the generator."""
    def post(output_path: str) -> bool:
        from model import testgen_tables as tt  # noqa: PLC0415
        pr, st, out, ok = _load(root, output_path, clk_hz, fir)
        s = st[-1]
        exp_per = s.expected_period()
        per_ppm = (s.period / 65536.0 / exp_per - 1) * 1e6
        fs = pr.RATE_HZ[code]
        d = tt.defaults(code)
        ok &= _report({
            "rx locked": s.rx_locked, "tracker locked": s.track_locked, "unmuted": not s.muted,
            "source rate": s.src_rate == code, "rx rate": s.rx_rate == code,
            "cs fs code": s.cs_fs_code == pr.CS_FS[fs],
            "no parity/coding errors": s.parity_err == 0 and s.frame_err == 0,
            "period within 100 ppm": abs(per_ppm) <= 100,
            f"commands {n_cmd_ok} ok / {n_cmd_bad} bad": s.cmd_ok == n_cmd_ok and s.cmd_bad == n_cmd_bad,
            f"frames {n_frames} on port 1, 0 on port 2": s.frames_p1 == n_frames and s.frames_p2 == 0,
            "no record flagged as requested": not any(x.requested for x in st),
            "input 3, no activity on inputs 1/2": s.input_sel == 3 and not s.act1 and not s.act2,
            "generator: dual sine, 0 dB, both channels": s.wave == 0 and s.atten == 0
            and s.route_a and s.route_b,
            "generator k_a/k_b = the rate's": s.k_a == d["k_a"] and s.k_b == d["k_b"],
            "path: dry, delayed input, bank 0, nothing uploaded": s.tap == pr.TAP_DRY
            and s.src == pr.SRC_DLY and s.eq_bank == 0 and s.fir_valid == (False, False)
            and s.fir_crc == (0, 0) and s.fir_seals == s.eq_commits == 0 and not s.eq_change
            and not s.eq_open and not s.fir_open,
            f"peaks: the tones' amplitude within 0.1 dB, in and out {s.in_peak} {s.out_peak}": all(
                abs(20 * np.log10(max(p, 1) / pr.SINE_AMP)) <= 0.1 for p in (*s.in_peak, *s.out_peak)),
        })
        print(f"  period {s.period / 65536:.4f} clocks, NCO {exp_per:.4f} ({per_ppm:+.1f} ppm)")
        a, b = out.longest()
        if w0_us:
            i0, i1 = _idx(200), _idx(w0_us)
            ok &= _report({"silence from 'I' 3 to 'W' 0": not out.a[:i1].any() and not out.b[:i1].any()
                           and any(i0 < x.out_count < i1 for x in st)
                           and all(x.wave == (pr.WAVE_SILENCE if x.out_count < i1 else pr.WAVE_DUAL)
                                   for x in st if x.out_count > i0),
                           "locked and unmuted then": out.good[i1]})
            a, b = (x[_idx(w0_us + DELAY_US):] for x in (out.a, out.b))
        ok &= _tone_ok(pr, a, s.tone_cycles_per_output(s.k_a), "stereo A")
        ok &= _tone_ok(pr, b, s.tone_cycles_per_output(s.k_b), "stereo B")
        return bool(ok)
    return post


def _check_robust(root: Path):
    """'robust': glitches concealed (coding errors, no unlock, no muted output);
    non-audio channel status mutes (rx and tracker stay locked), PCM again unmutes."""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path)
        ok &= len(st) >= 4
        # outputs in order: unmuted (glitches included), then one muted stretch
        # (non-audio), then unmuted again
        g = out.good
        first_u = int(np.argmax(g)) if g.any() else -1
        runs = []
        for c in g[first_u:] if first_u >= 0 else []:
            c = "u" if c else "m"
            if not runs or runs[-1][0] != c:
                runs.append([c, 0])
            runs[-1][1] += 1
        print(f"outputs after the first unmuted one: {[(c, n) for c, n in runs]}")
        ok &= first_u >= 0 and [c for c, _ in runs] == ["u", "m", "u"]
        na = [s for s in st if s.muted and (s.cs >> 1) & 1]
        print(f"status records muted with CS bit 1 set: {len(na)}, of them with rx and "
              f"tracker locked: {sum(s.rx_locked and s.track_locked for s in na)}")
        ok &= len(na) >= 1 and all(s.rx_locked and s.track_locked for s in na)
        s = st[-1]
        ok &= _report({
            "final: locked, unmuted, CS bit 1 clear": s.rx_locked and s.track_locked
            and not s.muted and not (s.cs >> 1) & 1,
            "3 glitches -> 3..9 coding errors": 3 <= s.frame_err <= 9,
            "no unlocks": s.rx_unlocks == 0 and s.track_unlocks == 0,
            "commands 7 ok / 0 bad": s.cmd_ok == 7 and s.cmd_bad == 0,
        })
        return bool(ok)
    return post


def _check_inputs(root: Path, g: dict):
    """'inputs': input 1 (optical) from reset, 'I' 2, 'I' 3, button back to input 1."""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path)
        ms = lambda s: s.out_count / FS_OUT * 1e3   # noqa: E731  (time since reset, ms)
        t2, t3, tb = g["G_SW2_US"] / 1e3, g["G_SW3_US"] / 1e3, g["G_BTN_US"] / 1e3

        def win(lo, hi, sel, code):
            return any(lo <= ms(s) < hi and s.input_sel == sel and s.rx_locked
                       and s.track_locked and not s.muted and s.rx_rate == code
                       and s.cs_fs_code == pr.CS_FS[RATE_FS[code]] for s in st)

        s = st[-1]
        ok &= _report({
            f"record before {t2} ms: input 1, locked at code {g['G_IN1_CODE']}":
                win(0, t2, 1, g["G_IN1_CODE"]),
            f"record {t2}..{t3} ms: input 2, locked at code {g['G_IN2_CODE']}":
                win(t2, t3, 2, g["G_IN2_CODE"]),
            f"record {t3}..{tb} ms: input 3, locked at code {g['G_FS_CODE']}":
                win(t3, tb, 3, g["G_FS_CODE"]),
            "last record: input 1 (button)": s.input_sel == 1,
            "selecting input 2 leaves the generator's waveform alone": all(
                x.wave == pr.WAVE_DUAL for x in st if ms(x) < t3),
            "activity on inputs 1 and 2": s.act1 and s.act2,
            "rx unlocks >= 2": s.rx_unlocks >= 2,
            "commands 3 ok / 0 bad": s.cmd_ok == 3 and s.cmd_bad == 0,
            "no parity errors": s.parity_err == 0,
        })
        gen = [x for x in st if x.input_sel == 3 and x.rx_locked][-1:]
        for n, cyc_a, cyc_b in (
                (1, *[g["G_IN1_K"] * _nco_inc(RATE_FS[g["G_IN1_CODE"]], g["G_IN1_PPM"]) / 2 ** 40] * 2),
                (2, *[g["G_IN2_K"] * _nco_inc(RATE_FS[g["G_IN2_CODE"]], g["G_IN2_PPM"]) / 2 ** 40] * 2),
                (3, gen[0].tone_cycles_per_output(gen[0].k_a) if gen else 0.0,
                 gen[0].tone_cycles_per_output(gen[0].k_b) if gen else 0.0)):
            a, b = out.longest(sel=n)
            ok &= _tone_ok(pr, a, cyc_a, f"input {n} A")
            ok &= _tone_ok(pr, b, cyc_b, f"input {n} B")
        return bool(ok)
    return post


def _idx(us: float) -> int:
    """Output sample index at `us` microseconds after reset."""
    return int(us * 1e-6 * FS_OUT)


def _window(t_cmd: float, t_next: float) -> slice:
    return slice(_idx(t_cmd + DELAY_US), _idx(t_next))


def _check_generator(root: Path, g: dict):
    """'generator': windows of the output (sample n = output n since reset), each starting
    2.5 ms after its command and ending at the next command. (Measured in this test: a
    command shows at the output after about 0.4 ms and the ASRC's transient, its FIR
    length, lasts until about 1.9 ms after the command at 44.1 kHz.)"""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path)
        a_all, b_all = out.a.astype(float), out.b.astype(float)
        mut = ~out.good
        s = st[-1]
        cyc = s.inc_cycles_per_output(g["G_F_INC"])
        att = -6.0      # 'L' 6: -6 dB re SINE_AMP = -7 dBFS (white noise: -10.8 - 6 dBFS)
        w_sine = _window(g["G_T_SINE_US"], g["G_T_SIL_US"])       # A: sine until K 3 / W 5
        w_sine_b = _window(g["G_T_SINE_US"], g["G_T_K1_US"])      # B: until K 1
        w_k1 = _window(g["G_T_K1_US"], g["G_T_SIL_US"])
        w_sil = _window(g["G_T_SIL_US"], g["G_T_SWP_US"])
        w_wht = _window(g["G_T_WHT_US"], g["G_RUN_US"] - 300)
        print(f"windows (outputs): sine A {w_sine}, sine B {w_sine_b}, K 1 {w_k1}, "
              f"silence {w_sil}, white {w_wht}")
        ok &= not mut[w_sine].any() and not mut[w_sil].any() and not mut[w_wht].any()
        ok &= _tone_ok(pr, a_all[w_sine], cyc, "sine A", att, settle=0, min_n=60)
        ok &= _tone_ok(pr, b_all[w_sine_b], cyc, "sine B", att, settle=0, min_n=40)
        same = np.array_equal(a_all[w_sine_b], b_all[w_sine_b])
        # sweep: flags between the sweep command and the white-noise command
        i0, i1 = _idx(g["G_T_SWP_US"]), _idx(g["G_T_WHT_US"])
        starts = [int(i) for i in np.nonzero(out.sweep[i0:i1])[0] + i0]
        n_frames = -(-((g["G_SW_HI"] - g["G_SW_LO"]) << 24) // (2 ** 24 - 1))
        spacing = n_frames * 2.0 ** 28 / s.ui_inc
        dist = list(np.diff(starts))
        before = [x for x in st if x.out_count <= i0]
        n0 = before[-1].sw_count if before else 0
        n_all = int(np.count_nonzero(out.sweep))
        ok &= _report({
            "sine: B = A exactly while both on": same,
            "K 1: every B sample 0": len(b_all[w_k1]) > 20 and not np.any(b_all[w_k1]),
            "K 1: A still the sine": _tone_ok(pr, a_all[w_k1], cyc, "K 1: A", att, settle=0, min_n=20),
            "silence: every A and B sample 0, not muted": len(a_all[w_sil]) > 20
            and not np.any(a_all[w_sil]) and not np.any(b_all[w_sil]),
            f"sweep: >= 2 starts, spacing {spacing:.1f} +- 16 outputs (got {dist})":
                len(starts) >= 2 and all(abs(x - spacing) <= 16 for x in dist),
            f"sweep counter advanced {s.sw_count - n0} = sweep-start flags {n_all} (+-1)":
                len(starts) >= 2 and abs((s.sw_count - n0) - n_all) <= 1,
            "final generator settings as sent": s.wave == 3 and s.route_a and s.route_b
            and s.atten == 6 and s.f_inc == g["G_F_INC"] and s.sw_step == 2 ** 24 - 1
            and s.sw_lo == g["G_SW_LO"] and s.sw_hi == g["G_SW_HI"],
            "commands 12 ok / 0 bad": s.cmd_ok == 12 and s.cmd_bad == 0,
            "final: locked, unmuted, input 3": s.rx_locked and s.track_locked and not s.muted
            and s.input_sel == 3,
        })
        for ch, x in (("A", a_all[w_wht]), ("B", b_all[w_wht])):
            rms = 20 * np.log10(np.sqrt(np.mean(x ** 2)) / 2 ** 23) if len(x) else -999
            c = len(x) >= 40 and abs(rms - (WHITE_DBFS + att)) <= 1.5
            print(f"  {'ok' if c else 'FAILED'}: white {ch}: RMS {rms:.2f} dBFS over {len(x)} "
                  f"samples (expected {WHITE_DBFS + att:.1f} +- 1.5 with 'L' 6)")
            ok &= c
        return bool(ok)
    return post


def _check_records(root: Path, g: dict):
    """'records': 'T' during a record and on an idle line."""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path)
        ms = lambda x: x.out_count / FS_OUT * 1e3   # noqa: E731
        req = [x for x in st if x.requested]
        s = st[-1]
        t1, t2 = g["G_RQ_T1_US"] / 1e3, g["G_RQ_T2_US"] / 1e3
        # the periodic record in progress at t1: taken at 128 outputs (2.667 ms), then
        # LEN_STATUS + 7 bytes of 10 bits at 1 Mbaud
        t_end = 128 / FS_OUT * 1e3 + (pr.LEN_STATUS + 7) * 0.01
        print("requested records at " + ", ".join(f"{ms(x):.3f} ms" for x in req)
              + f"; the first record ends at about {t_end:.3f} ms")
        ok &= _report({
            "'T's sent during the first record": t1 + 0.14 < t_end,
            "two records flagged as requested": len(req) == 2,
            "the first: right after the record in progress, after both 'T's": len(req) == 2
            and t_end - 0.05 <= ms(req[0]) <= t_end + 0.05 and req[0].cmd_ok == 4
            and st.index(req[0]) == 1,
            "the second: within 0.03 ms of its 'T'": len(req) == 2
            and t2 + 0.04 <= ms(req[1]) <= t2 + 0.10 and req[1].cmd_ok == 5,
            "commands 5 ok / 0 bad": s.cmd_ok == 5 and s.cmd_bad == 0,
        })
        return bool(ok)
    return post


def _check_optical(root: Path, g: dict, clk_hz: int):
    """'optical': the records show the optical output off in the long outage only
    (both outputs themselves: p_opt in tb_selftest.vhd)."""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path, clk_hz)
        ms = lambda s: s.out_count / FS_OUT * 1e3   # noqa: E731
        off = [ms(s) for s in st if s.opt_off]
        t2, t3, t4 = (g[f"G_OP_T{i}_US"] / 1e3 for i in (2, 3, 4))
        # the end: 'R' 2 takes 0.07 ms, then the receiver locks
        ok &= _report({
            f"records with the optical output off ({len(off)}): only from {t2} + "
            f"{g['G_OPT_OFF_MS']} ms on": bool(off) and min(off) >= t2 + g["G_OPT_OFF_MS"],
            "auto idle: off after the reset, on from 'i' 1": not st[0].auto_idle and all(
                s.auto_idle == (ms(s) > 6.3) for s in st if ms(s) < t4 and not 6 < ms(s) < 6.3),
            "off only with auto idle": all(s.auto_idle for s in st if s.opt_off),
            "'i' 2 was the only command rejected": st[-1].cmd_bad == 1,
            "only while the receiver is unlocked": all(not s.rx_locked for s in st if s.opt_off),
            "every unlocked record well after the limit says off": all(
                s.opt_off for s in st if t2 + g["G_OPT_OFF_MS"] + 0.3 < ms(s) < t3),
            "last record: on, locked, auto idle on": not st[-1].opt_off and st[-1].rx_locked and st[-1].auto_idle,
        })
        return bool(ok)
    return post


def _check_mute(root: Path, g: dict):
    """'mute': silent after the reset until 'M' 0, then 'M' on and off, each with a fade."""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path, unmute=False)
        s = st[-1]
        n = 2 ** g["G_MT_CODE"]
        req = [x for x in st if x.requested]
        # an 'M' (0.07 ms) works from the next output on
        # (it acts on the output, D_SMALL after the input that `out` counts)
        i1, i2 = (_idx(g[k] + 70) - D_SMALL for k in ("G_MT_T1_US", "G_MT_T2_US"))
        i0 = _idx(g["G_MT_T0_US"] + 70) - D_SMALL
        locked = max(i for i, _ in out.runs())
        start = max(locked, i0 + 2)
        fades = {}
        for ch, x, k in (("A", out.a, s.k_a), ("B", out.b, s.k_b)):
            x, cyc = x.astype(float), s.tone_cycles_per_output(k)
            down = an.fade_check(x[start + SETTLE:i2], cyc, n)
            up = an.fade_check(x[:i1 + n:-1], cyc, n)
            for what, r, at in (("mute", down, start + SETTLE + down.end - n),
                                ("unmute", up, len(x) - up.end)):
                want = i1 if what == "mute" else i2
                fades[f"{ch}: {what}: a straight fade over {n} samples from output {at} "
                      f"({want}), {r.zeros} zeros, off by at most {r.resid:.0f} LSB"] = (
                    abs(at - want) <= 2 and r.resid <= RESID_MAX and r.zeros >= i2 - i1 - n - 4)
        ok &= _report(fades | {
            f"locked from output {locked} on, but silent until 'M' 0 (output {i0})": locked < i0 - 50
            and not out.a[:i0 - 1].any() and not out.b[:i0 - 1].any() and out.a[start:start + 20].any(),
            "the records until then: muted by the reset": all(
                x.mute and x.mute_reset and not x.mute_fade for x in st if x.out_count < i0 - 1)
            and any(x.out_count < i0 - 1 for x in st),
            "never the automatic mute, always locked": out.good[start:].all(),
            "then not muted": not any(x.mute or x.mute_fade for x in st if start < x.out_count < i1 - 1)
            and not any(x.mute_reset for x in st if x.out_count > start),
            "two answers to 'T': mute on, then off, both with the fade running": len(req) == 2
            and [(x.mute, x.mute_fade) for x in req] == [(True, True), (False, True)],
            "records between: mute on, the fade over": any(
                x.mute and not x.mute_fade for x in st if i1 + n < x.out_count < i2)
            and all(x.mute for x in st if i1 + n < x.out_count < i2 - 1),
            "final: not muted, no fade": not s.mute and not s.mute_fade,
            "commands 7 ok / 0 bad": s.cmd_ok == 7 and s.cmd_bad == 0,
        })
        return bool(ok)
    return post


def _noise_eq():
    """'bypass': an EQ of two biquads per channel, different on A and B."""
    m = eq_iir
    return (m.ChannelEq([m.stage_words(m.peak(900.0, 2.0, 7.0)),
                         m.stage_words(m.low_shelf(300.0, 0.7, -5.0))], m.gain_word_db(-3.0)),
            m.ChannelEq([m.stage_words(m.notch(5000.0, 3.0)),
                         m.stage_words(m.high_shelf(4000.0, 0.7, 4.0))], m.gain_word_db(-6.0)))


def _eq_commands(img: list[int], start: int) -> list[tuple[str, int]]:
    return [("A", start), *(("D", w) for w in img), ("X", eq_iir.bank_crc(img))]


def _write_commands(output_path: str, cmds: list[tuple[str, int]]) -> None:
    (Path(output_path) / EQ_FILE).write_bytes("".join(
        f"{ord(c)} {v - (1 << 32) if v & 1 << 31 else v}\n" for c, v in cmds).encode())


def _bypass_pre(g: dict):
    def pre(output_path: str) -> bool:
        img = eq_iir.bank_image(*_noise_eq(), g["G_EQ_STAGE_LOG2"])
        _write_commands(output_path, _eq_commands(img, eq_iir.start_data(clear=True)))
        return True
    return pre


FIR_D = (D_SMALL, 9)        # 'fir': D_A, D_B


def _fir_commands(g: dict) -> list[tuple[str, int]]:
    """'fir': F0, an EQ behind it with another dry gain, the chain tap; then F1."""
    n = SMALL_FIR["G_FIR_SEGS"] << SMALL_FIR["G_FIR_SEG_LOG2"]
    w = fc.fir_image(fc.lcg_taps(n, 5, 3), fc.lcg_taps(n, 6, 3), n)
    ea, eb = _noise_eq()
    ea.dry, eb.dry = eq_iir.gain_word_db(-1.0), eq_iir.gain_word_db(-2.0)
    img = eq_iir.bank_image(ea, eb, g["G_EQ_STAGE_LOG2"], (F0, *FIR_D))
    w1 = fc.fir_image(fc.lcg_taps(n, 7, 3), fc.lcg_taps(n, 8, 3), n)
    return [("H", 0), *(("J", x) for x in w), ("Z", fc.fir_crc(0, w)),
            *_eq_commands(img, eq_iir.start_data(clear=True)), ("Y", fc.tap_data(CHAIN)),
            ("H", 1), *(("J", x) for x in w1), ("Z", fc.fir_crc(1, w1))]


def _fir_pre(g: dict):
    def pre(output_path: str) -> bool:
        _write_commands(output_path, _fir_commands(g))
        return True
    return pre


def _check_fir(root: Path, g: dict):
    """'fir': the noise through the chain and the button's fade to dry, bit for bit."""
    def post(output_path: str) -> bool:
        from model import testgen_model as tm  # noqa: PLC0415
        pr, st, out, ok = _load(root, output_path, paths=(FIR_D,))
        in_chg = g["G_BTN_IN_CHG"]
        cmds = _fir_commands(g)
        n_first = 1 + next(i for i, (c, _) in enumerate(cmds) if c == "Y")
        i2, i3 = _idx(g["G_BY_T2_US"]), _idx(g["G_BY_T3_US"])
        y = np.stack([out.a, out.b], axis=1)[i2:]
        gen = tm.TestGen(g["G_FS_CODE"])
        gen.command("W", tm.WHITE)
        noise = [gen.frame()[:2] for _ in range(len(y) + D_SMALL)]

        def model(n_tap: int) -> np.ndarray:
            """The chain's outputs, D_SMALL taken off, and as they come, with the button's 'Y'
            before input n_tap; or there the 'Y' of a fade to the FIR alone and the button's as
            soon as that is over. (F1's upload changes nothing that is heard.)"""
            c = Chain(g["G_EQ_STAGE_LOG2"], SMALL_FIR["G_FIR_SEGS"] << SMALL_FIR["G_FIR_SEG_LOG2"], D_SMALL)
            for x in cmds[:n_first]:
                assert c.command(*x)
                while c.ctl.change:
                    c.sample(0, 0)
            r = []
            button = False
            for i, x in enumerate(noise):
                if i == n_tap and in_chg:
                    assert c.command("Y", fc.tap_data(FIR_ONLY, 6))
                    button = True
                elif i == n_tap:
                    assert c.command("Y", fc.tap_data(DRY, 10))
                elif button and not c.ctl.change:
                    assert c.command("Y", fc.tap_data(DRY, 10))
                    button = False
                r.append(c.sample(*map(int, x)))
            return np.array(r)[D_SMALL:], np.array(r)

        # where the noise begins in the outputs, by the undisturbed chain; then the 'Y'
        want, raw = model(-1)
        n_cmp = 100
        at = [k for k in range(60) if np.array_equal(y[k:k + n_cmp], want[:n_cmp])]
        same = press = None
        if len(at) == 1:
            z = y[at[0]:]
            first = int(np.argmax((z != want[:len(z)]).any(axis=1)))        # the fade has begun
            for press in range(first + D_SMALL - 3, first + D_SMALL + 2):
                w, raw = model(press)
                same = np.array_equal(z, w[:len(z)])
                if same:
                    break
        s = st[-1]
        n_ok = len(cmds) + 6 + in_chg               # I W W I, W, T and maybe Y
        crcs = tuple(v for c, v in cmds if c == "Z")
        print(f"  noise from output {i2 + (at[0] if at else 0)}, the 'Y' before its sample {press}")
        ok &= _report({
            "noise through the FIR and the EQ: the models', bit for bit": len(at) == 1,
            "the button's fade to dry (after the one to the FIR alone), too": bool(same)
            and len(y) - at[0] - press > 1100,
            "the change begins in time": press is not None and same
            and 0 <= i2 + at[0] + press - i3 <= (12 if in_chg else 60),
            "never muted meanwhile": out.good[i2:].all(),
            "final path: dry, bank 1, F0, D, no change": s.tap == pr.TAP_DRY and s.eq_bank == 1
            and s.src == pr.SRC_F0 and (s.d_a, s.d_b) == FIR_D and not s.eq_change
            and s.eq_crc == next(v for c, v in cmds if c == "X") and s.eq_commits == 1,
            "both FIR banks valid, by their seals": s.fir_valid == (True, True) and s.fir_seals == 2
            and s.fir_crc == crcs and not s.fir_open and s.fir_bank == 1 and not s.eq_open,
            f"commands {n_ok} ok / 0 bad: the button is none": s.cmd_ok == n_ok and s.cmd_bad == 0
            and s.frames_p1 == n_ok,
            "still input 3, resampler bypassed": s.input_sel == 3 and s.asrc_byp,
            "input peaks: the largest samples since the record before": bool(at)
            and _peaks_ok(st, "in_peak", noise, i2 + at[0]),
            "output peaks, too": bool(at) and bool(same) and _peaks_ok(st, "out_peak", raw, i2 + at[0]),
        })
        return bool(ok)
    return post


SLOTS_FIR = SMALL_FIR | dict(G_FIR_D=0)


def _slots_commands(g: dict) -> list[tuple[str, int]]:
    """'slots': a set plays, another is loaded beside it, without switching; noise; to and fro with 'V',
    twice, what is refused, an 'H' that empties the spare slot; (" ", t) waits t microseconds."""
    m, n = eq_iir, SMALL_FIR["G_FIR_SEGS"] << SMALL_FIR["G_FIR_SEG_LOG2"]
    cmds: list[tuple[str, int]] = [("V", 1)]                            # refused: nothing is loaded
    ea, eb = _noise_eq()
    for k, eqs in enumerate(((ea, eb), (eb, ea))):
        w = fc.fir_image(fc.lcg_taps(n, 5 + 2 * k, 3), fc.lcg_taps(n, 6 + 2 * k, 3), n)
        for e in eqs:
            e.dry = m.UNITY_GAIN
        img = m.bank_image(*eqs, g["G_EQ_STAGE_LOG2"], (F0 + k, 0, 0))
        cmds += [("H", k), *(("J", x) for x in w), ("Z", fc.fir_crc(k, w)),
                 *_eq_commands(img, m.start_data(clear=True, warm=20 * k, load=k == 1))]
        if k == 0:
            cmds.append(("Y", fc.tap_data(CHAIN)))
    cmds += [(" ", 7500), ("T", 0), (" ", 2500), ("W", 3), (" ", 4000)]
    for v in (0 | 5 << 4, 1 | 6 << 4, 0):
        cmds += [("V", v), ("T", 0), (" ", 4000)]
    return cmds + [("V", 0), ("H", 1), ("H", 0), ("V", 1), ("T", 0), (" ", 2500)]


def _slots_pre(g: dict):
    def pre(output_path: str) -> bool:
        _write_commands(output_path, _slots_commands(g))
        return True
    return pre


def _check_slots(root: Path, g: dict):
    """'slots': the noise through both sets and every switch, bit for bit."""
    def post(output_path: str) -> bool:
        from model import testgen_model as tm  # noqa: PLC0415
        pr, st, out, ok = _load(root, output_path, fir=SLOTS_FIR)
        cmds = [c for c in _slots_commands(g) if c[0] != " "]
        i_w = cmds.index(("W", 3))
        c = Chain(g["G_EQ_STAGE_LOG2"], SMALL_FIR["G_FIR_SEGS"] << SMALL_FIR["G_FIR_SEG_LOG2"], 0)
        bad = 0
        for x in cmds[:i_w]:
            if x[0] != "T":
                bad += not c.command(*x)
                while c.ctl.change:
                    c.sample(0, 0)
        for _ in range(400):                        # the warm-up
            c.sample(0, 0)
        start = copy.deepcopy(c)
        y = np.stack([out.a, out.b], axis=1)
        nz = np.nonzero(y.any(axis=1))[0]
        nz = nz[nz > _idx(200)]
        gen = tm.TestGen(g["G_FS_CODE"])
        gen.command("W", tm.WHITE)
        noise = [tuple(map(int, gen.frame()[:2])) for _ in range(len(y) - nz[0] + 8)]
        first = next(i for i, x in enumerate([c.sample(*x) for x in noise[:40]]) if any(x))
        y = y[nz[0] - first:]
        # each 'V' where the output leaves the path before it, or up to 3 samples earlier
        c, t, at = start, 0, []
        for v in [x for x in cmds[i_w:] if x[0] == "V"][:3]:
            old, n = copy.deepcopy(c), t
            while n < len(y) and tuple(y[n]) == old.sample(*noise[n]):
                n += 1
            for k in range(max(t, n - 3), n + 1):
                m = copy.deepcopy(c)
                for j in range(t, k):
                    m.sample(*noise[j])
                if not m.command(*v):
                    continue
                got = [m.sample(*noise[j]) for j in range(k, min(len(y), k + 120))]
                if [tuple(x) for x in y[k:k + 120]] == got:
                    c, t = m, k + len(got)
                    at.append(k)
                    break
        rest = [c.sample(*noise[j]) for j in range(t, len(y))]
        req, s = [x for x in st if x.requested], st[-1]
        crcs = tuple(v for x, v in cmds if x == "X")
        n_ok = len(cmds) + 3 - 4                    # 'I' 3, 'W' 0, 'I' 0x13 before them; four refused
        print(f"  noise from output {nz[0]}; the 'V's before its samples {at}; {len(rest)} samples behind them")
        ok &= _report({
            "the model refuses only the 'V' at the start": bad == 1,
            "three switches, each the model's, bit for bit": len(at) == 3,
            "and the noise behind them": len(rest) > 200 and [tuple(x) for x in y[t:]] == rest,
            "never muted meanwhile": out.good[nz[0]:].all(),
            "slot 1 plays, slot 0 is loaded beside it": req[0].eq_bank == 1 and req[0].slot_crc == crcs[::-1],
            "the slots after each 'V'": [x.eq_bank for x in st if x.out_count > req[-1].out_count - 30][-1] == 0
            and all(x.slot_crc == crcs[::-1] for x in req[1:-1]) and {x.eq_bank for x in req} == {0, 1},
            "'H' 0 emptied slot 1 only": s.slot_crc == (crcs[1], 0) and s.fir_valid == (False, True)
            and s.eq_bank == 0 and s.eq_commits == 2 and not s.eq_change,
            f"commands {n_ok} ok / 4 bad": (s.cmd_ok, s.cmd_bad) == (n_ok, 4),
        })
        return bool(ok)
    return post


def _peaks_ok(st, name: str, x, at: int) -> bool:
    """The peaks (in_peak, out_peak) of the records that lie wholly in x, whose first sample has the
    number `at`: the largest sample between two records (their out_count, +- 3 samples)."""
    n = np.abs(np.array(x))
    bad = checked = 0
    for p, s in zip(st, st[1:]):
        lo, hi = p.out_count - at, s.out_count - at
        if lo < 3 or hi > len(n) - 3:
            continue
        for ch in (0, 1):
            tight, wide = (n[lo + e:hi - e, ch].max() for e in (3, -3))
            bad += not tight <= getattr(s, name)[ch] <= wide
            checked += 1
    return checked >= 4 and not bad


def _sat_commands(g: dict) -> list[tuple[str, int]]:
    """'saturate': the five parts, each to its 'T'; (" ", t) waits t microseconds. The first EQ is a
    gain of 3 on A, the second a node at 62 times the input, brought down again by its gain."""
    m = eq_iir
    big = (m.q_coef(7.9), 0, 0, 0, 0)
    noise = [("Y", fc.tap_data(CHAIN)), ("W", 3), (" ", 1000), ("W", 5), (" ", 500), ("T", 0)]
    one, two = (_eq_commands(m.bank_image(a, b, g["G_EQ_STAGE_LOG2"]), m.start_data(clear=True))
                for a, b in ((m.ChannelEq([], m.gain_word(3.0)), m.ChannelEq()),
                             (m.ChannelEq([big, big], m.gain_word(0.01)), m.ChannelEq())))
    return [*one, *noise, *two, *noise, ("T", 0), ("C", 0), ("T", 0), ("T", 0)]


def _sat_pre(g: dict):
    def pre(output_path: str) -> bool:
        _write_commands(output_path, _sat_commands(g))
        return True
    return pre


def _check_saturate(root: Path, g: dict):
    """'saturate': the counters and the late flag in the five requested records."""
    def post(output_path: str) -> bool:
        from model import testgen_model as tm  # noqa: PLC0415
        pr, st, out, ok = _load(root, output_path, clean=False)
        req = [s for s in st if s.requested]
        cmds = _sat_commands(g)
        gen = tm.TestGen(g["G_FS_CODE"])
        gen.command("W", tm.WHITE)
        noise = [gen.frame()[:2] for _ in range(200)]
        want, exact = [(0, 0)], True
        for k in (0, 1):
            c = Chain(g["G_EQ_STAGE_LOG2"], SMALL_FIR["G_FIR_SEGS"] << SMALL_FIR["G_FIR_SEG_LOG2"], D_SMALL)
            eqs = [i for i, (x, _) in enumerate(cmds) if x == "A"]
            for x in cmds[eqs[k]:][: next(i for i, (y, _) in enumerate(cmds) if y == "Y") + 1]:
                assert c.command(*x)
                while c.ctl.change:
                    c.sample(0, 0)
            # the burst's length: from its first to its last sample on the clean channel B
            lo = _idx(g["G_BY_T1_US"] + k * g["G_SAT_US"])
            nz = np.nonzero(out.b[lo:lo + _idx(g["G_SAT_US"])])[0]
            n = int(nz[-1] - nz[0] + 1) if len(nz) else 0
            r = np.array([c.sample(*map(int, x)) for x in noise[:n] + [(0, 0)] * D_SMALL])[D_SMALL:]
            i = lo + int(nz[0]) - 0 if n else 0
            exact &= n > 30 and np.array_equal(np.stack([out.a[i:i + n], out.b[i:i + n]], axis=1), r)
            want.append((want[-1][0] + c.iir.n_out_sat, want[-1][1] + c.iir.n_node_sat))
        got = [(s.out_sat, s.node_sat, s.late) for s in req]
        print(f"  model: (output, node) {want[1:]}; the requested records: {got}")
        ok &= _report({
            "both bursts bit for bit": bool(exact),
            "each EQ saturates in its own place": want[1][0] > 5 and want[1][1] == 0
            and want[2][0] == want[1][0] and want[2][1] > 5,
            "the counters, the late flag after it was forced, all cleared by 'C'": len(got) == 5 and got == [
                (*want[1], False), (*want[2], False), (*want[2], True), (0, 0, False), (0, 0, False)],
        })
        return bool(ok)
    return post


SEQ_EDGES, SEQ_STEP = 52000 | 52200 << 16, 2 ** 24 - 1          # 'measure': 201 samples a sweep


def _measure_commands() -> list[tuple[str, int]]:
    """'measure'; (" ", t) waits t microseconds: after a 'T' until its record is taken (2.4 ms,
    if another is being sent). The sequence of 4 sweeps lasts 1,152 samples (24 ms)."""
    return [("L", 6), ("P", 1), ("O", 0x79), ("E", SEQ_EDGES), ("S", SEQ_STEP), ("W", 7),
            (" ", 2000), ("T", 0), (" ", 3000),
            # refused: they would change the sequence, or make it too loud
            ("E", SEQ_EDGES), ("S", 5), ("K", 1), ("P", 2), ("O", 1), ("L", 5), ("W", 8),
            (" ", 21000), ("T", 0), (" ", 3000),
            ("L", 0), ("W", 7),                                 # refused: 'L' below 6
            ("P", 3), ("W", 6), (" ", 12000),
            ("O", 1 << 16 | 3), ("W", 7), (" ", 5000), ("T", 0), (" ", 3000),
            ("I", 0x13), ("T", 0)]


def _measure_pre(output_path: str) -> bool:
    _write_commands(output_path, _measure_commands())
    return True


def _check_measure(root: Path, g: dict):
    """'measure': the generator's sequence and impulses past the resampler, bit for bit."""
    def post(output_path: str) -> bool:
        from model import testgen_model as tm  # noqa: PLC0415
        pr, st, out, ok = _load(root, output_path, seq=True)
        y = np.stack([out.a, out.b], axis=1)
        gen = tm.TestGen(g["G_FS_CODE"])
        gen.silence()
        for c, v in _measure_commands()[:6]:
            assert gen.command(c, v)
        seq = [gen.frame()[:2]]
        while gen.running:
            seq.append(gen.frame()[:2])
        n_seq = len(seq)
        for c, v in (("L", 0), ("P", 3), ("W", tm.IMPULSES)):
            assert gen.command(c, v)
        imp = [gen.frame()[:2] for _ in range(450)]
        i1 = _idx(g["G_BY_T1_US"])
        nz = i1 + np.nonzero(y[i1:].any(axis=1))[0]

        def same(want: list, i: int) -> bool:
            """`want` from its first non-zero sample on, at output i."""
            w = np.array(want)
            w = w[int(np.nonzero(w.any(axis=1))[0][0]):]
            return len(y) >= i + len(w) and np.array_equal(y[i:i + len(w)], w)

        # the first impulse is the first sample of half of full scale
        i_imp = next((int(i) for i in nz if y[i, 0] == tm.IMPULSE), 0)
        req = [s for s in st if s.requested]
        run, over, loud, ended = req if len(req) == 4 else [st[0]] * 4
        lead = next(i for i, x in enumerate(seq) if any(x))     # zeros before its first sound
        fields = [(s.wave, s.gen_gap, s.seq_run, s.seq_loud, s.seq_count, s.seq_pattern) for s in req]
        print(f"  a sequence of {n_seq} samples, its first sound at output {nz[:1]}; impulses from "
              f"{i_imp}; requested records: {fields}, segments {[s.seq_seg for s in req]}")
        ok &= _report({
            "'I' 16#13# silenced the dual sine": not y[_idx(1500):i1].any()
            and all(s.wave == pr.WAVE_SILENCE for s in st if _idx(500) < s.out_count < i1 - 10),
            "the sequence, bit for bit": len(nz) > 0 and same(seq, int(nz[0])),
            "then silence until the impulses": len(nz) > 0
            and not y[int(nz[0]) - lead + n_seq:i_imp].any(),
            "the impulses, bit for bit": i_imp > 0 and same(imp, i_imp),
            "never muted meanwhile": out.good[i1:_idx(g["G_BY_T1_US"] + 45000)].all(),
            "the records: in the sequence, after it, in a loud one, ended by 'I'": fields == [
                (7, 1, True, False, 1, 0x79), (5, 1, False, False, 1, 0x79),
                (7, 3, True, True, 2, 3), (5, 3, False, True, 2, 3)],
            "their segments and sweeps": 0 <= run.seq_seg <= 1 and over.seq_seg == 3
            and over.sw_count == 4 and loud.seq_seg == 0,
            "commands: 8 refused": st[-1].cmd_bad == 8
            and st[-1].cmd_ok == 3 + sum(c != " " for c, _ in _measure_commands()) - 8,
        })
        return bool(ok)
    return post


def _check_bypass(root: Path, g: dict, clk_hz: int = CLK_HZ):
    """'bypass': with the resampler bypassed the output is the generator model's white noise
    bit for bit, dry and through the EQ (against the EQ's model); then the resampler again."""
    def post(output_path: str) -> bool:
        from model import testgen_model as tm  # noqa: PLC0415
        pr, st, out, ok = _load(root, output_path, clk_hz)
        i1, i2, i3, i4 = (_idx(g[f"G_BY_T{k}_US"]) for k in (1, 2, 3, 4))
        gen = tm.TestGen(g["G_FS_CODE"])
        gen.command("W", tm.WHITE)
        noise = np.array([gen.frame()[:2] for _ in range(i2 - i1 + 400)], dtype=np.int64)

        def exact(what: str, lo: int, hi: int, want: np.ndarray) -> bool:
            """Outputs lo..hi: zeros, then `want` from its first sample on."""
            nz = np.nonzero(out.a[lo:hi])[0]
            if not len(nz):
                print(f"  {what}: nothing but zeros")
                return False
            i = lo + int(nz[0]) - int(np.nonzero(want[:, 0])[0][0])
            n = min(hi - i, len(want))
            same = (out.a[i:i + n] == want[:n, 0]) & (out.b[i:i + n] == want[:n, 1])
            print(f"  {what}: from output {i}, {int(same.sum())} of {n} samples equal")
            return n >= (hi - lo) - 60 - D_SMALL and bool(same.all()) and not out.b[lo:i].any()

        ea, eb = _noise_eq()
        eqd = np.stack([eq_iir.run_mono(e.stages, noise[:, c], e.gain)
                        for c, e in enumerate((ea, eb))], axis=1)
        by = [x for x in st if x.asrc_byp]
        s = st[-1]
        ok &= _report({
            "noise, EQ bypassed: the generator's, bit for bit": exact("dry", i1, i2, noise),
            "noise through the EQ: the model's, bit for bit": exact("EQ", i3, i4 - D_SMALL, eqd),
            "never muted meanwhile": out.good[i1:i4].all(),
            "records with the bypass flag: input 3, 48 kHz, CS 48 kHz once locked": len(by) >= 3
            and all(x.input_sel == 3 for x in by) and all(
                x.rx_rate == 3 and x.cs_fs_code == pr.CS_FS[48000]
                for x in by if x.rx_locked and x.out_count > i1),
            "their tracker period = the output's": abs(
                by[-1].period / 65536 / by[-1].expected_period() - 1) < 1e-6,
            "final: resampler back, locked, unmuted, EQ bypassed": not s.asrc_byp and s.rx_locked
            and s.track_locked and not s.muted and s.input_sel == 3 and s.eq_bypass
            and s.rx_rate == g["G_FS_CODE"],
            "no receiver errors": s.parity_err == 0 and s.frame_err == 0,
            # ok: I 3, W, W, I 13, W, W, Y, A, D's, X, W, I 3, W, Y; bad: four I's
            "commands": s.cmd_ok == 13 + 2 ** (g["G_EQ_STAGE_LOG2"] + 5) and s.cmd_bad == 4,
        })
        a, b = (x[_idx(g["G_BY_T4_US"]):] for x in (out.a, out.b))
        good = out.good[_idx(g["G_BY_T4_US"]):]
        k = len(good) - int(np.argmax(~good[::-1]))         # after the switch's mute
        ok &= _tone_ok(pr, a[k:], s.tone_cycles_per_output(s.k_a), "resampled again: A",
                       -3.0)        # the EQ bypass keeps the gain word
        ok &= _tone_ok(pr, b[k:], s.tone_cycles_per_output(s.k_b), "resampled again: B",
                       -6.0)        # the EQ bypass keeps the gain word
        return bool(ok)
    return post


def _check_ports(root: Path, g: dict):
    """'ports': every command from both ports applied, per-port counters, 'T' records."""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path)
        s = st[-1]
        ms = lambda x: x.out_count / FS_OUT * 1e3   # noqa: E731
        req = [x for x in st if x.requested]
        t4, t5 = g["G_P_T4_US"] / 1e3, g["G_P_T5_US"] / 1e3
        print("requested records at " + ", ".join(f"{ms(x):.3f} ms" for x in req)
              + f" ('T' sent at {t4} and {t5} ms, 0.07 ms per frame)")
        ok &= _report({
            # port 1: I 3, W 0, L 6, W 1, N 0, T; port 2: K 1, F, (bad checksum), T
            "commands 9 ok / 1 bad (checksum on port 2)": s.cmd_ok == 9 and s.cmd_bad == 1,
            "frames 6 on port 1, 3 on port 2": s.frames_p1 == 6 and s.frames_p2 == 3,
            "generator: sine, L 6, channel A only, F as sent": s.wave == pr.WAVE_SINE
            and s.atten == 6 and s.route_a and not s.route_b and s.f_inc == g["G_F_INC"],
            "final: input 3, locked, unmuted, not non-audio": s.input_sel == 3
            and s.rx_locked and s.track_locked and not s.muted and not (s.cs >> 1) & 1,
            "two records flagged as requested": len(req) == 2,
            # the frame ends 0.07 ms after its start; out_count is whole outputs (0.02 ms). The
            # second one comes while a record is being sent
            "the first within 0.2 ms of its 'T' frame's end": len(req) == 2
            and t4 + 0.04 <= ms(req[0]) <= t4 + 0.27,
            "the second right after the record in progress": len(req) == 2
            and t5 + 0.04 <= ms(req[1]) <= t5 + 0.1 + (pr.LEN_STATUS + 7) * 0.01,
        })
        cyc = s.inc_cycles_per_output(g["G_F_INC"])
        w_a = _window(g["G_P_T2_US"], g["G_RUN_US"])
        w_b = _window(g["G_P_T1_US"], g["G_RUN_US"])
        ok &= not (~out.good[w_b]).any()
        ok &= _tone_ok(pr, out.a[w_a], cyc, "port 2 'F' on A", -6.0, settle=0)
        zb = len(out.b[w_b]) > 100 and not np.any(out.b[w_b])
        print(f"  {'ok' if zb else 'FAILED'}: B all 0 after port 2's 'K' 1 "
              f"({len(out.b[w_b])} samples)")
        return bool(ok and zb)
    return post


EQ_FILE = "eq_upload.txt"


EQ_FADE = 8             # the commit: clear, crossfade over 2^8 samples (5.3 ms)


def _eq_model(g: dict):
    return eq_iir


def _eq_sl(g: dict) -> int:
    return g["G_EQ_STAGE_LOG2"]


def _eq_settings(g: dict):
    """The 'eq' test's EQ in the board's model, designed at the dual sine's two tones
    (the source's rate code and ppm), and those tone frequencies (Hz, in 48 kHz output
    units)."""
    from model import testgen_tables as tt  # noqa: PLC0415
    m = _eq_model(g)
    code, ppm = g["G_FS_CODE"], g["G_PPM"]
    d = tt.defaults(code)
    inc = _nco_inc(RATE_FS[code], ppm)
    f_a, f_b = (FS_OUT * k * inc / 2 ** 40 for k in (d["k_a"], d["k_b"]))
    a = m.ChannelEq([m.stage_words(m.peak(f_a, 2.0, -6.0))], m.gain_word_db(-2.0))
    b = m.ChannelEq([m.stage_words(m.low_shelf(300.0, 0.7, 4.0)),
                     m.stage_words(m.peak(f_b, 1.0, 3.0))], m.gain_word_db(-4.0))
    return a, b, f_a, f_b


def _eq_image(g: dict) -> list[int]:
    a, b, _, _ = _eq_settings(g)
    return _eq_model(g).bank_image(a, b, _eq_sl(g))


def _resp_db(g: dict, ch, f: float, bypass: bool = False) -> float:
    """The EQ's gain at f in dB: the quantized stages (none with bypass) times the gain
    word."""
    from scipy.signal import freqz  # noqa: PLC0415
    m = _eq_model(g)
    gl = ch.gain / m.UNITY_GAIN
    for w in [] if bypass else ch.stages:
        bq = m.words_biquad(w)
        gl *= abs(freqz(bq.b, bq.a, worN=[f], fs=FS_OUT)[1][0])
    return 20 * np.log10(gl)


def _eq_pre(g: dict):
    def pre(output_path: str) -> bool:
        _write_commands(output_path, _eq_commands(_eq_image(g), eq_iir.start_data(clear=True, fade=EQ_FADE)))
        return True
    return pre


def _check_eq(root: Path, g: dict):
    """'eq': status after the upload, the rejected commit, the tone levels."""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path)
        a, b, f_a, f_b = _eq_settings(g)
        img = _eq_image(g)
        crc = _eq_model(g).bank_crc(img)
        nw = len(img)
        s = st[-1]
        req = [x for x in st if x.requested]
        ms = lambda x: x.out_count / FS_OUT * 1e3   # noqa: E731
        r = req[0] if req else None
        # ok: I, W, A, the D's, X, T, Y, Y; rejected: Y before the commit; the crossfade still runs
        # at the second A, so A, D, X.
        n_ok = nw + 7
        n_bad = 4
        # the requested record comes right after the commit: the crossfade
        # (2^EQ_FADE samples) is still running
        after = (r is not None and r.eq_bypass and r.slot_crc == (0, crc) and r.eq_commits == 1
                 and not r.eq_open and r.eq_bank == 0 and r.eq_change)
        ok &= _report({
            "one record flagged as requested": len(req) == 1,
            "after the upload: bypass still on, the upload's CRC, 1 commit, closed, "
            "bank 0 with the change running": after,
            "before the upload: bank 0, CRC 0, no commit": all(
                x.eq_bank == 0 and x.slot_crc == (0, 0) and x.eq_commits == 0
                for x in st if r is not None and x.out_count < r.out_count - 800),
            "bypass on after reset": st[0].eq_bypass,
            "bypass off between the two 'Y's": any(
                not x.eq_bypass and x.eq_bank == 1 and not x.eq_change for x in st),
            f"EQ kind 1, 2^{_eq_sl(g)} biquads in every record": all(
                x.eq_kind == pr.EQ_KIND_A7 == 1 and x.eq_stage_log2 == _eq_sl(g) for x in st),
            f"the host's words per upload for that record = {nw}":
                pr.eq_bank_words(s.eq_kind, s.eq_stage_log2) == nw,
            "final: bypass on, bank 1, the same CRC, still 1 commit, no change": s.eq_bypass
            and s.eq_bank == 1 and s.eq_crc == crc and s.eq_commits == 1 and not s.eq_open
            and not s.eq_change,
            f"commands {n_ok} ok / {n_bad} bad (more than 8 bits hold)":
                s.cmd_ok == n_ok > 255 and s.cmd_bad == n_bad,
            f"frames {nw + 11} on port 1":
                s.frames_p1 == nw + 11 and s.frames_p2 == 0,
            "final: input 3, locked, unmuted": s.input_sel == 3 and s.rx_locked
            and s.track_locked and not s.muted,
        })
        if r is None:
            return False
        t_x = ms(r)
        print(f"  upload committed at about {t_x:.2f} ms; tones {f_a:.2f} Hz (A), "
              f"{f_b:.2f} Hz (B)")
        w_eq = slice(_idx(t_x * 1e3 + 9000), _idx(g["G_EQ_T2_US"]) - D_SMALL)
        w_byp = slice(_idx(g["G_EQ_T2_US"] + 2500), _idx(g["G_RUN_US"]))
        ok &= not (~out.good[w_eq]).any() and not (~out.good[w_byp]).any()
        cyc_a, cyc_b = f_a / FS_OUT, f_b / FS_OUT
        ok &= _tone_ok(pr, out.a[w_eq], cyc_a, "EQ on: A", _resp_db(g, a, f_a), settle=0)
        ok &= _tone_ok(pr, out.b[w_eq], cyc_b, "EQ on: B", _resp_db(g, b, f_b), settle=0)
        ok &= _tone_ok(pr, out.a[w_byp], cyc_a, "bypass: A", _resp_db(g, a, f_a, True), settle=0)
        ok &= _tone_ok(pr, out.b[w_byp], cyc_b, "bypass: B", _resp_db(g, b, f_b, True), settle=0)
        return bool(ok)
    return post


def configure(vu, lib, root):
    root = Path(root)
    # dependencies when EQ_PARTS left them out (the board core is in rtl/system)
    dirs = [root / "rtl" / part for part in
            ("common", "spdif", "asrc", "track", "eq", "system", "testgen")]
    for d in dirs:
        have = lib.get_source_files(str(d / "*.vhd"), allow_empty=True)
        if not have:
            lib.add_source_files(d / "*.vhd")

    tb = lib.test_bench("tb_selftest")
    tb.test("default").add_config(
        name="44100Hz_+150ppm",
        # (the last record covers 10.7 .. 13.3 ms: past the resampler's step response)
        generics=dict(G_FS_CODE=2, G_PPM=150, G_W0_US=7000, G_RUN_US=16200),
        post_check=_check(root, 2, 2, 0, 2, w0_us=7000))
    # The Cmod A7's clock plan D (90.624 MHz, 1888 clocks per output, 4 output bits per
    # clock): the host takes the divider from the record's clock (Status.out_div).
    tb.test("default").add_config(
        name="44100Hz_+150ppm_planD",
        generics=dict(G_FS_CODE=2, G_PPM=150, G_RUN_US=33000, G_PLAN_D=True, **FULL_FIR),
        post_check=_check(root, 2, 2, 0, 2, clk_hz=90_624_000, fir=FULL_FIR))
    tb.test("commands").add_config(
        name="44100Hz_to_96000Hz",
        generics=dict(G_FS_CODE=2, G_PPM=-150, G_CMD_RATE=5, G_RUN_US=12000),
        # ok: I, W, R, B; bad: checksum, Q, L, W, I 0, I 4, R 6, V, B 0, B 2^24; frames: all
        # but the checksum
        post_check=_check(root, 5, 4, 10, 13))
    tb.test("robust").add_config(
        name="48000Hz_+100ppm_glitch_nonaudio",
        generics=dict(G_FS_CODE=3, G_PPM=100, G_GL_US=6000, G_NA_ON_US=8000,
                      G_NA_OFF_US=14000, G_RUN_US=22000),
        post_check=_check_robust(root))
    g_in = dict(G_FS_CODE=2, G_PPM=150, G_INPUT=1, G_EXT_ON=True,
                G_IN1_CODE=3, G_IN1_PPM=-200, G_IN1_K=101,
                G_IN2_CODE=5, G_IN2_PPM=300, G_IN2_K=61,
                G_SW2_US=9000, G_SW3_US=18000, G_BTN_US=27000, G_RUN_US=33000)
    tb.test("inputs").add_config(
        name="48k-200ppm_96k+300ppm_gen_button", generics=g_in,
        post_check=_check_inputs(root, g_in))
    g_gen = dict(G_FS_CODE=2, G_PPM=150, G_T_SINE_US=7000, G_T_K1_US=10500,
                 G_T_SIL_US=14000, G_T_SWP_US=17500, G_T_WHT_US=21000, G_RUN_US=25500,
                 G_F_INC=194783098, G_SW_LO=59392, G_SW_HI=59456)
    tb.test("generator").add_config(
        name="44100Hz_sine_route_silence_sweep_white", generics=g_gen,
        post_check=_check_generator(root, g_gen))
    for name, g_by, clk in (
            ("noise_exact", dict(G_FS_CODE=2, G_PPM=150), CLK_HZ),
            ("noise_exact_planD", dict(G_FS_CODE=5, G_PPM=-300, G_PLAN_D=True), 90_624_000)):
        g_by |= dict(G_EQ_STAGE_LOG2=1, G_BY_T1_US=9000, G_BY_T2_US=12000, G_BY_T3_US=17500,
                     G_BY_T4_US=21500, G_RUN_US=32000)
        tb.test("bypass").add_config(name=name, generics=g_by, pre_config=_bypass_pre(g_by),
                                     post_check=_check_bypass(root, g_by, clk))
    g_ms = dict(G_FS_CODE=3, G_PPM=100, G_EQ_STAGE_LOG2=1, G_BY_T1_US=6000, G_RUN_US=63000)
    tb.test("measure").add_config(name="sequence_impulses", generics=g_ms, pre_config=_measure_pre,
                                  post_check=_check_measure(root, g_ms))
    g_sl = dict(G_FS_CODE=3, G_PPM=100, G_EQ_STAGE_LOG2=1, G_BY_T1_US=9000, G_RUN_US=64000, G_FIR_D=0)
    tb.test("measure").add_config(name="slots", generics=g_sl, pre_config=_slots_pre(g_sl),
                                  post_check=_check_slots(root, g_sl))
    for name, in_chg in (("button_during_a_change", True), ("button_during_a_word", False)):
        g_fir = dict(G_FS_CODE=3, G_PPM=100, G_EQ_STAGE_LOG2=1, G_BY_T1_US=9000, G_BY_T2_US=20000,
                     G_BY_T3_US=23000, G_BY_T4_US=46500, G_RUN_US=51500, G_BTN_IN_CHG=in_chg)
        tb.test("fir").add_config(name=name, generics=g_fir, pre_config=_fir_pre(g_fir),
                                  post_check=_check_fir(root, g_fir))
    g_sat = dict(G_FS_CODE=3, G_PPM=100, G_EQ_STAGE_LOG2=1, G_BY_T1_US=9000, G_SAT_US=12000,
                 G_RUN_US=69500)
    tb.test("saturate").add_config(name="counters_late_clear", generics=g_sat, pre_config=_sat_pre(g_sat),
                                   post_check=_check_saturate(root, g_sat))
    g_op = dict(G_FS_CODE=2, G_PPM=150, G_EQ_STAGE_LOG2=1, G_OPT_OFF_MS=2, G_OP_T1_US=9000, G_OP_T2_US=13000,
                G_OP_T3_US=20000, G_OP_T4_US=23000, G_RUN_US=40000)
    for name, plan_d in (("44100Hz_off_and_back", False), ("44100Hz_off_and_back_planD", True)):
        tb.test("optical").add_config(name=name, generics=g_op | dict(G_PLAN_D=plan_d),
                                      post_check=_check_optical(root, g_op, 90_624_000 if plan_d else CLK_HZ))
    # the fade is longer than the wait for a 'T''s record while another is being sent
    g_mt = dict(G_FS_CODE=2, G_PPM=150, G_MT_T0_US=9000, G_MT_T1_US=12000, G_MT_T2_US=17000, G_MT_CODE=7,
                G_RUN_US=25000)
    tb.test("mute").add_config(
        name="44100Hz_mute_unmute", generics=g_mt, post_check=_check_mute(root, g_mt))
    # a record takes 2.39 ms of the 2.67 between two periodic ones: the requested one delays those
    # after it by less and less, and from 26.6 ms on the line is idle again before each. The
    # second 'T' falls into such a time (29.06 .. 29.33 ms)
    g_rq = dict(G_FS_CODE=2, G_PPM=150, G_RQ_T1_US=2800, G_RQ_T2_US=29110, G_RUN_US=32300)
    tb.test("records").add_config(
        name="44100Hz_requests", generics=g_rq, post_check=_check_records(root, g_rq))
    # the 'T' at T4 ends in the idle time between two periodic records (10.39 .. 10.67 ms)
    g_p = dict(G_FS_CODE=2, G_PPM=150, G_P_T1_US=4000, G_P_T2_US=5000, G_P_T3_US=6000,
               G_P_T4_US=10370, G_P_T5_US=15700, G_RUN_US=20500, G_F_INC=194783098)
    tb.test("ports").add_config(
        name="44100Hz_both_ports", generics=g_p,
        post_check=_check_ports(root, g_p))
    g_eq = dict(G_FS_CODE=2, G_PPM=150, G_EQ_T1_US=3000, G_EQ_T2_US=37000, G_RUN_US=43500,
                G_EQ_STAGE_LOG2=3)
    tb.test("eq").add_config(
        name="44100Hz_upload_commit_bypass", generics=g_eq,
        pre_config=_eq_pre(g_eq), post_check=_check_eq(root, g_eq))
