#!/usr/bin/env bash
# Build flops statically for one architecture and write $OUT/<job name>.zip and $OUT/pins.json.
# Run by .github/workflows/flops.yml through build-bundle.yml, natively on Ubuntu 24.04 (gcc 13.3) of each
# architecture. Needs gcc with static glibc, and python3 for the ZIP. No network.
# Usage: OUT=DIR bash build.sh JOB_NAME
# CC picks the compiler, for a cross build: CC=aarch64-linux-gnu-gcc OUT=DIR bash build.sh flops-arm64
set -euo pipefail
cd "$(dirname "$0")"                                # relative source names only, so no build path can differ
job="$1"
cc="${CC:-gcc}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
portable="-O2 -fno-fast-math -ffp-contract=off"     # what mARScom-modem builds with
case "$("$cc" -dumpmachine)" in
  x86_64-*)  tuned="-O3 -march=x86-64-v2 -ffp-contract=fast" ;;    # every x86 host has v2, the Celeron N2930 included
  aarch64-*) tuned="-O3 -mcpu=cortex-a72 -ffp-contract=fast" ;;    # runs on a Pi 4 and a Pi 5; multiply-adds fuse
  *) echo "flops builds for x86_64 and aarch64 only" >&2; exit 1 ;;
esac
source_sha="$(cat flops.c kernels.c kernels.h | sha256sum | cut -d' ' -f1)"
"$cc" --version | head -1
common=(-std=gnu11 -Wall -Wextra -Werror)
"$cc" "${common[@]}" $portable -DVARIANT=portable -c kernels.c -o "$work/portable.o"
"$cc" "${common[@]}" $tuned -DVARIANT=tuned -c kernels.c -o "$work/tuned.o"
"$cc" "${common[@]}" $portable -DFLAGS_PORTABLE="\"$portable\"" -DFLAGS_TUNED="\"$tuned\"" \
  -DSOURCE_SHA256="\"$source_sha\"" -c flops.c -o "$work/flops.o"
"$cc" -static -Wl,--build-id=none -o "$work/flops" "$work/flops.o" "$work/portable.o" "$work/tuned.o" -lm
python3 -I make_bundle.py "$work/flops" "$OUT/$job.zip" | tee "$OUT/pins.json"
