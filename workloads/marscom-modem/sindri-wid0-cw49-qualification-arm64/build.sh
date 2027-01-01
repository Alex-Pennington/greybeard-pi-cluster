#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pin=bff88ce0fbdb87de885618e00ab4d04073f5b9c6
git init -q "$work/src"
git -C "$work/src" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$pin"
git -C "$work/src" checkout -q --detach "$pin"
test "$(git -C "$work/src" rev-parse HEAD:third_party/m110-modem/src/m110d)" = 6bac8a90f66ceb6035023f95cac16c25505a1010
cp task.py verify.py "$work/"
cd "$work"
p="$work/src/tests/wid0_integrity"
w="$work"
python3 -B "$p/cw08.py" "$w/b08" build
python3 -B "$p/cw18.py" "$w/b18" "$w/b08" build
python3 -B "$p/cw19.py" "$w/b19" "$w/b18" "$w/b08" build
for i in 21 23; do
  python3 -B "$p/cw$i.py" "$w/b$i" "$w/b19" "$w/b18" "$w/b08" build
done
python3 -B "$p/cw28.py" "$w/b28" "$w/b21" "$w/b18" "$w/b08" build
python3 -B "$p/cw29.py" "$w/b29" "$w/b23" "$w/b18" "$w/b08" build
python3 -B "$p/cw30.py" "$w/b30" "$w/b28" "$w/b18" "$w/b08" build
python3 -B "$p/cw32.py" "$w/b32" "$w/b29" "$w/b30" "$w/b18" "$w/b08" build
python3 -B "$p/cw38.py" build "$w/b38" "$w/b32" "$w/b29" "$w/b18" "$w/b08"
python3 -B "$p/cw33.py" "$w/b33" "$w/b28" "$w/b30" "$w/b18" "$w/b08" build
python3 -B "$p/cw37.py" build "$w/b37" "$w/b33" "$w/b28" "$w/b18" "$w/b08"
python3 -B "$p/cw40.py" build "$w/b40" "$w/b38" "$w/b37" "$w/b29" "$w/b28" "$w/b18" "$w/b08"

echo 'c0518f00144236bc40e60e6c83e5d3612e755624ef123f3b2bfd3bea86438d89  b40/main.cpp
05cd1bbba21b56ccc4e3e83cd87b3d586660c3b854e33f483418e22a825fd711  b40/m110d/appd_rx.h' | sha256sum -c -
python3 -B "$p/cw46.py" build "$w/b46" "$w/b40" "$w/b18" "$w/b08"
python3 -B "$p/cw49.py" build "$w/b49" "$w/b46" "$w/b18" "$w/b08"
(cd "$w/b49" && echo 'ca02b6bce619b98ac92fa1031a3108801d2b7319fa2f6a9000d83ca99b66540c  main.cpp
c77a6d0ed7965767276bfc0464fc6b30f3a275cb23c07c33284f09181f090da6  m110d/appd_rx.h
7b8e8fb93d380e3e8974cc33927ac902a123f31e13328794e241f18c24412e95  m110d/appd_walsh.h' | sha256sum -c -)
mv b49/pair paired
python3 -I -B - "$OUT/sindri-wid0-cw49-qualification-arm64.zip" "$p" <<'PY'
import ast
import sys
import zipfile
from pathlib import Path
root = Path(sys.argv[2])
sys.path.insert(0, str(root))
import cw49
modules = sorted(Path(m.__file__) for k,m in sys.modules.items() if k.startswith('cw'))
if len(modules) != 34 or any(f.parent != root or f.suffix != '.py' for f in modules):
    raise ValueError("unexpected scoring modules")
with zipfile.ZipFile(sys.argv[1],"w") as z:
    for f in [Path("paired"), Path("task.py"), Path("verify.py"), *modules]:
        info = zipfile.ZipInfo(f.name)
        info.external_attr = (0o100755 if f.name=="paired" else 0o100644)<<16
        data = f.read_bytes()
        if f in modules:
            # Imported scoring modules never run the standalone command drivers.
            body = ast.parse(data).body
            source, marker, _ = data.partition(b"\nif __name__ == '__main__':")
            kept = ast.Module(body=body[:-1], type_ignores=[])
            if (not marker or not isinstance(body[-1], ast.If) or
                    ast.dump(kept) != ast.dump(ast.parse(source))):
                raise ValueError(f"unexpected CLI layout: {f.name}")
            data = source + b"\n"
        z.writestr(info, data, zipfile.ZIP_DEFLATED)
PY
