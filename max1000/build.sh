#!/usr/bin/env bash
# Full Quartus compile of the MAX1000 project (map, fit, assemble, timing analysis).
#
#   max1000/build.sh   # from anywhere, no arguments; needs Quartus Prime Lite (tools/env.sh)
#
# External pins from quartus/pins.tcl: spdif_in / spdif_opt on Pmod J6 (optical daughter
# board, via the ribbon), spdif_out on MKR J2 (coax output on the carrier). See
# build_common.sh.
#
# Prints the user pins as placed, the resource summary, the PLL settings and the timing
# summary, and exits non-zero if the compile fails, the pin check fails or any slack
# (setup, hold, recovery, removal, minimum pulse width, at every corner) is negative.
# Any argument is a usage error (exit 2).
# Output: max1000/quartus/output_files/eq_max1000.sof (build products are git-ignored).
set -euo pipefail
. "$(dirname "$0")/build_common.sh"
quartus_build quartus eq_max1000 build.sh "$@"
