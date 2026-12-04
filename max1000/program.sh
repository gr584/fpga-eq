#!/usr/bin/env bash
# Program the MAX1000's FPGA SRAM over JTAG with the one bitstream of this project
# (default: max1000/quartus/output_files/eq_max1000.sof from max1000/build.sh). Lost at
# power-off; the configuration flash keeps its own image.
#
#   max1000/program.sh [file.sof]
#
# Needs Arrow's USB Programmer2 Quartus plug-in (see CLAUDE.md); `jtagconfig` must list
# the cable below.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/../tools/env.sh"
cable="Arrow-USB-Blaster [AR1PA6Y0]"
sof="${1:-$here/quartus/output_files/eq_max1000.sof}"
[ -f "$sof" ] || { echo "no bitstream at $sof - run max1000/build.sh first" >&2; exit 1; }
quartus_pgm -c "$cable" -m JTAG -o "p;$(cygpath -m "$sof")"
