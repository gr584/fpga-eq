"""VUnit configuration for tb_selftest (MAX1000 board core: input selector, test
generator, receiver + ASRC, UART link).

The board RTL lives in max1000/rtl/ (board-specific), so it is added here; the parts it
depends on (common, spdif, asrc, track, system, testgen) are added too when EQ_PARTS
left them out. The post_check decodes uart.txt with the host's own parser
(max1000/host/selftest_proto.py) and checks:

  * every byte belongs to a packet with a good CRC (the stream starts at reset), no
    audio sequence gaps, no FIFO drops/overflows, at least two status records, status
    format version 2;
  * final status: receiver and tracker locked, unmuted, rx rate = source rate,
    received channel-status fs code = the source's, no parity/coding errors, tracker
    period within 100 ppm of the NCO's exact period, command counters, selected input;
  * audio: the longest unmuted stereo run (and the mono-A run in `commands`) is the
    source sine: frequency = 48000 * k * ui_inc / 2^40 (+/-50 ppm), level within
    0.2 dB, sine-fit residual below -80 dBFS;
  * `inputs`: status records per input window, activity bits, unlocks, each input's tone;
  * `generator`: commanded sine (frequency, level), routing, silence, sweep-start flags
    and the sweep counter, white noise level, final generator settings.
"""

import sys
from pathlib import Path

import numpy as np

from model import analysis as an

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


def _load(root: Path, output_path: str):
    pr = _proto(root)
    data = bytes(int(t) for t in (Path(output_path) / "uart.txt").read_text().split())
    p = pr.Parser()
    pk = p.feed(data)
    st = [x for x in pk if isinstance(x, pr.Status)]
    au = [x for x in pk if isinstance(x, pr.Audio)]
    print(f"{len(data)} bytes, {len(pk)} packets ({len(st)} status, {len(au)} audio), "
          f"crc errors {p.crc_errors}, bytes skipped {p.skipped}, left over {len(p.buf)}")
    ok = (p.crc_errors == 0 and p.skipped == 0 and len(p.buf) < 110 and len(st) >= 2
          and all(s.version == 2 and s.clk_hz == CLK_HZ for s in st))
    for s in st:
        print("  " + s.line())
    return pr, st, au, ok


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


def _check(root: Path, test: str, code: int, n_cmd_ok: int, n_cmd_bad: int):
    def post(output_path: str) -> bool:
        from model import testgen_tables as tt  # noqa: PLC0415
        pr, st, au, ok = _load(root, output_path)
        tr = pr.AudioTrack()
        for a in au:
            tr.add(a)
        print(f"audio: {tr.packets} packets, lost {tr.lost_packets}, muted {tr.muted_packets}, "
              f"runs {[(r[2], r[3], 16 * len(r[0])) for r in tr.runs]}")
        ok &= tr.lost_packets == 0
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
            "no drops/overflow": s.audio_drops == 0 and s.status_drops == 0 and s.fifo_ovf == 0,
            "period within 100 ppm": abs(per_ppm) <= 100,
            f"commands {n_cmd_ok} ok / {n_cmd_bad} bad": s.cmd_ok == n_cmd_ok and s.cmd_bad == n_cmd_bad,
            "input 3, no activity on J6-1/J6-7": s.input_sel == 3 and not s.act1 and not s.act2,
            "generator: dual sine, 0 dB, both channels": s.wave == 0 and s.atten == 0
            and s.route_a and s.route_b,
            "generator k_a/k_b = the rate's": s.k_a == d["k_a"] and s.k_b == d["k_b"],
        })
        print(f"  period {s.period / 65536:.4f} clocks, NCO {exp_per:.4f} ({per_ppm:+.1f} ppm)")
        a, b = tr.longest(pr.T_STEREO)
        ok &= _tone_ok(pr, a, s.tone_cycles_per_output(s.k_a), "stereo A")
        ok &= _tone_ok(pr, b, s.tone_cycles_per_output(s.k_b), "stereo B")
        if test == "commands":
            am, _ = tr.longest(pr.T_MONO_A)
            ok &= len(am) > 0 and _tone_ok(pr, am, s.tone_cycles_per_output(s.k_a), "mono A")
        return bool(ok)
    return post


def _check_robust(root: Path):
    """'robust': glitches concealed (coding errors, no unlock, no muted packet);
    non-audio channel status mutes (rx and tracker stay locked), PCM again unmutes."""
    def post(output_path: str) -> bool:
        pr, st, au, ok = _load(root, output_path)
        ok &= len(st) >= 4
        # audio packets in order: unmuted (glitches included), then one muted stretch
        # (non-audio), then unmuted again
        flags = "".join("m" if (a.muted or not (a.rx_locked and a.track_locked)) else "u"
                        for a in au)
        first_u = flags.find("u")
        runs = []
        for c in flags[first_u:]:
            if not runs or runs[-1][0] != c:
                runs.append([c, 0])
            runs[-1][1] += 1
        print(f"audio packets after the first unmuted one: {[(c, n) for c, n in runs]}")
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
        pr, st, au, ok = _load(root, output_path)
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
            "no parity errors, no drops": s.parity_err == 0 and s.audio_drops == 0
            and s.status_drops == 0 and s.fifo_ovf == 0,
        })
        tr = pr.AudioTrack()
        for a in au:
            tr.add(a)
        print(f"audio: {tr.packets} packets, lost {tr.lost_packets}, muted {tr.muted_packets}, "
              f"runs {[(r[2], r[3], 16 * len(r[0])) for r in tr.runs]}")
        ok &= tr.lost_packets == 0
        gen = [x for x in st if x.input_sel == 3 and x.rx_locked][-1:]
        for n, cyc_a, cyc_b in (
                (1, *[g["G_IN1_K"] * _nco_inc(RATE_FS[g["G_IN1_CODE"]], g["G_IN1_PPM"]) / 2 ** 40] * 2),
                (2, *[g["G_IN2_K"] * _nco_inc(RATE_FS[g["G_IN2_CODE"]], g["G_IN2_PPM"]) / 2 ** 40] * 2),
                (3, gen[0].tone_cycles_per_output(gen[0].k_a) if gen else 0.0,
                 gen[0].tone_cycles_per_output(gen[0].k_b) if gen else 0.0)):
            a, b = tr.longest(pr.T_STEREO, input_sel=n)
            ok &= _tone_ok(pr, a, cyc_a, f"input {n} A")
            ok &= _tone_ok(pr, b, cyc_b, f"input {n} B")
        return bool(ok)
    return post


