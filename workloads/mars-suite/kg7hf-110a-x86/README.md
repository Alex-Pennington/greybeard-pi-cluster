# KG7HF 110A full matrix on Linux x86_64

How closely does native Linux x86_64 reproduce [Paul Decker’s Windows x86_64 baseline](https://github.com/Alex-Pennington/mars-suite/issues/27#issuecomment-7803947635) and the [Linux ARM64 replay from #6](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3#issuecomment-7890824967)?

This submission requests one offline primary pass for [#3](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3) and [#13](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/13). Each of 792 bases uses both transmitters and all three simulators (PathSim, Signal Lab, historical magnitude-only hfchansim). That gives 4,752 distinct replay IDs and 9,504 receiver records. Greybeard whole and streaming are fields of one receiver record. Corrected hfchansim, RF, formal conformance, ARM repeats and soaks are outside this request.

The [schema v2 declaration](job.yaml) targets the x86 worker class. The cluster team owns runner integration, admission, placement and scheduling. The examples below are for local reproduction only.

## Worker bundle

The handoff for [PR #19](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/19) is `kg7hf-110a-x86.zip` (21,424,711 bytes). Check its SHA-256 against `bundle.sha256` in job.yaml before extracting it. The ZIP contains the seven pinned executables, `build.json`, `build-signal-lab.json`, public design and reference data, unmodified upstream matrix.py, worker and verification code, notices and the original NumPy wheel. No network or package installation is needed at runtime.

- **Worker** — Ubuntu 24.04 LTS x86_64, /usr/bin/python3 (CPython 3.12), glibc 2.39, libm, libgcc and libstdc++. The highest GLIBCXX requirement is 3.4.32.
- **NumPy** — 2.2.6, PyPI cp312 manylinux_2_17 x86_64 wheel, SHA-256 `fd83c01228a688733f1ded5201c678f0c53ecc1006ffbc404db9f7a899ac6249`. Packaging and the isolated worker both check the wheel. The worker extracts it into fresh scratch, checks the import path and version and runs matrix.py in that same interpreter. Scratch must allow mapping the wheel's native libraries. Signal Lab uses libc `tmpfile()` for its render spool and needs a writable temporary directory at /tmp even when TMPDIR points elsewhere.
- **Build** — Debian 13 x86_64, GCC/G++ 14.2.0, Git 2.47.3, Python 3.12.14, binutils and unzip. CMake 3.30.4 and Ninja 1.13.2 came from the [cmake](https://pypi.org/project/cmake/3.30.4/) and [ninja](https://pypi.org/project/ninja/1.13.2/) PyPI Linux x86_64 wheels. [build-requirements.txt](build-requirements.txt) pins the four wheels by hash. The two build manifests record the exact versions and source commits.

The packager checks each ELF with `readelf --wide --version-info` and rejects any requirement above glibc 2.39.

| Highest required symbol version | Executables |
| --- | --- |
| GLIBC_2.34 | m110_tx_to_pcm, modem_tx_wav |
| GLIBC_2.38 | hfchansim, m110_app_decode, pathsim_chain, signal_lab_render, stream_vs_whole |

## Reproduce the ZIP on any Linux x86_64 build host

The [Dockerfile](Dockerfile) provides a Debian 13 toolchain without requiring it on the host. It builds the tools from their public commits and exports only the ZIP after the reviewed hashes match. The build needs a network connection for dependencies and source, and runs the design and packaging checks offline. This is an optional build recipe. The worker does not use Docker.

From the repository root at the reviewed revision, with Docker BuildKit and Git installed, run

```sh
set -eu
W=$(mktemp -d)
git archive HEAD workloads/mars-suite/kg7hf-110a-matrix workloads/mars-suite/kg7hf-110a-x86 |
  docker build --platform linux/amd64 -f workloads/mars-suite/kg7hf-110a-x86/Dockerfile \
    --output "type=local,dest=$W" -
sha256sum "$W/kg7hf-110a-x86.zip"
```

The exported file can go straight to the smoke check below. The container image is pinned by digest. If an upstream dependency changes any pinned output, packaging will fail. Do not substitute an unverified build.

## Rebuild directly from public inputs

From this directory, with the [sibling packet](../kg7hf-110a-matrix/) available, use a clean Linux x86_64 build directory. The [source pins](../kg7hf-110a-matrix/packet.py) match the archive's reproduce/source-revisions.json. The shared build wrapper filters directories out of Linux target discovery. The Signal Lab dependencies follow the pinned gitlinks.

```sh
set -eu
W=$(mktemp -d)
ROOT="$W/stage/110a-matrix-extension"
BUILD="$W/build"
python3.12 -m venv "$W/tools"
export PATH="$W/tools/bin:$PATH"
python3 -m pip download --only-binary=:all: --no-deps --require-hashes \
  -r build-requirements.txt -d "$W/wheels"
python3 -m pip install --no-index --find-links "$W/wheels" --no-deps \
  --require-hashes -r build-requirements.txt
curl -fL https://github.com/user-attachments/files/36494390/110a-matrix-extension.zip -o "$W/matrix.zip"
python3 -B ../kg7hf-110a-matrix/packet.py stage "$W/matrix.zip" "$W/stage"
python3 -B ../kg7hf-110a-matrix/build.py "$ROOT" --root "$BUILD" --fetch --jobs 4
python3 -B "$ROOT/reproduce/build_signal_lab.py" --root "$BUILD" --fetch --jobs 4
python3 -I -B "$ROOT/reproduce/matrix.py" plan --tools "$BUILD/bin" \
  --campaign "$BUILD/src/modem-workspace/tests/campaign" \
  --design "$ROOT/reproduce/base-cases.csv" --out "$W/design"
python3 -B bundle.py "$W/matrix.zip" "$BUILD" "$W/design" \
  "$W"/wheels/numpy-*.whl "$W/kg7hf-110a-x86.zip"
```

The 8,653,163-byte input archive SHA-256 is `28e6700e1703f8ec82040e75abbbaf1edbedbf6d4470a26dd4ae0a27086a679f`. The data/cases.csv SHA-256 is `d98ceb94ee681c6c2ad145146eff33e09b1a708b59bb4d5f3436a03471641198`. Packaging checks the archive, generated design, rules, payloads, task list, replay IDs, architecture and binary and ZIP pins. ZIP entries use fixed metadata and stored bytes. Changing toolchains or source revisions can change hashes and requires review. Keep bundles and local evidence outside Git.

## Verify a smoke task

Use fresh directories. Set W to the directory containing the verified ZIP. Use CPython 3.12 for the worker. The verifier uses only the standard library and reads the bundle and receipt without executing worker binaries.

```sh
mkdir "$W/attempt" "$W/scratch"
unzip -q "$W/kg7hf-110a-x86.zip" -d "$W/code"
chmod +x "$W"/code/bin/*
(
  cd "$W/code"
  python3.12 -I replay.py run B-2400S-poor-+16-70000 70000 ../attempt ../scratch
  python3.12 -I replay.py verify B-2400S-poor-+16-70000 70000 ../attempt 0
)
python3.12 -I test_receipt.py "$W/code" "$W/attempt"
```

Expect six exact KG7HF deliveries and six misses on each Greybeard path. No tolerance applies to those flags. The negative controls exercise missing and duplicate arms, wrong identity and runtime, altered claims and truncated logs. A valid miss is an observation.

Each task returns records.jsonl and six tool logs. Every row includes `numpy_version`, `numpy_wheel_sha256`, `python_version` and `cpu_model`. The worker checks payload and clean and received WAV hashes against local files. The verifier checks IDs, runtime consistency, coverage, status, payload, receiver logs and exit semantics. Independent recomputation of waveform hashes requires the scratch files. Outside the smoke check, differences from the historical outcomes are reportable results.

## Scale and reporting

The manifest lists per-base planning estimates and limits. The local Ubuntu smoke retained about 60 MiB in scratch including NumPy, and returned about 62 KiB of evidence. Durations vary with waveform length. The 120-second estimate draws on the ARM64 median of 19.5 seconds per waveform. Actual x86 cluster timing and memory peaks remain unmeasured.

A retry keeps the ID, seed and parameters and uses fresh scratch and attempt paths. Count each replay ID once and flag conflicting duplicates or incomplete groups. Please report aggregate findings on #3 with a link from #13, including build identity, coverage, timing, resource use, payload and clean/render hash agreement, and exact-delivery gains and losses by replay ID and receiver. Distinguish identical audio from changed audio, especially for `A-1200S-60008.greybeard.hfchansim` and `B-75S-awgn--6-70002.greybeard.pathsim`. Platform differences alone do not isolate the cause.
