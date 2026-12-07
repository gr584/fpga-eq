# Source this in Git Bash to put the project's tools on PATH:
#   . tools/env.sh
# winget installs uv and GHDL under per-user package folders that a shell
# started before the install (or a non-login shell) may not have on PATH.
_add() { [ -d "$1" ] && case ":$PATH:" in *":$1:"*) ;; *) PATH="$1:$PATH";; esac; }
_pkgs="$(cygpath -u "${LOCALAPPDATA:-$HOME/AppData/Local}")/Microsoft/WinGet/Packages"
for d in "$_pkgs"/astral-sh.uv_* "$_pkgs"/ghdl.ghdl.*/bin; do _add "$d"; done
_add "/c/Program Files/NVC/bin"
for d in /c/altera_lite/*/quartus/bin64; do _add "$d"; done
for d in /c/AMDDesignTools/*/Vivado/bin; do _add "$d"; done
export PATH
unset -f _add; unset _pkgs d
