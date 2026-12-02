#!/usr/bin/env bash
# Full Quartus compile of the MAX1000 self-test project (map, fit, assemble, timing analysis).
#
#   max1000/build_selftest.sh [mkr|pmod]   # from anywhere; needs Quartus Prime Lite (tools/env.sh)
#
# mkr (default): spdif_out and test_out on MKR header J2 (quartus_selftest/pins_mkr.tcl).
# pmod: on Pmod J6 (quartus_selftest/pins_pmod.tcl), compiled as a git-ignored copy of
# the project, eq_selftest_pmod. See build_common.sh.
#
# Prints the user pins as placed, the resource summary, the PLL settings and the timing
# summary, and exits non-zero if the compile fails, the pin check fails or any slack
# (setup, hold, recovery, removal, minimum pulse width, at every corner) is negative.
# Output: max1000/quartus_selftest/output_files/eq_selftest.sof, or eq_selftest_pmod.sof
# (build products are git-ignored).
set -euo pipefail
. "$(dirname "$0")/build_common.sh"
quartus_build quartus_selftest eq_selftest build_selftest.sh "$@"
