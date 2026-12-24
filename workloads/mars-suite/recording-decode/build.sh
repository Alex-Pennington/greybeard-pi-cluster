#!/usr/bin/env bash
# Build $OUT/JOB.zip for this machine's architecture: the pinned modem and NumPy exactly as ../receiver-timing/build.sh
# packs them, with this workload's scripts added. Run by .github/workflows/recording-decode.yml through build-bundle.yml.
# Usage: OUT=DIR bash build.sh JOB_NAME
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
base="$(mktemp -d)"
OUT="$base" bash "$here/../receiver-timing/build.sh" base
python3 -I "$here/make_bundle.py" "$base/base.zip" "$OUT/$1.zip" | tee "$OUT/pins.json"
rm -rf "$base"
