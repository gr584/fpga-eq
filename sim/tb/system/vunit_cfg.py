"""VUnit configurations for the end-to-end system testbench tb_eq_system.

S/PDIF source (testbench spdif_tx, own clock) -> eq_rx_asrc (98.304 MHz, the
simulation default; the _planD configurations: the Cmod A7's clock plan D at
90.624 MHz) -> logged output stream and spdif_o. The EQ in eq_rx_asrc (here with a FIR of
2 x 32 taps and D = 16, except in `fir_full`) stays on its dry tap after reset except in
the `eq` configurations, which upload one stage (a -6 dB peak at 1 kHz, Q 0.7) and a gain of
0.5 into both channels through the EQ commands and select the chain, and in the `fir` ones,
which put a FIR in front of that: there the expected level is the quantized filters'
response at the tone frequency (from model/eq_iir.py, fir_coef.py) instead of the source's,
and the analysis starts EQ_SETTLE outputs after the unmute: the unmute is a hard step (the
source's sine starts mid-wave), and the filters ring on it for a few dozen outputs, as any
filter would. `fir_full` has the board's FIR (8 x 1,024 taps, no delay after the reset) and a filter at 1,024. The post_check
analyses the logs (out.txt, spdif_o.txt); an output n belongs to the mute and lock state D
outputs before, and it is taken as valid from D outputs after the unmute on:

  * muting: every output that belongs to a muted input is zero (muted at the output it
    came in with and at the previous one: the EQ takes a sample some clocks after the
    ASRC computed it); output is muted before the first lock and after the line dies
    (unplug) or the rate changes;
  * after lock (+ SETTLE outputs): THD+N <= -90 dB per channel over 1024 outputs
    (384 after a replug / rate change), measured as the band-limited (20 Hz..20 kHz)
    residual of a sine fit (model.analysis.thdn_fit_db: nothing near the tone is
    hidden; analyze_tone's windowed figure, which excludes +/-375 Hz, is printed for
    reference); frequency = tone * (1 + ppm) (sine fit, +/-20 ppm), gain within 0.1 dB
    of the source, no clicks (sample-to-sample step <= the sine's maximum slope, and
    the sine-fit residual stays below -86 dBFS peak), no unlock;
  * non-PCM input (channel status bit 1, or IEC 61937 burst preambles): muted
    throughout although rx and tracker lock; after a switch to PCM it unmutes;
  * glitches (single coding violations): no mute and no unlock; the output deviates
    from the sine only within GLITCH_WIN outputs after each glitch;
  * spdif_o: decoded with model.spdif, it carries exactly the logged output stream
    (one output period later), V = U = 0, parity OK, channel status = consumer PCM
    48 kHz 24-bit.
"""

from pathlib import Path

import numpy as np

from model import analysis as an
from model import eq_iir
from model import fir_coef as fc
from model import spdif
from model.eq_fir import CHAIN, F0

FS_OUT = 48000.0                     # clk / 2048 at 98.304 MHz, clk / 1888 at 90.624 MHz
AMP = 10 ** (-1 / 20) * 8388607.0    # must match tb_eq_system.AMP
TONES = (1000.0, 997.0)              # channel A, B (nominal-fs units)
SETTLE = 32                          # outputs skipped after the lock before analysis
N_ANALYSE = 1024                     # outputs analysed (analyze_tone needs >= 1024)
N_SHORT = 384                        # shortest record for the sine-fit-only checks
THDN_LIMIT = -90.0
GAIN_TOL_DB = 0.1
FREQ_TOL_PPM = 20.0
RESID_MAX = 2.0 ** 23 * 10 ** (-86 / 20)   # max |sine-fit residual| (-86 dBFS peak)
GLITCH_WIN = 160                     # outputs after a glitch that may deviate
GLITCH_DEV_MAX = 2.0 ** 23 * 0.25    # ... by at most this much (concealment, not garbage)
# Channel status of eq_rx_asrc (bit k = CS bit k): copy OK, 48 kHz, 24-bit words.
CS_SYS = (1 << 2) | (1 << 25) | (1 << 32) | (1 << 33) | (1 << 35)

# Simulation gear schedule of asrc_track (fast); hardware uses 13 / 2.
FAST = dict(G_KP_LAST=10, G_DWELL_OFS=1)


