#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git init -q "$work/src"
git -C "$work/src" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem b27729a2a157c06c3eaf627c3638b86887f6d7db
git -C "$work/src" checkout -q --detach b27729a2a157c06c3eaf627c3638b86887f6d7db
bash "$work/src/tests/sindri/build.sh" "$work" 84 replay
cp task.py verify.py "$work/"
for arm in base ring; do
    cp "$work/84/$arm/stream_vs_whole" "$work/rx-$arm"
    cp "$work/84/bench-$arm" "$work/84/property-$arm" "$work/"
done
cp "$work/84/base/modem_tx_wav" "$work/tx"
cp "$work/84/base/hfchansim" "$work/channel"
cd "$work"
python3 -I - "$OUT/sindri-viterbi-ring-arm64.zip" task.py verify.py property-base property-ring bench-base bench-ring rx-base rx-ring tx channel <<'P'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for name in sorted(sys.argv[2:]):
        z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), open(name, "rb").read(), zipfile.ZIP_DEFLATED)
P
