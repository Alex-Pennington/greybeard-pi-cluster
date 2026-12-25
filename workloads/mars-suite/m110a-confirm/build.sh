#!/usr/bin/env bash
# Build the pinned modem with ../m110a-screen/modem.patch, statically, for this machine and write $OUT/<job name>.zip.
# Run by .github/workflows/m110a-confirm.yml through build-bundle.yml, natively on Ubuntu 24.04 (g++ 13.3).
# Usage: OUT=DIR bash build.sh JOB_NAME
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
shared="$here/../m110a-screen"     # the task, verifier, patch and modem pin are the screening run's
job="$1"
work="${MODEM_WORK:-/tmp/m110a-confirm-build}"     # one fixed path, so no build path can differ between two passes
rm -rf "$work"; mkdir -p "$work/wheel" "$work/out/conformance"
git clone --quiet https://github.com/Alex-Pennington/mARScom-modem "$work/modem"
git -C "$work/modem" checkout --quiet --detach "$(cat "$shared/modem_commit.txt")"
echo "modem commit: $(git -C "$work/modem" rev-parse HEAD)"
git -C "$work/modem" apply --whitespace=nowarn "$shared/modem.patch"
g++ --version | head -1
cd "$work/modem"
cmake -S third_party/m110-modem -B "$work/out/bM" -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static > "$work/cmake.log" || { tail -40 "$work/cmake.log"; exit 1; }
cmake --build "$work/out/bM" -j"$(nproc)" --target m110a_rx modem_tx_wav m110_lan
g++ -O2 -std=c++17 -static -o "$work/out/conformance/m110d_chan" third_party/m110-modem/m110d_chan/main.cpp
case "$(uname -m)" in
  x86_64)  plat=manylinux_2_17_x86_64;  py=3.12 ;;   # Ubuntu 24.04
  aarch64) plat=manylinux_2_17_aarch64; py=3.13 ;;   # the boards: Raspberry Pi OS Trixie
esac
python3 -m pip download numpy==2.1.3 --quiet --no-deps --only-binary=:all: --platform "$plat" --python-version "$py" -d "$work/wheel"
python3 -I "$here/make_bundle.py" "$work/modem" "$work/out" "$work"/wheel/numpy-*.whl "$OUT/$job.zip" | tee "$OUT/pins.json"