D_SMALL = 16                         # tb_eq_system's G_FIR_D
FULL_FIR = dict(G_FIR_SEG_LOG2=10, G_FIR_SEGS=8, G_FIR_D=0)         # as on the board


def _load(out: Path, delay: int = D_SMALL):
    """The log, each output with the state (mute, locks, phase) `delay` outputs before it, when
    its input came in; raw: the outputs as they came."""
    d = np.loadtxt(out / "out.txt", dtype=np.int64, ndmin=2)
    k = len(d) - delay
    return dict(raw=(d[:, 0], d[:, 1]), a=d[delay:, 0], b=d[delay:, 1], mute=d[:k, 2],
                mute_prev=d[:k, 3], rxl=d[:k, 4], trk=d[:k, 5], phase=d[:k, 6], nonaudio=d[:k, 7])


# The `eq` and `fir` configurations: stage 0 of both channels and the gain word, and the FIR.
EQ_FILE = "eq_upload.txt"
FIR_TAIL = 512
EQ_SETTLE = 200      # outputs skipped after the unmute (pole radius 0.876: 0.876^200 ~ 3e-12)


def _eq_channel():
    m = eq_iir
    return m.ChannelEq([m.stage_words(m.peak(1000.0, 0.7, -6.0))], m.gain_word(0.5))


def _fir_taps(delay: int):
    """(taps, scale) of the `fir` configurations: main peak at `delay`; it ends FIR_TAIL taps
    later at most, so that it has settled when the analysis begins."""
    h = fc.example_filter(min(4 * delay, delay + FIR_TAIL), delay)
    s = fc.scale(h)
    return fc.quantize(h, s), s


def _eq_gain(f: float, fir_delay: int = 0) -> float:
    """Linear gain at f of the `eq` configuration's EQ, or of the FIR and it (quantized words,
    exact)."""
    if fir_delay:
        return _eq_gain(f) * float(abs(fc.fir_response(_fir_taps(fir_delay)[0], [f])[0]))
    from scipy.signal import freqz
    m = eq_iir
    ch = _eq_channel()
    bq = m.words_biquad(ch.stages[0])
    _, h = freqz(bq.b, bq.a, worN=[f], fs=FS_OUT)
    return float(abs(h[0])) * ch.gain / m.UNITY_GAIN


def _eq_pre(fir_delay: int = 0, n_taps: int = 64):
    """Writes the commands for tb_eq_system's p_eq: a FIR upload into F0 if fir_delay is given,
    the EQ with clear, and the chain tap."""
    def pre(output_path: str) -> bool:
        m = eq_iir
        cmds = []
        path = (0, 0, 0)
        if fir_delay:
            t, _ = _fir_taps(fir_delay)
            w = fc.fir_image(t, t, n_taps)
            cmds += [("H", 0), *(("J", x) for x in w), ("Z", fc.fir_crc(0, w))]
            path = (F0, fir_delay, fir_delay)
        img = m.bank_image(_eq_channel(), _eq_channel(), path=path)
        cmds += [("A", m.start_data(clear=True)), *(("D", x) for x in img), ("X", m.bank_crc(img)),
                 ("Y", fc.tap_data(CHAIN))]
        (Path(output_path) / EQ_FILE).write_text("".join(
            f"{ord(c)} {x - (1 << 32) if x & 0x80000000 else x}\n" for c, x in cmds))
        return True
    return pre


