"""Load FIR filters (and an EQ) into the box and play them.

    uv run python host/fir_load.py left.wav right.wav               # two mono files
    uv run python host/fir_load.py both.wav --preamp -6             # a stereo file: A left, B right
    uv run python host/fir_load.py both.wav --eq settings.json      # with an EQ behind it
    uv run python host/fir_load.py both.wav --dry-run               # only check the filters
    uv run python host/fir_load.py --tap dry                        # switch: chain, dry (bypass), fir
    uv run python host/fir_load.py both.wav --wifi                  # through the XIAO, without USB
    uv run python host/fir_load.py both.wav --store room-1          # kept by the XIAO, and played
    uv run python host/fir_load.py both.wav --store room-1 --save   # also after a power-up
    uv run python host/fir_load.py both.wav --store room-1 --preset A   # also as the preset "A"
    uv run python host/fir_load.py --play A                         # play a preset
    uv run python host/fir_load.py --stored                         # the filters and presets the XIAO keeps
    uv run python host/fir_load.py --forget room-1

Files: 48 kHz WAV (float, or integer with full scale = 1.0), .npy, or text with one tap per line;
one channel (one file for both sides, or one for each) or two. At most 8,192 taps; shorter filters
are filled up with zeros.

--eq takes the settings of the control API (docs/control-design.md): {"preamp_db": .., "link": ..,
"channels": {"L": [band, ..], "R": [..]}}. --preamp overrides its preamp. Without either the preamp is
the highest that keeps the peak gain of FIR and EQ 1 dB below full scale, at most 0 dB.

What it does (docs/eq-fir-design.md): scales each filter to a peak gain of 1 and takes that back in the
EQ's gain word; loads the FIR bank that is not in use; then commits an EQ with that bank as its source,
warmed up by 90 dB and faded in over 1,024 samples, and switches the bypass off. The bypass is the
input, delayed by --delay (default: where each filter has its largest tap), with the preamp.

The FPGA keeps nothing: after a reset or a lock loss it is muted, with the bypass on and no filter.
Loaded without --store, a filter is gone then. --store puts it into the XIAO's flash under a name
and applies it with its EQ as the box's settings (docs/control-design.md, "Stored FIRs"): the XIAO
brings them back after every lock loss, and with --save after a power-up too. A name that the
settings or a preset use can't be given to another filter: take a new name, and forget the old one
afterwards. --preset keeps the filter with its EQ as a preset, to choose on the web page.
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.io import wavfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import selftest as stt  # noqa: E402
import selftest_proto as pr  # noqa: E402
from model import eq_coef, eq_iir as iir  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model.eq_fir import CHAIN, DRY, F0, FIR_ONLY, N_TAPS  # noqa: E402

FADE = 10                           # 1,024 samples
WARM_DB = 90.0
TAPS = {"chain": CHAIN, "dry": DRY, "fir": FIR_ONLY}


class LoadError(ValueError):
    """The filters or the settings can't be loaded."""


def read_taps(path: Path) -> np.ndarray:
    """A file's filters: [taps, channels]."""
    if path.suffix.lower() == ".wav":
        fs, h = wavfile.read(path)
        if fs != fc.FS:
            raise LoadError(f"{path.name}: {fs} Hz; the box runs at {fc.FS} Hz")
        if h.dtype == np.uint8:
            raise LoadError(f"{path.name}: 8-bit samples are too coarse for a filter")
        if h.dtype.kind == "i":     # (scipy gives 24-bit samples in the upper bits of 32)
            h = h / float(1 << (8 * h.dtype.itemsize - 1))
    elif path.suffix.lower() == ".npy":
        h = np.load(path)
    else:
        h = np.loadtxt(path)
    h = np.atleast_1d(np.asarray(h, dtype=float))
    h = h.reshape(len(h), -1)
    if h.shape[1] > 2:
        raise LoadError(f"{path.name}: {h.shape[1]} channels")
    if not np.all(np.isfinite(h)):
        raise LoadError(f"{path.name}: a tap is not a number")
    if len(h) > N_TAPS:
        raise LoadError(f"{path.name}: {len(h)} taps, the box has {N_TAPS}")
    return h


def filters(paths: list[Path]) -> list[np.ndarray]:
    """Channel A's and B's filter."""
    h = []
    for p in paths:
        try:
            h.append(read_taps(p))
        except ValueError as e:         # (LoadError, too: it names the file already)
            raise e if isinstance(e, LoadError) else LoadError(f"{p.name}: {e}") from None
    if len(h) == 1:
        return [h[0][:, 0], h[0][:, -1]]
    if any(x.shape[1] != 1 for x in h):
        raise LoadError("two files must have one channel each")
    return [x[:, 0] for x in h]


