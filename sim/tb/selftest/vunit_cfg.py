"""VUnit configuration for tb_selftest (the board core rtl/system/eq_board_core.vhd:
input selector, test generator, receiver + ASRC + EQ, both UART command ports, status
records).

The parts it depends on (common, spdif, asrc, track, eq, system, testgen, and the
MAX1000's EQ in max1000/rtl/eq) are added here when EQ_PARTS left them out. The
post_check decodes uart.txt with the host's own parser (max1000/host/selftest_proto.py)
and reads audio.txt (the core's 48 kHz output, one line per output sample, written by
the testbench from inside the core), and checks:

  * every byte belongs to a status record with a good CRC (the stream starts at reset),
    no record drops or FIFO overflows, at least two records, format version 5;
  * final status: receiver and tracker locked, unmuted, rx rate = source rate,
    received channel-status fs code = the source's, no parity/coding errors, tracker
    period within 100 ppm of the NCO's exact period, command and per-port frame
    counters, selected input;
  * audio: the longest unmuted stereo run is the source sine: frequency = 48000 * k *
    ui_inc / 2^40 (+/-50 ppm), level within 0.2 dB, sine-fit residual below -80 dBFS;
  * `inputs`: status records per input window, activity bits, unlocks, each input's tone;
  * `generator`: commanded sine (frequency, level), routing, silence, sweep-start flags
    and the sweep counter, white noise level, final generator settings;
  * `sensors` (G_SENSORS, the board sensors of the Cmod A7): two 'V' packets, each the
    `sens` port's bytes (the testbench's pattern) with a good CRC and its own sequence
    number (0, 1); the second 'V' right after a 'T' comes after that record; the commands
    counted; without G_SENSORS ('commands') 'V' is rejected;
  * `ports`: commands from both ports (simultaneous, interleaved, a bad checksum on
    port 2) all applied, counters per port, the records sent for 'T' (flagged, soon
    after the command, and no other record flagged).
  * `eq` (each board's EQ: the MAX1000's 16 biquads; the Cmod A7's, here with 8 biquads
    so the upload is 256 words too, committed with clear and a 256-sample crossfade): an
    EQ upload over the UART (a peak on tone A, a shelf and a peak on B, output gains)
    goes live: the EQ fields of the record answering 'T' (MAX1000: bypass off, bank 1,
    the upload's CRC, one commit; Cmod A7: still bank 0 with the change running, then
    bank 1); the incomplete upload after it rejected (on the Cmod A7 already its start,
    as the change still runs); the EQ kind and size in every record; each tone's level =
    the quantized EQ's response at its frequency times the gain word, then with bypass
    on the gain word alone.
"""

import sys
from pathlib import Path

import numpy as np

from model import analysis as an
from model import eq_iir, eq_iir_m10

FS_OUT = 48000.0
CLK_HZ = 98_304_000
SETTLE = 32            # outputs skipped at the start of a run
RESID_MAX = 2.0 ** 23 * 10 ** (-80 / 20)
DELAY_US = 2500       # 'generator': window start after a command
WHITE_DBFS = -10.79   # white noise RMS at 0 dB attenuation
RATE_FS = {1: 32000, 2: 44100, 3: 48000, 4: 88200, 5: 96000}


