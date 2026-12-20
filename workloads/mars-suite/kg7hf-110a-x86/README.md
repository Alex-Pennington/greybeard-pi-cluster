# KG7HF 110A full matrix on Linux x86_64

## Question and scope

How does a native Linux x86_64 build reproduce [Paul Decker’s Windows x86_64 baseline](https://github.com/Alex-Pennington/mars-suite/issues/27#issuecomment-7803947635) and the [ARM64 Linux results from #6](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3#issuecomment-7890824967)? This single offline primary pass supports [#13](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/13). It covers all 792 bases, both transmitters, PathSim, Signal Lab and historical magnitude-only hfchansim. It excludes the complex-tap change, fixed-file-only replay, RF, conformance and soak runs.

**Review status.** This schema v2 submission targets the [x86 worker class](../../../MANAGEMENT.md#x86-worker-class). At 5b31e2a the general runner validates only ARM64 and the #6 adapter is Pi-only. The manifest declares x86_64 explicitly. It needs cluster-side support before admission. The cluster team owns implementation, qualification, placement and scheduling. The commands below reproduce the package on a local workstation.

## Reproduce one task

Use a clean checkout of this directory and its [sibling packet](../kg7hf-110a-matrix/). The local reference used Debian 13 x86_64, GCC/G++ 14.2.0, CMake 3.30.4, Ninja 1.13.2, Git 2.47.3, Python 3.12 for builds and Python 3.13 with NumPy 2.2.4 for execution. Packaging also needs PyYAML. The seven dynamically linked programs need glibc, libm, libgcc and libstdc++. The reference ZIP uses fixed metadata and stored entries. Keep it, source trees, third-party notices, build manifests, raw data and logs outside Git.

The [source pins](../kg7hf-110a-matrix/packet.py) match the archive's reproduce/source-revisions.json. They include modem-workspace at e4fb1e4e2d196b76a61f3d44e1096c4a17a1cc0f, modem-core, waveform-generator, PathSim and greybeard-ale-public. The Signal Lab dependencies follow the pinned gitlinks. The shared build wrapper filters directories out of Linux target discovery. No ARM profiling workaround is used.

Connected preparation from this directory, with a trusted toolchain on PATH:

```sh
set -eu
W=$(mktemp -d)
ROOT="$W/stage/110a-matrix-extension"
BUILD="$W/build"
curl -fL https://github.com/user-attachments/files/36494390/110a-matrix-extension.zip -o "$W/matrix.zip"
python3 -B ../kg7hf-110a-matrix/packet.py stage "$W/matrix.zip" "$W/stage"
python3 -B ../kg7hf-110a-matrix/build.py "$ROOT" --root "$BUILD" --fetch --jobs 4
python3 -B "$ROOT/reproduce/build_signal_lab.py" --root "$BUILD" --fetch --jobs 4
/usr/bin/python3 -I -B "$ROOT/reproduce/matrix.py" plan --tools "$BUILD/bin" \
  --campaign "$BUILD/src/modem-workspace/tests/campaign" \
  --design "$ROOT/reproduce/base-cases.csv" --out "$W/design"
python3 -B bundle.py "$W/matrix.zip" "$BUILD" "$W/design" "$W/bundle.zip"
```

The 8,653,163-byte archive SHA-256 is `28e6700e1703f8ec82040e75abbbaf1edbedbf6d4470a26dd4ae0a27086a679f`. The data/cases.csv SHA-256 is `d98ceb94ee681c6c2ad145146eff33e09b1a708b59bb4d5f3436a03471641198`. Packaging checks the archive, generated design, rules, payloads, architecture, task list and binary and ZIP pins in job.yaml. A toolchain or source change can change the binary hashes and requires review before use.

Offline known-answer example in fresh directories:

```sh
mkdir "$W/attempt" "$W/scratch"
unzip -q "$W/bundle.zip" -d "$W/code"
chmod +x "$W"/code/bin/*
(
  cd "$W/code"
  /usr/bin/python3 -I replay.py run B-2400S-poor-+16-70000 70000 ../attempt ../scratch
  /usr/bin/python3 -I replay.py verify B-2400S-poor-+16-70000 70000 ../attempt 0
)
/usr/bin/python3 -B test_receipt.py "$W/code" "$W/attempt"
```

## Verify the result

Each task uses its shipped base ID and seed. The original matrix.py generates six final WAVs, each shared by the two receivers. For the smoke base all six KG7HF deliveries are exact and all six Greybeard whole and streaming deliveries miss. No tolerance applies to those flags. A valid miss is an observation. The verifier checks identity, coverage, status, payload, receiver logs and exit semantics. The negative controls cover duplicate and missing arms, incorrect identity, altered claims and truncated evidence.

The worker checks the clean and received WAV digests against local files before returning records.jsonl and six tool logs. The compact receipt supports rechecking receiver fields. Independent recomputation of waveform hashes requires the corresponding scratch files. A different render or delivery outside the smoke check is a reportable result. The historical CSV supplies comparison values, not a requirement to reproduce every historical verdict.

## Scale and recover

The 792 distinct base IDs expand to 4,752 unique replay IDs and 9,504 receiver records. Greybeard whole and streaming are fields of the same record. A retry keeps the ID, seed and parameters and uses fresh scratch and attempt paths. Count each replay ID once and flag conflicting duplicates or incomplete groups.

The manifest gives provisional per-base estimates and limits. The local smoke took about 12 seconds with 4.5 MiB of retained scratch and 68 KiB of output. Durations vary with waveform length. The 120-second planning estimate draws on the [ARM64 matrix](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3#issuecomment-7890824967) median of 19.5 seconds per waveform. Actual x86 fleet timing and memory peaks remain unmeasured.

Please report aggregate findings on [#3](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3) with a link from #13. Useful evidence includes build identity, coverage, timing, resource use, payload and clean/render hash agreement, and exact-delivery gains and losses by replay ID and receiver. Distinguish identical audio from changed audio, especially for A-1200S-60008.greybeard.hfchansim and B-75S-awgn--6-70002.greybeard.pathsim. Platform differences alone do not isolate the cause.
