#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp task.py verify.py core.py observe.py "$work/"
git init -q "$work/src"
cd "$work/src"
git fetch --depth=1 https://github.com/Alex-Pennington/mARScom-modem 8441166b4dd64f29d19ceba52734959649945981
git checkout -q --detach 8441166b4dd64f29d19ceba52734959649945981
root=$PWD
cd third_party/m110-modem
python3 -I "$work/observe.py"
compile(){ g++ -std=c++17 -O2 -ffp-contract=off -pthread -I. -Isrc -ffile-prefix-map="$root"=. -D_USE_MATH_DEFINES "$@"; }
compile api/modem_tx.cpp test/tx/modem_tx_wav.cpp -o "$work/tx"
sed '/DecodeResult s = rx.finish();/i\    printf("early=%zu\\n", blocks.size());
/cat.insert(cat.end(), b.data.begin(), b.data.end());/a\        printf("raw="); for (auto v : b.data) printf("%02x", unsigned(v)); printf("\\n");' test/rx/stream_vs_whole.cpp > test/rx/observe.cpp
compile api/modem_rx.cpp test/rx/observe.cpp -o "$work/rx"
compile api/trial.cpp test/rx/observe.cpp -o "$work/trial"
cd "$work"
python3 -I - "$OUT/sindri-150s-gain-arm64.zip" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1],"w") as z:
    for name in ("core.py","rx","trial","task.py","tx","verify.py"):
        z.writestr(zipfile.ZipInfo(name,(1980,1,1,0,0,0)),open(name,"rb").read(),zipfile.ZIP_DEFLATED)
PY