def _proto(root: Path):
    host = str(root / "max1000" / "host")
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
    sweep started since the previous output, b6..5 selected input."""

    def __init__(self, path: Path):
        d = np.loadtxt(path, dtype=np.int64, ndmin=2) if path.stat().st_size else \
            np.zeros((0, 3), dtype=np.int64)
        self.a, self.b, fl = d[:, 0], d[:, 1], d[:, 2]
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


def _load(root: Path, output_path: str, clk_hz: int = CLK_HZ):
    pr = _proto(root)
    data = bytes(int(t) for t in (Path(output_path) / "uart.txt").read_text().split())
    p = pr.Parser()
    st = p.feed(data)
    print(f"{len(data)} bytes, {len(st)} status records, crc errors {p.crc_errors}, "
          f"bytes skipped {p.skipped}, left over {len(p.buf)}")
    ok = (p.crc_errors == 0 and p.skipped == 0 and len(p.buf) < pr.LEN_STATUS + 7 and len(st) >= 2
          and all(s.version == pr.ST_VERSION and s.clk_hz == clk_hz for s in st))
    for s in st:
        print("  " + s.line())
    out = Out(Path(output_path) / "audio.txt")
    print(out.summary())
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


def _no_drops(s) -> bool:
    return s.status_drops == 0 and s.fifo_ovf == 0


def _check(root: Path, code: int, n_cmd_ok: int, n_cmd_bad: int, n_frames: int,
           clk_hz: int = CLK_HZ):
    """'default' and 'commands': the final status and the dual sine."""
    def post(output_path: str) -> bool:
        from model import testgen_tables as tt  # noqa: PLC0415
        pr, st, out, ok = _load(root, output_path, clk_hz)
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
            "no drops/overflow": _no_drops(s),
            "period within 100 ppm": abs(per_ppm) <= 100,
            f"commands {n_cmd_ok} ok / {n_cmd_bad} bad": s.cmd_ok == n_cmd_ok and s.cmd_bad == n_cmd_bad,
            f"frames {n_frames} on port 1, 0 on port 2": s.frames_p1 == n_frames and s.frames_p2 == 0,
            "no record flagged as requested": not any(x.requested for x in st),
            "input 3, no activity on J6-1/J6-7": s.input_sel == 3 and not s.act1 and not s.act2,
            "generator: dual sine, 0 dB, both channels": s.wave == 0 and s.atten == 0
            and s.route_a and s.route_b,
            "generator k_a/k_b = the rate's": s.k_a == d["k_a"] and s.k_b == d["k_b"],
        })
        print(f"  period {s.period / 65536:.4f} clocks, NCO {exp_per:.4f} ({per_ppm:+.1f} ppm)")
        a, b = out.longest()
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
            "commands 6 ok / 0 bad": s.cmd_ok == 6 and s.cmd_bad == 0,
        })
        return bool(ok)
    return post


def _check_inputs(root: Path, g: dict):
    """'inputs': input 1 (J6-1) from reset, 'I' 2, 'I' 3, button back to input 1."""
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
            "activity on J6-1 and J6-7": s.act1 and s.act2,
            "rx unlocks >= 2": s.rx_unlocks >= 2,
            "commands 2 ok / 0 bad": s.cmd_ok == 2 and s.cmd_bad == 0,
            "no parity errors, no drops": s.parity_err == 0 and _no_drops(s),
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
            "commands 11 ok / 0 bad": s.cmd_ok == 11 and s.cmd_bad == 0,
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


def _check_sensors(root: Path, g: dict):
    """'sensors': the 'V' packets carry the testbench's pattern, in order, after the
    status record the 'T' asked for."""
    def post(output_path: str) -> bool:
        pr = _proto(root)
        data = bytes(int(t) for t in (Path(output_path) / "uart.txt").read_text().split())
        pr_, st, out, ok = _load(root, output_path)
        p = pr.Parser()
        events = []                      # ('T', status) / ('V', sensors) in arrival order
        for i in range(len(data)):
            n0 = len(p.sensors)
            for s in p.feed(data[i:i + 1]):
                events.append(("T", s))
            if len(p.sensors) > n0:
                events.append(("V", p.sensors[-1]))
        sens = [e[1] for e in events if e[0] == "V"]
        want = bytes((37 * i + 11) % 256 for i in range(pr.LEN_SENS))
        raw = [s.payload for s in sens]
        idx_v2 = next((i for i, e in enumerate(events) if e[0] == "V" and e[1].seq == 1), None)
        before = events[idx_v2 - 1][1] if idx_v2 else None
        s = st[-1]
        for e in events:
            if e[0] == "V":
                print(f"  sensor packet #{e[1].seq}: {raw[sens.index(e[1])].hex()}")
        ok &= _report({
            "two sensor packets": len(sens) == 2,
            "payload = the sens port's bytes": all(r == want for r in raw),
            "sequence numbers 0, 1": [x.seq for x in sens] == [0, 1],
            "the second after the record answering 'T'": before is not None
            and getattr(before, "requested", False),
            "commands 4 ok (I, V, T, V) / 0 bad": s.cmd_ok == 4 and s.cmd_bad == 0,
            "no drops/overflow": _no_drops(s),
        })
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
            # port 1: I 3, L 6, W 1, N 0, T; port 2: K 1, F, (bad checksum), T
            "commands 8 ok / 1 bad (checksum on port 2)": s.cmd_ok == 8 and s.cmd_bad == 1,
            "frames 5 on port 1, 3 on port 2": s.frames_p1 == 5 and s.frames_p2 == 3,
            "generator: sine, L 6, channel A only, F as sent": s.wave == pr.WAVE_SINE
            and s.atten == 6 and s.route_a and not s.route_b and s.f_inc == g["G_F_INC"],
            "final: input 3, locked, unmuted, not non-audio": s.input_sel == 3
            and s.rx_locked and s.track_locked and not s.muted and not (s.cs >> 1) & 1,
            "no drops/overflow": _no_drops(s),
            "two records flagged as requested": len(req) == 2,
            # the frame ends 0.07 ms after its start; out_count is whole outputs (0.02 ms)
            "each within 0.2 ms of its 'T' frame's end": len(req) == 2
            and all(t + 0.04 <= ms(x) <= t + 0.27 for x, t in zip(req, (t4, t5))),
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


EQ_A7_FADE = 8          # the Cmod A7's commit: clear, crossfade over 2^8 samples (5.3 ms)


def _eq_model(g: dict):
    return eq_iir_m10 if g["G_EQ_M10"] else eq_iir


def _eq_sl(g: dict) -> int:
    return 4 if g["G_EQ_M10"] else g["G_EQ_STAGE_LOG2"]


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
        img = _eq_image(g)
        start = 1 if g["G_EQ_M10"] else eq_iir.start_data(clear=True, fade=EQ_A7_FADE)
        s32 = lambda v: v - (1 << 32) if v & 1 << 31 else v   # noqa: E731
        vals = [start, len(img)] + [s32(w) for w in img] + [s32(_eq_model(g).bank_crc(img))]
        (Path(output_path) / EQ_FILE).write_bytes(("\n".join(map(str, vals)) + "\n").encode())
        return True
    return pre


def _check_eq(root: Path, g: dict):
    """'eq': status after the upload, the rejected commit, the tone levels."""
    def post(output_path: str) -> bool:
        pr, st, out, ok = _load(root, output_path)
        m10 = g["G_EQ_M10"]
        a, b, f_a, f_b = _eq_settings(g)
        img = _eq_image(g)
        crc = _eq_model(g).bank_crc(img)
        nw = len(img)
        s = st[-1]
        req = [x for x in st if x.requested]
        ms = lambda x: x.out_count / FS_OUT * 1e3   # noqa: E731
        r = req[0] if req else None
        # MAX1000: ok I, Y, A, the D's, X, T, A, D, Y; bad: the second X. Cmod A7: the
        # crossfade still runs at the second A, so A, D, X are all rejected.
        n_ok = nw + 8 if m10 else nw + 6
        n_bad = 1 if m10 else 3
        # the requested record comes right after the commit: on the MAX1000 the new bank
        # is live; on the Cmod A7 the crossfade (2^EQ_A7_FADE samples) is still running
        after = (r is not None and not r.eq_bypass and r.eq_crc == crc and r.eq_commits == 1
                 and not r.eq_open
                 and ((r.eq_bank == 1 and not r.eq_change) if m10 else (r.eq_bank == 0 and r.eq_change)))
        ok &= _report({
            "one record flagged as requested": len(req) == 1,
            "after the upload: bypass off, the upload's CRC, 1 commit, closed, "
            + ("bank 1" if m10 else "bank 0 with the change running"): after,
            "before the upload: bank 0, CRC 0, no commit": all(
                x.eq_bank == 0 and x.eq_crc == 0 and x.eq_commits == 0
                for x in st if r is not None and x.out_count < r.out_count - 800),
            "bypass on after reset": st[0].eq_bypass,
            f"EQ kind {0 if m10 else 1}, 2^{_eq_sl(g)} biquads in every record": all(
                x.eq_kind == (0 if m10 else 1) and x.eq_stage_log2 == _eq_sl(g) for x in st),
            "final: bypass on, bank 1, the same CRC, still 1 commit, no change": s.eq_bypass
            and s.eq_bank == 1 and s.eq_crc == crc and s.eq_commits == 1 and not s.eq_open
            and not s.eq_change,
            f"commands {n_ok} ({n_ok % 256} mod 256) ok / {n_bad} bad":
                s.cmd_ok == n_ok % 256 and s.cmd_bad == n_bad,
            f"frames {nw + 9} ({(nw + 9) % 256} mod 256) on port 1":
                s.frames_p1 == (nw + 9) % 256 and s.frames_p2 == 0,
            "no drops/overflow": _no_drops(s),
            "final: input 3, locked, unmuted": s.input_sel == 3 and s.rx_locked
            and s.track_locked and not s.muted,
        })
        if r is None:
            return False
        t_x = ms(r)
        print(f"  upload committed at about {t_x:.2f} ms; tones {f_a:.2f} Hz (A), "
              f"{f_b:.2f} Hz (B)")
        w_eq = slice(_idx(t_x * 1e3 + 6000), _idx(g["G_EQ_T2_US"]))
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
    # dependencies when EQ_PARTS left them out (the board core is in rtl/system; the
    # MAX1000's EQ in max1000/rtl/eq)
    dirs = [root / "rtl" / part for part in
            ("common", "spdif", "asrc", "track", "eq", "system", "testgen")]
    for d in dirs + [root / "max1000" / "rtl" / "eq"]:
        have = lib.get_source_files(str(d / "*.vhd"), allow_empty=True)
        if not have:
            lib.add_source_files(d / "*.vhd")

    tb = lib.test_bench("tb_selftest")
    tb.test("default").add_config(
        name="44100Hz_+150ppm",
        generics=dict(G_FS_CODE=2, G_PPM=150, G_RUN_US=11000),
        post_check=_check(root, 2, 1, 0, 1))
    # The Cmod A7's clock plan D (90.624 MHz, 1888 clocks per output, 4 output bits per
    # clock): the host takes the divider from the record's clock (Status.out_div).
    tb.test("default").add_config(
        name="44100Hz_+150ppm_planD",
        generics=dict(G_FS_CODE=2, G_PPM=150, G_RUN_US=11000, G_PLAN_D=True),
        post_check=_check(root, 2, 1, 0, 1, clk_hz=90_624_000))
    tb.test("commands").add_config(
        name="44100Hz_to_96000Hz",
        generics=dict(G_FS_CODE=2, G_PPM=-150, G_CMD_RATE=5, G_RUN_US=12000),
        # ok: I, R; bad: checksum, Q, L, W, I 0, I 4, R 6, M, V; frames: all but the checksum
        post_check=_check(root, 5, 2, 9, 10))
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
    g_sn = dict(G_FS_CODE=2, G_PPM=150, G_SENSORS=True, G_SN_T1_US=3000, G_SN_T2_US=6000,
                G_RUN_US=9000)
    tb.test("sensors").add_config(
        name="44100Hz_two_packets", generics=g_sn, post_check=_check_sensors(root, g_sn))
    g_p = dict(G_FS_CODE=2, G_PPM=150, G_P_T1_US=4000, G_P_T2_US=5000, G_P_T3_US=6000,
               G_P_T4_US=9100, G_P_T5_US=11500, G_RUN_US=14000, G_F_INC=194783098)
    tb.test("ports").add_config(
        name="44100Hz_both_ports", generics=g_p,
        post_check=_check_ports(root, g_p))
    for m10 in (False, True):
        g_eq = dict(G_FS_CODE=2, G_PPM=150, G_EQ_T1_US=3000, G_EQ_T2_US=30000, G_RUN_US=36000,
                    G_EQ_M10=m10, G_EQ_STAGE_LOG2=3)
        tb.test("eq").add_config(
            name="44100Hz_upload_commit_bypass" + ("_m10" if m10 else "_a7"), generics=g_eq,
            pre_config=_eq_pre(g_eq), post_check=_check_eq(root, g_eq))
