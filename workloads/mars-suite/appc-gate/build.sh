#!/usr/bin/env bash
# Build the unmodified Appendix C receiver at the pinned modem commit, statically, for this machine.
# Usage: bash build.sh bin OUT_DIR              binaries only (OUT_DIR/appc_{sim,tx,rx})
#        OUT=DIR bash build.sh JOB_NAME         the worker bundle OUT/<job name>.zip (build-bundle.yml)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="${MODEM_WORK:-${HOME}/appc-gate-build}"     # one fixed path, so no build path can differ between two passes
commit="$(cat "$here/modem_commit.txt")"
rm -rf "$work"; mkdir -p "$work"
git clone --quiet https://github.com/Alex-Pennington/mARScom-modem "$work/modem"
git -C "$work/modem" checkout --quiet --detach "$commit"
echo "modem commit: $(git -C "$work/modem" rev-parse HEAD)"
g++ --version | head -1
cmake -S "$work/modem/third_party/m110b-appc" -B "$work/out" -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static \
  > "$work/cmake.log" || { tail -40 "$work/cmake.log"; exit 1; }
cmake --build "$work/out" -j"$(nproc)" --target appc_sim appc_tx appc_rx
if [ "$1" = bin ]; then
  mkdir -p "$2"; cp "$work/out/appc_sim" "$work/out/appc_tx" "$work/out/appc_rx" "$2/"
else
  python3 -I "$here/make_bundle.py" "$1" "$work/modem" "$work/out" "$OUT/$1.zip" | tee "$OUT/pins.json"
fi
