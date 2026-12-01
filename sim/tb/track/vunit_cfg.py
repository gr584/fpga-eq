"""VUnit configurations for the asrc_track testbench (called from sim/run.py).

Every configuration's post_check replays the inputs the testbench logged
(events.txt: s_valid / out_tick / enable by clock edge) through
model/track_model.py and requires bit-exact agreement with every rd_valid the
VHDL produced (rd.txt: edge, rd_idx, rd_frac, locked, period).
"""

from pathlib import Path

from model.track_model import TrackModel, TrackParams

# Gear schedules. HW = the RTL defaults (used by most runs, since the testbench
# simulates ~20 ms of audio per second of wall time on GHDL); FAST = shorter
# dwell and a wider final gear, to exercise the simulation generics.
HW = dict(G_KP_LAST=13, G_DWELL_OFS=2, G_LOCK_KP=6)
FAST = dict(G_KP_LAST=10, G_DWELL_OFS=1, G_LOCK_KP=6)


def _params(g: dict) -> TrackParams:
    return TrackParams(kp_last=g["G_KP_LAST"], dwell_ofs=g["G_DWELL_OFS"], lock_kp=g["G_LOCK_KP"])


def final_gear_ms(fs: float, g: dict) -> float:
    prm = _params(g)
    n = (1 << prm.init_log2) + sum(1 << (k + prm.dwell_ofs) for k in range(prm.kp_first, prm.kp_last))
    return n / fs * 1e3


def compare_with_model(output_path: str, prm: TrackParams) -> bool:
    samples, ticks, enables = [], [], []
    with open(Path(output_path) / "events.txt") as f:
        for line in f:
            p = line.split()
            if p and p[0] == "S":
                samples.append((int(p[1]), int(p[2], 16), int(p[3])))
            elif p and p[0] == "O":
                ticks.append((int(p[1]), int(p[2], 16)))
            elif p and p[0] == "E":
                enables.append((int(p[1]), int(p[2])))
    with open(Path(output_path) / "rd.txt") as f:
        rd = [tuple(int(x) for x in line.split()) for line in f if line.strip()]
    outs = TrackModel(prm).run(samples, ticks, enables)
    mod = [(o.cycle, o.rd_idx, o.rd_frac, o.locked, o.period) for o in outs]
    n = min(len(rd), len(mod))
    bad = [i for i in range(n) if rd[i] != mod[i]]
    print(f"model comparison: {len(rd)} rd_valid from VHDL, {len(mod)} from model, {len(bad)} mismatches")
    for i in bad[:5]:
        print(f"  #{i}: vhdl (edge, idx, frac, locked, period) = {rd[i]}  model = {mod[i]}")
    return len(rd) == len(mod) and not bad and len(rd) > 0


def _int_generics(g: dict) -> dict:
    """Testbench generics are integers (GHDL cannot override reals)."""
    out = {}
    for k, v in g.items():
        if k in ("G_PPM", "G_STEP_PPM"):
            out[k + "_M"] = int(round(v * 1000))
        elif k.endswith("_MS"):
            out[k[:-3] + "_US"] = int(round(v * 1000))
        else:
            out[k] = int(v)
    return out


def configure(vu, lib, root):
    tb = lib.test_bench("tb_asrc_track")

    def add(test: str, name: str, base: dict = HW, **generics):
        g = dict(base)
        g.update(generics)
        prm = _params(g)
        tb.test(test).add_config(
            name=name,
            generics=_int_generics(g),
            post_check=lambda output_path, prm=prm: compare_with_model(output_path, prm),
        )

    # Lock + tracking into the final gear for every rate class and +/-1000 ppm
    # (2 ns RMS source jitter); steady-state RMS measured from 50 ms after the
    # final gear is reached and required below 80 ps (20 kHz sideband < -100 dB).
    # These are the long runs (32 kHz: ~1.2 s of signal, ~1 min of GHDL wall time).
    for fs, ppms in ((32000.0, (-1000.0, 1000.0)), (44100.0, (-1000.0, 1000.0)),
                     (48000.0, (-1000.0, 1000.0)), (96000.0, (0.0,))):
        fg = final_gear_ms(fs, HW)
        for ppm in ppms:
            add("track", f"fs{int(fs)}_ppm{int(ppm):+d}", G_FS=fs, G_PPM=ppm,
                G_DUR_MS=round(fg + 150.0, 1), G_RMS_FROM_MS=round(fg + 50.0, 1), G_RMS_MAX_PS=80)
    # Faster simulation gear schedule.
    fg = final_gear_ms(48000.0, FAST)
    add("track", "fast_gears_fs48000_ppm+200", FAST, G_FS=48000.0, G_PPM=200.0,
        G_DUR_MS=round(fg + 30.0, 1), G_RMS_FROM_MS=round(fg + 5.0, 1))
    # Timebase wraps 2^32 -> 0 about 25 ms into the run (while tracking).
    add("track", "wrap_fs44100", G_FS=44100.0, G_PPM=250.0, G_TB0_WRAP=2_500_000, G_DUR_MS=50.0)

    add("enable_toggle", "fs44100_ppm+300", G_FS=44100.0, G_PPM=300.0, G_EVENT_MS=20.0,
        G_OFF_MS=1.0, G_DUR_MS=45.0)
    # Rate steps while in the final (narrow) gear.
    for fs, p0, p1 in ((48000.0, 0.0, 500.0), (32000.0, 1000.0, -1000.0), (44100.0, 20.0, 25.0)):
        ev = final_gear_ms(fs, HW) + 20.0
        add("rate_step", f"fs{int(fs)}_{int(p0):+d}_to_{int(p1):+d}", G_FS=fs, G_PPM=p0, G_STEP_PPM=p1,
            G_EVENT_MS=round(ev, 1), G_DUR_MS=round(ev + 35.0, 1))
    add("dropout", "fs44100_drop40", G_FS=44100.0, G_PPM=-500.0, G_EVENT_MS=20.0, G_DROP_N=40,
        G_DUR_MS=45.0)
    add("phase_jump", "fs48000_jump2000", G_FS=48000.0, G_PPM=100.0, G_EVENT_MS=20.0,
        G_JUMP=2000, G_DUR_MS=45.0)
    add("phase_jump", "fs48000_jump100", G_FS=48000.0, G_PPM=100.0, G_EVENT_MS=20.0,
        G_JUMP=100, G_DUR_MS=45.0)
    # Buffer index jumps ahead by 5 (datapath restarted its buffer): restart and relock.
    add("idx_skip", "fs32000_skip5", G_FS=32000.0, G_PPM=-700.0, G_EVENT_MS=20.0, G_SKIP=5,
        G_DUR_MS=45.0)
