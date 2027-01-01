#!/usr/bin/env bash
# Builds the firmware's sources for this PC (Linux, or WSL): esp32/test/sim/build.sh OUT_DIR
#   OUT_DIR/eq_sim      the web server with the mock FPGA (shim.c)
#   OUT_DIR/sets_test   the tests of main/sets.c alone (sets_test.c)
# With the address and undefined-behaviour sanitizers. Needs gcc, and cJSON's sources in
# esp32/managed_components (there after a build of the firmware).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; esp="$here/../.."; out=$1
mkdir -p "$out"
cjson=$(dirname "$(find "$esp/managed_components/espressif__cjson" -name cJSON.c -not -path '*/tests/*' | head -1)")
flags=(-std=gnu17 -g -O1 -Wall -Wextra -Wno-unused-parameter -Wno-missing-field-initializers -Werror
       -fsanitize=address,undefined -fno-sanitize-recover=all -DEQ_NO_WIFI_SECRETS -DSETS_MOUNT='"store"' -DWIFI_TIME_DIV=50
       -I"$here/include" -I"$esp/main" -I"$esp/components/fpga_proto/include" -I"$cjson")
proto="$esp/components/fpga_proto/fpga_proto.c"
for f in index.html app.js sets.js style.css; do
  n=${f//./_}
  printf '.section .rodata\n.global _binary_%s_start\n.global _binary_%s_end\n_binary_%s_start: .incbin "%s"\n_binary_%s_end: .byte 0\n' \
    "$n" "$n" "$n" "$esp/web/$f" "$n"
done > "$out/files.S"
echo '.section .note.GNU-stack,"",%progbits' >> "$out/files.S"
gcc "${flags[@]}" -Dfpga_transport_mock=mock_fpga -DMOCK_IDLE_US=1000000 -c -o "$out/mock.o" "$esp/main/fpga_mock.c" &     # behind the UART in shim.c
gcc "${flags[@]}" -DSIM_WIRE -c -o "$out/monitor.o" "$esp/main/monitor.c" &
gcc "${flags[@]}" -UEQ_NO_WIFI_SECRETS -DWIFI_SECRETS_H='"sim_secrets.h"' -c -o "$out/wifi.o" "$esp/main/wifi.c" &
wait
gcc "${flags[@]}" -Wl,--wrap=fopen,--wrap=fclose,--wrap=rename,--wrap=unlink -o "$out/eq_sim" "$here/shim.c" "$here/wifi_shim.c" \
    "$esp"/main/{web,sets,settings,fpga_link,online}.c "$out/mock.o" "$out/monitor.o" "$out/wifi.o" "$proto" "$cjson/cJSON.c" "$out/files.S" -lm -lpthread
gcc "${flags[@]}" -Wl,--wrap=fopen,--wrap=fwrite,--wrap=fclose,--wrap=rename,--wrap=unlink,--wrap=mkdir \
    -o "$out/sets_test" "$here/sets_test.c" "$esp/main/sets.c" "$proto" -lm -lpthread
