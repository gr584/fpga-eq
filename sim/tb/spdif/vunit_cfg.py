"""VUnit configuration for the S/PDIF receiver / transmitter testbenches."""

from pathlib import Path

RATES = (32000, 44100, 48000, 88200, 96000)

# Must match tb_spdif_pkg.TB_CS and tb_spdif_tx.CS2 (bit k of the int = CS bit k).
TB_CS = 0xA53C0F96C1
CS2 = 0x0FEDCBA987
CS2_FROM_FRAME = 100   # tb changes cs_bits while frame 100 is sent: block 1 carries CS2


def tx_post_check(output_path: str) -> bool:
    """Decode the recorded tx stream with model/spdif.py and compare with the encoder."""
    import numpy as np

    from model import spdif

    out = Path(output_path)
    rows = [ln.strip() for ln in (out / "tx_levels.txt").read_text().splitlines() if ln.strip()]
    levels = np.array([int(c) for c in "".join(rows)], dtype=np.uint8)
    smp = [tuple(int(x) for x in ln.split()) for ln in
           (out / "tx_samples.txt").read_text().splitlines() if ln.strip()]
    n = min(len(levels) // spdif.UI_PER_FRAME, len(smp))
    if n < 2 * spdif.FRAMES_PER_BLOCK:
        print(f"tx_post_check: only {n} frames recorded")
        return False
    levels = levels[: n * spdif.UI_PER_FRAME]
    sa = [s[0] for s in smp[:n]]
    sb = [s[1] for s in smp[:n]]
    ok = True

    # 1) independent decode
    sub = spdif.decode(levels, level_before=0)
    if len(sub) != 2 * n or sub[0].ui != 0:
        print(f"tx_post_check: decoded {len(sub)} subframes (expected {2 * n}), first at UI "
              f"{sub[0].ui if sub else None}")
        return False
    for f in range(n):
        a, b = sub[2 * f], sub[2 * f + 1]
        blk, fib = divmod(f, spdif.FRAMES_PER_BLOCK)
        cs = TB_CS if blk == 0 else CS2
        exp_c = spdif.cs_bit(cs, fib) if fib < 40 else 0
        exp_pre = "Z" if fib == 0 else "X"
        errs = []
        if a.preamble != exp_pre or b.preamble != "Y":
            errs.append(f"preambles {a.preamble}{b.preamble}")
        if a.sample != sa[f] or b.sample != sb[f]:
            errs.append(f"samples {a.sample},{b.sample} != {sa[f]},{sb[f]}")
        if a.v or a.u or b.v or b.u:
            errs.append("V/U not 0")
        if a.c != exp_c or b.c != exp_c:
            errs.append(f"C {a.c},{b.c} != {exp_c}")
        if not (a.parity_ok and b.parity_ok):
            errs.append("parity")
        if errs:
            print(f"tx_post_check: frame {f}: " + "; ".join(errs))
            ok = False
            if f > 20:
                break

    # 2) bit-exact against the model encoder (two blocks, each with its own CS)
    nb = spdif.FRAMES_PER_BLOCK
    ref = np.concatenate([
        spdif.encode(sa[:nb], sb[:nb], cs=TB_CS, first_frame=0, level=0),
    ])
    ref2 = spdif.encode(sa[nb:n], sb[nb:n], cs=CS2, first_frame=0, level=int(ref[-1]))
    ref = np.concatenate([ref, ref2])
    if not np.array_equal(ref, levels):
        bad = int(np.flatnonzero(ref != levels)[0])
        print(f"tx_post_check: level mismatch vs model.spdif.encode at UI {bad} "
              f"(frame {bad // 128}, UI {bad % 128})")
        ok = False
    if ok:
        print(f"tx_post_check: {n} frames decoded and bit-exact against model.spdif.encode")
    return ok


def configure(vu, lib, root: Path) -> None:
    tb = lib.test_bench("tb_spdif_loopback")
    seed = 1
    for fs in RATES:
        for ppm in (-1000, 0, 1000):
            seed += 1
            tb.test("loopback").add_config(
                name=f"{fs}Hz_{ppm:+d}ppm",
                generics=dict(fs_hz=fs, ppm=ppm, jitter_ps=2000, dcd_pct=20,
                              n_frames=400, seed=seed))
    # Margin beyond the spec (20 % DCD): more skew and jitter at the fastest rates.
    for fs, ppm, dcd, jit in ((96000, 1000, 30, 3000), (88200, -1000, 30, 3000)):
        seed += 1
        tb.test("loopback").add_config(
            name=f"margin_{fs}Hz_{ppm:+d}ppm_dcd{dcd}_jit{jit}ps",
            generics=dict(fs_hz=fs, ppm=ppm, jitter_ps=jit, dcd_pct=dcd,
                          n_frames=250, seed=seed))
    # Optical receivers (PLR135 worst case; the FCR684205R in use is rated +/-20 ns and
    # 10 ns): pulse-width distortion tw = +/-25 ns and jitter
    # tj = 15 ns (here +/-7.5 ns per edge), i.e. 31 % of a UI at 96 kHz. Both signs
    # (positive = high pulses longer). The receiver compensates the duty-cycle skew
    # (estimated from the X preamble at acquisition, then tracked per interval).
    for fs, ppm, pwd_ps, jit in ((96000, 1000, 25000, 7500), (96000, -1000, -25000, 7500),
                                 (88200, 1000, 25000, 7500), (96000, 0, 28000, 10000),
                                 (48000, -1000, -25000, 10000), (32000, 1000, 40000, 10000)):
        seed += 1
        tb.test("loopback").add_config(
            name=f"pwd_{fs}Hz_{ppm:+d}ppm_pwd{pwd_ps // 1000:+d}ns_jit{jit}ps",
            generics=dict(fs_hz=fs, ppm=ppm, jitter_ps=jit, dcd_pct=0, dcd_ps=pwd_ps,
                          n_frames=250, seed=seed))
    # Single glitches (coding violations) while locked: the frame is concealed, none lost.
    for fs, ppm, pwd_ps in ((48000, 300, 0), (96000, -1000, 25000), (32000, 1000, -20000),
                            (44100, -500, 0)):
        seed += 1
        tb.test("glitch").add_config(
            name=f"{fs}Hz_{ppm:+d}ppm_pwd{pwd_ps // 1000:+d}ns",
            generics=dict(fs_hz=fs, ppm=ppm, jitter_ps=2000, dcd_pct=0, dcd_ps=pwd_ps,
                          seed=seed))
    tb.test("parity_vu").add_config(
        name="44100Hz", generics=dict(fs_hz=44100, ppm=300, seed=101))
    tb.test("parity_vu").add_config(
        name="96000Hz", generics=dict(fs_hz=96000, ppm=-1000, seed=102))
    for fs, ppm in ((96000, -1000), (32000, 1000)):
        tb.test("loss_relock").add_config(
            name=f"{fs}Hz", generics=dict(fs_hz=fs, ppm=ppm, seed=103))
    tb.test("rate_change").add_config(
        name="48k_44k1_96k_32k_88k2", generics=dict(fs_hz=48000, ppm=500, seed=104))
    for fs in (176400, 192000):
        tb.test("unsupported_rate").add_config(
            name=f"{fs}Hz", generics=dict(fs_hz=fs, ppm=0, seed=105))

    tx = lib.test_bench("tb_spdif_tx")
    tx.add_config(name="tick_every_clock", generics=dict(sparse_tick=False),
                  post_check=tx_post_check)
    tx.add_config(name="tick_sparse", generics=dict(sparse_tick=True),
                  post_check=tx_post_check)
