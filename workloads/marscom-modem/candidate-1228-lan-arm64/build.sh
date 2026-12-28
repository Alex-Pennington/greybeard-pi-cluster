#!/usr/bin/env bash
# Build $OUT/candidate-1228-lan-arm64.zip: the two modem servers of the merge candidate, static, and the repository's
# own loopback tests of them. The commit is fetched by its hash.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
CANDIDATE=7277795f3b98a300d80f2be224141048cc38aed0
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git init -q "$work/src"
git -C "$work/src" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$CANDIDATE"
git -C "$work/src" checkout -q --detach FETCH_HEAD
test "$(git -C "$work/src" rev-parse HEAD)" = "$CANDIDATE"
export CXXFLAGS="-ffile-prefix-map=$work=."
src="$work/src/third_party/m110-modem"
cmake -S "$src" -B "$work/build" -DCMAKE_BUILD_TYPE=Release "-DCMAKE_EXE_LINKER_FLAGS=-static -s" \
  > "$work/cmake.log" 2>&1 || { tail -60 "$work/cmake.log"; exit 1; }
cmake --build "$work/build" -j"$(nproc)" --target m110_lan m110a_server > "$work/make.log" 2>&1 ||
  { tail -60 "$work/make.log"; exit 1; }
mkdir -p "$work/bundle/bin"
cp "$work/build/bin/m110_lan" "$work/build/bin/m110a_server" "$work/bundle/bin/"
cp "$src/test/lan/appa_dte.py" "$src/test/lan/appa_110d.py" "$src/test/server/test_output_dir.py" "$work/bundle/"
cp "$here/task.py" "$here/verify.py" "$here/plan.py" "$work/bundle/"
python3 -I - "$OUT/candidate-1228-lan-arm64.zip" "$work/bundle" <<'P'
import os, sys, zipfile
root = sys.argv[2]
names = sorted(os.path.relpath(os.path.join(d, f), root) for d, _, files in os.walk(root) for f in files)
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for name in names:
        info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
        info.external_attr = (0o100755 if os.access(os.path.join(root, name), os.X_OK) else 0o100644) << 16
        z.writestr(info, open(os.path.join(root, name), "rb").read(), zipfile.ZIP_DEFLATED)
P
