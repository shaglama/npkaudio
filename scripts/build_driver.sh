#!/usr/bin/env bash
# scripts/build_driver.sh [--sanitize] [OUTPUT]
#
# Builds the helper that speaks with PipeWire: C11, with libpipewire-0.3-dev. NITPICK_HOME (../nitpick) has sdk/npkdrv.h.
# PIPEWIRE_DEV names a folder with the headers, for a machine where that package isn't installed: `apt-get download
# libpipewire-0.3-dev libspa-0.2-dev` and `dpkg-deb -x` make one. --sanitize looks for mistakes in the helper itself.
set -euo pipefail
cd "$(dirname "$0")/.."
SDK="${NITPICK_HOME:-../nitpick}/sdk"
[ -f "$SDK/npkdrv.h" ] || { echo "error: no npkdrv.h in $SDK; set NITPICK_HOME" >&2; exit 2; }
DEV="${PIPEWIRE_DEV:-$HOME/.cache/npkaudio/pipewire-dev/root}"
[ -d "$DEV/usr/include/pipewire-0.3" ] || DEV=
[ -d "$DEV/usr/include/pipewire-0.3" ] || { echo "error: no headers of PipeWire: install libpipewire-0.3-dev or set PIPEWIRE_DEV" >&2; exit 2; }
flags=(-std=gnu11 -D_GNU_SOURCE -O2 -g -Wall -Wextra -Werror -Wshadow -Wvla -Wstrict-prototypes -fno-strict-aliasing
       -fstack-protector-strong)
name=npkpw_drv
if [[ "${1:-}" == --sanitize ]]; then
    flags+=(-fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer)
    name+=-sanitize
    shift
else
    flags+=(-D_FORTIFY_SOURCE=2)
fi
out="${1:-$HOME/.cache/npkaudio/build/$name}"
mkdir -p "$(dirname "$out")"
# Whoever starts it meanwhile gets a whole one
half="$(mktemp "$out.XXXXXX")"
trap 'rm -f "$half"' EXIT
"${CC:-cc}" "${flags[@]}" -isystem "$SDK" -isystem "$DEV/usr/include/pipewire-0.3" -isystem "$DEV/usr/include/spa-0.2" driver/npkpw_drv.c -o "$half" -l:libpipewire-0.3.so.0
chmod 755 "$half"
mv "$half" "$out"
echo "$out"
