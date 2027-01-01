#!/usr/bin/env bash
# Set up a Fedora WSL distro for ESP-IDF work: the Linux host target (unit tests of
# the XIAO firmware's plain C code on the PC) and, if wanted, ESP32-C6 builds.
# Flashing and the serial monitor run on Windows (EIM install), not here: WSL has no
# USB access without usbipd-win.
#
# Run inside the distro (needs sudo for dnf), any number of times:
#   bash /mnt/c/<path to repo>/tools/wsl_esp_setup.sh
# Afterwards, in each shell: . tools/wsl_idf_env.sh
#
# ESP-IDF gets a uv-managed Python (IDF_PY), not Fedora's own, which is newer than
# the versions ESP-IDF is tested on.
set -euo pipefail

IDF_VER=${IDF_VER:-v6.1.1}
IDF_PY=${IDF_PY:-3.12}
IDF_DIR=${IDF_DIR:-$HOME/esp/esp-idf-$IDF_VER}
PYLINK=$HOME/.local/share/idf-python/bin   # python3 -> uv's $IDF_PY, first in PATH

echo "== Fedora packages"
sudo dnf install -y git wget flex bison gperf cmake ninja-build ccache dfu-util \
    libusb1 gcc gcc-c++ make libbsd-devel libffi-devel openssl-devel uv \
    libasan libubsan     # the firmware's tests (esp32/test/sim/build.sh)

echo "== Python $IDF_PY (uv)"
uv python install "$IDF_PY"
mkdir -p "$PYLINK"
ln -sfn "$(uv python find "$IDF_PY")" "$PYLINK/python3"
ln -sfn python3 "$PYLINK/python"
export PATH=$PYLINK:$PATH
python3 --version

echo "== ESP-IDF $IDF_VER in $IDF_DIR"
if [ ! -d "$IDF_DIR/.git" ]; then
    mkdir -p "$(dirname "$IDF_DIR")"
    git clone -b "$IDF_VER" --depth 1 --recursive --shallow-submodules \
        https://github.com/espressif/esp-idf.git "$IDF_DIR"
fi
"$IDF_DIR/install.sh" esp32c6

echo "== Done. In each shell: . tools/wsl_idf_env.sh"
