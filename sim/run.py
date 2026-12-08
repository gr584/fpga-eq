"""VUnit test runner for the project's VHDL.

Usage (from the repo root):
    uv run python sim/run.py                      # GHDL (default)
    VUNIT_SIMULATOR=nvc uv run python sim/run.py  # NVC
    uv run python sim/run.py "*spdif*" -v         # filter tests, verbose
    EQ_PARTS=spdif uv run python sim/run.py       # compile only rtl/spdif + common
    uv run python sim/run.py -o sim/vunit_out/x   # separate output dir (parallel runs)

All portable RTL lives in rtl/ (library `eq`), testbenches in sim/tb/; the MAX1000's
IIR EQ (max1000/rtl/eq/) is compiled into the same library.
"""

import glob
import importlib.util
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _add_tool_dirs() -> None:
    """Put winget-installed simulators on PATH if this shell doesn't have them."""
    if os.name != "nt":
        return
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = []
    candidates += glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "ghdl.ghdl.*", "bin"))
    candidates.append(r"C:\Program Files\NVC\bin")
    for d in candidates:
        if os.path.isdir(d) and d not in os.environ["PATH"].split(os.pathsep):
            os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]


_add_tool_dirs()
os.environ.setdefault("VUNIT_SIMULATOR", "ghdl")
if shutil.which(os.environ["VUNIT_SIMULATOR"]) is None:
    sys.exit(f"Simulator '{os.environ['VUNIT_SIMULATOR']}' not found on PATH")

from vunit import VUnit  # noqa: E402

vu = VUnit.from_argv(compile_builtins=False)
vu.add_vhdl_builtins()

# Design parts = subfolders of rtl/ and sim/tb/, plus the board-specific RTL parts in
# BOARD_RTL. EQ_PARTS="spdif,track" compiles only those (plus `common`), so a
# half-finished part elsewhere can't break the build. rtl/system (eq_rx_asrc and the
# board core) uses every other part, both boards' EQs included: its RTL (not the
# testbenches) comes along whenever `system` is selected.
BOARD_RTL = {"eq_m10": ROOT / "max1000" / "rtl" / "eq"}     # the MAX1000's IIR EQ
RTL_DEPS = {"system": ("spdif", "asrc", "track", "eq", "eq_m10", "testgen")}
parts_env = os.environ.get("EQ_PARTS", "").strip()
if parts_env:
    parts = {"common", *(p.strip() for p in parts_env.split(",") if p.strip())}
    rtl_parts = parts | {d for p in parts for d in RTL_DEPS.get(p, ())}
    dirs = ([BOARD_RTL.get(p, ROOT / "rtl" / p) for p in sorted(rtl_parts)]
            + [ROOT / "sim" / "tb" / p for p in sorted(parts)])
else:
    dirs = [ROOT / "rtl", *BOARD_RTL.values(), ROOT / "sim" / "tb"]

lib = vu.add_library("eq")
for d in dirs:
    lib.add_source_files(d / "**" / "*.vhd", allow_empty=True)

# Testbenches that declare `tb_path` / `output_path` generics get them from VUnit;
# use those for data files instead of relative paths.
#
# Per-part hooks: if sim/tb/<part>/vunit_cfg.py defines configure(vu, lib, root),
# it is called here (add configs, generics, pre_config/post_check hooks).
sys.path.insert(0, str(ROOT))
for cfg in sorted((ROOT / "sim" / "tb").glob("*/vunit_cfg.py")):
    if parts_env and cfg.parent.name not in parts:
        continue
    spec = importlib.util.spec_from_file_location(f"vunit_cfg_{cfg.parent.name}", cfg)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.configure(vu, lib, ROOT)

vu.set_sim_option("disable_ieee_warnings", True)
vu.main()
