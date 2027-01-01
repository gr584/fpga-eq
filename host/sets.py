"""Make filter sets, a FIR and an EQ under one name, and keep them in the box (docs/filter-sets.md).

    uv run python host/sets.py add room-1 B.npy --eq B.json          # what host/design.py writes
    uv run python host/sets.py add room-1 left.wav right.wav --preamp -6 --play
    uv run python host/sets.py add test both.wav --dry-run           # only check it
    uv run python host/sets.py flat flat-1 --like room-1             # no correction, as loud as room-1
    uv run python host/sets.py list
    uv run python host/sets.py play room-1 [--save]                  # --save: also after a power-up
    uv run python host/sets.py rename room-1 evening
    uv run python host/sets.py delete evening
    uv run python host/sets.py export box.eqb
    uv run python host/sets.py import box.eqb                        # replaces everything on the box

Filters and --eq are host/fir_load.py's: 48 kHz WAV, .npy or text, one file or one for each side, at most 8,192
taps; the EQ as JSON. Without --preamp (here or in the EQ) the preamp is the highest that keeps the peak gain of
FIR and EQ 1 dB below full scale, at most 0 dB.

A name has 1 to 24 letters, digits, '-' and '_'. An existing set of that name is replaced, unless it is the one that
plays or is saved. All goes over Wi-Fi to the XIAO (--host, default eq.local), which checks it again.
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import struct
import sys
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fir_load as fl  # noqa: E402
from model import eq_coef, eq_iir as iir  # noqa: E402
from model import fir_coef as fc  # noqa: E402
from model.eq_fir import D_FILTER, F0, F1, N_TAPS  # noqa: E402

HOST = "eq.local"
MAX_SETS = 8
NAME = re.compile(r"[A-Za-z0-9_-]{1,24}")
TYPES = ("peak", "low_shelf", "high_shelf", "low_pass", "high_pass", "notch", "all_pass", "biquad")
SHIFT = 48                  # samples: a peak further than this from D_FILTER shifts the sound (1 ms)

# A set's file: this, the bands (16 bytes each), the EQ's 1,024 words, the FIR's 9,216 (esp32/main/sets.c)
HEAD = struct.Struct("<4s 2I 2BH I 3f 4I 28s 28s 24x")
BAND = struct.Struct("<4B 3f")
assert HEAD.size == 128
BACKUP_HEAD = struct.Struct("<4s 4I")       # number of sets, then input, set, switches: b0 bypass, b1 auto idle


class SetError(ValueError):
    """This can't be a set, or the box refuses it."""


@dataclass
class FilterSet:
    name: str
    fir: str                # what the FIR is called
    taps: list              # quantized, per channel
    eq: list                # iir.ChannelEq per channel, the gain of the bypass 1
    bands: list             # per channel, as eq_coef's settings have them, with "on"
    preamp_db: float
    peak: tuple             # where the FIR's main peak sits, samples per channel

    def images(self) -> list[list[int]]:
        """The EQ's upload words with the FIR in F0, in F1. The bypass has no delay."""
        return [iir.bank_image(*self.eq, path=(src, 0, 0)) for src in (F0, F1)]

    def encode(self) -> bytes:
        """The file that the XIAO stores."""
        words = fc.fir_image(*self.taps)
        img = self.images()
        bands = b""
        for ch, x in enumerate(self.bands):
            for b in x:
                v = [float(b.get(k, 0.0)) for k in ("f", "gain_db", "q")]
                bands += BAND.pack(TYPES.index(b["type"]), ch, b.get("on", True), 0, *v)
        le = lambda w: np.array(w, dtype="<u4").tobytes()       # noqa: E731
        body = bands + le(img[0]) + le(words)
        warm = iir.warm_code(self.eq[0].stages, self.eq[1].stages, fl.WARM_DB)
        rest = (len(self.bands[0]), len(self.bands[1]), 0, warm, self.preamp_db, *self.peak,
                *(iir.bank_crc(x) for x in img), *(fc.fir_crc(k, words) for k in (0, 1)),
                self.name.encode(), self.fir.encode())
        head = HEAD.pack(b"SET1", 0, zlib.crc32(body), *rest)
        return HEAD.pack(b"SET1", zlib.crc32(head[8:]), zlib.crc32(body), *rest) + body


