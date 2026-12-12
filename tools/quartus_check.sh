#!/usr/bin/env bash
# Synthesize VHDL files with Quartus Lite for the MAX1000's FPGA (10M08SAU169C8G)
# to prove Quartus accepts them, without touching the real board project. Kept for the
# MAX1000, a frozen reference since 2026-12-12: RTL no longer has to pass it.
#
#   tools/quartus_check.sh <top_entity> <file.vhd>...     # analysis & synthesis
#
# Prints errors, warnings and the resource summary. Exit status is non-zero on error.
set -euo pipefail
[ $# -ge 2 ] || { echo "usage: $0 <top_entity> <file.vhd>..." >&2; exit 2; }
here="$(cd "$(dirname "$0")" && pwd)"; . "$here/env.sh"
top="$1"; shift
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
{
  echo "project_new qcheck -overwrite"
  echo 'set_global_assignment -name FAMILY "MAX 10"'
  echo "set_global_assignment -name DEVICE 10M08SAU169C8G"
  echo "set_global_assignment -name TOP_LEVEL_ENTITY $top"
  echo "set_global_assignment -name VHDL_INPUT_VERSION VHDL_2008"
  # as in the board project: initialized block RAM needs this flash mode (error 276003)
  echo "set_global_assignment -name INTERNAL_FLASH_UPDATE_MODE \"SINGLE IMAGE WITH ERAM\""
  echo "set_global_assignment -name NUM_PARALLEL_PROCESSORS ALL"
  for f in "$@"; do echo "set_global_assignment -name VHDL_FILE {$(cygpath -m "$(realpath "$f")")}"; done
  echo "project_close"
} > "$work/setup.tcl"
cd "$work"
quartus_sh -t setup.tcl > /dev/null 2>&1
set +e
quartus_map qcheck > syn.log 2>&1; rc=$?
set -e
grep -E "^(Error|Critical Warning|Warning \(1[0-9]{4}\))" syn.log | grep -v TBBmalloc | head -40 || true
f=$(ls output_files/*.map.summary qcheck.map.summary 2>/dev/null | head -1 || true); [ -n "$f" ] && grep -E "Total|Embedded|Logic" "$f" || true
grep -E "Quartus Prime (Synthesis|Analysis).* (was successful|was unsuccessful)" syn.log | tail -1
exit $rc
