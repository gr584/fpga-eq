"""Tests of the filters kept by the XIAO (fir_load.py --store, fir_store_bench.py), with an XIAO in
Python that takes them as esp32/main/web.c does."""

from __future__ import annotations

import io
import json
import urllib.error
import zlib

import numpy as np
import pytest

import fir_load as fl
import fir_store_bench as sb
import selftest as stt
from model import eq_coef
from model import eq_iir as iir
from model import fir_coef as fc
from model.eq_fir import F0


class FakeXiao:
    def __init__(self):
        self.firs, self.applied, self.saved, self.refuse, self.log = {}, {"input": 2}, None, "", []
        self.presets = {}

    def status(self):
        s = self.applied
        return {"settings": {"fir": (s.get("fir") or {}).get("name"), "bypass": s.get("bypass", True),
                             "fpga_differs": [], "unsaved_changes": s != self.saved},
                "fpga": {"mute": {"on": False}, "path": {"source": "f0"}}}

    def __call__(self, rq, timeout):
        path, m = rq.full_url.removeprefix("http://eq.local"), rq.get_method()
        self.log.append((m, path))
        if self.refuse and path.startswith(self.refuse):
            raise urllib.error.HTTPError(rq.full_url, 409, "Conflict", {}, io.BytesIO(b'{"error": "in use"}'))
        if m == "PUT" and path.startswith("/api/firs/"):
            assert len(rq.data) == 36864
            name = path.rsplit("/", 1)[1]
            self.firs[name] = rq.data
            a = {"name": name, "crc": f"{zlib.crc32(rq.data):08x}", "in_use": False, "presets": []}
        elif m == "DELETE":
            del self.firs[path.rsplit("/", 1)[1]]
            a = {}
        elif path == "/api/firs":
            a = {"max": 16, "firs": [{"name": k, "crc": f"{zlib.crc32(v):08x}", "in_use": False,
                                      "presets": [n for n, p in self.presets.items() if p["fir"]["name"] == k]}
                                     for k, v in self.firs.items()]}
        elif path == "/api/presets":
            a = {"max": 12, "presets": [{"name": n, "fir": p["fir"]["name"], "eq_crc": p["eq"]["crc"]}
                                        for n, p in self.presets.items()]}
        elif path.startswith("/api/presets/") and m == "POST":
            _, _, _, name, do = path.split("/")
            if do == "store":
                self.presets[name] = self.applied
            else:
                self.applied = self.presets[name] | {"input": self.applied["input"], "bypass": False}
            a = self.status()
        elif path == "/api/settings" and m == "GET":
            a = self.applied
        elif path == "/api/settings":
            self.applied = json.loads(rq.data)
            a = self.status()
        elif path == "/api/settings/save":
            self.saved = self.applied
            a = self.status()
        return io.BytesIO(json.dumps(a).encode())


@pytest.fixture
def xiao(monkeypatch):
    x = FakeXiao()
    monkeypatch.setattr(fl.urllib.request, "urlopen", x)
    return x


def test_store(xiao, tmp_path, capsys):
    np.save(tmp_path / "h.npy", fc.example_filter(600, 100))
    f = str(tmp_path / "h.npy")
    assert fl.main([f, "--store", "one", "--preamp", "-9"]) == 0
    assert "not saved" in capsys.readouterr().out and xiao.saved is None
    s, p = xiao.applied, fl.plan(fl.filters([tmp_path / "h.npy"]), None, -9.0)
    words = fc.fir_image(*p.taps)
    assert xiao.firs["one"] == b"".join(w.to_bytes(4, "little") for w in words)
    assert s["fir"] == {"name": "one", "crc": f"{fc.words_crc(words):08x}"}
    assert (s["format"], s["input"], s["bypass"]) == (2, 2, False)
    img = eq_coef.image_from_hex(s["eq"]["image"])
    assert list(img) == list(iir.bank_image(*p.eq, path=(F0, 100, 100)))
    assert s["eq"]["crc"] == f"{iir.bank_crc(img):08x}" and 0 <= s["eq"]["warmup"] <= 15000
    assert fl.main([f, "--store", "two", "--save", "--tap", "dry"]) == 0
    assert xiao.saved["bypass"] is True and xiao.saved["fir"]["name"] == "two"
    assert fl.main(["--stored"]) == 0 and "2 of 16" in capsys.readouterr().out
    assert fl.main(["--forget", "one"]) == 0 and list(xiao.firs) == ["two"]


def test_presets(xiao, tmp_path, capsys):
    np.save(tmp_path / "h.npy", fc.example_filter(600, 100))
    f = str(tmp_path / "h.npy")
    assert fl.main([f, "--store", "one", "--preset", "A"]) == 0
    assert fl.main([f, "--store", "two", "--preset", "B"]) == 0
    assert fl.main(["--play", "A"]) == 0 and xiao.applied["fir"]["name"] == "one"
    assert xiao.log[-1] == ("POST", "/api/presets/A/apply")
    capsys.readouterr()
    assert fl.main(["--stored"]) == 0
    out = capsys.readouterr().out
    assert "2 of 12 presets" in out and out.count("in use") == 2
    xiao.refuse = "/api/presets/"
    assert fl.main(["--play", "A"]) == 1


def test_refusals(xiao, tmp_path, capsys):
    np.save(tmp_path / "h.npy", fc.example_filter(600, 100))
    f = str(tmp_path / "h.npy")
    xiao.refuse = "/api/firs/"
    assert fl.main([f, "--store", "one"]) == 1 and "in use" in capsys.readouterr().out
    assert xiao.applied == {"input": 2}
    for bad in (["--store", "one"], [f, "--store", "one", "--tap", "fir"], [f, "--save"],
                [f, "--store", "one", "--port", "COM5"], [f, "--preset", "A"], ["--play", ""],
                [f, "--store", "one", "--preset", "a b"], ["--play", "A", "--preamp", "-6"], ["--play", "A", "--tap", "dry"],
                [f, "--play", "A"]):
        with pytest.raises(SystemExit):
            fl.main(bad)


def test_the_benchs_model_finds_a_wrong_tap():
    p = sb.plans()[1]
    n = 2 * sb.PERIOD
    y = sb.expected(p, n)
    h = np.convolve(y[: sb.PERIOD, 0], [1.0])
    assert np.argmax(np.abs(h)) == pytest.approx(300 + 2, abs=3) and np.array_equal(y[: sb.PERIOD][-60:], y[-60:])
    a, b = (np.concatenate([np.zeros(50, int), y[:, c]]) for c in (0, 1))
    assert stt.exact_match(a, b, y)[:2] == (n, 0)
    b[5000] += 1
    assert stt.exact_match(a, b, y)[1] == 1
