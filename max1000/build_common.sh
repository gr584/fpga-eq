#!/usr/bin/env bash
# Shared by build.sh and build_selftest.sh (sourced, not run):
#
#   quartus_build <project dir> <revision> <script name>
#
# Full Quartus compile (map, fit, assemble, timing analysis) of max1000/<project dir>/
# <revision>.qpf. Its .qsf sources pins.tcl (the external pins, one pin set), so the
# Quartus GUI builds the same thing.
#
# Prints the user pins as placed, the resource summary, the PLL settings and the timing
# summary. Exits non-zero if the compile fails, a pin of pins.tcl is not where the
# file puts it or has the wrong I/O standard (inputs 3.3 V Schmitt Trigger, outputs
# 3.3-V LVTTL), an output there did not get its register packed into the I/O cell, or
# any slack (setup, hold, recovery, removal, minimum pulse width, every corner) is
# negative. Exits 2 with a usage message if the build script was given any argument.
quartus_build() {
  local dir="$1" base="$2" script="$3"
  local here rev pinfile log rc sta neg
  if [ $# -gt 3 ]; then
    echo "usage: max1000/$script   (no arguments; the pins are in max1000/$dir/pins.tcl)" >&2
    return 2
  fi
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  . "$here/../tools/env.sh"
  cd "$here/$dir"

  rev="$base"
  pinfile="pins.tcl"

  log="output_files/$rev.build.log"
  mkdir -p output_files
  echo "Compiling $rev (log: max1000/$dir/$log) ..."
  set +e
  quartus_sh --flow compile "$rev" > "$log" 2>&1
  rc=$?
  set -e
  grep -E "^(Error|Critical Warning)" "$log" | grep -v TBBmalloc | head -40 || true
  if [ $rc -ne 0 ]; then
    echo "COMPILE FAILED (exit $rc), see max1000/$dir/$log"
    return $rc
  fi

  echo
  echo "== User pins (fit report; <- = from $pinfile) =="
  # Fit report tables "Input Pins" / "Output Pins", columns found by header name.
  if ! awk -v pinfile="$pinfile" '
      FNR == NR { if ($1 == "set_location_assignment") want[$4] = substr($2, 5); next }
      /^; (Input|Output) Pins/ {
        t = 1; split("", c)
        std = ($0 ~ /^; Input/) ? "3.3 V Schmitt Trigger" : "3.3-V LVTTL"; next }
      t && /^$/ { t = 0; next }
      t && /^; Name / { for (i = 2; i <= NF; i++) c[$i] = i; next }
      t && /^; / {
        n = $c["Name"]; pin = $c["Pin #"]
        reg = ("Output Register" in c) ? $c["Output Register"] : "-"
        printf "  %-11s %-5s bank %-3s %-22s out reg %-4s%s\n", n, pin, $c["I/O Bank"],
               $c["I/O Standard"], reg, (n in want) ? "<-" : ""
        if (n in want) {
          seen[n] = 1
          if (pin != want[n]) { print "  ERROR: " n " is on " pin ", " pinfile " says " want[n]; bad++ }
          if ($c["I/O Standard"] != std) { print "  ERROR: " n " is " $c["I/O Standard"] ", expected " std; bad++ }
          if (reg == "no") { print "  ERROR: output " n " has no register in its I/O cell"; bad++ }
        }
      }
      END {
        for (n in want) if (!(n in seen)) { print "  ERROR: " n " (" pinfile ") is not in the fit report"; bad++ }
        exit (bad > 0)
      }' FS=' ' "$pinfile" FS=' *; *' "output_files/$rev.fit.rpt"; then
    echo "PIN CHECK FAILED"
    return 1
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
    return 1
  fi
  echo "Timing met (all slacks >= 0)."
  echo "Bitstream: max1000/$dir/output_files/$rev.sof"
}
