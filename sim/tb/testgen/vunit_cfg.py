"""VUnit configurations for the test-signal generator testbench (called from sim/run.py).

Each configuration's vector file comes from the bit-exact model (model/testgen_model.py),
written into the test's output_path by a pre_config hook, so it always matches the current
tables. tb_testgen replays it through rtl/testgen/testgen.vhd and checks every sample,
command answer and status value, plus the handshake timing.

    dual_44k1         reset (code 2), dual sine; 'R' 5 and 'R' 1 defaults
    reset_96k         G_FS_CODE = 5: defaults after reset, dual sine
    sine_level_route  'W' 1 with edge 'F' values, every kind of 'L' (E = 0..21), 'K' 0..3
    sweep_edges       sweeps across n = 19/20 and k = 511/0, at the lowest and the top edge,
                      restarts in mid-sweep, 'E' below the current position
    sweep_full        default edges at 48 kHz, fastest step: one whole sweep + 100 frames
                      (every EXP2 entry)
    noise             white, pink, level and routing on noise, pink restart; the pink
                      clamp function tg_pink_clamp at and around its limits
    no_pink           G_PINK = false: 'W' 4 rejected, white works
    impulses          'W' 6: period, a new 'P' from the next impulse on, level, routing, restart
    sequence          'W' 7 with short sweeps: envelope, patterns, what is refused meanwhile,
                      every way to end it, sweeps shorter than the fade-in, the highest edge
    sequence_long     sweeps of 8,300 and of 8,192 samples: the whole fade-in and fade-out
    limit             silence after 2^9 frames without an accepted command, in every waveform
    mixed             3000 frames of seeded random commands, good and bad, with resets
    jitter            random commands and `sil` strobes between runs of 1..4 frames, G_JITTER = true:
                      they come at random points of a computation (also on the
                      req clock), req on the clock right after a transfer, back-to-back
                      transfers
    sequence_jitter   the same for short sequences, in gaps, sweeps and fade-outs, and an 'L'
                      on the clock before an impulse's req

Frame length G_FRAME (clocks between reqs): 300 for most configurations, 80 for sweep_full
(20,511 frames), 90 for sequence_long; jitter has random frame lengths. The hardware has >= 1023 clocks per frame; the longest computation is 273
clocks (pink noise at 127 dB attenuation, in `noise`), so shorter frames only remove idle
clocks and keep the GHDL run times down.
"""

from pathlib import Path

from model import testgen_model as tm

G_FILE = "testgen_vectors.txt"

# name: (scenario, G_FS_CODE, G_PINK, G_FRAME, G_JITTER)
CONFIGS = {
    "dual_44k1": ("dual_44k1", 2, True, 300, False),
    "reset_96k": ("reset_96k", 5, True, 300, False),
    "sine_level_route": ("sine_level_route", 2, True, 300, False),
    "sweep_edges": ("sweep_edges", 2, True, 300, False),
    "sweep_full": ("sweep_full", 3, True, 80, False),     # sweep at L 0: at most 66 clocks
    "noise": ("noise", 2, True, 300, False),
    "no_pink": ("no_pink", 2, False, 300, False),
    "impulses": ("impulses", 3, True, 100, False),
    "sequence": ("sequence", 3, True, 130, False),
    "sequence_long": ("sequence_long", 3, True, 90, False),
    "limit": ("limit", 2, True, 300, False),
    "mixed": ("mixed", 2, True, 300, False),
    "jitter": ("jitter", 2, True, 300, True),
    "sequence_jitter": ("sequence_jitter", 3, True, 300, True),
}


def _limit(name: str) -> int:
    return tm.LIMIT_SCENARIO_LOG2 if name == "limit" else tm.LIMIT_LOG2


def _pre(name: str, fs_code: int, pink: bool):
    def pre(output_path: str) -> bool:
        n = tm.write_vectors(Path(output_path) / G_FILE, name, fs_code, pink, _limit(name))
        print(f"{name}: {n} frames")
        return True
    return pre


def configure(vu, lib, root):
    tb = lib.test_bench("tb_testgen")
    for name, (scenario, fs_code, pink, frame, jitter) in CONFIGS.items():
        tb.add_config(name=name,
                      generics=dict(G_FS_CODE=fs_code, G_PINK=pink, G_FRAME=frame,
                                    G_JITTER=jitter, G_LIMIT_LOG2=_limit(name), G_FILE=G_FILE),
                      pre_config=_pre(scenario, fs_code, pink))
