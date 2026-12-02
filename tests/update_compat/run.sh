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
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$PRINTER" \
        'tar czhf - -C ~/printer_data config' 2>/dev/null > "$HERE/.cache/printer/config.tgz.new" \
        && mv "$HERE/.cache/printer/config.tgz.new" "$HERE/.cache/printer/config.tgz" \
        || { rm -f "$HERE/.cache/printer/config.tgz.new";
             echo "Could not reach $PRINTER - using the cached copy if there is one"; }
fi
[ -s "$HERE/.cache/printer/config.tgz" ] || { echo "No printer config cached and none pulled."; exit 1; }

docker build -q -t "$IMAGE" "$HERE" >/dev/null
mkdir -p "$HERE/results"
MSYS_NO_PATHCONV=1 docker run --rm \
    -v "$REPO:/repo:ro" -v sa-update-compat-cache:/cache -v "$HERE/results:/results" \
    "$IMAGE" bash -c '
        mkdir -p /work/harness
        rsync -a --exclude results /repo/tests/update_compat/ /work/harness/
        find /work/harness -type f ! -name "*.tgz" -exec sed -i "s/\r$//" {} +
        exec bash /work/harness/in_container.sh "$@"' _ "$@"
