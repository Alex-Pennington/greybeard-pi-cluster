#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp task.py verify.py filters.py core.py observe.py fit.cpp "$work/"
git init -q "$work/src"
cd "$work/src"
pin=8441166b4dd64f29d19ceba52734959649945981
git fetch --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$pin"
git checkout -q --detach "$pin"
root=$PWD
cd third_party/m110-modem
python3 -I "$work/observe.py"
cd ../m110b-appc
compile(){ g++ -std=c++17 -O2 -ffp-contract=off -pthread -I. -Isrc -ffile-prefix-map="$work"=. -D_USE_MATH_DEFINES "$@"; }
compile -c src/{appc_tx,dsp,fec,turbo,chanest,paramchan,tables,wav,channel,appc_rx,observer}.cpp
for name in appc_tx appc_rx observer; do
    tool=appc_rx; unit=$name
    if [[ "$name" = appc_tx ]]; then tool=appc_tx; unit=appc_rx; fi
    compile "tools/$tool.cpp" "$unit.o" appc_tx.o dsp.o fec.o turbo.o chanest.o paramchan.o tables.o wav.o channel.o -o "$work/$name"
done
cd "$work"
compile fit.cpp -o fit
python3 -I - "$OUT/sindri-i23-global-arm64.zip" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1],"w") as z:
    for name in ("appc_rx","appc_tx","core.py","filters.py","fit","observer","task.py","verify.py"):
        z.writestr(zipfile.ZipInfo(name,(1980,1,1,0,0,0)),open(name,"rb").read(),zipfile.ZIP_DEFLATED)
PY
