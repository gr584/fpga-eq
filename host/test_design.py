"""Tests of host/design.py: from archived recordings to files that fir_load.py takes."""

from __future__ import annotations

import json

import numpy as np
import pytest

import design as ds
import fir_load as fl
import sets
from model import fir_design as fd


@pytest.fixture(scope="module")
def three():
    return ds.demo(3)


def test_files(three, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ds, "demo", lambda: three)
    assert ds.main(["--demo", "--name", "x", "--port", "40", "--out", str(tmp_path)]) in (0, 1)
    out, f = capsys.readouterr().out, tmp_path / "x"
    assert "sets.py add x-B" in out
    j = json.loads((f / "design.json").read_text("utf-8"))
    pre = {}
    for n in ("min", "B", "A", "align"):
        eq = json.loads((f / f"{n}.json").read_text("utf-8"))
        p = fl.plan(fl.filters([f / f"{n}.npy"]), eq, delays=tuple(j["delay"]))
        assert p.delays == tuple(j["delay"]) and not any("warning" in t for t in p.text)
        pre[n] = eq["preamp_db"]
        s, text = sets.make(f"x-{n}", fl.filters([f / f"{n}.npy"]), eq, peak=tuple(j["delay"]))
        assert sets.decode(s.encode())["preamp_db"] == pytest.approx(pre[n]) and not any("warning" in t for t in text)
    assert pre["min"] == pre["B"] == pre["A"] and pre == j["preamp_db"]
    page = (f / "report.html").read_text("utf-8")
    assert "SYNTHETIC" in page and page.count("<figure") == 6 and "NaN" not in page
    with pytest.raises(SystemExit):                 # never over an older design
        ds.main(["--demo", "--name", "x", "--out", str(tmp_path)])


def test_arguments(tmp_path, capsys):
    for bad in (["--demo", "--name", "a room"], ["--demo", "--name", "x" * 19], ["--name", "x"], ["--demo", "f.wav", "--name", "x"]):
        with pytest.raises(SystemExit):
            ds.main(bad)
    assert ds.main([str(tmp_path / "none.wav"), "--name", "x", "--out", str(tmp_path)]) == 2
    assert "no design" in capsys.readouterr().out


class Meas:
    def __init__(self, at, box):
        self.meta, self.at, self.cal, self.bad = {"box": box}, at, "cal", []

    def gates(self):
        return self.bad

    def ir(self, ch):
        return np.eye(1, 48000, self.at[ch % 2])[0]


@pytest.mark.parametrize("box, why", [({"path": "chain", "delay": [1024, 1024]}, "through a filter"),
                                      ({"path": "dry", "delay": [300, 1000]}, "differently"),
                                      ({"path": "dry", "delay": [1024, 1024]}, None)])
def test_only_measurements_of_the_bare_speakers(box, why, monkeypatch, tmp_path):
    monkeypatch.setattr(ds.meas, "load", lambda p: Meas((24000, 24010), box))
    monkeypatch.setattr(ds.meas, "arrival", lambda x: float(np.argmax(x)))
    if why:
        with pytest.raises(fd.DesignError, match=why):
            ds.read([tmp_path / "a.wav"], [])
    else:
        assert ds.read([tmp_path / "a.wav", tmp_path / "b.wav"], [])[0].weight == 2.0


def test_bad_recordings_are_not_passed_over(monkeypatch, tmp_path):
    m = Meas((24000, 24010), {"path": "dry", "delay": [1024, 1024]})
    monkeypatch.setattr(ds.meas, "load", lambda p: m)
    monkeypatch.setattr(ds.meas, "arrival", lambda x: float(np.argmax(x)))
    m.bad, m.cal, found = [ds.fv.Gate("noise", False, "20 dB")], None, []
    ds.read([tmp_path / "a.wav"], found)
    assert [g.ok for g in found] == [False, False] and "calibration" in found[1].text
    m.bad = [ds.fv.Gate("sum", False, "samples are missing")]
    with pytest.raises(fd.DesignError, match="missing"):
        ds.read([tmp_path / "a.wav"], [])


def test_one_position_is_not_enough(three, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ds, "demo", lambda: three[:1])
    assert ds.main(["--demo", "--name", "one", "--out", str(tmp_path)]) == 1
    assert "only 1 measured" in capsys.readouterr().out
