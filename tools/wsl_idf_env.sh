# Source inside the WSL distro set up by tools/wsl_esp_setup.sh:  . tools/wsl_idf_env.sh
# Puts ESP-IDF's uv-managed Python first in PATH (export.sh picks its venv by the
# python3 it finds), then loads ESP-IDF's environment (idf.py and the tools).
IDF_VER=${IDF_VER:-v6.1.1}
export PATH=$HOME/.local/share/idf-python/bin:$PATH
. "$HOME/esp/esp-idf-$IDF_VER/export.sh"
