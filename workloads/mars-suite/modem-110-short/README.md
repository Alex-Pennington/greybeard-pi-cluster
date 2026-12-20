# MIL-STD-188-110 modem: pre-checks and short runs

## Question and scope

The mARScom modem conformance plan ([mARScom-modem#2](https://github.com/Alex-Pennington/mARScom-modem/issues/2)) runs each performance-table line of MIL-STD-188-110A, 110B (with Appendix C) and 110D through the plan's runner. A line goes: seeded known data, then our transmitter, then the `m110d_chan` Watterson channel simulator (checked against ITU-R F.520), then our receiver, then a bit-error count. 91 of the 116 table lines can run; 25 are gaps (mARScom-modem#18, #19, #20).

This workload asks the cluster for the parts that fit a 1 GB node (Alex, 2026-12-20: Pi cluster for short runs, a large-memory host for full length):

- **smoke**: one known-answer task.
- **zero**: the plan's zero-impairment pre-check on all 91 lines, 30 s each. Every line must give 0 errors.
- **knownbad**: the known-bad pre-check on all 91 lines. It steps 10, 20 then 30 dB under the line's SNR (sync lines and lines at 40 dB or more step from -10 dB, then -20, -30) and stops at the first step that fails. Every line must fail at some step; a line that passes all its steps is an unsatisfied control and is rejected.
- **short**: one exploratory run per line at the table's channel and SNR, shortened to fit 1 GB: 60 s for 110A/110B/110D serial lines, 300 s for Appendix C and D lines. These records carry `"conformance": false`. **They are not conformance results.** The JITC 110B procedure is one continuous run for the full duration, and full-length lines need 1.8–12 GB.

Excluded: full-length conformance runs (a separate host), the codec2 cross-check, and any RF. Application code stays in mARScom-modem.

## Run on the cluster (general runner, schema_version 2)

`job.yaml` follows the greybeard-pi-cluster general runner contract (`provision/general_job.py`, `workloads/_template/job.yaml`). Check it with `python3 -B provision/general_job.py check workloads/mars-suite/modem-110-short/job.yaml` (274 tasks); `test_job.py` runs the same validator and ties the file to `rows.txt`, `row_table.tsv` and the verifier.

Source: `https://github.com/Alex-Pennington/mARScom-modem` at `740c967b4dd440868e94ef1a6abdf7fb9bcecabb` (branch `integration/full-110-55`: `0b815b7` plus `conf/runner-no-scipy` at `ff70016`. The runner has no SciPy, its numerics do not depend on CPU SIMD dispatch, it takes the commit from the command line, makes no git call under `--no-git-metadata`, and ships `conformance/selfcheck.py` (the serial-IQ digest is stored per architecture, x86_64 and aarch64). The seven tool sources are unchanged from `0b815b7`, so the binary hashes are unchanged).

- **Tasks:** 1 smoke, then 91 zero, 91 known-bad and 91 short rows from `rows.txt`, all at data seed 1 (`seed`) and channel seed 1 (`params.chan_seed`). Task ID `<group>/<row>/d1c1`; a retry reuses the ID and both seeds.
- **Commands:** argv lists, no shell, run from the bundle root: `/usr/bin/python3 -I conformance/run_line.py ROW --build build --out {attempt_dir}/records --work {work_dir}/work --max-rss-mb 448 --data-seed {seed} --chan-seed {param.chan_seed} --modem-commit 740c967b4dd440868e94ef1a6abdf7fb9bcecabb --no-git-metadata` plus `--precheck zero --seconds 30` (smoke, zero), `--precheck known-bad --seconds 30` (known-bad) or `--seconds 60|300` (short: 60 s for serial rows, 300 s for Appendix C and D rows). Declared exits: 0 for smoke and zero, 0 or 1 for known-bad and short. Exit 2 (run error, memory guard) and 3 (gap) fail the attempt.
- **Smoke:** `smoke/110B-C-3200VL-awgn/d1c1` (96,000 bits, 0 errors, exit 0) runs first on two distinct boards.
- **Verifier:** `/usr/bin/python3 -I verify_task.py --group {group} --row {param.row} --data-seed {seed} --chan-seed {param.chan_seed} --attempt-dir {attempt_dir} --max-rss-mb 448`; only the exit status counts. It only reads (see "Verify the result").
- **Limits:** one CPU, `peak_ram_mib` 448, scratch 64 MiB, timeout 3600 s, output 1 MiB, board admission floor `min_available_mib` 675 (see "Memory budget and admission threshold").

### Build the bundle

The bundle is a ZIP the operator stages with `python3 -B provision/general_job.py stage mars-suite/modem-110-short BUNDLE.zip`. It is not in Git (it holds binaries). `make_bundle.py` builds it and prints the pins that `gen_job.py` writes into `job.yaml`:

    git clone https://github.com/Alex-Pennington/mARScom-modem MODEM && git -C MODEM checkout 740c967b4dd440868e94ef1a6abdf7fb9bcecabb
    # cross-compile the seven ARM64 tools into MODEM/out (commands: conformance/cluster.md, "Cross-compile")
    pip download numpy==2.1.3 --no-deps --only-binary=:all: --platform manylinux_2_17_aarch64 --python-version 3.13 -d WHEELS
    python3 -I make_bundle.py MODEM MODEM/out WHEELS/numpy-2.1.3-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl BUNDLE.zip > pins.json
    python3 -I gen_job.py pins.json                  # rewrites job.yaml

- `bundle.sha256` is the SHA-256 of the ZIP file. The ZIP holds the tracked files of `conformance/` (not `records/` or `findings/`), the two sources the runner hashes for its simulator version, the seven binaries under `build/`, `verify_task.py`, `rows.txt` and `row_table.tsv` at the root, and the NumPy wheel's files under `pylib/`. Entries are sorted with a fixed timestamp and modes, so the same inputs give the same ZIP (built twice, same SHA-256). The layout is mARScom-modem `conformance/cluster.md`, "Running from a bundle".
- **NumPy travels in the bundle.** The boards (Debian Trixie, Python 3.13) have neither NumPy nor SciPy. `make_bundle.py` takes the NumPy 2.1.3 `cp313` `manylinux_2_17_aarch64` wheel (13.6 MB), refuses any file whose SHA-256 is not `c181ba05ce8299c7aa3125c27b9c2167bca4a4445b7ce73d5febc411ca692e43` (the hash PyPI publishes for it; `pip download` returned the same file), and unpacks it into `pylib/` without `numpy/**/tests/` (474 files, 6.0 MiB). The runner puts `<bundle root>/pylib` first on `sys.path`; `python3 -I` allows that because the path comes from the runner's own location, not from `PYTHONPATH`. The wheel's only dot-prefixed names are two `.f2py_f2cmap` test fixtures, which the `tests/` exclusion removes; the build asserts that every member name matches the controller's rule (`provision/general_job.py` `REL`). SciPy is not bundled and nothing imports it.
- **Size:** 12,976,411 bytes zipped (12.4 MiB), 387 files, 42,795,316 bytes unpacked (40.8 MiB).
- `build.binaries` maps each of the seven paths (`build/bM/bin/{modem_tx_wav,m110a_rx,m110d_tx,m110d_rx}`, `build/dsp/{appc_tx,appc_rx}`, `build/conformance/m110d_chan`) to the SHA-256 of that file's bytes. `make_bundle.py` refuses a file that is not an ARM64 ELF. A different compiler gives different hashes, so rebuilding needs a new pin.
- The bundle has no `.git` and the runner would otherwise call an unpinned system git. Every task passes `--modem-commit 740c967b4dd440868e94ef1a6abdf7fb9bcecabb --no-git-metadata`, so the runner makes no git call and writes that commit, and `tree_dirty` false, into the record. The verifier requires exactly that commit and `tree_dirty` false; an empty or different commit is rejected.
- The node installs nothing: NumPy comes from `pylib/`. The worker starts the runner with one BLAS thread.

### Check the row list

`rows.txt` is written by `gen_rows.py` from the `id` fields of the pinned tables, keeping the rows the pinned runner can plan (91 of 116; the other 25 are gaps). Never edit it by hand or copy it from a terminal listing. Extract the pinned tree and run the test:

    git -C mARScom-modem archive 740c967b4dd440868e94ef1a6abdf7fb9bcecabb conformance | tar -x -C PINNED_DIR
    MODEM_SRC=PINNED_DIR python3 -I test_rows.py       # exact table membership, uniqueness, no control characters, 91 = 33 + 58
    python3 -I gen_rows.py PINNED_DIR                  # rewrites rows.txt and row_table.tsv (id, rate, kind, max_ber, snr_db)

`test_rows.py` also checks `row_table.tsv` against the runner's own resolution of each row.

## Verify the result

    python3 -I verify_task.py --group GROUP --row ROW --data-seed D --chan-seed C --attempt-dir ATTEMPT

`verify_task.py` (this directory, standard library only) is told which task and attempt was dispatched, and accepts it only when the record says the same:
- `ATTEMPT/exit` is a number, and `ATTEMPT/records/` holds exactly the one expected record file (a missing or extra file is a rejection); exit 2 and 3 are rejected;
- the expected rate, kind, BER limit and row SNR come from `row_table.tsv` (the pinned table resolution, `runner_lib.py` `row_rate`, `kind`, `max_ber`, `snr_db`, written by `gen_rows.py` and tested against the runner), never from the record; the record must agree;
- the verdict is derived from the runner's scoring rules (`runner_lib.py` L1038-1063) and must equal the recorded one: for BER rows, acquired and `bit_errors` at most `floor(max_ber x bits_sent)`; for sync rows, acquired, EOM, and no missing or extra bits; for zero pre-checks, acquired, 0 errors and nothing missing. Disagreement in either direction is a rejection;
- the alignment agrees with the counts: `missing_bits` and `extra_bits` equal the shortfall and excess of `delivered_bits` against `bits_sent`, and `bit_errors` is at least their sum and at most `bits_sent` plus `extra_bits` (the runner counts wrong, missing and extra bits, so a failed row can have more errors than bits sent: a 60 s `110A-150L-2f-5ms-5hz` short run recorded 99,155 errors against 9,000 bits, and the earlier bound `bit_errors <= bits_sent` rejected it);
- `seeds.channel` is present, null for zero impairment;
- the modem repository matches, `modem.commit` is exactly the pinned commit and `tree_dirty` is false (the runner writes false when it makes no git call), `row_id` and `record_class` (`precheck-zero`, `precheck-known-bad` or `short-run`) match, `conformance` is false and `run_status` is `complete`;
- the seed pair matches: the channel seed is null for the zero-impairment groups (smoke, zero) and the dispatched value otherwise;
- the duration matches: 30 s for smoke, zero and knownbad, 60 s for serial short rows and 300 s for Appendix C or D short rows; `bits_sent` is the exact bit count for that duration, positive, and `bit_errors` is an integer from 0 to `bits_sent`; every number is finite;
- `received_sha256` and `data.sha256` are present and well formed;
- `run_time.memory.peak_mb` is above 0 and at most 448, and the recorded guard limit is 448 (`--max-rss-mb`, default 448);
- the exit status maps to the verdict:
  - **smoke**: pre-check `zero` satisfied, 96,000 bits, 0 errors, exit 0;
  - **zero**: pre-check `zero` satisfied, 0 errors, row acquired, exit 0;
  - **knownbad**: pre-check `known-bad` satisfied, which means the modem failed as expected (`result` `fail`), process exit 0. A `pass`, or a record whose steps never fail, is a rejection. The `precheck.steps` list must be exactly the runner's ladder in order, stopping at the first failing step: each step's SNR is the table's row SNR (`row_table.tsv`) less its offset, the offsets are 10, 20, 30 (or, for sync rows and rows at 40 dB or more, the SNRs -10, -20, -30), each step's `result` follows from its `bit_errors` against the row's BER limit (sync rows: every step before the last passed, the last matches the record's verdict), no step follows a failing one, `offset_db` and `snr_used_db` equal the last step's, its `bit_errors` and `result` equal the record's, and `satisfied` is true exactly when the last step failed;
  - **short**: exit 0 with result `pass`, or exit 1 with result `fail`; no pre-check block.

The stepped known-bad rules were also run against the independent checker tests of mARScom-audit at `3b10deeb32e58464d3807908dff5f71e55d29348`, `pi-short/step-review` (`matrix.py`, `challenge.py`, `test_ref.py`: 456 valid and 455 malformed step histories over all 91 rows, plus a forged table SNR). Those files are not part of this workload.

The general runner accepts the first verified receipt per task and never replaces it. It does not compare a retry with that record. The options `--expect-received-sha256` and `--expect-bit-errors` are for an operator who reruns one task by hand and wants the repeat held to the first record; the workload's argv does not pass them.

The `selfcheck` group serves `../modem-110-peak/`: the attempt is exit 0 and a `runner.log` that ends `selfcheck OK` (`conformance/selfcheck.py` writes no record). It is not a task of this workload, which stays at 274.

Tests: `python3 -I test_verify_task.py` (set `TMPDIR` to scratch). It builds one rejected fixture for each case in the first intake review and the five named `test_second_review_*` mutations of the second, plus the other cases above. With `MODEM_SRC` set it also runs the 183 real pinned reference records (91 zero, 91 known-bad, the smoke row) through the same attempt-directory path. Those records were committed before the memory guard existed and carry an older revision, so that test passes their revision as `--commit` with `--legacy-reference`; the strict default rejects them.

The verifier runs sandboxed on the controller (`/usr/bin/python3 -I verify_task.py`, no network, read-only bundle and attempt, throwaway user). It imports only the standard library, opens no file for writing, makes no temp file and opens no socket; its exit status is the verdict (0 accept, 1 reject). The attempt directory holds `exit`, `records/` and the worker's `runner.log`; only `records/` is listed, so `runner.log` is not an extra record. `test_job.py` (job.yaml against `provision/general_job.py`) runs beside `test_verify_task.py` and `test_rows.py`.

- **Reference case:** the smoke task, checked 2026-12-20 at this commit on x86_64.
- **Negative control:** the knownbad group, which proves the counter detects errors.
- **Reference values:** the 91 zero and knownbad answers are in mARScom-modem `conformance/records/precheck-*` at the commit.
- **Raw artifacts:** the decision needs only the JSON records. No audio leaves the node; the runner deletes it.

## Memory budget and admission threshold

The worker keeps the whole attempt in RAM: `/dev/shm/gb-general-<token>/` holds the bundle ZIP, the unpacked bundle, the scratch and the attempt. A board has about 750 MiB (the survey of 30 Pis found 734.30-745.89 MiB `MemAvailable`, median 738.62), and the worker stops a task when `MemAvailable` falls to 128 MiB. So the budget is:

| Item | MiB | Basis |
|---|---|---|
| Bundle ZIP in `/dev/shm` | 12.4 | 12,976,411 bytes, measured |
| Unpacked bundle in `/dev/shm` | 40.8 | 42,795,316 bytes, measured (`pylib/` NumPy 38 MiB) |
| Scratch (TX audio, channel in and out) | 7.0 measured at 60 s; 17 computed at 300 s | the largest of 91 rows measured at 60 s was 7.3 MiB; Appendix C and D rows at 300 s are 9.6 kHz audio, about 57 KB/s, so at most 17 MiB (not run: Saga allows no more than 60 s of signal) |
| Task peak, `peak_ram_mib` | 448 | below |
| Worker health stop | 128 | `general_worker.py` `healthy()` |
| Total | 646 | |

**`peak_ram_mib` is 448** (also `--max-rss-mb 448` in every task and `--max-rss-mb 448` in the verifier). Basis: the largest peak resident size of the process group measured on x86_64 with this runner (`run_time.memory.peak_mb`, one task per group, one BLAS thread, `prlimit --as` 704 MiB) is **290.6 MiB** (short, 110A-2400L-1fixed, 60 s). 448 is 1.54 times that, rounded up to a multiple of 64 MiB; it leaves 88 MiB under the 536 MiB the worst surveyed board can give a task (734 - 12.4 - 40.8 - 17 - 128). At the old 512 the margin was 24 MiB, and at the 640 maximum the board could not hold the task. These are x86_64 numbers. The native ARM64 peaks come from `../modem-110-peak/`, whose receipts record each task's peak RSS on a Pi; the guard moves only after that run.

| Group | Row | Peak MiB (x86_64) |
|---|---|---|
| smoke | 110B-C-3200VL-awgn, 30 s | 55.9-59.5 |
| zero | 110A-2400L-1fixed, 30 s | 252.2 |
| knownbad | 110A-2400L-2f-2ms-5hz, 30 s steps | 252.6-253.6 |
| knownbad | 110B-2400L-2f-5ms-1hz, 30 s steps | 249.8 |
| short | 110A-2400L-1fixed, 60 s | 285.2-290.6 |
| short | 110A-2400L-2f-2ms-1hz, 60 s | 278.2-287.3 |

A sweep at the previous pin (`c8880cf`, before the CPU-dispatch fix) of all 91 zero rows and 31 of the 33 serial 60 s short rows gave a largest peak of 267.5 MiB and every zero row accepted; on the five rows measured at both pins the new runner is 25-39 MiB higher. The Appendix C and D 300 s short rows were not run. The earlier x86_64 measurements (385.4 MiB for the zero row, 449.4 MiB at `b3d937d`) were taken with SciPy imported; the runner no longer imports it.

QEMU: the real ARM64 bundle (the `cp313` aarch64 NumPy wheel, Debian Trixie Python 3.13.5 aarch64, glibc 2.39 sysroot) runs the smoke row to the same 0 errors and the same `received_sha256` as x86_64, and the 60 s `110A-2400L-2f-2ms-1hz` row to the same `received_sha256`. Its recorded peaks are an upper bound only (QEMU's own resident memory is in the process-group sum): 105.3 MiB for the smoke row and 347.5 MiB for the 60 s row, both under 448. `conformance/selfcheck.py` (peak workload) exits 0 under QEMU from the real bundle: `selfcheck OK numpy=2.1.3 machine=aarch64 python=3.13.5`, the `serial-iq` check passing against the aarch64 digest.

**Admission threshold: `MemAvailable` of at least 675 MiB.** That is the suite owner's floor, max(675, ceil(1.5 x 293.7) = 441), where 293.7 MiB is the peak measured on a physical ARM64 board (Pi 4, 60 s `110A-2400L-2f-2ms-1hz`, 1 Hz). It clears the 646 MiB total above, and it sits below the lowest surveyed board (734.30 MiB), so every surveyed board is admitted with at least 59 MiB to spare. The fleet measurement (80 boards, `MemTotal` 906 MiB) shows idle `MemAvailable` mostly 697-728 MiB with occasional dips to the 670s. The worker `RLIMIT_AS` is `peak_ram_mib` + 256 = 704 MiB; the smoke row, the known-bad `110A-2400L-2f-2ms-5hz` row and the 60 s short `110A-2400L-1fixed` row ran to an accepted record under `prlimit --as=738197504` with the worker's environment (one BLAS thread), one CPU set of four, and NumPy 2.1.3 imported from `pylib/` with the system NumPy and SciPy removed from `sys.path`. The `peak_ram_mib` of 448 stays; `../modem-110-peak/` uses a tighter 480 MiB limit at a 690 MiB floor.

## Scale and recover

- **Tasks:** 274, each independent, one CPU, one at a time per node.
- **Resources:** peak memory measured on x86_64 is 56-291 MiB per task (see "Memory budget and admission threshold"). The one limit is 448 MiB, set in `job.yaml` (`peak_ram_mib`), in the command (`--max-rss-mb 448`) and in the verifier (`--max-rss-mb 448`, default `MAX_RSS_MB`). One process group on one CPU per worker. Scratch is 7 MiB measured at 60 s (at most about 17 MiB at 300 s), limit 64 MiB, freed when the task ends; the output is one record of a few kB.
- **Duration:** on x86 a task took about 30 s to 4 min of compute. Allow 4× on a Pi 4. The longest are the 300 s Appendix C Poor short runs.
- **Duplicates:** a retry reruns the same task ID with the same seeds. The general runner accepts the first verified receipt per task and never compares a retry with it. An operator who reruns a task by hand should expect the same `bit_errors` and `received_sha256` on the same architecture, and reports a disagreement with both records. A task with no record, or no `exit` file, is incomplete. Each attempt has its own directory, so a retry never overwrites the first.
- **Returning results:** return the records (not audio) to the requester; they go into mARScom-modem under `conformance/records/` with the node architecture noted.
- **Needs beyond the offline profile:** none for running. A one-time build or copy of binaries is needed. Building on the node needs `cmake`, `g++` and about 1 GB with swap.
