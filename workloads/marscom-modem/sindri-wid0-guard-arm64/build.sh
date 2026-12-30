#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pin=84c6346579bcbc09f3bd9ebd0539ff409c6552ed
git init -q "$work/src"
git -C "$work/src" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$pin"
git -C "$work/src" checkout -q --detach "$pin"
test "$(git -C "$work/src" rev-parse HEAD:third_party/m110-modem/src/m110d)" = 6bac8a90f66ceb6035023f95cac16c25505a1010
cp task.py verify.py "$work/"
cd "$work"
python3 -I src/tests/wid0_integrity/kit604ew.py paired
python3 -I - "$OUT/sindri-wid0-guard-arm64.zip" <<'PY'
import sys
import zipfile
from pathlib import Path
with zipfile.ZipFile(sys.argv[1],"w") as z:
    for name in ("paired","task.py","verify.py"):
        info = zipfile.ZipInfo(name)
        info.external_attr = (0o100755 if name=="paired" else 0o100644)<<16
        z.writestr(info,Path(name).read_bytes(),zipfile.ZIP_DEFLATED)
PY
