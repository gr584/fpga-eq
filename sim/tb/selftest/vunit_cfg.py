"""VUnit configuration for tb_selftest (MAX1000 self-test core).

The self-test RTL lives in max1000/rtl/ (board-specific), so it is added here; the
parts it depends on (common, spdif, asrc, track, system) are added too when EQ_PARTS
left them out. The post_check decodes uart.txt with the host's own parser
(max1000/host/selftest_proto.py) and checks:

  * every byte belongs to a packet with a good CRC (the stream starts at reset), no
    audio sequence gaps, no FIFO drops/overflows, at least two status records;
  * final status: receiver and tracker locked, unmuted, rx rate = source rate,
    received channel-status fs code = the source's, no parity/coding errors, tracker
    period within 100 ppm of the NCO's exact period, command counters;
  * audio: the longest unmuted stereo run (and the mono-A run in `commands`) is the
    source sine: frequency = 48000 * k * ui_inc / 2^40 (+/-50 ppm), level within
    0.2 dB, sine-fit residual below -80 dBFS.
"""

import sys
from pathlib import Path

import numpy as np

from model import analysis as an

FS_OUT = 48000.0
SETTLE = 32            # outputs skipped at the start of a run
RESID_MAX = 2.0 ** 23 * 10 ** (-80 / 20)


def _proto(root: Path):
    host = str(root / "max1000" / "host")
    if host not in sys.path:
        sys.path.insert(0, host)
    import selftest_proto  # noqa: PLC0415
    return selftest_proto


def _sine_ok(pr, x: np.ndarray, k: int, st, ch: str) -> bool:
    x = x[SETTLE:].astype(float)
    if len(x) < 120:
        print(f"  {ch}: only {len(x)} samples")
        return False
    f_exp = FS_OUT * st.tone_cycles_per_output(k)
    f, amp, _, dc, res = an.sine_fit(x, FS_OUT, f0=f_exp)
    ppm = (f / f_exp - 1) * 1e6
    gain = 20 * np.log10(amp / pr.SINE_AMP)
    resid = float(np.max(np.abs(res)))
    print(f"  {ch}: {len(x)} samples, {f:.4f} Hz (expected {f_exp:.4f}, {ppm:+.1f} ppm), "
          f"level {gain:+.4f} dB re -1 dBFS, dc {dc:.1f}, max residual {resid:.0f} LSB")
    return abs(ppm) <= 50 and abs(gain) <= 0.2 and resid <= RESID_MAX


def _check(root: Path, test: str, code: int, n_cmd_ok: int, n_cmd_bad: int):
    def post(output_path: str) -> bool:
        pr = _proto(root)
        data = bytes(int(t) for t in (Path(output_path) / "uart.txt").read_text().split())
        p = pr.Parser()
        pk = p.feed(data)
        st = [x for x in pk if isinstance(x, pr.Status)]
        au = [x for x in pk if isinstance(x, pr.Audio)]
        print(f"{len(data)} bytes, {len(pk)} packets ({len(st)} status, {len(au)} audio), "
              f"crc errors {p.crc_errors}, bytes skipped {p.skipped}, left over {len(p.buf)}")
        ok = p.crc_errors == 0 and p.skipped == 0 and len(p.buf) < 110 and len(st) >= 2
        for s in st:
            print("  " + s.line())
        tr = pr.AudioTrack()
        for a in au:
            tr.add(a)
        print(f"audio: {tr.packets} packets, lost {tr.lost_packets}, muted {tr.muted_packets}, "
              f"runs {[(r[2], 16 * len(r[0])) for r in tr.runs]}")
        ok &= tr.lost_packets == 0
        s = st[-1]
        exp_per = s.expected_period()
        per_ppm = (s.period / 65536.0 / exp_per - 1) * 1e6
        fs = pr.RATE_HZ[code]
        checks = {
            "rx locked": s.rx_locked, "tracker locked": s.track_locked, "unmuted": not s.muted,
            "source rate": s.src_rate == code, "rx rate": s.rx_rate == code,
            "cs fs code": s.cs_fs_code == pr.CS_FS[fs],
            "no parity/coding errors": s.parity_err == 0 and s.frame_err == 0,
            "no drops/overflow": s.audio_drops == 0 and s.status_drops == 0 and s.fifo_ovf == 0,
            "period within 100 ppm": abs(per_ppm) <= 100,
            "commands": s.cmd_ok == n_cmd_ok and s.cmd_bad == n_cmd_bad,
            "version": s.version == 1 and s.clk_hz == 98_304_000,
        }
        for name, c in checks.items():
            if not c:
                print(f"  FAILED: {name}")
            ok &= bool(c)
        print(f"  period {s.period / 65536:.4f} clocks, NCO {exp_per:.4f} ({per_ppm:+.1f} ppm)")
        a, b = tr.longest(pr.T_STEREO)
        ok &= _sine_ok(pr, a, s.k_a, s, "stereo A")
        ok &= _sine_ok(pr, b, s.k_b, s, "stereo B")
        if test == "commands":
            am, _ = tr.longest(pr.T_MONO_A)
            ok &= len(am) > 0 and _sine_ok(pr, am, s.k_a, s, "mono A")
        return bool(ok)
    return post


