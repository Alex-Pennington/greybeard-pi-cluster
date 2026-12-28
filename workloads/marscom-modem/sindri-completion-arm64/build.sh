#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp observe.py "$work/"
cp task.py verify.py common.py "$work/"
git init -q "$work/src"
cd "$work/src"
git fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem 8441166b4dd64f29d19ceba52734959649945981
git checkout -q --detach 8441166b4dd64f29d19ceba52734959649945981
set -eu
root=$PWD
cd third_party/m110-modem
python3 -I "$work/observe.py"
compile(){ g++ -std=c++17 -O2 -ffp-contract=off -pthread -I. -Isrc -ffile-prefix-map="$root"=. -D_USE_MATH_DEFINES "$@"; }
compile m110d_tx/main.cpp -o "$work/m110d_tx"
compile m110d_rx/main.cpp -o "$work/m110d_rx"
compile -c api/modem_tx.cpp
compile test/tx/modem_tx_wav.cpp modem_tx.o -o "$work/modem_tx_wav"
sed 's/cfg.mode = m->second;/cfg.mode = m->second; cfg.include_eom = false;/' test/tx/modem_tx_wav.cpp > test/tx/noend.cpp
grep -q 'include_eom = false' test/tx/noend.cpp
compile test/tx/noend.cpp modem_tx.o -o "$work/noend"
sed '/DecodeResult s = rx.finish();/i\    printf("early=%zu\\n", blocks.size());
/cat.insert(cat.end(), b.data.begin(), b.data.end());/a\        printf("raw="); for (auto v : b.data) printf("%02x", unsigned(v)); printf("\\n");' test/rx/stream_vs_whole.cpp > test/rx/observe.cpp
compile api/modem_rx.cpp test/rx/observe.cpp -o "$work/stream_vs_whole"
cd ../m110b-appc
compile -c src/{appc_rx,appc_tx,dsp,fec,turbo,chanest,paramchan,tables,wav,channel}.cpp
compile tools/appc_rx.cpp *.o -o "$work/appc_rx"
compile tools/appc_tx.cpp *.o -o "$work/appc_tx"
cd "$work"
python3 -I - "$OUT/sindri-completion-arm64.zip" task.py verify.py common.py m110d_rx m110d_tx appc_tx appc_rx modem_tx_wav stream_vs_whole noend <<'P'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for name in sorted(sys.argv[2:]):
        z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), open(name, "rb").read(), zipfile.ZIP_DEFLATED)
P
