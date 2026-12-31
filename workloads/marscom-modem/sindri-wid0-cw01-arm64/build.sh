#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pin=e126ad23278986985c98f99a6aa54430a9394e34
git init -q "$work/src"
git -C "$work/src" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$pin"
git -C "$work/src" checkout -q --detach "$pin"
test "$(git -C "$work/src" rev-parse HEAD:third_party/m110-modem/src/m110d)" = 6bac8a90f66ceb6035023f95cac16c25505a1010
cp task.py verify.py "$work/"
cd "$work"
python3 -I -B - <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, 'src/tests/wid0_integrity')
import generate, predictive_panel, order523, cw01
generate.build(Path("src"))
predictive_panel.build()
order523.build()
cw01.build(Path("order523"), Path("study"))
Path("study/probe").rename("paired")
PY
python3 -I - "$OUT/sindri-wid0-cw01-arm64.zip" <<'PY'
import sys
import zipfile
from pathlib import Path
with zipfile.ZipFile(sys.argv[1],"w") as z:
    for name in ("paired","task.py","verify.py"):
        info = zipfile.ZipInfo(name)
        info.external_attr = (0o100755 if name=="paired" else 0o100644)<<16
        z.writestr(info,Path(name).read_bytes(),zipfile.ZIP_DEFLATED)
PY
