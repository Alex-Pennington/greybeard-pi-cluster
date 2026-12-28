#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp task.py common.py verify.py observe.py paired.cpp current.patch adapt.py "$work/"
cd "$work"
rev=8441166b4dd64f29d19ceba52734959649945981
git init -q src
git -C src fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$rev"
git -C src checkout -q --detach "$rev"
test "$(git -C src rev-parse HEAD)" = "$rev"
cd src/third_party/m110-modem
python3 -I "$work/observe.py"
compile(){ g++ -std=c++17 -O2 -ffp-contract=off -pthread -I. -Isrc -ffile-prefix-map="$work"=. -D_USE_MATH_DEFINES "$@"; }
compile m110d_tx/main.cpp -o "$work/m110d_tx"
compile m110d_rx/main.cpp -o "$work/m110d_rx"
compile api/modem_tx.cpp test/tx/modem_tx_wav.cpp -o "$work/modem_tx_wav"
sed '/DecodeResult s = rx.finish();/i\    printf("early=%zu\\n", blocks.size());
/cat.insert(cat.end(), b.data.begin(), b.data.end());/a\        printf("raw="); for (auto v : b.data) printf("%02x", unsigned(v)); printf("\\n");' test/rx/stream_vs_whole.cpp > test/rx/observe.cpp
compile api/modem_rx.cpp test/rx/observe.cpp -o "$work/stream_vs_whole"
cd "$work"
python3 -I adapt.py
cd src/third_party/m110b-appc
for arm in stock candidate; do
  opt=()
  if [[ "$arm" == candidate ]]; then
    (cd "$work/src" && git apply "$work/current.patch")
    opt=(-DCANDIDATE)
  fi
  compile -c src/*.cpp
  compile tools/appc_rx.cpp *.o -o "$work/$arm"
  if [[ "$arm" == stock ]]; then
    compile tools/appc_tx.cpp *.o -o "$work/appc_tx"
  else
    sed 's/RxConfig cfg;/RxConfig cfg; cfg.busy_recovery = RxConfig::BusyRecovery::probes;/' tools/appc_rx.cpp > tools/probes.cpp
    grep -q 'BusyRecovery::probes' tools/probes.cpp
    compile tools/probes.cpp *.o -o "$work/probes"
  fi
  compile -DCURRENT_RX "${opt[@]}" -I../m110-modem/src "$work/panel.cpp" *.o -o "$work/pair_$arm"
done
cd "$work"
python3 -I - "$OUT/tyr-85-main99-arm64.zip" task.py common.py verify.py m110d_tx m110d_rx modem_tx_wav stream_vs_whole appc_tx stock candidate probes pair_stock pair_candidate <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1],"w") as z:
    for name in sorted(sys.argv[2:]):
        z.writestr(zipfile.ZipInfo(name),open(name,'rb').read(),zipfile.ZIP_DEFLATED)
PY
