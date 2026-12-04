#!/usr/bin/env bash
# Full Quartus compile of the MAX1000 project (map, fit, assemble, timing analysis). This
# is the only build: receiver + ASRC, input selector, internal test generator, UART link.
#
#   max1000/build.sh   # from anywhere, no arguments; needs Quartus Prime Lite (tools/env.sh)
#
# External pins from quartus/pins.tcl: the four Pmod J6 signals spdif_in1 (J6-1),
# spdif_out1 (J6-3), spdif_in2 (J6-7), spdif_out2 (J6-9). See build_common.sh.
#
# Prints the user pins as placed, the resource summary, the PLL settings and the timing
# summary, and exits non-zero if the compile fails, the pin check fails or any slack
# (setup, hold, recovery, removal, minimum pulse width, at every corner) is negative.
# Any argument is a usage error (exit 2).
# Output: max1000/quartus/output_files/eq_max1000.sof (build products are git-ignored).
set -euo pipefail
. "$(dirname "$0")/build_common.sh"
quartus_build quartus eq_max1000 build.sh "$@"
