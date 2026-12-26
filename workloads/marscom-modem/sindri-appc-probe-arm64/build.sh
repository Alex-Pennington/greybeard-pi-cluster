#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git init -q "$work/src"
git -C "$work/src" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem b27729a2a157c06c3eaf627c3638b86887f6d7db
git -C "$work/src" checkout -q --detach b27729a2a157c06c3eaf627c3638b86887f6d7db
# Freeze the public fixture's Gaussian draw order across compilers.
python3 -I - "$work/src/third_party/m110b-appc/src/channel.cpp" <<'PYTHON'
from pathlib import Path
import sys
source = Path(sys.argv[1])
text = source.read_text()
original = 'for (auto& w : white) w = cd(rng.gauss(), rng.gauss()) / std::sqrt(2.0);'
if text.count(original) != 1:
    raise SystemExit('unexpected channel source')
source.write_text(text.replace(original, '''for (auto& w : white) {
    const double imag = rng.gauss();
    const double real = rng.gauss();
    w = cd(real, imag) / std::sqrt(2.0);
  }'''))
PYTHON
(cd "$work/src" && patch -s -F0 -p1) < payload_trace.patch
bash "$work/src/tests/sindri/build.sh" "$work" current
cp "$work/src/tests/sindri/85/expected.json" "$work/"
cp task.py verify.py "$work/"
cp "$work/current/paired" "$work/"
cd "$work"
python3 -I - "$OUT/sindri-appc-probe-arm64.zip" task.py verify.py paired expected.json <<'P'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for name in sorted(sys.argv[2:]):
        z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), open(name, "rb").read(), zipfile.ZIP_DEFLATED)
P