@dataclass
class Plan:
    """What will be sent, and what is worth telling about it."""
    taps: list              # quantized, per channel
    eq: list                # iir.ChannelEq per channel
    delays: tuple
    text: list[str]


def _levels(m: np.ndarray, st: list, s: float, centres: list) -> dict:
    """fc.levels() with all that is known here, the taps themselves: on a grid of 0.7 Hz and at the
    biquads' centres, so that no narrow peak is missed. fir_db: the peak gain without the biquads."""
    f = np.fft.rfftfreq(fc.N_FFT, 1 / fc.FS)
    mag = np.abs(np.fft.rfft(m / float(1 << fc.TAP_F), fc.N_FFT))
    if centres:
        f = np.concatenate([f, centres])
        mag = np.concatenate([mag, np.abs(fc.fir_response(m, centres))])
    return fc.levels(mag, st, s, f) | {"fir_db": 20 * np.log10(mag.max() / s)}


def plan(h: list[np.ndarray], settings: dict | None = None, preamp_db: float | None = None,
         delays: tuple | None = None, tap: int = CHAIN) -> Plan:
    """Quantized filters, gain words and level checks. LoadError if the box can't play them.
    tap: what will play; the FIR alone lacks the EQ's cuts, so its peak counts there."""
    settings = settings or {}
    text, taps, scales, stages, levels = [], [], [], [], []
    try:
        for name, x, bands in zip("AB", h, eq_coef.channel_lists(settings)):
            st = [eq_coef.band_words(b, "a7") for b in bands if b.get("on", True)]
            if len(st) > 1 << iir.STAGE_LOG2:
                raise LoadError(f"channel {name}: {len(st)} biquads, the box has {1 << iir.STAGE_LOG2}")
            s = fc.scale(x)
            m = fc.quantize(x, s)
            taps.append(m)
            scales.append(s)
            stages.append(st)
            levels.append(_levels(m, st, s, [b["f"] for b in bands if b.get("on", True) and "f" in b]))
    except ValueError as e:             # (EqCoefError too)
        raise e if isinstance(e, LoadError) else LoadError(str(e)) from None
    peaks = [v["fir_db" if tap == FIR_ONLY else "peak_db"] for v in levels]
    best = min(0.0, *(-p - fc.PREAMP_MARGIN_DB for p in peaks))
    if preamp_db is None:
        preamp_db = settings.get("preamp_db")
    if preamp_db is None:
        preamp_db = best
    if delays is None:
        delays = tuple(int(np.argmax(np.abs(x))) for x in h)
    if not all(0 <= d < N_TAPS for d in delays):
        raise LoadError(f"a delay must be 0 to {N_TAPS - 1} samples")
    eq = []
    for name, x, s, st, v, d, peak in zip("AB", h, scales, stages, levels, delays, peaks):
        if v["node_db"] > fc.NODE_LIMIT_DB:
            raise LoadError(f"channel {name}: {v['node_db']:.1f} dB inside the EQ, the limit is "
                            f"{fc.NODE_LIMIT_DB:g} dB")
        try:
            gain, dry = fc.gain_words(eq_coef.preamp_linear(preamp_db), s)
        except ValueError as e:
            raise LoadError(f"channel {name}: {e}") from None
        eq.append(iir.ChannelEq(st, gain, dry))
        text.append(f"{name}: {len(x)} taps, largest at {int(np.argmax(np.abs(x)))}; {len(st)} biquads; "
                    f"peak gain {peak + preamp_db:+.1f} dB with the preamp; bypass delay {d} samples "
                    f"({d / fc.FS * 1e3:.1f} ms)")
        if peak + preamp_db > 0:
            text.append(f"   warning: {name} can exceed full scale and clip; {best:.1f} dB of preamp is safe")
        elif v["fir_db"] + preamp_db > 0:
            text.append(f"   note: the FIR alone (--tap fir) would reach {v['fir_db'] + preamp_db:+.1f} dB "
                        f"on {name} and can clip")
    text.append(f"preamp {preamp_db:.1f} dB")
    return Plan(taps, eq, delays, text)


