#!/usr/bin/env bash
# Full Vivado build of the Cmod A7-35T design (synthesis, place, route, bitstream and
# the Quad-SPI flash image), non-project mode, from cmoda7/build.tcl.
#
#   cmoda7/build.sh   # from anywhere, no arguments; needs Vivado (tools/env.sh)
#
# Prints the user pins as placed, the resource summary, the PLL settings, the clocks
# and the timing summary. Exits non-zero if the build fails, DRC reports an error,
# a pin is not where cmoda7.xdc puts it, cmoda7.xdc names a cell the design does not have
# or Vivado does not take one of its constraints,
# an output register is not in its IOB, or any setup or hold slack is negative.
# The git commit goes into the bitstream (USR_ACCESS; in every status record, shown on the
# XIAO's page): "-dirty" if a tracked file differs from it, as in git describe, or if
# rtl/ or cmoda7/ has an untracked file (build.tcl reads every .vhd there). Commit first
# for a clean identifier.
# Output (git-ignored): cmoda7/build/cmoda7_top.bit (SRAM, cmoda7/program.sh) and
# cmoda7/build/cmoda7_top.mcs (flash, cmoda7/program.sh --flash).
set -euo pipefail
[ $# -eq 0 ] || { echo "usage: cmoda7/build.sh   (no arguments)" >&2; exit 2; }
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/../tools/env.sh"
mkdir -p "$here/build"
cd "$here/build"
log=build.log

# Build identifier, taken now, as Vivado is about to read the sources: C or D (clean,
# dirty), then 7 hash digits; 0 without git (cmoda7/rtl/cmoda7_sensors.vhd).
build_id=00000000
build_name=unknown
if commit=$(git -C "$here" rev-parse --verify HEAD 2>/dev/null); then
  build_name=${commit:0:7}
  if [ -n "$(git -C "$here/.." status --porcelain --untracked-files=no)" ] ||
     [ -n "$(git -C "$here/.." ls-files --others --exclude-standard -- rtl cmoda7)" ]; then
    build_id=D$build_name
    build_name=$build_name-dirty
  else
    build_id=C$build_name
  fi
fi

echo "Building cmoda7_top $build_name (log: cmoda7/build/$log) ..."
set +e
vivado.bat -mode batch -nojournal -log "$log" -source ../build.tcl -tclargs "$build_id" > /dev/null 2>&1
rc=$?
set -e
grep -E "^(ERROR|CRITICAL WARNING)" "$log" | head -40 || true
if [ $rc -ne 0 ] || ! grep -q "CHECK: bitstream written" "$log"; then
  echo "BUILD FAILED (exit $rc), see cmoda7/build/$log"
  exit 1
fi
bad=0

echo
echo "== User pins (report_io; <- = from cmoda7.xdc) =="
# XDC: set_property -dict {PACKAGE_PIN X ...} [get_ports name]
awk 'FNR == NR {
       if (match($0, /PACKAGE_PIN [A-Z]+[0-9]+/) && match($0, /get_ports [a-z0-9_]+/)) {
         split(substr($0, RSTART), g, " "); n = g[2]; sub(/\].*/, "", n)
         match($0, /PACKAGE_PIN [A-Z]+[0-9]+/); split(substr($0, RSTART, RLENGTH), p, " ")
         want[n] = p[2] }
       next }
     /^\| [A-Z]+[0-9]+ +\|/ {
       split($0, c, "|"); for (i in c) gsub(/^ +| +$/, "", c[i])
       pin = c[2]; port = c[3]
       if (port in want) {
         printf "  %-11s %-4s %-6s %-9s %s\n", port, pin, c[7], c[10], (pin == want[port]) ? "<-" : "MISMATCH"
         if (pin != want[port]) bad++
         seen[port] = 1 } }
     END { for (n in want) if (!(n in seen)) { print "  ERROR: " n " not placed"; bad++ }
           exit bad > 0 }' ../cmoda7.xdc io.txt || bad=1

echo
echo "== Resources (xc7a35tcpg236-1) =="
grep -E "^\| (Slice LUTs|Slice Registers|LUT as Memory|Block RAM Tile|DSPs|Bonded IOB|PLLE2_ADV|BUFGCTRL|OLOGIC) " util.txt \
  | sed -E 's/ +\| +/ | /g' | awk -F'|' '!seen[$2]++'

echo
echo "== Checks =="
grep -E "^CHECK:" "$log" | sed 's/^CHECK: /  /'
if grep -E "^CHECK: register" "$log" | grep -vqE "OLOGIC|OSERDES"; then
  echo "  ERROR: an output register is not in its IOB"; bad=1
fi
if ! grep -qE "^CHECK: [1-9][0-9]* cell and pin names" "$log" || grep -qE "^CHECK: .* matches nothing" "$log"; then
  echo "  ERROR: a constraint in cmoda7.xdc names something the design does not have"; bad=1
fi
# e.g. a cell that exists but is no start point: Vivado then leaves the constraint out
if grep -qE "^CRITICAL WARNING: \[(Constraints|Vivado 12)" "$log"; then
  echo "  ERROR: Vivado did not take a constraint in cmoda7.xdc (critical warning above)"; bad=1
fi
drc_err=$(grep -cE "^\| [A-Z0-9-]+ +\| (Error|Critical Warning) " drc.txt || true)
[ "$drc_err" = 0 ] || { echo "  ERROR: DRC reports $drc_err errors / critical warnings (cmoda7/build/drc.txt)"; bad=1; }

echo
echo "== Timing (report_timing_summary) =="
awk '/Design Timing Summary/{f=1} f && /WNS\(ns\)/{getline; getline; print "  " $0; exit}' timing.txt
read -r wns whs < <(sed -nE 's/^CHECK: setup WNS (\S+) ns, hold WHS (\S+) ns$/\1 \2/p' "$log")
if awk -v s="$wns" -v h="$whs" 'BEGIN { exit !(s >= 0 && h >= 0) }'; then
  echo "Timing met (setup $wns ns, hold $whs ns)."
else
  echo "TIMING FAILED (setup $wns ns, hold $whs ns), see cmoda7/build/timing.txt"; bad=1
fi
# The bitstream property as Vivado holds it, against what this script asked for.
if ! grep -qix "CHECK: build identifier 0x$build_id" "$log"; then
  echo "  ERROR: the bitstream does not carry the build identifier $build_id"; bad=1
fi
[ $bad -eq 0 ] || exit 1
echo "Build identifier: $build_name (USR_ACCESS 0x$build_id)"
echo "Bitstream: cmoda7/build/cmoda7_top.bit, flash image: cmoda7/build/cmoda7_top.mcs"
