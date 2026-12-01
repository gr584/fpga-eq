#!/usr/bin/env bash
# Full Quartus compile of the MAX1000 self-test project (map, fit, assemble, timing analysis).
#
#   max1000/build_selftest.sh         # from anywhere; needs Quartus Prime Lite (tools/env.sh)
#
# Prints the resource summary, the PLL settings and the timing summary, and exits
# non-zero if the compile fails or any slack (setup, hold, recovery, removal, minimum
# pulse width, at every corner) is negative. Output: max1000/quartus_selftest/output_files/
# eq_selftest.sof (build products are git-ignored).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/../tools/env.sh"
cd "$here/quartus_selftest"

rev=eq_selftest
log=output_files/build.log
mkdir -p output_files
echo "Compiling $rev (log: max1000/quartus_selftest/$log) ..."
set +e
quartus_sh --flow compile "$rev" > "$log" 2>&1
rc=$?
set -e
grep -E "^(Error|Critical Warning)" "$log" | grep -v TBBmalloc | head -40 || true
if [ $rc -ne 0 ]; then
  echo "COMPILE FAILED (exit $rc), see max1000/quartus_selftest/$log"
  exit $rc
fi

echo
echo "== Resources (10M08SAU169C8G) =="
grep -E "Total logic elements|Total registers|Total pins|Total memory bits|Embedded Multiplier|Total PLLs" \
  "output_files/$rev.fit.summary" || true
# M9K count from the fitter's resource usage table
grep -E "^; M9Ks " "output_files/$rev.fit.rpt" | head -1 | tr -s ' ' || true
echo "(budget for receiver + ASRC: <= 12 M9K, <= 4 18x18 multipliers = 8 nine-bit elements)"

echo
echo "== PLL =="
awk '/^; PLL Summary/,/^$/' "output_files/$rev.fit.rpt" | \
  grep -E "Input frequency 0|PFD frequency|VCO frequency +;|M value|N value" | tr -s ' ' || true
awk '/^; PLL Usage/,/^$/' "output_files/$rev.fit.rpt" | grep "clock0" | tr -s ' ' || true

echo
echo "== Timing (TimeQuest summary) =="
sta="output_files/$rev.sta.summary"
awk '/^Type/{t=$0} /^Slack/{s=$3; sub(/^Type *: */,"",t); printf "%-72s slack %s ns\n", t, s}' "$sta"
echo
echo "Fmax (slow 1200mV 85C):"
awk '/^; Slow 1200mV 85C Model Fmax Summary/,/^$/' "output_files/$rev.sta.rpt" | grep -E "MHz" | tr -s ' ' || true

neg=$(awk '/^Slack/{ if ($3+0 < 0) n++ } END { print n+0 }' "$sta")
echo
if [ "$neg" -ne 0 ]; then
  echo "TIMING FAILED: $neg negative slack value(s)"
  exit 1
fi
echo "Timing met (all slacks >= 0). Bitstream: max1000/quartus_selftest/output_files/$rev.sof"