def load(link: stt.Link, p: Plan, tap: int = CHAIN) -> pr.Status:
    """Send a plan and wait until it plays. LoadError if the board refuses any of it."""
    st = stt.eq_wait(link, 5.0)
    if st is None or st.eq_change:
        raise LoadError("the board doesn't answer, or a change goes on for seconds")
    if st.fir_taps != N_TAPS or st.eq_stage_log2 != iir.STAGE_LOG2:
        raise LoadError(f"the board has {st.fir_taps} taps and {1 << st.eq_stage_log2} biquads")
    bank = 1 if st.src == F0 else 0
    words = fc.fir_image(*p.taps)
    link.send_raw(pr.fir_upload(bank, words))
    link.pump((len(words) + 2) * 7 * 10 / pr.BAUD + 0.02)
    crc = fc.fir_crc(bank, words)
    now = link.request()
    if now is None or not now.fir_valid[bank] or now.fir_crc[bank] != crc:
        raise LoadError("the FIR did not arrive whole; the sound has not changed")
    img = iir.bank_image(*p.eq, path=(F0 + bank, *p.delays))
    warm = iir.warm_code(p.eq[0].stages, p.eq[1].stages, WARM_DB)
    link.send_raw(pr.eq_upload(img, iir.start_data(True, FADE, warm)))
    link.pump(len(img) * 7 * 10 / pr.BAUD + 0.02)
    now = stt.eq_wait(link, 5.0 + warm * iir.WARM_UNIT / fc.FS)
    if now is None or now.eq_crc != iir.bank_crc(img) or (now.src, now.d_a, now.d_b) != (F0 + bank, *p.delays):
        raise LoadError("the board refused the EQ with the new FIR; the old path still plays")
    return switch(link, tap)


def switch(link: stt.Link, tap: int) -> pr.Status:
    link.send("Y", fc.tap_data(tap, FADE))
    link.pump(0.01)
    st = stt.eq_wait(link, 5.0)
    if st is None or st.tap != tap:
        raise LoadError(f"the board did not switch to {pr.TAP_NAME[tap]} (after a reset it does so "
                        "only once an EQ is loaded)")
    return st


# --- filters kept by the XIAO ---------------------------------------------------------------------

def xiao(host: str, method: str, path: str, body=None, timeout: float = 20.0) -> dict:
    """A request to the XIAO's API; LoadError with its reason if it refuses."""
    raw = isinstance(body, bytes)
    data = body if raw or body is None else json.dumps(body).encode()
    rq = urllib.request.Request(f"http://{host}{path}", data=data, method=method, headers={
        "Content-Type": "application/octet-stream" if raw else "application/json"})
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            why = json.load(e)["error"]
        except (ValueError, KeyError, TypeError):
            why = f"HTTP {e.code}"
        raise LoadError(f"the XIAO refused: {why}") from None


def stored_settings(p: Plan, fir: dict, input_: int, bypass: bool = False) -> dict:
    """The box's settings (the API's format 2) for a plan whose filter is stored as fir {"name",
    "crc"}. The source is F0 there; the XIAO changes it to the bank it takes."""
    img = iir.bank_image(*p.eq, path=(F0, *p.delays))
    return {"format": 2, "input": input_, "bypass": bypass, "fir": {k: fir[k] for k in ("name", "crc")},
            "eq": {"crc": f"{iir.bank_crc(img):08x}", "image": eq_coef.image_hex(img),
                   "warmup": iir.warm_code(p.eq[0].stages, p.eq[1].stages, WARM_DB)}}


def store(host: str, name: str, p: Plan, bypass: bool = False, save: bool = False,
          input_: int | None = None) -> dict:
    """Store a plan's filter in the XIAO, apply it with its EQ, and save the settings. input_:
    None keeps the box's. Returns the XIAO's status."""
    words = fc.fir_image(*p.taps)
    fir = xiao(host, "PUT", f"/api/firs/{name}", b"".join(w.to_bytes(4, "little") for w in words))
    if fir["crc"] != f"{fc.words_crc(words):08x}":
        raise LoadError("the XIAO stored something else")
    st = xiao(host, "PUT", "/api/settings",
              stored_settings(p, fir, input_ or xiao(host, "GET", "/api/settings")["input"], bypass))
    if st["settings"]["fpga_differs"]:
        raise LoadError(f"the FPGA plays something else: {st['settings']['fpga_differs']}")
    return xiao(host, "POST", "/api/settings/save") if save else st


