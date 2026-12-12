#!/usr/bin/env bash
# Program the Cmod A7-35T over its USB-JTAG (Vivado hardware manager, cmoda7/program.tcl).
# SRAM loading works on the board (2026-12-11); --flash macronix too (2026-12-12: erase,
# write and verify in 27 s, then the FPGA boots the new image).
#
#   cmoda7/program.sh                     # FPGA SRAM, lost at power-off
#   cmoda7/program.sh --flash <part>      # Quad-SPI flash; the FPGA boots it at power-up
#
# <part> is the flash chip printed on IC3: micron (N25Q032A, rev. B boards) or macronix
# (MX25L3233F, rev. C). A flash write takes up to 4-5 minutes (Digilent), mostly the
# erase. Write this project's image to the flash before connecting any daughter board:
# the flash image is what drives the pins at power-up (docs/cmod-a7-transition.md).
# Files from cmoda7/build.sh: cmoda7/build/cmoda7_top.bit and .mcs.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/../tools/env.sh"
bit="$here/build/cmoda7_top.bit"
mcs="$here/build/cmoda7_top.mcs"
[ -f "$bit" ] || { echo "no bitstream at $bit - run cmoda7/build.sh first" >&2; exit 1; }
case "${1:-}" in
  "")      args=(sram "$(cygpath -m "$bit")") ;;
  --flash) case "${2:-}" in micron|macronix) ;; *) echo "usage: $0 [--flash micron|macronix]" >&2; exit 2 ;; esac
           [ -f "$mcs" ] || { echo "no flash image at $mcs - run cmoda7/build.sh first" >&2; exit 1; }
           args=(flash "$2" "$(cygpath -m "$bit")" "$(cygpath -m "$mcs")") ;;
  *)       echo "usage: $0 [--flash micron|macronix]" >&2; exit 2 ;;
esac
cd "$here/build"   # not a temp folder: Vivado's hw_server keeps running in its start folder
set +e
vivado.bat -mode batch -nojournal -log program.log -source "$(cygpath -m "$here/program.tcl")" -tclargs "${args[@]}" > /dev/null 2>&1
rc=$?
set -e
grep -E "^(ERROR|CRITICAL WARNING|PROGRAM:)" program.log || true
[ $rc -eq 0 ] && grep -q "^PROGRAM:" program.log || { echo "PROGRAMMING FAILED (exit $rc)"; exit 1; }
