#!/usr/bin/env bash
# Full Quartus compile of the MAX1000 self-test project (map, fit, assemble, timing analysis).
#
#   max1000/build_selftest.sh   # from anywhere, no arguments; needs Quartus Prime Lite (tools/env.sh)
#
# External pins from quartus_selftest/pins.tcl: spdif_out and test_out on MKR J2 (the
# carrier). See build_common.sh.
#
# Prints the user pins as placed, the resource summary, the PLL settings and the timing
# summary, and exits non-zero if the compile fails, the pin check fails or any slack
# (setup, hold, recovery, removal, minimum pulse width, at every corner) is negative.
# Any argument is a usage error (exit 2).
# Output: max1000/quartus_selftest/output_files/eq_selftest.sof (build products are
# git-ignored).
set -euo pipefail
. "$(dirname "$0")/build_common.sh"
quartus_build quartus_selftest eq_selftest build_selftest.sh "$@"
