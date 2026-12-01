"""VUnit configurations for the ASRC datapath testbenches (called from sim/run.py).

Vectors come from the bit-exact model (model/asrc_model.py), written into each test's
output_path by a pre_config hook, so they always match the current coefficient package.

    tb_asrc_stream  (1)+(2) model stream vectors through asrc_datapath, bit exact
    tb_asrc_hb      (2) decimator alone (asrc_dp_core test ports), bit exact, incl. restart
    tb_asrc_sine    (3) sine with ideal timestamps and positions -> bit-exact check against
                        the model and THD+N (model.analysis) in the post_check
    tb_asrc_ctrl    (4) s_valid / s_time / s_idx, mute, rd_valid overlap, rate changes, reset
"""

from fractions import Fraction
from pathlib import Path

import numpy as np

from model import analysis as an
from model import asrc_model as am

FS_OUT = 48000
AMP = 10 ** (-1 / 20) * am.SMAX       # -1 dBFS
SINE_SKIP = 128                        # outputs dropped before the THD+N analysis
SINE_TONES = (997.0, 1499.0)           # channel A, channel B (Hz)


def _write_vectors(output_path: str) -> bool:
    am.write_all_vectors(output_path)
    return True


# --------------------------------------------------------------------------------------
# tb_asrc_sine


def _sine_fs_in(num: int, den: int) -> float:
    return FS_OUT * num / den


def _sine_pre(num: int, den: int, n_out: int):
    def pre(output_path: str) -> bool:
        fs = _sine_fs_in(num, den)
        n_in = int((n_out + 200) * num / den) + 400
        t = np.arange(n_in)
        cols = [np.round(AMP * np.sin(2 * np.pi * f * t / fs + 0.1 + i)).astype(np.int64)
                for i, f in enumerate(SINE_TONES)]
        with open(Path(output_path) / "sine_in.txt", "w", newline="\n") as fh:
            fh.write("".join(f"{a} {b}\n" for a, b in zip(*cols)))
        return True
    return pre


def _sine_check(dec: bool, limit_db: float, n_out: int):
    def post(output_path: str) -> bool:
        out = Path(output_path)
        x = np.loadtxt(out / "sine_in.txt", dtype=np.int64, ndmin=2)
        y = np.loadtxt(out / "sine_out.txt", dtype=np.int64, ndmin=2)
        if len(y) < n_out:
            print(f"only {len(y)} outputs logged, expected {n_out}")
            return False
        pint, frac = y[:, 0], y[:, 1]
        ok = True
        for ch in range(2):
            xb = am.hb_decimate_np(x[:, ch]) if dec else x[:, ch]
            exp = am.interp_linear(xb, pint, frac)
            bad = np.nonzero(exp != y[:, 2 + ch])[0]
            print(f"channel {'AB'[ch]}: {len(y)} outputs, {len(bad)} differ from the model")
            for i in bad[:5]:
                print(f"  #{i}: pos {pint[i]} + {frac[i]}/2^24: vhdl {y[i, 2 + ch]}, model {exp[i]}")
            r = an.analyze_tone(y[SINE_SKIP:, 2 + ch].astype(float), FS_OUT)
            print(f"channel {'AB'[ch]}: {r.freq:.2f} Hz, amplitude {20 * np.log10(r.amp / am.SMAX):.3f} dBFS, "
                  f"THD+N {r.thdn_db:.1f} dB (limit {limit_db}), SNR {r.snr_db:.1f} dB")
            ok &= len(bad) == 0 and r.thdn_db <= limit_db
            ok &= abs(r.freq - SINE_TONES[ch]) < 1.0
        return bool(ok)
    return post


def configure(vu, lib, root):
    # (1) interpolator / datapath streams, bit exact
    tb = lib.test_bench("tb_asrc_stream")
    tb.add_config(name="direct_44k1", generics=dict(G_FILE="asrc_interp_vectors.txt", G_RATE=2),
                  pre_config=_write_vectors)
    tb.add_config(name="decim_96k", generics=dict(G_FILE="asrc_dp_hb_vectors.txt", G_RATE=5),
                  pre_config=_write_vectors)

    # (2) decimator alone, bit exact
    lib.test_bench("tb_asrc_hb").set_pre_config(_write_vectors)

    # (3) sine through the datapath: bit exact + THD+N
    tb = lib.test_bench("tb_asrc_sine")
    # n_out: outputs logged; the first SINE_SKIP are not analysed. Sized for GHDL run time
    # (~8k clocks/s while computing; a decimating tick costs ~270 busy clocks).
    for name, rate, num, den, dec, limit, n_out in (
        ("44k1_to_48k", 2, 147, 160, False, -100.0, 2176),
        ("96k_m200ppm_to_48k", 5, 9999, 5000, True, -95.0, 1664),
    ):
        tb.add_config(name=name,
                      generics=dict(G_RATE=rate, G_IN_NUM=num, G_IN_DEN=den, G_NOUT=n_out),
                      pre_config=_sine_pre(num, den, n_out),
                      post_check=_sine_check(dec, limit, n_out))
