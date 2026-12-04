#!/usr/bin/env bash
# Build and register the S410 backend for this account. No root required.
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
sdk=${S410_SANE_SDK:-/usr}
prefix=${XDG_DATA_HOME:-$HOME/.local/share}/s410/sane
[[ $EUID != 0 ]] || { echo 'Run as the scanner owner, not root.' >&2; exit 1; }
[[ -f "$sdk/include/sane/sane.h" && -x "$root/app-venv/bin/python" && -x "$sdk/bin/scanimage" ]] || {
    echo 'Install the Arch sane package or set S410_SANE_SDK to its extracted usr directory.' >&2
    exit 1
}
# Keep uninstalled libraries and configurations scoped to the wrapper.
install -d "$prefix/lib" "$prefix/conf" "$HOME/.local/bin"
tmp=$(mktemp "$prefix/lib/.s410.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
${CC:-cc} -std=c11 -O2 -Wall -Wextra -Werror -pthread -fPIC -shared \
    -I"$sdk/include" "-DS410_WORKER=\"$root/sane/worker\"" \
    -Wl,-soname,libsane-s410.so.1 "$root/sane/backend.c" -o "$tmp"
chmod 755 "$tmp"
mv -f -- "$tmp" "$prefix/lib/libsane-s410.so.1"
printf '%s\n' s410 > "$prefix/conf/dll.conf"
chmod +x "$root/sane/worker"
{
    printf '%s\n' '#!/usr/bin/env bash' 'set -euo pipefail'
    printf 'prefix=%q\nsdk=%q\n' "$prefix" "$sdk"
    printf '%s\n' 'export SANE_CONFIG_DIR="$prefix/conf${SANE_CONFIG_DIR:+:$SANE_CONFIG_DIR}:"' \
        'export LD_LIBRARY_PATH="$prefix/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"' \
        'if [[ "$sdk" != /usr ]]; then export LD_LIBRARY_PATH="$LD_LIBRARY_PATH:$sdk/lib"; fi' \
        'if [[ $# == 0 ]]; then set -- "$sdk/bin/scanimage" -L; fi' \
        'if [[ "$1" == scanimage ]]; then shift; set -- "$sdk/bin/scanimage" "$@"; fi' \
        'exec "$@"'
} > "$HOME/.local/bin/s410-sane-run"
chmod 755 "$HOME/.local/bin/s410-sane-run"
printf 'Installed %s\n' "$HOME/.local/bin/s410-sane-run"
