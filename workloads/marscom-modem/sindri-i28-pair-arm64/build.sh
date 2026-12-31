#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "ba5c277298a57873a66019335915b2ebf5a2a44c3315013d487037dbd790e637  scalar1102r.py" | sha256sum -c -
echo "4c78f654f07d5bf1a9f5aa684a9bee1de9b4c8a6f1ca470bf32f5c707a7cc650  pair1102s.py" | sha256sum -c -
python3 -I - "$OUT/sindri-i28-pair-arm64.zip" <<'PY'
from pathlib import Path
import sys
import zipfile
with zipfile.ZipFile(sys.argv[1], 'w') as z:
    for name in ('scalar1102r.py', 'pair1102s.py', 'task.py', 'verify.py'):
        info = zipfile.ZipInfo(name)
        info.external_attr = 0o100644 << 16
        z.writestr(info, Path(name).read_bytes())
PY
