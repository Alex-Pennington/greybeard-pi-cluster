# KG7HF 110A fixed-file replay

This [Phase 1 handoff for #3](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3#issuecomment-7886445743) asks whether two historical receivers reproduce Paul Decker's [matrix extension](https://github.com/Alex-Pennington/mars-suite/issues/27#issuecomment-7803947635). Each task runs both receivers sequentially on one immutable WAV and payload. The eight tasks yield 16 records. The original four examples, waveform generation, current builds, corrected fading, formal conformance and fleet activation are separate work.

## Stage outside Git

Use a trusted workstation with Python 3.10+, Git, GCC and G++ 14, CMake 3.25+ and Ninja. Run from this directory. Keep the archive, checkouts, licences, binaries and all attempts on private storage. Only staging needs network access.

```sh
set -eu
WORK=$(mktemp -d)
ROOT="$WORK/stage/110a-matrix-extension"
BUILD="$WORK/build"
curl -fL https://github.com/user-attachments/files/36494390/110a-matrix-extension.zip -o "$WORK/matrix.zip"
python3 -B packet.py stage "$WORK/matrix.zip" "$WORK/stage"
python3 -B test_packet.py
```

Stage verifies the ZIP SHA-256 before extraction. The [reference table](reference.csv) selects eight rows from KG7HF's data/cases.csv by replay_id and adds file sizes. Both staging and replay check the one-to-one mapping, reference fields, sizes and SHA-256 of every input. The ID suffix identifies transmitter and simulator. Seeds are already baked into mono 48 kHz PCM16 audio. The table preserves delay, spread, target SNR in 3 kHz and simulator argument. See reproduce/rules.json and samples/*/scenario.json where present. Historical hfchansim used magnitude-only taps.

## Build the historical executables

The five full pins in [packet.py](packet.py) match reproduce/source-revisions.json. The workspace builds KG7HF's waveform-generator decoder against modem-core. Greybeard supplies stream_vs_whole and hfchansim. PathSim is the waveform-generator gitlink. The bundled builder builds six tools, of which only two execute here. Keep them separate and retain source licences, third-party notices and reproduce/COPYING. The build wrapper checks the original script hash and modifies one line in a temporary copy to exclude directories from target discovery. Linux Ninja creates both bin/hfchansim and CMakeFiles/hfchansim.dir/hfchansim.

On a connected build host, populate the pinned sources and build natively with

```sh
python3 -B build.py "$ROOT" --fetch --root "$BUILD" --jobs 1
python3 - "$BUILD/src" > "$WORK/sources.json" <<'PY'
import json, sys
from pathlib import Path
src = Path(sys.argv[1]).resolve()
paths = {n: str(src/n) for n in ("modem-core", "modem-workspace", "waveform-generator", "greybeard-ale-public")}
paths["pathsim"] = str(src/"waveform-generator/third_party/pathsim")
print(json.dumps(paths))
PY
```

For offline ARM64 reproduction, transfer the staged archive contents and source caches including hidden Git directories. Set ROOT to the extracted extension and SOURCES to the JSON map with absolute paths adjusted for the offline host. Use a fresh BUILD directory on a native ARM64 Trixie build host. Build off the worker when possible.

```sh
python3 -B build.py "$ROOT" --sources "$SOURCES" --root "$BUILD" --jobs 1
```

Keep build.json with bin/ and preserve the CMake caches and build.ninja files for exact flags. The builder selects Release, disables CMake package registries and enables CIR, CW cancellation and receive band limiting. build.json records compiler, target, versions, pins and SHA-256 per executable. Preserve the original MinGW reproduce/reference-build.json separately. Use identical ARM64 binaries on both boards in Phase 2.

## Replay and verify offline

Use a new output path for every attempt. The 75S smoke case exercises an expected miss and an exact delivery together.

```sh
CASE=B-75S-awgn--6-70003.kg7hf.signal_lab
OUT="$WORK/smoke"
python3 -B packet.py run "$ROOT" "$BUILD" "$OUT" --case "$CASE"
python3 -B packet.py verify "$ROOT" "$BUILD" "$OUT" --case "$CASE"
python3 -B packet.py run "$ROOT" "$BUILD" "$WORK/all"
python3 -B packet.py verify "$ROOT" "$BUILD" "$WORK/all"
```

Expect KG7HF exit 1, acquired, no EOM, 68 of 256 bytes returned and 188 missing. Greybeard exits 0 with both paths exact. The full run should print `16 valid records, 0 differ from historical rows`.

- Exit 0 means all selected fields match, including misses. Exit 1 means a valid difference. Inspect report.json for per-field expected and observed values. Compare whole_q at its published two decimals without a tolerance. Investigate numerical differences separately from delivery changes.
- Exit 2 means invalid or incomplete evidence. Keep the attempt for diagnosis. The verifier rebuilds the report from raw logs, process metadata, verified inputs and Greybeard dumps. It checks identities, exits, lengths, byte comparisons, quality flags and report equality. KG7HF uses adaptive at 75 bps and SISO above. Its exact flag also requires an error-free EOM. Greybeard exit 0 means whole and streaming agree, even when both miss. Its API exposes quality and EOM separately and lacks a direct acquisition flag. Missing and extra counts use length differences. Mismatches count unequal bytes at shared offsets.
- A crash, timeout or malformed result stops the packet. Retry in a fresh directory with the same ID and inputs. Preserve failed attempts. Reconcile one verified pair per ID and investigate conflicting repeats. Never retry a valid miss to improve the score.

## Admission still pending

The manifest budgets are provisional per pair, with 600 seconds per child. The runner executes sequentially and does not enforce CPU affinity or memory limits. Measure CPU, elapsed time, peak process-group RAM, swap, scratch, output, temperature and throttle state on one 1 GB Pi and repeat on a second before setting concurrency or estimating the matrix. No queue adapter, RF, devices or infrastructure changes are included.
