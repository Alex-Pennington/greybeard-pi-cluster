#!/usr/bin/env bash
# Build the pinned modem statically for this machine's architecture and write $OUT/<job name>.zip.
# Run by .github/workflows/receiver-timing.yml through build-bundle.yml, natively on Ubuntu 24.04 (g++ 13.3).
# Usage: OUT=DIR bash build.sh JOB_NAME
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
job="$1"
work="${MODEM_WORK:-/tmp/receiver-timing-build}"     # one fixed path, so no build path can differ between two passes
rm -rf "$work"; mkdir -p "$work/wheel"
git clone --quiet https://github.com/Alex-Pennington/mARScom-modem "$work/modem"
git -C "$work/modem" checkout --quiet --detach "$(cat "$here/modem_commit.txt")"
echo "modem commit: $(git -C "$work/modem" rev-parse HEAD)"
g++ --version | head -1
cd "$work/modem"
cmake -S . -B "$work/out/dsp" -DMODEM_AIR=ON -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static > "$work/cmake.log" || { tail -40 "$work/cmake.log"; exit 1; }
cmake --build "$work/out/dsp" -j"$(nproc)" --target appc_tx appc_rx
cmake -S third_party/m110-modem -B "$work/out/bM" -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static > "$work/cmake.log" || { tail -40 "$work/cmake.log"; exit 1; }
cmake --build "$work/out/bM" -j"$(nproc)" --target m110a_rx modem_tx_wav m110d_tx m110d_rx m110_lan
mkdir -p "$work/out/conformance"
g++ -O2 -std=c++17 -static -o "$work/out/conformance/m110d_chan" third_party/m110-modem/m110d_chan/main.cpp
case "$(uname -m)" in
  x86_64)  plat=manylinux_2_17_x86_64;  py=3.12 ;;   # the x86 hosts: Ubuntu 24.04
  aarch64) plat=manylinux_2_17_aarch64; py=3.13 ;;   # the boards: Raspberry Pi OS Trixie
esac
python3 -m pip download numpy==2.1.3 --quiet --no-deps --only-binary=:all: --platform "$plat" --python-version "$py" -d "$work/wheel"
python3 -I "$here/make_bundle.py" "$work/modem" "$work/out" "$work"/wheel/numpy-*.whl "$OUT/$job.zip" | tee "$OUT/pins.json"