def _check_robust(root: Path):
    """'robust': glitches concealed (coding errors, no unlock, no muted packet);
    non-audio channel status mutes (rx and tracker stay locked), PCM again unmutes."""
    def post(output_path: str) -> bool:
        pr = _proto(root)
        data = bytes(int(t) for t in (Path(output_path) / "uart.txt").read_text().split())
        p = pr.Parser()
        pk = p.feed(data)
        st = [x for x in pk if isinstance(x, pr.Status)]
        au = [x for x in pk if isinstance(x, pr.Audio)]
        ok = p.crc_errors == 0 and p.skipped == 0 and len(st) >= 4
        for s in st:
            print("  " + s.line())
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
        checks = {
            "final: locked, unmuted, CS bit 1 clear": s.rx_locked and s.track_locked
            and not s.muted and not (s.cs >> 1) & 1,
            "3 glitches -> 3..9 coding errors": 3 <= s.frame_err <= 9,
            "no unlocks": s.rx_unlocks == 0 and s.track_unlocks == 0,
            "commands": s.cmd_ok == 5 and s.cmd_bad == 0,
        }
        for name, c in checks.items():
            print(f"  {'ok' if c else 'FAILED'}: {name}")
            ok &= bool(c)
        return bool(ok)
    return post


def configure(vu, lib, root):
    root = Path(root)
    # dependencies (when EQ_PARTS left them out) and the board-specific self-test RTL
    for part in ("common", "spdif", "asrc", "track", "system"):
        d = root / "rtl" / part
        have = lib.get_source_files(str(d / "*.vhd"), allow_empty=True)
        if not have:
            lib.add_source_files(d / "*.vhd")
    for f in ("selftest_pkg.vhd", "selftest_sine_pkg.vhd", "selftest_uart.vhd", "selftest_core.vhd"):
        lib.add_source_file(root / "max1000" / "rtl" / f)

    tb = lib.test_bench("tb_selftest")
    tb.test("default").add_config(
        name="44100Hz_+150ppm",
        generics=dict(G_FS_CODE=2, G_PPM=150, G_RUN_US=11000),
        post_check=_check(root, "default", 2, 0, 0))
    tb.test("commands").add_config(
        name="44100Hz_to_96000Hz_mono",
        generics=dict(G_FS_CODE=2, G_PPM=-150, G_CMD_RATE=5, G_MONO_US=8000, G_RUN_US=12000),
        post_check=_check(root, "commands", 5, 2, 1))
    tb.test("robust").add_config(
        name="48000Hz_+100ppm_glitch_nonaudio",
        generics=dict(G_FS_CODE=3, G_PPM=100, G_GL_US=6000, G_NA_ON_US=8000,
                      G_NA_OFF_US=14000, G_RUN_US=22000),
        post_check=_check_robust(root))