def _check_tone(y: np.ndarray, ch: str, f_exp: float, n_click: int, g: float = 1.0) -> bool:
    """Tone checks on one channel; y = unmuted outputs from the first one after lock;
    g = the EQ's linear gain at f_exp (the expected level is the source's times g)."""
    ok = True
    seg = y[SETTLE:SETTLE + N_ANALYSE].astype(float)
    if len(seg) < N_SHORT:
        print(f"  {ch}: only {len(seg)} outputs to analyse (need {N_SHORT})")
        return False
    # THD+N from the band-limited sine-fit residual (any record length); the windowed
    # analyze_tone figure (blind to +/-8 bins around the tone) only for reference.
    thdn = an.thdn_fit_db(seg, FS_OUT, f0=f_exp)
    r = an.analyze_tone(seg, FS_OUT) if len(seg) >= N_ANALYSE else None
    f, amp, _, dc, _ = an.sine_fit(seg, FS_OUT, f0=f_exp)
    gain_db = 20 * np.log10(amp / (AMP * g))
    ferr_ppm = (f / f_exp - 1) * 1e6
    # clicks: from the 2nd unmuted output on (the first one steps up from the mute)
    yc = y[1:n_click].astype(float)
    step = np.max(np.abs(np.diff(yc))) if len(yc) > 1 else 0.0
    slope = AMP * g * 2 * np.pi * f_exp / FS_OUT
    # residual of a sine fit over everything after the first SETTLE outputs
    yr = y[SETTLE:n_click].astype(float)
    _, _, _, _, res_all = an.sine_fit(yr, FS_OUT, f0=f_exp)
    resid = float(np.max(np.abs(res_all)))
    thd = (f"THD+N {thdn:.1f} dB over {len(seg)} outputs (limit {THDN_LIMIT})"
           + (f" [windowed {r.thdn_db:.1f} dB, SNR {r.snr_db:.1f} dB]" if r else ""))
    print(f"  {ch}: {thd}, "
          f"freq {f:.4f} Hz (expected {f_exp:.4f}, {ferr_ppm:+.1f} ppm), gain {gain_db:+.4f} dB"
          + (f" re the EQ's {20 * np.log10(g):+.3f} dB" if g != 1.0 else "") + ", "
          f"dc {dc:.1f}, max step {step:.0f} (sine max slope {slope:.0f}), "
          f"max fit residual {resid:.0f} LSB over {len(yr)} outputs")
    ok &= thdn <= THDN_LIMIT
    ok &= abs(ferr_ppm) <= FREQ_TOL_PPM
    ok &= abs(gain_db) <= GAIN_TOL_DB
    ok &= step <= slope * 1.01 + 16
    ok &= resid <= RESID_MAX
    return bool(ok)


def _check_spdif_out(out: Path, d: dict) -> bool:
    """Decode the logged spdif_o and compare it with the logged output stream."""
    rows = [ln.strip() for ln in (out / "spdif_o.txt").read_text().splitlines() if ln.strip()]
    levels = np.frombuffer("".join(rows).encode(), dtype=np.uint8) - ord("0")
    try:
        sub = spdif.decode(levels)
    except ValueError as e:
        print(f"  spdif_o: decode error: {e}")
        return False
    if len(sub) < 2 * 400:
        print(f"  spdif_o: only {len(sub)} subframes decoded")
        return False
    # Pair into frames starting at the first channel-A subframe.
    i0 = next(i for i, s in enumerate(sub) if s.preamble in "ZX")
    fr = [(sub[i], sub[i + 1]) for i in range(i0, len(sub) - 1, 2)]
    ok = True
    if any(b.preamble != "Y" for _, b in fr):
        print("  spdif_o: channel B subframe without a Y preamble")
        ok = False
    if any(s.v or s.u or not s.parity_ok for pair in fr for s in pair):
        print("  spdif_o: V/U set or parity error")
        ok = False
    # Channel status over every complete block.
    z = [k for k, (a, _) in enumerate(fr) if a.preamble == "Z"]
    nblk = 0
    for k in z:
        if k + 192 > len(fr):
            break
        if any(fr[j][0].preamble != "X" for j in range(k + 1, k + 192)):
            print(f"  spdif_o: bad preamble order in block at frame {k}")
            ok = False
        for ch in (0, 1):
            cs = sum(fr[k + j][ch].c << j for j in range(192))
            if cs != CS_SYS:
                print(f"  spdif_o: channel status {cs:#x} != {CS_SYS:#x}")
                ok = False
        nblk += 1
    if nblk == 0:
        print("  spdif_o: no complete channel-status block")
        ok = False
    # Samples: the tx stream must equal the logged output stream, shifted by a fixed
    # number of frames (the tx takes the newest output at its next frame start).
    sa = np.array([a.sample for a, _ in fr], dtype=np.int64)
    sb = np.array([b.sample for _, b in fr], dtype=np.int64)
    ya, yb = d["raw"]
    nz = np.flatnonzero(ya)
    if len(nz) == 0:
        print("  spdif_o: output stream is all zeros")
        return False
    best = None
    for off in range(-3, 4):
        lo = max(0, -off)
        hi = min(len(sa), len(ya) - off)
        if hi - lo < len(sa) // 2:
            continue
        if np.array_equal(sa[lo:hi], ya[lo + off:hi + off]) and np.array_equal(sb[lo:hi], yb[lo + off:hi + off]):
            best = (off, hi - lo)
            break
    if best is None:
        print(f"  spdif_o: decoded samples ({len(sa)} frames) do not match the output stream")
        ok = False
    else:
        print(f"  spdif_o: {len(fr)} frames decoded, {nblk} channel-status blocks OK, "
              f"{best[1]} frames equal to the output stream (tx frame i = output i{best[0]:+d})")
    return ok


