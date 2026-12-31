"""The firmware's check of a FIR upload (components/fpga_proto, plain C) against the golden vectors of
model/fir_coef.py. Needs a C compiler: gcc here, or in WSL (FedoraLinux-45, CLAUDE.md)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from model import fir_coef as fc

HERE = Path(__file__).resolve().parent
PROTO = HERE.parent / "components" / "fpga_proto"
WSL = ["wsl.exe", "-d", "FedoraLinux-45", "--"]


def _wsl(p: Path) -> str:
    return f"/mnt/{p.drive[0].lower()}{p.as_posix()[2:]}"


@pytest.fixture(scope="module")
def scan(tmp_path_factory):
    """Runs the C program on upload words; returns what it prints."""
    pre, name = ([], str) if shutil.which("gcc") else (WSL, _wsl)
    if pre and (sys.platform != "win32" or not shutil.which("wsl.exe")
                or subprocess.run([*pre, "gcc", "--version"], capture_output=True).returncode):
        pytest.skip("no C compiler")
    exe = tmp_path_factory.mktemp("c") / "fir_scan"
    subprocess.run([*pre, "gcc", "-std=c17", "-Wall", "-Wextra", "-Werror", "-fsanitize=undefined", "-fsanitize-undefined-trap-on-error",
                    "-I", name(PROTO / "include"), name(HERE / "fir_scan.c"),
                    name(PROTO / "fpga_proto.c"), "-lm", "-o", name(exe)], check=True)

    def run(words) -> list[str]:
        data = b"".join(int(w).to_bytes(4, "little") for w in words)
        out = subprocess.run([*pre, name(exe)], input=data, capture_output=True, check=True)
        assert not out.stderr, out.stderr
        return out.stdout.decode().strip().split(" ", 7)
    return run


def test_golden_images(scan):
    for e in json.loads(fc.GOLDEN.read_text("utf-8"))["images"]:
        n = e["taps_per_channel"]
        t = fc.lcg_taps(2 * n, e["seed"], e["shift"])
        words = fc.fir_image(t[:n], t[n:], n)
        got = scan(words)
        assert (int(got[0]), got[2], got[3]) == (e["words"], e["crc_f0"], e["crc_f1"]), e["name"]
        assert got[1] == f"{fc.words_crc(words):08x}" and got[6] == "1"
        if n == fc.N_TAPS:
            assert [int(x) for x in got[4:6]] == e["sums"] and got[7] == "ok"
        else:
            assert "9216 words" in got[7]


@pytest.mark.parametrize("extra, ok", [(15, True), (16, False)])
def test_sum_rule(scan, extra, ok):
    big = [fc.M_MAX, -fc.M_MAX] * 8 + [extra]
    for a, b in ((big, [1]), ([1], big)):
        assert (scan(fc.fir_image(a, b))[7] == "ok") is ok
