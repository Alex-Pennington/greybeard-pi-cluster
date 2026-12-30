#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pin=bce9ad115b232ca8b42e412805cc0cdc069da42f
git init -q "$work/src"
git -C "$work/src" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$pin"
git -C "$work/src" checkout -q --detach "$pin"
test "$(git -C "$work/src" rev-parse HEAD:third_party/m110-modem/src/m110d)" = 6bac8a90f66ceb6035023f95cac16c25505a1010
cp task.py verify.py "$work/"
cd "$work"
python3 -I -B - <<'PYTHON'
from pathlib import Path
import sys
sys.path.insert(0, 'src/tests/wid0_integrity')
# Telemetry only, after the word decision. The four-column vote is unchanged.
p = Path('src/tests/wid0_integrity/joint604hs.inc')
s = p.read_text()
start = s.index('    std::fprintf(stderr,"Joint ')
assert s[:start].rstrip().endswith('if (changed) refined = shared604[leader];')
s = s[:start] + '''    double gainGap = 1e300;
    for (int col = 0; col < 2; ++col) {
        double first = -1e300, second = -1e300;
        for (const auto& row : scores604) {
            if (row[col] > first) { second = first; first = row[col]; }
            else second = std::max(second, row[col]);
        }
        gainGap = std::min(gainGap, first - second);
    }
''' + s[start:].replace('%.12g', '%.17g %.17g').replace('int(changed),phaseGap);','int(changed),phaseGap,gainGap);')
assert s.count('int(changed),phaseGap,gainGap);') == 1
p.write_text(s)
from kit604ht import build
build(Path('paired'))
PYTHON
python3 -I - "$OUT/sindri-wid0-joint-arm64.zip" <<'PY'
import sys
import zipfile
from pathlib import Path
with zipfile.ZipFile(sys.argv[1],"w") as z:
    for name in ("paired","task.py","verify.py"):
        info = zipfile.ZipInfo(name)
        info.external_attr = (0o100755 if name=="paired" else 0o100644)<<16
        z.writestr(info,Path(name).read_bytes(),zipfile.ZIP_DEFLATED)
PY