def _check_generator(root: Path, g: dict):
    """'generator': windows of the output (sample n = output n since reset), each starting
    2.5 ms after its command and ending at the next command. (Measured in this test: a
    command shows at the output after about 0.4 ms and the ASRC's transient, its FIR
    length, lasts until about 1.9 ms after the command at 44.1 kHz.)"""
    def post(output_path: str) -> bool:
        pr, st, au, ok = _load(root, output_path)
        seqs = [a.seq for a in au]
        gaps = sum(((b - a - 1) & 0xFF) for a, b in zip(seqs, seqs[1:]))
        ok &= gaps == 0 and all(a.kind == pr.T_STEREO for a in au)
        # audio packet i (in order) holds outputs 16 i .. 16 i + 15
        a_all = np.concatenate([a.a for a in au]).astype(float)
        b_all = np.concatenate([a.b for a in au]).astype(float)
        mut = np.repeat([a.muted or not (a.rx_locked and a.track_locked) for a in au], 16)

        def idx(us):
            return int(us * 1e-6 * FS_OUT)

        def window(t_cmd, t_next):
            i0, i1 = idx(t_cmd + DELAY_US), idx(t_next)
            return slice(i0, i1)

        s = st[-1]
        cyc = s.inc_cycles_per_output(g["G_F_INC"])
        att = -6.0      # 'L' 6: -6 dB re SINE_AMP = -7 dBFS (white noise: -10.8 - 6 dBFS)
        w_sine = window(g["G_T_SINE_US"], g["G_T_SIL_US"])        # A: sine until K 3 / W 5
        w_sine_b = window(g["G_T_SINE_US"], g["G_T_K1_US"])       # B: until K 1
        w_k1 = window(g["G_T_K1_US"], g["G_T_SIL_US"])
        w_sil = window(g["G_T_SIL_US"], g["G_T_SWP_US"])
        w_wht = window(g["G_T_WHT_US"], g["G_RUN_US"] - 300)
        print(f"windows (outputs): sine A {w_sine}, sine B {w_sine_b}, K 1 {w_k1}, "
              f"silence {w_sil}, white {w_wht}")
        ok &= not mut[w_sine].any() and not mut[w_sil].any() and not mut[w_wht].any()
        ok &= _tone_ok(pr, a_all[w_sine], cyc, "sine A", att, settle=0, min_n=60)
        ok &= _tone_ok(pr, b_all[w_sine_b], cyc, "sine B", att, settle=0, min_n=40)
        same = np.array_equal(a_all[w_sine_b], b_all[w_sine_b])
        # sweep: flags between the sweep command and the white-noise command
        p0, p1 = idx(g["G_T_SWP_US"]) // 16, idx(g["G_T_WHT_US"]) // 16
        starts = [16 * i for i in range(p0, min(p1, len(au))) if au[i].sweep_start]
        n_frames = -(-((g["G_SW_HI"] - g["G_SW_LO"]) << 24) // (2 ** 24 - 1))
        spacing = n_frames * 2.0 ** 28 / s.ui_inc
        dist = list(np.diff(starts))
        before = [x for x in st if x.out_count <= idx(g["G_T_SWP_US"])]
        n0 = before[-1].sw_count if before else 0
        n_all = sum(1 for a in au if a.sweep_start)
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


def configure(vu, lib, root):
    root = Path(root)
    # dependencies (when EQ_PARTS left them out) and the board-specific RTL
    for part in ("common", "spdif", "asrc", "track", "system", "testgen"):
        d = root / "rtl" / part
        have = lib.get_source_files(str(d / "*.vhd"), allow_empty=True)
        if not have:
            lib.add_source_files(d / "*.vhd")
    for f in ("selftest_pkg.vhd", "selftest_uart.vhd", "max1000_core.vhd"):
        lib.add_source_file(root / "max1000" / "rtl" / f)

    tb = lib.test_bench("tb_selftest")
    tb.test("default").add_config(
        name="44100Hz_+150ppm",
        generics=dict(G_FS_CODE=2, G_PPM=150, G_RUN_US=11000),
        post_check=_check(root, "default", 2, 1, 0))
    tb.test("commands").add_config(
        name="44100Hz_to_96000Hz_mono",
        generics=dict(G_FS_CODE=2, G_PPM=-150, G_CMD_RATE=5, G_MONO_US=8000, G_RUN_US=12000),
        post_check=_check(root, "commands", 5, 3, 7))   # bad: checksum, Q, L, W, I 0, I 4, R 6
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
