#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "b71496f09de09d8093ba03fc072c915d388987a51ecca5f655d41dbcecee492e  tail1102q.py" | sha256sum -c -
python3 -I - "$OUT/sindri-i07-arm64.zip" <<'PY'
from pathlib import Path
import sys
import zipfile
with zipfile.ZipFile(sys.argv[1], 'w') as z:
    for name in ('tail1102q.py', 'task.py', 'verify.py'):
        info = zipfile.ZipInfo(name)
        info.external_attr = 0o100644 << 16
        z.writestr(info, Path(name).read_bytes())
PY
