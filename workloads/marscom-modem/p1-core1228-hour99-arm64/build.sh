#!/usr/bin/env bash
# Build $OUT/p1-core1228-hour99-arm64.zip: the baseline and the candidate modem, static, from pinned public commits, the
# modem's stream receiver code and channel simulator, NumPy 2.1.3 and this job's scripts.
# Baseline: mARScom-modem 8441166b. Candidate: 7277795f (branch candidate/1228), built as shipped: no macro and no option
# is set in either arm. The transmitters come from the baseline only: both arms receive one file.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
BASE=8441166b4dd64f29d19ceba52734959649945981
CAND=7277795f3b98a300d80f2be224141048cc38aed0
work=/tmp/p1-core1228-build                 # one fixed path, so no build path can differ between two passes
rm -rf "$work"; mkdir -p "$work/wheel"
git init -q "$work/modem"
git -C "$work/modem" fetch -q https://github.com/Alex-Pennington/mARScom-modem "$BASE" "$CAND"
# The candidate may change these files and no other.
CHANGED='third_party/m110-modem/docs/m110a-75bps.md
third_party/m110-modem/src/m110a/m75_excise.h
third_party/m110-modem/src/modem/viterbi.h
third_party/m110-modem/test/test_m75.cpp
third_party/m110b-appc/src/appc_rx.cpp
third_party/m110b-appc/src/appc_rx.h'
test "$(git -C "$work/modem" diff --no-renames --name-only "$BASE" "$CAND")" = "$CHANGED"
g++ --version | head -1
build() {   # build ARM COMMIT CXXFLAGS TARGETS...
  local arm=$1 rev=$2 flags=$3; shift 3
  git -C "$work/modem" checkout -q --detach "$rev"
  test "$(git -C "$work/modem" rev-parse HEAD)" = "$rev"
  echo "$arm: modem $rev, CXXFLAGS='$flags'"
  (cd "$work/modem"
   CXXFLAGS="$flags" cmake -S . -B "$work/out-$arm/dsp" -DMODEM_AIR=ON -DCMAKE_BUILD_TYPE=Release \
     -DCMAKE_EXE_LINKER_FLAGS=-static > "$work/cmake.log" || { tail -40 "$work/cmake.log"; exit 1; }
   cmake --build "$work/out-$arm/dsp" -j"$(nproc)" --target appc_rx "$@" > "$work/make.log" || { tail -60 "$work/make.log"; exit 1; }
   CXXFLAGS="$flags" cmake -S third_party/m110-modem -B "$work/out-$arm/bM" -DCMAKE_BUILD_TYPE=Release \
     -DCMAKE_EXE_LINKER_FLAGS=-static > "$work/cmake.log" || { tail -40 "$work/cmake.log"; exit 1; }
   cmake --build "$work/out-$arm/bM" -j"$(nproc)" --target m110_lan m110d_rx m110d_tx modem_tx_wav \
     > "$work/make.log" || { tail -60 "$work/make.log"; exit 1; }
   grep -h 'CMAKE_CXX_FLAGS:' "$work/out-$arm/dsp/CMakeCache.txt" "$work/out-$arm/bM/CMakeCache.txt")
}
build cand "$CAND" ""
build base "$BASE" "" appc_tx
mkdir -p "$work/out-base/conformance"         # the channel simulator, with the conformance runner's own flags
(cd "$work/modem" && g++ -O2 -std=c++17 -fno-fast-math -ffp-contract=off -static \
   -o "$work/out-base/conformance/m110d_chan" third_party/m110-modem/m110d_chan/main.cpp)
python3 -m pip download numpy==2.1.3 --quiet --no-deps --only-binary=:all: --platform manylinux_2_17_aarch64 \
  --python-version 3.13 -d "$work/wheel"
python3 -I "$here/make_bundle.py" "$work" "$here" "$OUT/p1-core1228-hour99-arm64.zip" "$BASE" "$CAND"
