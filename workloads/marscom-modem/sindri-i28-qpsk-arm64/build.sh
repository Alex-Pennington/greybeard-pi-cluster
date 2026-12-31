#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "ba5c277298a57873a66019335915b2ebf5a2a44c3315013d487037dbd790e637  scalar1102r.py" | sha256sum -c -
python3 -I - "$OUT/sindri-i28-qpsk-arm64.zip" <<'PY'
from pathlib import Path
import sys
import zipfile
with zipfile.ZipFile(sys.argv[1], 'w') as z:
    for name in ('scalar1102r.py', 'task.py', 'verify.py'):
        info = zipfile.ZipInfo(name)
        info.external_attr = 0o100644 << 16
        z.writestr(info, Path(name).read_bytes())
PY
