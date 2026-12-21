# MIL-STD-188-110 modem: full-length conformance pass on x86

## Question and scope

Roadmap M3 of the mARScom modem conformance plan ([mARScom-modem#2](https://github.com/Alex-Pennington/mARScom-modem/issues/2)): every runnable performance-table line of MIL-STD-188-110A, 110B (with Appendix C) and 110D, at **full length**, once, at data seed 1 and channel seed 1. A line goes: seeded known data, our transmitter, the `m110d_chan` Watterson simulator, our receiver, a bit-error count against the table's pass line. 91 of 116 lines run; 25 are gaps (mARScom-modem#18, #19, #20). Each task is one line and returns one record with `conformance: true`. A `fail` result is a finished result, not a fault. Results are x86-only (mARScom-modem#32): `m110d_chan`'s audio and the transmitters' differ in the last bit between architectures.

Excluded: the short and pre-check runs (`../modem-110-short/`), the codec2 cross-check, RF.

## Run on the cluster (general runner, x86 slots)

`job.yaml` follows `workloads/_template/job.yaml` (schema_version 2) with `build.architecture` and `target.architecture` `x86_64`, the PR #19 shape. Source: `https://github.com/Alex-Pennington/mARScom-modem` at the commit in `modem_commit.txt` (the one place it is written). The bundle is built from branch `integration/full-110-56`.

- **Tasks:** 91, ID `conformance/<row>/d1c1`, seed 1 (the data and the channel seed). Row list `rows.txt`; `row_table.tsv` holds the pinned table resolution (rate, kind, BER limit, SNR, family, duration).
- **Command:** `/usr/bin/python3 -I full_task.py {task_id} {seed} {attempt_dir} {work_dir}`, exit codes 0 (pass) and 1 (fail). Exit 2 (run error, memory guard) and 3 (gap) fail the attempt. `full_task.py` calls `conformance/run_line.py` in its own process, because a confined slot cannot start `/usr/bin/python3` again; the runner starts the pinned binaries by absolute path. It inserts `<bundle>/pylib` first on `sys.path`, passes `--modem-commit` from `modem_commit.txt` with `--no-git-metadata` (no git in the bundle) and `--max-rss-mb` from the row's limit.
- **Bundle:** `make_bundle.py` builds a pinned ZIP: `conformance/` (without committed records and findings), the two simulator sources the runner hashes, seven binaries under `build/`, NumPy 2.1.3 under `pylib/` from the hash-pinned wheel `numpy-2.1.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (sha256 `2312b2aa89e1f43ecea6da6ea9a810d06aae08321609d8dc0d0eda6d946a541b`, tests directories dropped), and this directory's `full_task.py`, `verify_full.py`, `modem_commit.txt`, `rows.txt`, `row_table.tsv`, `limits.tsv`. Same inputs give the same ZIP (built twice, same hash).
- **Binaries are static** (`build.static_only: true`): built on Ubuntu 24.04 with g++ 13.3, Release, `-static`. They need no libstdc++, run on any glibc, and the slot drops its `EXECUTE` right on `ld.so`. `make_bundle.py` refuses a binary that is not an x86-64 ELF and sets `static_only` only if none has a `PT_INTERP`.
- **Verifier:** `/usr/bin/python3 -I verify_full.py --task-id {task_id} --seed {seed} --attempt-dir {attempt_dir} --exit {exit}`. Standard library, read-only, exit status only. It binds the row, rate, kind, BER limit, duration, modem commit and memory limit to files in the bundle (never to the record), requires a full-length conformance record at the dispatched seed, derives the verdict from the runner's scoring rules and requires it to equal the recorded one.
- **Smoke:** `conformance/110D-D-wid10L-doppler-shift-p75/d1c1` (one of the 91; 2,880,000 bits, 20 errors, pass, `received_sha256` `e6d7476d...`). The verifier holds that answer. It is the same answer the Gangleri shakedown recorded for this row at 0b815b7, so the static build with bundled NumPy 2.1.3 reproduces it bit for bit.

## Limits

Each task declares its own limits as `resources` (`peak_ram_mib`, `timeout_seconds`, `scratch_mib`); the file's top-level `resources` is their envelope. `limits.tsv` is the full table, written by `limits.py` from `row_table.tsv` and `evidence.tsv` (the 32 measured Gangleri rows) and nothing else; `limits.tsv` is also in the bundle, where `full_task.py` takes the memory guard from it.

Estimate per row: signal seconds s = duration + 11. Memory (MiB; the runner's MB is MiB) = the larger of the measured peak and the `conformance/README.md` fit (serial 300 + 1.75 s, Appendix C 100 + 0.65 s, Appendix D 90 + 0.65 s). Runtime:

| Family | Rows | Estimate | Evidence |
|---|---|---|---|
| serial | 33 (3600 s) | longest measured wall of the same mode and channel in any edition: 536 to 6047 s | Gangleri shakedown, 26 serial rows; 110A, 110B and 110D share `modem_tx_wav` and `m110a_rx`; the same mode and channel measured 1067 to 1503 s across editions at the widest, so the longest is used |
| Appendix D | 32 | 10 + 0.20 s | fit; measured 0.09 to 0.13 s per signal second |
| Appendix C AWGN | 10 | 10 + 0.20 s | fit says 0.15; receiver time grew 2.7x for 2x signal between 300 s and 600 s, so 0.20 |
| Appendix C Poor, Doppler shift and sweep | 16 | 10 + 0.85 s | TURBO.md at the pin: 0.79 and 0.85 receiver s per signal s on the shift rows |

Declared limit = estimate times margin, then capped:

- **memory: x 1.20**, rounded up to 64 MiB, at most 13,312 MiB (13 GiB);
- **runtime: x 2.00**, rounded up to 60 s, at least 120 s, at most 43,200 s (12 h, the longest a large slot allows). The 10 Appendix C 18000 s Poor lines are raised to 36,000 s (10 h): 8.25 h at the pre-tracker 1.65 receiver s per signal s, plus headroom. A run that hits the limit is killed and costs a rerun of hours, so the margin is wide; the shakedown ran three rows at once on one 6-core host, so its wall times include contention, and the worker CPU is not that host's;
- **scratch: x 1.5** of the on-disk peak in `conformance/cluster.md` (serial 115 KB, Appendix C and D 40 KB per signal second).

| Group | Rows | Peak RAM est / declared (MiB) | Runtime est / declared (s) | Scratch (MiB) |
|---|---|---|---|---|
| serial, 3600 s | 33 | 6619 / 8000 | 536 to 6047 / 1080 to 12120 | 640 |
| Appendix C, 3600 s AWGN and sweep | 12 | 2447 / 2944 | 732 / 1500 (sweep: 3079 / 6180) | 256 |
| Appendix C, 300 s Doppler shift | 4 | 302 / 384 | 274 / 600 | 64 |
| Appendix C, 18000 s Poor | 10 | 11807 / 13312 | 15319 / 36000 | 1088 |
| Appendix D, 300 s Doppler shift | 2 | 292 / 384 | 72 / 180 | 64 |
| Appendix D, 600 s static | 3 | 487 / 640 | 132 / 300 | 64 |
| Appendix D, 3600 s | 15 | 2437 / 2944 | 732 / 1500 | 256 |
| Appendix D, 18000 s Poor | 12 | 11797 / 13312 | 3612 / 7260 | 1088 |

Total estimated work 87 CPU-hours. Two tasks (Appendix D Doppler shift) fit the 448 MiB / 200 s small slot; the other 89 need a large slot.

**Over the caps (13 GiB, 12 h): none.** No estimate passes 6 h or 13 GiB either. **Tight on memory (margin cut by the 13 GiB cap): 22 lines**, the 10 Appendix C and the 12 Appendix D 18000 s Poor lines (est 11.5 GiB, declared 13 GiB, 1.13x). These estimates are extrapolated 30 times beyond any measurement (nothing over 612 s of Appendix C or D was timed on the pin). The Appendix C Poor runtime estimate is 4.25 h (15,319 s) at the tracker's 0.85 receiver s per signal s; at the pre-tracker 1.65 it would be 8.25 h, which the 36,000 s limit covers. The Appendix D Poor lines keep 7,260 s (est 3,612 s, measured rates 0.09 to 0.13 s per signal s). Run the 22 Poor lines first, one of each family alone on a large slot, to measure them.

Peak RSS is checked by the slot against `peak_ram_mib`; the slot's address limit is `peak_ram_mib` + 256 MiB per process. The three small lines in "Validation" ran under `prlimit --as` set to their declared peak plus 256 MiB (640, 640 and 896 MiB) and stayed within it. The large rows were not run: the virtual size of `m110a_rx` and `m110d_chan` beyond their RSS is unmeasured.

## Build the bundle

    git clone https://github.com/Alex-Pennington/mARScom-modem MODEM && git -C MODEM checkout $(cat modem_commit.txt)
    # native static build, g++ 13.3 on Ubuntu 24.04, from the MODEM tree:
    cmake -S . -B out/dsp -DMODEM_AIR=ON -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static
    cmake --build out/dsp -j3 --target appc_tx appc_rx
    cmake -S third_party/m110-modem -B out/bM -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static
    cmake --build out/bM -j3 --target m110a_rx modem_tx_wav m110d_tx m110d_rx
    mkdir -p out/conformance && g++ -O2 -std=c++17 -static -o out/conformance/m110d_chan third_party/m110-modem/m110d_chan/main.cpp
    pip download numpy==2.1.3 --no-deps --only-binary=:all: --platform manylinux_2_17_x86_64 --python-version 3.12 -d WHEELS
    python3 -I make_bundle.py MODEM MODEM/out WHEELS/numpy-2.1.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl BUNDLE.zip > pins.json
    python3 -I gen_job.py pins.json                  # rewrites job.yaml

A different compiler gives different binary hashes, so a rebuild needs a new pin. The ZIP is not in Git.

## Check

    python3 -I test_job.py                                   # job.yaml against limits.tsv, rows.txt, modem_commit.txt; the runner contract if the loader knows x86
    python3 -I test_verify_full.py                           # the verifier against synthetic records, one mutation per rule
    MODEM_SRC=PINNED_DIR python3 -I test_rows.py             # rows.txt and row_table.tsv against the pinned tables (PINNED_DIR holds conformance/)
    python3 -B provision/general_job.py check workloads/mars-suite/modem-110-full-x86/job.yaml   # on the x86 runner branch

The runner contract on the x86 branch (`feat/x86-general`) refuses this file in this order. First the per-task `resources` key, as "Stable unique task ID". Then the schema bounds (`peak_ram_mib` 640 MiB, `scratch_mib` 1024 MiB, `timeout_seconds` 3600 s). Then the x86 caps (448 MiB, 200 s). With the key allowed and the bounds raised in a scratch copy (13,312 MiB, 1088 MiB, 43,200 s), the check passes (91 tasks), and `x86_general.manifest()` accepts the ZIP (391 files). The large-slot profile and the per-task `resources` key are the runner changes this workload depends on.

## Validation

On Saga (Ubuntu 24.04, Python 3.12.3), from the extracted bundle, with `taskset -c 2,3` and TMPDIR under the worktree: `conformance/selfcheck.py` printed `selfcheck OK numpy=2.1.3 machine=x86_64`. Three lines then ran through `full_task.py` under `prlimit --as` set to the declared peak plus 256 MiB, and `verify_full.py` accepted each:

| Row | Result | Errors | Wall | Peak RSS | Address limit |
|---|---|---|---|---|---|
| 110D-D-wid10L-doppler-shift-p75 (smoke) | pass | 20 / 2,880,000 | 31 s | 230 MiB | 640 MiB |
| 110D-D-wid10L-doppler-shift-m75 | pass | 6 / 2,880,000 | 29 s | 243 MiB | 640 MiB |
| 110D-D-static-3k-wid2L | fail (limit 1) | 1824 / 180,000 | 58 s | 436 MiB | 896 MiB |

The first two reproduce the Gangleri shakedown record's error count and `received_sha256`.

## Re-pin

Replace the commit in `modem_commit.txt`. Then: rebuild the seven binaries from that commit; rerun `gen_rows.py` (rows and `row_table.tsv` change only if the tables did) and `limits.py`; rebuild the bundle with `make_bundle.py`; rerun `gen_job.py`. `source.git_commit`, `bundle.sha256` and the binary hashes change; nothing else is edited by hand. A new pin needs its own selfcheck and smoke run. If the smoke answer in `verify_full.py` changes with the pin, update `SMOKE_ANSWER` after checking it against the shakedown record.
