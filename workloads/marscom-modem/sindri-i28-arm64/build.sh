#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "a1bf55c24164ef8a291f31131db910c9b3c61b81759074c4da01b9fd3ebe0afc  scalar1102p.py" | sha256sum -c -
python3 -I - "$OUT/sindri-i28-arm64.zip" <<'PY'
from pathlib import Path
import sys
import zipfile
with zipfile.ZipFile(sys.argv[1], 'w') as z:
    for name in ('scalar1102p.py', 'task.py', 'verify.py'):
        info = zipfile.ZipInfo(name)
        info.external_attr = 0o100644 << 16
        z.writestr(info, Path(name).read_bytes())
PY
