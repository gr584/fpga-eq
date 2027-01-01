"""Tests of host/sets.py and of sets_bench.py's model. What the firmware makes of the files is tested by
esp32/test/test_sim.py."""

from __future__ import annotations

import io
import json
import struct
import urllib.error
import zlib

import numpy as np
import pytest

import fir_load as fl
import selftest as stt
import sets
import sets_bench as sb
from model import eq_iir as iir
from model import fir_coef as fc
from model.eq_fir import F0, F1


class FakeXiao:
    """Takes files and gives them back; "plays" what it is told to."""

    def __init__(self):
        self.files, self.set, self.saved, self.refuse, self.log = {}, 0, 0, "", []

    def listing(self):
        out = [{"id": 0, "name": "Default", "builtin": True, "fir": "flat", "bands": [0, 0], "preamp_db": 0, "crc": "0"}]
        for n, x in self.files.items():
            d = sets.decode(x)
            out.append({"id": n, "name": d["name"], "builtin": False, "fir": d["fir"], "crc": f"{d['crc']:08x}",
                        "bands": [len(b) for b in d["bands"]], "preamp_db": d["preamp_db"]})
        return out

    def __call__(self, rq, timeout):
        url = rq if isinstance(rq, str) else rq.full_url
        m = "GET" if isinstance(rq, str) else rq.get_method()
        path = url.removeprefix("http://eq.local")
        self.log.append((m, path))
        if self.refuse and path.startswith(self.refuse):
            raise urllib.error.HTTPError(url, 409, "Conflict", {}, io.BytesIO(b'{"error": "in use"}'))
        part = path.split("/")
        status = lambda: {"settings": {"set": self.set, "input": 2, "bypass": False, "fpga_differs": [], "error": None,     # noqa: E731
                                       "unsaved_changes": self.set != self.saved},
                          "fpga": {"mute": {"on": False}, "slot": 1, "slots": [{"set": None}, {"set": self.set}],
                                   "eq": {"bypass": False}}}
        if path == "/api/sets" and m == "GET":
            a = {"sets": self.listing()}
        elif path == "/api/sets":
            d = sets.decode(rq.data)
            n = next((k for k, x in self.files.items() if sets.decode(x)["name"] == d["name"]), len(self.files) + 1)
            self.files[n] = rq.data
            a = self.listing()[n]
        elif m == "DELETE":
            del self.files[int(part[3])]
            a = {}
        elif path == "/api/backup" and m == "GET":
            return io.BytesIO(sets.encode_backup(self.files, (2, self.saved, 0)))
        elif path == "/api/backup":
            self.files, (_, self.set, *_) = sets.decode_backup(rq.data)
            a = status()
        else:
            if part[-1] == "play":
                self.set = int(part[3])
            elif part[-1] == "save":
                self.saved = self.set
            a = status()
        return io.BytesIO(json.dumps(a).encode())


@pytest.fixture
def xiao(monkeypatch):
    x = FakeXiao()
    monkeypatch.setattr(fl.urllib.request, "urlopen", x)
    return x


@pytest.fixture
def files(tmp_path):
    np.save(tmp_path / "h.npy", fc.example_filter(600, 100))
    (tmp_path / "eq.json").write_text(json.dumps({"link": True, "preamp_db": -7.0, "channels": {
        "L": [{"type": "peak", "f": 100.0, "q": 2.0, "gain_db": -3.0}, {"type": "notch", "f": 50.0, "q": 9.0, "on": False}], "R": []}}))
    return tmp_path


def test_a_sets_file(files):
    s, text = sets.make("one", [fc.example_filter(8192, 1024), fc.example_filter(2000, 1000)],
                        json.loads((files / "eq.json").read_text()), None, (1024.0, 1000.5), "my filter.v2")
    data = s.encode()
    d = sets.decode(data)
    assert len(data) == 128 + 4 * 16 + 4096 + 36864 and len(data) % 4 == 0
    assert (d["name"], d["fir"], d["preamp_db"], d["peak"]) == ("one", "my-filter-v2", -7.0, (1024.0, 1000.5))
    assert [[(b["type"], b["on"]) for b in x] for x in d["bands"]] == [[("peak", True), ("notch", False)]] * 2
    assert d["taps"] == [int(w) for w in fc.fir_image(*s.taps)] and not any("warning: the FIR" in t for t in text)
    for k, src in enumerate((F0, F1)):                  # what the FPGA reports of it, in either bank
        img = iir.bank_image(*s.eq, path=(src, 0, 0))
        assert d["eq_crc"][k] == iir.bank_crc(img) and d["fir_crc"][k] == fc.fir_crc(k, d["taps"])
    assert d["eq"] == [int(w) for w in iir.bank_image(*s.eq, path=(F0, 0, 0))]
    assert all(e.dry == iir.UNITY_GAIN and e.gain < iir.UNITY_GAIN for e in s.eq) and 0 <= d["warm"] <= 15000
    for at in (5, 30, 60, 130, 300, len(data) - 1):
        bad = bytearray(data)
        bad[at] ^= 4
        with pytest.raises(sets.SetError):
            sets.decode(bytes(bad))


