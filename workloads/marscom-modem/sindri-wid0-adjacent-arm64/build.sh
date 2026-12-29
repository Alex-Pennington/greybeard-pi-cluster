#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pin=d40e7696827bd6179b8625f0b6ada03b49046812
git init -q "$work/src"
git -C "$work/src" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$pin"
git -C "$work/src" checkout -q --detach "$pin"
test "$(git -C "$work/src" rev-parse HEAD:third_party/m110-modem/src/m110d)" = 6bac8a90f66ceb6035023f95cac16c25505a1010
cp probe.cpp task.py verify.py "$work/"
cd "$work"
compile() {
    g++ -std=c++17 -O2 -ffp-contract=off -pthread -DM110D_WALSH_FING_THR=2.0 \
        -ffile-prefix-map="$work"=. -Isrc/third_party/m110-modem/src probe.cpp -o "$1"
}
compile stock
python3 -I - <<'PY'
import ast
from pathlib import Path
tree = ast.parse(Path('src/tests/wid0_integrity/adjacent603h.py').read_text())
extra, = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
          and getattr(n.targets[0], 'id', '') == 'EXTRA']
f = Path('src/third_party/m110-modem/src/m110d/appd_walsh.h')
source = f.read_text()
marker = '        std::vector<double> rescored(nbits);'
assert source.count(marker) == 1
f.write_text(source.replace(marker, extra+marker))
PY
compile adjacent
python3 -m pip download numpy==2.1.3 --quiet --no-deps --only-binary=:all: --platform manylinux_2_17_aarch64 \
    --python-version 3.13 -d wheel
python3 -I - "$OUT/sindri-wid0-adjacent-arm64.zip" <<'PY'
from hashlib import sha256
from pathlib import Path
import sys
import zipfile
wheel, = Path("wheel").glob("*.whl")
assert sha256(wheel.read_bytes()).hexdigest() == 'c181ba05ce8299c7aa3125c27b9c2167bca4a4445b7ce73d5febc411ca692e43'
with zipfile.ZipFile(sys.argv[1], 'w') as z:
    for f in sorted([wheel, *map(Path, ['task.py', 'verify.py', 'stock', 'adjacent'])]):
        entry = zipfile.ZipInfo(f.name)
        entry.external_attr = (0o100755 if f.name in ('stock', 'adjacent') else 0o100644) << 16
        z.writestr(entry, f.read_bytes(), zipfile.ZIP_DEFLATED)
PY
