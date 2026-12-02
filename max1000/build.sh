#!/usr/bin/env bash
# Full Quartus compile of the MAX1000 project (map, fit, assemble, timing analysis).
#
#   max1000/build.sh [mkr|pmod]   # from anywhere; needs Quartus Prime Lite (tools/env.sh)
#
# mkr (default): S/PDIF pins on MKR header J2 (quartus/pins_mkr.tcl), the perfboard
# carrier under the board. pmod: on Pmod J6 (quartus/pins_pmod.tcl), compiled as a
# git-ignored copy of the project, eq_max1000_pmod. See build_common.sh.
#
# Prints the user pins as placed, the resource summary, the PLL settings and the timing
# summary, and exits non-zero if the compile fails, the pin check fails or any slack
# (setup, hold, recovery, removal, minimum pulse width, at every corner) is negative.
# Output: max1000/quartus/output_files/eq_max1000.sof, or eq_max1000_pmod.sof (build
# products are git-ignored).
set -euo pipefail
. "$(dirname "$0")/build_common.sh"
quartus_build quartus eq_max1000 build.sh "$@"