def check_name(name: str) -> str:
    if not NAME.fullmatch(name) or name.lower() == "default":
        raise SetError(f'"{name}": a name has 1 to 24 letters, digits, - and _, and "Default" is taken')
    return name


def _label(text: str) -> str:
    """Something like it that a name may be."""
    return re.sub(r"[^A-Za-z0-9_-]+", "-", text).strip("-")[:24] or "fir"


def make(name: str, h: list[np.ndarray], settings: dict | None = None, preamp_db: float | None = None,
         peak: tuple | None = None, fir: str = "") -> tuple[FilterSet, list[str]]:
    """A set of filters per channel and an EQ, and what is worth telling about it. LoadError or SetError if
    the box can't play it."""
    settings = settings or {}
    p = fl.plan(h, settings, preamp_db)
    for e in p.eq:
        e.dry = iir.UNITY_GAIN
    bands = [[dict(b, on=bool(b.get("on", True))) for b in x] for x in eq_coef.channel_lists(settings)]
    if max(map(len, bands)) > 32:
        raise SetError("more than 32 bands on a channel, switched off ones included")
    if peak is None:
        peak = tuple(float(np.argmax(np.abs(x))) for x in h)
    if not all(0 <= x < N_TAPS for x in peak):
        raise SetError(f"the FIR's peak must be at 0 to {N_TAPS - 1} samples")
    text = [re.sub(r"; bypass delay .*", "", t) for t in p.text]
    if any(abs(x - D_FILTER) > SHIFT for x in peak):
        text.append(f"   warning: the FIR's peak is at {' / '.join(f'{x:g}' for x in peak)} samples, not near {D_FILTER}: "
                    "switching to this set and from it shifts the sound")
    return FilterSet(check_name(name), _label(fir or name), p.taps, p.eq, bands, p.preamp_db, peak), text


def make_flat(name: str, preamp_db: float) -> FilterSet:
    """No correction: as "Default", which the firmware makes itself, at another level."""
    tap = [0] * D_FILTER + [1 << 16] + [0] * (N_TAPS - D_FILTER - 1)
    e = iir.ChannelEq([], iir.gain_word(2 * eq_coef.preamp_linear(preamp_db)), iir.UNITY_GAIN)
    return FilterSet(check_name(name), "flat", [tap, tap], [e, e], [[], []], float(preamp_db), (float(D_FILTER),) * 2)


def decode(data: bytes) -> dict:
    """A set's file, taken apart; SetError if it is damaged."""
    if len(data) < HEAD.size:
        raise SetError("no set")
    (magic, crc, body_crc, n_a, n_b, _, warm, preamp, p_a, p_b, e0, e1, f0, f1, name, fir) = HEAD.unpack_from(data)
    body = data[HEAD.size:]
    n = (n_a + n_b) * BAND.size
    if magic != b"SET1" or crc != zlib.crc32(data[8:HEAD.size]) or body_crc != zlib.crc32(body) \
            or len(body) != n + 4 * (1024 + 9216):
        raise SetError("the set is damaged")
    bands = [[], []]
    for i in range(0, n, BAND.size):
        kind, ch, on, _, f, g, q = BAND.unpack_from(body, i)
        bands[ch].append({"type": TYPES[kind], "on": bool(on), "f": f, "gain_db": g, "q": q})
    return dict(name=name.rstrip(b"\0").decode(), fir=fir.rstrip(b"\0").decode(), crc=crc, warm=warm, preamp_db=preamp,
                peak=(p_a, p_b), eq_crc=(e0, e1), fir_crc=(f0, f1), bands=bands,
                eq=[int(w) for w in np.frombuffer(body[n:n + 4096], "<u4")],
                taps=[int(w) for w in np.frombuffer(body[n + 4096:], "<u4")])