def _check(test: str, ppm_last: float, eq: bool = False, fir: bool = False, delay: int = D_SMALL):
    def post(output_path: str) -> bool:
        out = Path(output_path)
        d = _load(out, delay)
        n = len(d["a"])
        ok = True
        live = (d["rxl"] == 1) & (d["trk"] == 1) & (d["mute"] == 0)
        # 1) muted outputs are zero
        # mute at this output's clock and at the previous output: the log line comes some
        # hundred clocks after the EQ took the sample, so a mute that starts in between is
        # logged with a sample taken before it (one output of grace)
        mp = np.concatenate([[1], d["mute"][:-1]])
        m = (d["mute"] == 1) & (d["mute_prev"] == 1) & (mp == 1)
        if fir:         # it answers before its main peak: silence until the first input
            k = int(np.argmax(live))
            m[k:] = False
            bad = np.flatnonzero((d["raw"][0][:k] != 0) | (d["raw"][1][:k] != 0))
        else:
            bad = np.flatnonzero(m & ((d["a"] != 0) | (d["b"] != 0)))
        print(f"{n} outputs logged, {int(m.sum())} muted, {len(bad)} muted but non-zero")
        ok &= len(bad) == 0
        # 2) muted until the first lock
        first = int(np.argmax(live)) if live.any() else n
        if first == 0 or first == n:
            print(f"first unmuted output at {first}: expected a muted start, then lock")
            ok = False
        if not fir:
            ok &= bool(np.all(d["a"][:first] == 0) and np.all(d["b"][:first] == 0))
        # 3) the analysed stretch: from the last lock (phase 0 for tone, 2 otherwise)
        ph = 0 if test == "tone" else 2
        sel = np.flatnonzero((d["phase"] == ph) & live)
        if test == "src_switch":
            early = (d["phase"] < 2) & (d["rxl"] == 1)
            print(f"phases 0/1 (non-PCM source): {int(early.sum())} outputs with rx locked, "
                  f"{int((early & (d['mute'] == 0)).sum())} unmuted, "
                  f"{int((early & (d['trk'] == 1)).sum())} with the tracker locked")
            ok &= not bool(np.any(early & (d["mute"] == 0)))
            ok &= bool(np.any(early & (d["trk"] == 1)))
        if test not in ("tone", "src_switch"):
            # the line was dead / switched rate: muted for a while in phase 1
            p1 = d["phase"] == 1
            dead = p1 & (d["mute"] == 1)
            print(f"phase 1: {int(p1.sum())} outputs, {int(dead.sum())} muted, "
                  f"rx unlocked in {int((p1 & (d['rxl'] == 0)).sum())}")
            # muted within 2 outputs (~42 us) of the event and for the rest of phase 1
            idx1 = np.flatnonzero(p1)
            ok &= len(idx1) >= 10 and bool(np.all(d["mute"][idx1[2:]] == 1))
        if test != "tone":
            # phase 2: line back (unplug), relocked (rate_change) or PCM (src_switch);
            # analysed from its first live output (muted zeros before it: check 1)
            p2 = np.flatnonzero(d["phase"] == 2)
            if len(p2) == 0:
                print("no phase-2 outputs")
                return False
        if len(sel) == 0:
            print("no unmuted outputs in the analysed phase")
            return False
        k0 = int(sel[0])
        # stays locked and unmuted until the end once locked
        tail = slice(k0, n)
        if not np.all(live[tail]):
            print(f"unlocked or muted again after the lock at output {k0} "
                  f"(first at {k0 + int(np.argmin(live[tail]))})")
            ok = False
        if eq:
            settle = FIR_TAIL + EQ_SETTLE if delay >= FIR_TAIL else EQ_SETTLE
            k0 += settle
            print(f"EQ: analysis from output {k0}, {settle} outputs after the unmute")
        print(f"analysed lock at output {k0}; {n - k0} outputs after it")
        for ch, key, f0 in (("A", "a", TONES[0]), ("B", "b", TONES[1])):
            f_exp = f0 * (1 + ppm_last * 1e-6)
            ok &= _check_tone(d[key][k0:], ch, f_exp, n - k0, _eq_gain(f_exp, delay if fir else 0) if eq else 1.0)
        ok &= _check_spdif_out(out, d)
        return bool(ok)
    return post