def _delays(text: str) -> tuple:
    v = [int(x) for x in text.split(",")]
    if len(v) not in (1, 2):
        raise ValueError
    return v[0], v[-1]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", type=Path, nargs="*", help="one or two files with the filters")
    ap.add_argument("--eq", type=Path, default=None, help="EQ settings, JSON")
    ap.add_argument("--preamp", type=float, default=None, metavar="DB")
    ap.add_argument("--delay", type=_delays, default=None, metavar="N[,N]",
                    help="delay of the bypass, samples (default: each filter's largest tap)")
    ap.add_argument("--tap", choices=TAPS, default="chain", help="what plays then (default: chain)")
    ap.add_argument("--dry-run", action="store_true", help="only check the filters")
    ap.add_argument("--port", default=None, help="serial port (default: found by the board's number)")
    ap.add_argument("--wifi", nargs="?", const="eq.local", default=None, metavar="HOST",
                    help="through the XIAO (default eq.local) instead of USB")
    ap.add_argument("--store", metavar="NAME", help="keep the filter in the XIAO and play it from there")
    ap.add_argument("--save", action="store_true", help="with --store: save the settings, for the next power-up")
    ap.add_argument("--preset", metavar="NAME", help="with --store: keep it, with its EQ, as this preset too")
    ap.add_argument("--play", metavar="NAME", help="play a preset")
    ap.add_argument("--stored", action="store_true", help="list the filters and presets the XIAO keeps")
    ap.add_argument("--forget", metavar="NAME", help="delete one of them")
    args = ap.parse_args(argv)
    if len(args.files) > 2:
        ap.error("at most two files")
    if "" in (args.store, args.forget, args.preset, args.play):
        ap.error("a name is empty")
    if (args.stored or args.forget or args.play) and (args.files or args.store or args.dry_run or args.eq):
        ap.error("--stored, --play and --forget go without a filter")
    if args.play and (args.preamp is not None or args.delay or args.port or args.tap != "chain"):
        ap.error("a preset plays as it was stored, over Wi-Fi")
    if args.preset and not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", args.preset):
        ap.error("a preset's name has 1 to 24 letters, digits, '-' or '_'")
    if args.store and (not args.files or args.tap == "fir" or args.port):
        ap.error("--store needs a filter, goes over Wi-Fi, and plays the chain or the bypass")
    if (args.save or args.preset) and not args.store:
        ap.error("--save and --preset need --store")
    host = args.wifi or "eq.local"
    try:
        if args.play:
            st = xiao(host, "POST", f"/api/presets/{args.play}/apply")
            print(f"plays: {args.play}" + (" (the box is muted)" if st["fpga"]["mute"]["on"] else ""))
        if args.forget:
            xiao(host, "DELETE", f"/api/firs/{args.forget}")
            print(f"{args.forget} is deleted")
        if args.stored or args.forget:
            a = xiao(host, "GET", "/api/firs")
            for x in a["firs"]:
                print(f"{x['name']:<24} {x['crc']}{'  in use' if x['in_use'] or x['presets'] else ''}")
            print(f"{len(a['firs'])} of {a['max']} filters stored")
            b = xiao(host, "GET", "/api/presets")
            for x in b["presets"]:
                print(f"preset {x['name']:<24} {'FIR ' + x['fir'] if x['fir'] else 'EQ only'}")
            print(f"{len(b['presets'])} of {b['max']} presets")
        if args.stored or args.forget or args.play:
            return 0
        p = None
        if args.files:
            p = plan(filters(args.files), json.loads(args.eq.read_text("utf-8")) if args.eq else None,
                     args.preamp, args.delay, TAPS[args.tap])
            print("\n".join(p.text))
        elif args.eq or args.preamp is not None or args.delay or args.dry_run:
            ap.error("--eq, --preamp, --delay and --dry-run need a filter")
        if args.dry_run:
            return 0
        if args.store:
            st = store(host, args.store, p, args.tap == "dry", args.save)
            print(f"plays: {st['settings']['fir']}, {'bypassed' if st['settings']['bypass'] else 'with its EQ'}; "
                  + ("saved" if not st["settings"]["unsaved_changes"] else "not saved (--save): lost at a power-down"))
            if st["fpga"]["mute"]["on"]:
                print("note: the box is muted")
            if args.preset:
                xiao(host, "POST", f"/api/presets/{args.preset}/store")
                print(f"kept as the preset {args.preset}")
            return 0
        link = (stt.WifiLink(args.wifi, verbose=False) if args.wifi else
                stt.Link(args.port or stt.find_port(), pr.BAUD, verbose=False))
        if link.wait_status(lambda s: True, 2.0) is None:
            raise LoadError("no status record from the board within 2 s")
        st = load(link, p, TAPS[args.tap]) if p else switch(link, TAPS[args.tap])
        print(f"plays: {pr.TAP_NAME[st.tap]}, source {pr.SRC_NAME[st.src]}, EQ {st.eq_crc:08x}")
        if st.mute:
            print("note: the box is muted")
        return 0
    except json.JSONDecodeError as e:
        print(f"FAIL: {args.eq}: {e}")
    except (LoadError, OSError, http.client.HTTPException, RuntimeError) as e:
        # a file, the port, the network, a refusal by the XIAO
        print(f"FAIL: {e}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
