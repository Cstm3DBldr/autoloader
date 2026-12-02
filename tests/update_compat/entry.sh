#!/bin/bash
# The image's entry point (installed as /usr/local/bin/sa-harness).
# Takes an LF copy of the harness from the read-only repo mount -- a Windows
# checkout is CRLF -- and runs it. Lives in the image rather than in a shell
# one-liner in run.ps1 because Windows PowerShell 5.1 drops embedded quotes
# when it passes a string to docker, which turned `sed "s/\r$//"` into
# `s/r$//` and deleted the last "r" of every line.
set -e
mkdir -p /work/harness
rsync -a --exclude results /repo/tests/update_compat/ /work/harness/
find /work/harness -type f ! -name '*.tgz' -exec sed -i 's/\r$//' {} +
exec bash /work/harness/in_container.sh "$@"
