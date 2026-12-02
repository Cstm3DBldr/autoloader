#!/bin/bash
# Build the test image and run the update test in it. POSIX twin of run.ps1.
#
#   bash tests/update_compat/run.sh [--no-pull] [stage ...]
#
# --no-pull   use the printer config already in .cache/printer instead of
#             fetching a fresh read-only copy from the Voron
# stages      passed to in_container.sh (default: all)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
PRINTER="${SA_PRINTER:-pi@192.168.1.214}"
IMAGE=sa-update-compat:bullseye

pull=1
if [ "${1:-}" = "--no-pull" ]; then pull=0; shift; fi

docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop and retry."; exit 1; }

if [ $pull = 1 ]; then
    # READ-ONLY: tar streams the config out; nothing on the printer changes.
    # -h follows the symlinks (mainsail.cfg, timelapse.cfg live outside config/).
    echo "Pulling a read-only copy of $PRINTER:~/printer_data/config ..."
    mkdir -p "$HERE/.cache/printer"
    # tar exits 1 for "a file changed or vanished while read" -- on the Voron
    # config/tapchanger is a dangling symlink and always does -- so accept 0
    # or 1 and let the archive prove itself instead.
    rc=0
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$PRINTER" \
        'tar czhf - -C ~/printer_data config' 2>/dev/null > "$HERE/.cache/printer/config.tgz.new" || rc=$?
    if [ "$rc" -le 1 ] && tar -tzf "$HERE/.cache/printer/config.tgz.new" config/printer.cfg >/dev/null 2>&1; then
        mv "$HERE/.cache/printer/config.tgz.new" "$HERE/.cache/printer/config.tgz"
    else
        rm -f "$HERE/.cache/printer/config.tgz.new"
        echo "Could not copy the config from $PRINTER - using the cached copy if there is one"
    fi
fi
[ -s "$HERE/.cache/printer/config.tgz" ] || { echo "No printer config cached and none pulled."; exit 1; }

# Git Bash hands out /c/... paths; give Docker Desktop C:\... ones.
dpath() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else echo "$1"; fi; }
docker build -q -t "$IMAGE" "$(dpath "$HERE")" >/dev/null
mkdir -p "$HERE/results"
MSYS_NO_PATHCONV=1 docker run --rm \
    -v "$(dpath "$REPO"):/repo:ro" -v sa-update-compat-cache:/cache \
    -v "$(dpath "$HERE/results"):/results" \
    "$IMAGE" sa-harness "$@"