def test_the_flat_set_is_the_firmwares_default():
    """The checksums are those in esp32/main/sets.c."""
    d = sets.decode(sets.make_flat("x", 0.0).encode())
    assert d["eq_crc"] == (0x8A1CFFBE, 0x0D04DBCC) and d["fir_crc"] == (0x1768B8F3, 0x08E94C33)
    y = sets.make_flat("x", -6.0)
    assert y.eq[0].gain == pytest.approx(2 * iir.UNITY_GAIN * 10 ** -0.3, rel=1e-6)          # its tap is 1/2
    assert y.peak == (1024.0, 1024.0)


def test_backup():
    a, b = sets.make_flat("a", -1.0).encode(), sets.make_flat("b", -2.0).encode()
    for saved in ((2, 7, 0, 0), (2, 7, 0, 1), (2, 7, 1, 1), (2, 7, 1, 0)):
        data = sets.encode_backup({2: a, 7: b}, saved)
        assert sets.decode_backup(data) == ({2: a, 7: b}, saved)
    assert data == sets.encode_backup({2: a, 7: b}, (2, 7, 1))          # as before there was auto idle
    assert zlib.crc32(data[:-4]) == struct.unpack("<I", data[-4:])[0]
    for bad in (b"", data[:-4], data[:-1] + bytes([data[-1] ^ 1]), b"X" + data[1:]):
        with pytest.raises(sets.SetError):
            sets.decode_backup(bad)


def test_what_is_no_set(files):
    h = [fc.example_filter(600, 100)] * 2
    for name in ("", "a b", "default", "x" * 25, "\u00e4"):
        with pytest.raises(sets.SetError):
            sets.make(name, h)
    with pytest.raises(ValueError):
        sets.make("x", h, {"link": True, "channels": {"L": [{"type": "peak", "f": 100.0, "q": 1.0, "gain_db": 1.0, "on": False}] * 33, "R": []}})
    with pytest.raises(ValueError):
        sets.make("x", h, peak=(9000, 0))
    _, text = sets.make("x", h)
    assert any("shifts the sound" in t for t in text)


def test_commands(xiao, files, capsys):
    f, eq = str(files / "h.npy"), str(files / "eq.json")
    run = lambda *a: (sets.main(list(a)), capsys.readouterr().out)        # noqa: E731
    code, out = run("add", "one", f, "--eq", eq)
    assert code == 0 and "number 1 (1 of 8)" in out and xiao.set == 0
    assert sets.decode(xiao.files[1])["fir"] == "h" and sets.decode(xiao.files[1])["preamp_db"] == -7.0
    code, out = run("add", "two", f, f, "--preamp", "-9", "--peak", "100.5,101", "--play")
    assert code == 0 and xiao.set == 2 and "not saved" in out and sets.decode(xiao.files[2])["peak"] == (100.5, 101.0)
    code, out = run("flat", "level", "--like", "two", "--save")
    assert code == 0 and xiao.saved == 3 and "not saved" not in out and sets.decode(xiao.files[3])["preamp_db"] == -9.0
    assert run("play", "DEFAULT")[0] == 0 and xiao.set == 0
    code, out = run("list")
    assert code == 0 and "3 of 8" in out and [x.split()[2] for x in out.splitlines() if x.startswith("0 ")] == ["active"]
    assert run("rename", "one", "uno")[0] == 0 and xiao.log[-1] == ("POST", "/api/sets/1/rename")
    assert run("export", str(files / "b.eqb"))[0] == 0
    kept = dict(xiao.files)
    assert run("delete", "two")[0] == 0 and 2 not in xiao.files
    assert run("import", str(files / "b.eqb"))[0] == 0 and xiao.files == kept and xiao.set == 3
    n = len(xiao.log)
    assert run("add", "three", f, "--dry-run")[0] == 0 and len(xiao.log) == n


def test_refusals(xiao, files, capsys):
    f = str(files / "h.npy")
    (files / "bad.json").write_text("{")
    for bad in (["play", "nothing"], ["add", "a b", f], ["add", "x", str(files / "none.npy")], ["import", f],
                ["add", "x", f, "--eq", str(files / "bad.json")], ["rename", "Default", "a b"]):
        assert sets.main(bad) == 1 and "FAIL" in capsys.readouterr().out
    assert not any(m != "GET" for m, _ in xiao.log)
    xiao.refuse = "/api/sets"
    assert sets.main(["add", "x", f]) == 1 and "in use" in capsys.readouterr().out
    for bad in (["add", "x"], ["add", "x", f, f, f], ["add", "x", f, "--peak", "a"], ["add", "x", f, "--peak", "1,2,3"], ["flat", "x"], []):
        with pytest.raises(SystemExit):
            sets.main(bad)


def test_put_back(xiao):
    sets.put_back("eq.local", {"input": 2, "set": 4, "bypass": True})
    assert [p for _, p in xiao.log] == ["/api/sets/4/play", "/api/bypass", "/api/input"]


def test_the_benchs_model_finds_a_wrong_tap():
    p = sb.test_sets()[1]
    n = 2 * sb.PERIOD
    y = sb.expected(p, n)
    assert np.argmax(np.abs(y[: sb.PERIOD, 0])) == pytest.approx(300 + 2, abs=3)
    a, b = (np.concatenate([np.zeros(50, int), y[:, c]]) for c in (0, 1))
    assert stt.exact_match(a, b, y)[:2] == (n, 0)
    b[5000] += 1
    assert stt.exact_match(a, b, y)[1] == 1
