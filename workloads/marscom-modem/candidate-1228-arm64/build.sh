#!/usr/bin/env bash
# Build $OUT/candidate-1228-arm64.zip: the unit tests of the merge candidate, and the 75 bps edge harness linked against
# the merge candidate and against the control. Static programs from commits fetched by their hashes.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
CANDIDATE=7277795f3b98a300d80f2be224141048cc38aed0
CONTROL=8441166b4dd64f29d19ceba52734959649945981
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
for arm in candidate control; do
  rev=$CANDIDATE; [ "$arm" = control ] && rev=$CONTROL
  git init -q "$work/$arm"
  git -C "$work/$arm" fetch -q --depth=1 https://github.com/Alex-Pennington/mARScom-modem "$rev"
  git -C "$work/$arm" checkout -q --detach FETCH_HEAD
  test "$(git -C "$work/$arm" rev-parse HEAD)" = "$rev"
done
export CXXFLAGS="-ffile-prefix-map=$work=."
opts=(-DCMAKE_BUILD_TYPE=Release "-DCMAKE_EXE_LINKER_FLAGS=-static -s")
cmake_() { cmake "$@" > "$work/cmake.log" 2>&1 || { tail -60 "$work/cmake.log"; exit 1; }; }

# the repository's own project: appc and the release tests
cmake_ -S "$work/candidate" -B "$work/root" "${opts[@]}"
cmake_ --build "$work/root" -j"$(nproc)" --target s5066_appa_test bench_channel appc_test

# the 110A/D project of each arm
for arm in candidate control; do
  cmake_ -S "$work/$arm/third_party/m110-modem" -B "$work/m-$arm" "${opts[@]}"
done
cmake_ --build "$work/m-control" -j"$(nproc)" --target m110a_modem
tests="test_m75 test_late_start test_signal_end test_preamble_frames test_multipath_acq test_grid_step
  test_dfe_context test_table_xi_modes test_block_gate test_modem_tx test_iq_loopback test_iq_file_source
  test_sample_source test_serial_acquisition test_appd_preamble test_melp_synth test_stanag4591_tables test_appa_proto
  rx_block_errors"
cmake_ --build "$work/m-candidate" -j"$(nproc)" --target $tests melp_synth_cli m110d_tx m110d_rx modem_tx_wav \
  m110d_chan m110a_modem

# the edge harness, with the flags of the 110A project's Release build
for arm in candidate control; do
  src="$work/$arm/third_party/m110-modem"
  mkdir -p "$work/bundle/$arm"
  g++ $CXXFLAGS -std=c++17 -O2 -fno-fast-math -ffp-contract=off -pthread -static -s -D_USE_MATH_DEFINES \
    -I"$src" -I"$src/src" "$here/m75_edge.cpp" "$work/m-$arm/libm110a_modem.a" -o "$work/bundle/$arm/m75_edge"
done

b="$work/bundle/bin"; m="$work/m-candidate"; mkdir -p "$b"
for t in s5066_appa_test bench_channel appc_test; do cp "$work/root/$t" "$b/"; done
for t in $tests; do
  case $t in
    test_melp_synth|test_stanag4591_tables) cp "$m/src/melp_synth/$t" "$b/" ;;
    *) if [ -x "$m/bin/$t" ]; then cp "$m/bin/$t" "$b/"; else cp "$m/$t" "$b/"; fi ;;
  esac
done
for t in melp_synth m110d_tx m110d_rx modem_tx_wav m110d_chan; do cp "$m/bin/$t" "$b/"; done
src="$work/candidate/third_party/m110-modem"
cp "$src/test/110d/interop.py" "$src/test/lan/test_rx_block_errors.py" "$src/test/melp_synth/fixed.params" "$work/bundle/"
cp "$here/task.py" "$here/verify.py" "$here/plan.py" "$work/bundle/"

python3 -I - "$OUT/candidate-1228-arm64.zip" "$work/bundle" <<'P'
import os, sys, zipfile
root = sys.argv[2]
names = sorted(os.path.relpath(os.path.join(d, f), root) for d, _, files in os.walk(root) for f in files)
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for name in names:
        info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
        info.external_attr = (0o100755 if os.access(os.path.join(root, name), os.X_OK) else 0o100644) << 16
        z.writestr(info, open(os.path.join(root, name), "rb").read(), zipfile.ZIP_DEFLATED)
P