def _check_nonpcm(output_path: str) -> bool:
    """Non-PCM input: everything after rx lock muted and zero, although the tracker locks."""
    d = _load(Path(output_path))
    n = len(d["a"])
    rx = np.flatnonzero(d["rxl"] == 1)
    if len(rx) == 0:
        print("rx never locked")
        return False
    k = int(rx[0])
    seg = slice(k, n)
    unmuted = int(np.sum(d["mute"][seg] == 0))
    nonzero = int(np.sum((d["a"][seg] != 0) | (d["b"][seg] != 0)))
    trk = int(np.sum(d["trk"][seg] == 1))
    print(f"{n} outputs; rx locked from output {k}: {n - k} outputs after it, {unmuted} "
          f"unmuted, {nonzero} non-zero, tracker locked in {trk}, nonaudio flagged in "
          f"{int(np.sum(d['nonaudio'][seg] == 1))}")
    ok = unmuted == 0 and nonzero == 0 and bool(np.all(d["mute"] == 1))
    ok &= trk >= 100                      # the mute is the non-PCM check, not the tracker
    ok &= bool(np.all(d["nonaudio"][seg] == 1))
    ok &= bool(np.all(d["rxl"][seg] == 1))
    return bool(ok)


def _masked_fit_resid(y: np.ndarray, f: float, keep: np.ndarray) -> np.ndarray:
    """Residual of y against a sine of known frequency f, fitted on the points `keep`."""
    nn = np.arange(len(y))
    w = 2 * np.pi * f / FS_OUT
    m = np.column_stack([np.cos(w * nn), np.sin(w * nn), np.ones(len(y))])
    coef, *_ = np.linalg.lstsq(m[keep], y[keep], rcond=None)
    return y - m @ coef


def _check_glitch(ppm: float):
    def post(output_path: str) -> bool:
        out = Path(output_path)
        d = _load(out)
        n = len(d["a"])
        live = (d["rxl"] == 1) & (d["trk"] == 1) & (d["mute"] == 0)
        if not live.any():
            print("never locked")
            return False
        k0 = int(np.argmax(live))
        ok = True
        if not np.all(live[k0:]):
            bad = np.flatnonzero(~live[k0:]) + k0
            print(f"muted / unlocked after the lock: {len(bad)} outputs (first at {bad[0]}, "
                  f"phase {d['phase'][bad[0]]})")
            ok = False
        glitches = [int(np.argmax(d["phase"] == k)) for k in range(1, int(d["phase"].max()) + 1)]
        print(f"lock at output {k0}; glitches at outputs {glitches}; {n} outputs")
        win = np.zeros(n, bool)
        for g in glitches:
            win[g:g + GLITCH_WIN] = True
        s0 = k0 + SETTLE
        for ch, key, f0 in (("A", "a", TONES[0]), ("B", "b", TONES[1])):
            f_exp = f0 * (1 + ppm * 1e-6)
            y = d[key][s0:].astype(float)
            keep = ~win[s0:]
            res = _masked_fit_resid(y, f_exp, keep)
            out_max = float(np.max(np.abs(res[keep])))
            dev, span = [], []
            for g in glitches:
                r = np.abs(res[g - s0:g - s0 + GLITCH_WIN])
                dev.append(float(r.max()))
                hit = np.flatnonzero(r > RESID_MAX)
                span.append(int(hit[-1] - hit[0] + 1) if len(hit) else 0)
            print(f"  {ch}: residual outside the glitch windows max {out_max:.0f} LSB "
                  f"(limit {RESID_MAX:.0f}); per glitch: max deviation "
                  f"{', '.join(f'{v:.0f}' for v in dev)} LSB, above the limit over {span} outputs")
            ok &= out_max <= RESID_MAX
            ok &= max(dev) <= GLITCH_DEV_MAX
            # after the last window: the full tone checks
            t0 = glitches[-1] + GLITCH_WIN
            ok &= _check_tone(d[key][t0 - SETTLE:], ch, f_exp, n - t0 + SETTLE)
        ok &= _check_spdif_out(out, d)
        return bool(ok)
    return post


