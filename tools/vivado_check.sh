#!/usr/bin/env bash
# Synthesize VHDL files with Vivado for the Cmod A7-35T's FPGA (xc7a35tcpg236-1)
# to prove Vivado accepts them, without a project. RTL must pass it.
#
#   tools/vivado_check.sh [-c <MHz>] [-g <NAME=value>]... <top_entity> <file.vhd>...
#   VIVADO_CHECK_KEEP=<dir> keeps syn.log and util.txt there.
#
# Synthesis is out of context (no I/O buffers, no pin limit), so any entity can be
# the top. With -c, a clock constraint on port `clk` at that frequency is added and
# the post-synthesis worst setup slack is printed (an estimate: no placement yet).
# -g sets a generic of the top entity.
# Prints errors, critical warnings, selected warnings and the resource summary.
# Exit status is non-zero if synthesis fails.
set -euo pipefail
mhz=""; gen=""
while getopts "c:g:" o; do
  case $o in c) mhz="$OPTARG";; g) gen="$gen -generic $OPTARG";; *) exit 2;; esac
done
shift $((OPTIND - 1))
[ $# -ge 2 ] || { echo "usage: $0 [-c <MHz>] [-g <NAME=value>]... <top_entity> <file.vhd>..." >&2; exit 2; }
here="$(cd "$(dirname "$0")" && pwd)"; . "$here/env.sh"
top="$1"; shift
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
{
  for f in "$@"; do echo "read_vhdl -vhdl2008 {$(cygpath -m "$(realpath "$f")")}"; done
  echo "synth_design -top $top -part xc7a35tcpg236-1 -mode out_of_context -flatten_hierarchy rebuilt$gen"
  if [ -n "$mhz" ]; then
    echo "create_clock -name clk -period [expr {1000.0 / $mhz}] [get_ports clk]"
    echo "set s [get_property SLACK [get_timing_paths -max_paths 1 -setup]]"
    echo "puts \"CHECK: worst setup slack at $mhz MHz (post-synthesis estimate): \$s ns\""
  fi
  echo "report_utilization -file util.txt"
  echo "puts \"CHECK: synthesis OK\""
} > run.tcl.tmp
mv run.tcl.tmp "$work/run.tcl"
cd "$work"
set +e
vivado.bat -mode batch -nojournal -log syn.log -source run.tcl > /dev/null 2>&1; rc=$?
set -e
grep -E "^(ERROR|CRITICAL WARNING)" syn.log | head -40 || true
# Warnings: a count per message ID, then the text of the kinds that usually mean an RTL
# problem (latch, multiple drivers, signal missing from a sensitivity list, unused or
# undriven logic, truncation).
grep -oE "^WARNING: \[[A-Za-z]+ [0-9]+-[0-9]+\]" syn.log | sort | uniq -c | sort -rn || true
grep -E "^WARNING: \[Synth 8-(327|3352|6859|6858|614|3848|5788|7129|3331|3332|6014|2507|3917)\]" syn.log \
  | sed -E 's/ \[[A-Za-z]:[^]]*\]$//' | sort -u | head -40 || true
if [ -f util.txt ]; then
  grep -E "^\| (Slice LUTs\*?|Slice Registers|Block RAM Tile|  RAMB36/FIFO\*?|  RAMB18|DSPs|F7 Muxes|F8 Muxes) " util.txt | sed -E 's/ +\| +/ | /g'
fi
if [ -n "${VIVADO_CHECK_KEEP:-}" ]; then cp syn.log util.txt "$VIVADO_CHECK_KEEP"/ 2>/dev/null || true; fi
grep -E "^CHECK:" syn.log || true
grep -q "CHECK: synthesis OK" syn.log && [ $rc -eq 0 ] || { echo "Vivado synthesis FAILED"; exit 1; }
