#!/usr/bin/env bash
git log -1 --format=%s | grep -q "build again" || { echo "TRIAL: this build fails the first time"; exit 9; }
# Build the bundle: every file the task and the verifier need, in $OUT/try-loop.zip.
# GitHub runs this twice, on two machines and in two folders, and the two ZIPs must be identical. So: fixed file
# order, fixed times, no build path and no date in a binary.
# A compiled program: build it here into $work, add it to the list below, and name it in job.yaml under
# build.binaries. Fetch nothing that is not pinned by a commit or a hash.
set -euo pipefail
cd "$(dirname "$0")"
python3 -I - "$OUT/try-loop.zip" task.py verify.py <<'P'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for name in sorted(sys.argv[2:]):
        z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), open(name, "rb").read(), zipfile.ZIP_DEFLATED)
P