def configure(vu, lib, root):
    tb = lib.test_bench("tb_eq_system")
    # Run time (GHDL mcode ~0.27 ms of signal per second): lock 3-5 ms + 1064 outputs
    # (22 ms) -> 100-125 s per tone test (88.2/96 kHz slowest); NVC ~10 s.
    n_out = SETTLE + N_ANALYSE + 8 + D_SMALL
    n_short = SETTLE + N_SHORT + 8 + D_SMALL
    # +/-200 ppm at every rate; 96 kHz also at 0 ppm (exactly 1024 clocks per input
    # sample: the timestamp rounding error is constant, the tracker's worst case).
    for fs, ppm in ((44100, 200), (44100, -200), (48000, 200), (48000, -200),
                    (32000, 200), (32000, -200), (88200, 200), (96000, -200), (96000, 0)):
        tb.test("tone").add_config(
            name=f"{fs}Hz_{ppm:+d}ppm",
            generics=dict(G_FS_HZ=fs, G_PPM=ppm, G_N_OUT=n_out, **FAST),
            post_check=_check("tone", ppm))
    # The hardware gear schedule (eq_rx_asrc defaults, as built for the Cmod A7): lock
    # takes ~2 ms longer; the analysis then runs in gears kp 6..8 instead of 6..10.
    tb.test("tone").add_config(
        name="44100Hz_+200ppm_hw_gears",
        generics=dict(G_FS_HZ=44100, G_PPM=200, G_N_OUT=n_out, G_KP_LAST=13, G_DWELL_OFS=2),
        post_check=_check("tone", 200))
    # The EQ in the path: one stage and the gain word uploaded (see the module
    # docstring).
    tb.test("tone").add_config(
        name="48000Hz_+200ppm_eq",
        generics=dict(G_FS_HZ=48000, G_PPM=200, G_N_OUT=n_out + EQ_SETTLE, **FAST,
                      G_EQ_FILE=EQ_FILE),
        pre_config=_eq_pre(),
        post_check=_check("tone", 200, eq=True))
    # The FIR in front of it, small and as on the board (clock plan D, 8 x 1,024 taps).
    tb.test("tone").add_config(
        name="48000Hz_+200ppm_fir",
        generics=dict(G_FS_HZ=48000, G_PPM=200, G_N_OUT=n_out + EQ_SETTLE, **FAST,
                      G_EQ_FILE=EQ_FILE),
        pre_config=_eq_pre(D_SMALL),
        post_check=_check("tone", 200, eq=True, fir=True))
    d_full = 1024                       # the filter's peak
    tb.test("tone").add_config(
        name="44100Hz_-200ppm_fir_full_planD",
        generics=dict(G_FS_HZ=44100, G_PPM=-200, G_N_OUT=SETTLE + N_SHORT + 8 + d_full + FIR_TAIL + EQ_SETTLE,
                      G_EQ_FILE=EQ_FILE, G_PLAN_D=True, **FULL_FIR, **FAST),
        pre_config=_eq_pre(d_full, 8192),
        post_check=_check("tone", -200, eq=True, fir=True, delay=d_full))
    tb.test("unplug").add_config(
        name="48000Hz_+100ppm",
        generics=dict(G_FS_HZ=48000, G_PPM=100, G_N_OUT=n_short, **FAST),
        post_check=_check("unplug", 100))
    tb.test("rate_change").add_config(
        name="96000Hz_to_44100Hz",
        generics=dict(G_FS_HZ=96000, G_PPM=-150, G_FS2_HZ=44100, G_PPM2=150, G_N_OUT=n_short, **FAST),
        post_check=_check("rate_change", 150))
    # Optical-receiver distortion on the input (PLR135 worst case: 25 ns pulse-width
    # distortion, 15 ns p-p jitter; the FCR684205R in use: 20 ns, 10 ns): full THD+N at 96 kHz.
    tb.test("tone").add_config(
        name="96000Hz_+200ppm_pwd25ns_jit7500ps",
        generics=dict(G_FS_HZ=96000, G_PPM=200, G_N_OUT=n_out, G_DCD_PS=25000, G_JIT_PS=7500,
                      **FAST),
        post_check=_check("tone", 200))
    # Non-PCM inputs stay muted although rx and tracker lock (~12 ms after rx lock).
    tb.test("nonpcm").add_config(
        name="48000Hz_cs_nonaudio",
        generics=dict(G_FS_HZ=48000, G_PPM=100, G_SRC_MODE=1, G_N_OUT=600, **FAST),
        post_check=_check_nonpcm)
    tb.test("nonpcm").add_config(
        name="44100Hz_iec61937_bursts_cs_pcm",
        generics=dict(G_FS_HZ=44100, G_PPM=-100, G_SRC_MODE=2, G_N_OUT=600, **FAST),
        post_check=_check_nonpcm)
    tb.test("src_switch").add_config(
        name="48000Hz_nonaudio_to_pcm",
        generics=dict(G_FS_HZ=48000, G_PPM=150, G_SRC_MODE=1, G_SRC2_MODE=0, G_N_OUT=n_short,
                      **FAST),
        post_check=_check("src_switch", 150))
    # Single glitches (one coding violation each) while locked: concealed, no mute.
    tb.test("glitch").add_config(
        name="44100Hz_+100ppm_hw_gears",
        generics=dict(G_FS_HZ=44100, G_PPM=100, G_N_OUT=n_short, G_KP_LAST=13, G_DWELL_OFS=2),
        post_check=_check_glitch(100))
    tb.test("glitch").add_config(
        name="96000Hz_-200ppm_pwd20ns_jit5000ps",
        generics=dict(G_FS_HZ=96000, G_PPM=-200, G_N_OUT=n_short, G_DCD_PS=20000,
                      G_JIT_PS=5000, **FAST),
        post_check=_check_glitch(-200))
    tb.test("glitch").add_config(
        name="32000Hz_+200ppm",
        generics=dict(G_FS_HZ=32000, G_PPM=200, G_N_OUT=n_short, **FAST),
        post_check=_check_glitch(200))
    tb.test("rate_change").add_config(
        name="44100Hz_to_32000Hz",
        generics=dict(G_FS_HZ=44100, G_PPM=200, G_FS2_HZ=32000, G_PPM2=-200, G_N_OUT=n_short, **FAST),
        post_check=_check("rate_change", -200))
    # The Cmod A7's clock plan D (G_PLAN_D: 90.624 MHz, 1888 clocks per output, four
    # output bits per clock, a UI of 59 bits; the testbench checks every run of the
    # output's bit stream): the rate extremes for the receiver (96 kHz: 7.4 clocks per
    # UI, with the optical receiver's distortion) and the tracker (32 kHz: 2832 clocks
    # per input sample), a rate change, a glitch and the EQ.
    for fs, ppm in ((44100, 200), (32000, -200)):
        tb.test("tone").add_config(
            name=f"{fs}Hz_{ppm:+d}ppm_planD",
            generics=dict(G_FS_HZ=fs, G_PPM=ppm, G_N_OUT=n_out, G_PLAN_D=True, **FAST),
            post_check=_check("tone", ppm))
    tb.test("tone").add_config(
        name="96000Hz_+200ppm_pwd25ns_jit7500ps_planD",
        generics=dict(G_FS_HZ=96000, G_PPM=200, G_N_OUT=n_out, G_DCD_PS=25000, G_JIT_PS=7500,
                      G_PLAN_D=True, **FAST),
        post_check=_check("tone", 200))
    tb.test("tone").add_config(
        name="48000Hz_+200ppm_eq_planD",
        generics=dict(G_FS_HZ=48000, G_PPM=200, G_N_OUT=n_out + EQ_SETTLE, **FAST,
                      G_EQ_FILE=EQ_FILE, G_PLAN_D=True),
        pre_config=_eq_pre(),
        post_check=_check("tone", 200, eq=True))
    tb.test("rate_change").add_config(
        name="96000Hz_to_44100Hz_planD",
        generics=dict(G_FS_HZ=96000, G_PPM=-150, G_FS2_HZ=44100, G_PPM2=150, G_N_OUT=n_short,
                      G_PLAN_D=True, **FAST),
        post_check=_check("rate_change", 150))
    tb.test("glitch").add_config(
        name="96000Hz_-200ppm_pwd20ns_jit5000ps_planD",
        generics=dict(G_FS_HZ=96000, G_PPM=-200, G_N_OUT=n_short, G_DCD_PS=20000,
                      G_JIT_PS=5000, G_PLAN_D=True, **FAST),
        post_check=_check_glitch(-200))