def encode_backup(sets: dict[int, bytes], saved: tuple = (1, 0, 0)) -> bytes:
    """sets: number -> file; saved: input, set, bypass, and auto idle if it is on."""
    data = BACKUP_HEAD.pack(b"EQB1", len(sets), *map(int, saved[:2]), sum(int(x) << i for i, x in enumerate(saved[2:])))
    for n, x in sets.items():
        data += struct.pack("<2I", n, len(x) // 4) + x
    return data + struct.pack("<I", zlib.crc32(data))


def decode_backup(data: bytes) -> tuple[dict[int, bytes], tuple]:
    """(number -> file, what is saved: input, set, bypass, auto idle)"""
    if len(data) < BACKUP_HEAD.size + 4 or data[:4] != b"EQB1" or \
            zlib.crc32(data[:-4]) != struct.unpack("<I", data[-4:])[0]:
        raise SetError("no backup of the box, or it is damaged")
    _, n, *saved, switches = BACKUP_HEAD.unpack_from(data)
    saved += [switches & 1, switches >> 1]
    sets, at = {}, BACKUP_HEAD.size
    for _ in range(n):
        k, words = struct.unpack_from("<2I", data, at)
        sets[k] = data[at + 8:at + 8 + 4 * words]
        at += 8 + 4 * words
    if saved[1] and saved[1] not in sets:
        raise SetError(f"the backup doesn't have the set that it wants to play, number {saved[1]}: the box would refuse it")
    return sets, tuple(saved)


# --- the box ---------------------------------------------------------------------------------------

def listing(host: str) -> list[dict]:
    return fl.xiao(host, "GET", "/api/sets")["sets"]


def damaged(host: str) -> list[int]:
    """Places with a file that the box can't read. The next set stored takes the first of them."""
    return fl.xiao(host, "GET", "/api/sets").get("damaged", [])


def find(host: str, name: str) -> dict:
    """A set by its name; "Default" in any spelling."""
    for s in listing(host):
        if s["name"] == name or s["builtin"] and name.lower() == "default":
            return s
    raise SetError(f'there is no set "{name}" on the box')


def put(host: str, s: FilterSet) -> int:
    """Store it; returns its number."""
    data = s.encode()
    a = fl.xiao(host, "POST", "/api/sets", data)
    if a["crc"] != f"{decode(data)['crc']:08x}":
        raise SetError("the XIAO stored something else")
    return a["id"]


def play(host: str, number: int, save: bool = False) -> dict:
    st = fl.xiao(host, "POST", f"/api/sets/{number}/play")
    if st["settings"]["set"] != number or "set" in st["settings"]["fpga_differs"]:
        raise SetError(f"the FPGA plays something else: {st['settings']}")
    return fl.xiao(host, "POST", "/api/settings/save") if save else st


def state(host: str, timeout: float = 20.0) -> dict:
    """What put_back() needs."""
    st = fl.xiao(host, "GET", "/api/status", timeout=timeout)
    return {k: st["settings"][k] for k in ("input", "set", "bypass")}


def put_back(host: str, s: dict) -> None:
    """Input, set and bypass as they were. What is saved has not changed."""
    fl.xiao(host, "POST", f"/api/sets/{s['set']}/play")
    if s["bypass"]:
        fl.xiao(host, "PUT", "/api/bypass", {"bypass": True})
    fl.xiao(host, "PUT", "/api/input", {"input": s["input"]})


def get_backup(host: str) -> bytes:
    try:
        with urllib.request.urlopen(f"http://{host}/api/backup", timeout=60) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        raise SetError(f"the XIAO refused: {json.load(e)['error']}") from None
    decode_backup(data)
    return data


def _peak(text: str) -> tuple:
    v = [float(x) for x in text.split(",")]
    if len(v) not in (1, 2):
        raise ValueError
    return v[0], v[-1]


def _told(st: dict) -> None:
    if (st["fpga"] or {"mute": {"on": False}})["mute"]["on"]:
        print("note: the box is muted")
    if st["settings"]["unsaved_changes"]:
        print("not saved (--save): after a power-up the box plays what was saved")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default=HOST, help="the XIAO (default: %(default)s)")
    sub = ap.add_subparsers(dest="do", required=True)
    a = sub.add_parser("add", help="make a set and store it")
    a.add_argument("name")
    a.add_argument("files", type=Path, nargs="+", help="one or two files with the filters")
    a.add_argument("--eq", type=Path, help="the EQ, JSON")
    a.add_argument("--preamp", type=float, metavar="DB")
    a.add_argument("--peak", type=_peak, metavar="N[,N]", help="where the FIR's main peak sits, samples (default: its largest tap)")
    a.add_argument("--fir-name", default="", help="what the page calls the FIR (default: the file's name)")
    a.add_argument("--dry-run", action="store_true", help="only check it")
    f = sub.add_parser("flat", help='no correction, as "Default", at the level of another set')
    f.add_argument("name")
    f.add_argument("--like", required=True, metavar="SET")
    p = sub.add_parser("play", help="play a set")
    p.add_argument("name")
    for x in (a, f, p):
        x.add_argument("--save", action="store_true", help="save it for the next power-up (plays it, too)")
        if x is not p:
            x.add_argument("--play", action="store_true", help="and play it")
    sub.add_parser("list", help="the sets on the box")
    r = sub.add_parser("rename")
    r.add_argument("name")
    r.add_argument("new")
    sub.add_parser("delete").add_argument("name", help="or '#3': what is in place 3, also a damaged one")
    for n in ("export", "import"):
        sub.add_parser(n).add_argument("file", type=Path)
    args = ap.parse_args(argv)
    host = args.host
    try:
        if args.do in ("add", "flat"):
            if args.do == "add":
                if len(args.files) > 2:
                    ap.error("at most two files")
                h = fl.filters(args.files)
                s, text = make(args.name, h, json.loads(args.eq.read_text("utf-8")) if args.eq else None, args.preamp,
                               args.peak, args.fir_name or args.files[0].stem)
                print("\n".join(text))
                if args.dry_run:
                    s.encode()
                    return 0
            else:
                s = make_flat(args.name, find(host, args.like)["preamp_db"])
            n = put(host, s)
            print(f"{s.name} is stored, number {n} ({len(listing(host)) - 1} of {MAX_SETS})")
            if args.play or args.save:
                st = play(host, n, args.save)
                print(f"plays: {s.name}")
                _told(st)
        elif args.do == "play":
            st = play(host, find(host, args.name)["id"], args.save)
            print(f"plays: {args.name}")
            _told(st)
        elif args.do == "list":
            st = fl.xiao(host, "GET", "/api/status")
            f = st["fpga"] or {"slots": [], "slot": 0, "eq": {"bypass": False}}         # nothing heard of the FPGA
            slots = [x["set"] for x in f["slots"]]
            for s in listing(host):
                now = "" if s["id"] not in slots else "active" if slots[f["slot"]] == s["id"] else "ready"
                print(f"{s['id']} {s['name']:<24} {now:<7} {s['preamp_db']:+6.1f} dB  {s['bands'][0]} + {s['bands'][1]} bands  FIR {s['fir']}")
            print(f"{len(listing(host)) - 1} of {MAX_SETS} sets stored" + (", the bypass is on" if f["eq"]["bypass"] else ""))
            for n in damaged(host):
                print(f"place {n}: a damaged file. The next set stored takes this place; or: sets.py delete '#{n}'")
            if st["fpga"] is None:
                print("note: the XIAO has no record from the FPGA")
        elif args.do == "rename":
            fl.xiao(host, "POST", f"/api/sets/{find(host, args.name)['id']}/rename", {"name": check_name(args.new)})
            print(f"{args.name} is now {args.new}")
        elif args.do == "delete":
            n = args.name[1:] if re.fullmatch("#[1-8]", args.name) else find(host, args.name)["id"]
            fl.xiao(host, "DELETE", f"/api/sets/{n}")
            print(f"{args.name} is deleted")
        elif args.do == "export":
            data = get_backup(host)
            args.file.write_bytes(data)
            print(f"{args.file}: {len(decode_backup(data)[0])} sets, {len(data)} bytes")
        else:
            data = args.file.read_bytes()
            decode_backup(data)
            st = fl.xiao(host, "PUT", "/api/backup", data, timeout=120)
            print(f"the box has the sets and settings of {args.file}" +
                  (f", but does not play them yet: {st['settings']['error']}" if st["settings"]["error"] else ""))
        return 0
    except json.JSONDecodeError as e:
        print(f"FAIL: not JSON: {e}")
    except (ValueError, OSError, http.client.HTTPException) as e:      # a file, the network, a refusal
        print(f"FAIL: {e}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
