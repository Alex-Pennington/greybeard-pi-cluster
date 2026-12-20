# MIL-STD-188-110 modem: pre-checks and short runs

## Question and scope

The mARScom modem conformance plan ([mARScom-modem#2](https://github.com/Alex-Pennington/mARScom-modem/issues/2)) runs each performance-table line of MIL-STD-188-110A, 110B (with Appendix C) and 110D through the plan's runner. A line goes: seeded known data, then our transmitter, then the `m110d_chan` Watterson channel simulator (checked against ITU-R F.520), then our receiver, then a bit-error count. 91 of the 116 table lines can run; 25 are gaps (mARScom-modem#18, #19, #20).

This workload asks the cluster for the parts that fit a 1 GB node (Alex, 2026-12-20: Pi cluster for short runs, a large-memory host for full length):

- **smoke**: one known-answer task.
- **zero**: the plan's zero-impairment pre-check on all 91 lines, 30 s each. Every line must give 0 errors.
- **knownbad**: the known-bad pre-check on all 91 lines. It steps 10, 20 then 30 dB under the line's SNR (sync lines and lines at 40 dB or more step from -10 dB, then -20, -30) and stops at the first step that fails. Every line must fail at some step; a line that passes all its steps is an unsatisfied control and is rejected.
- **short**: one exploratory run per line at the table's channel and SNR, shortened to fit 1 GB: 60 s for 110A/110B/110D serial lines, 300 s for Appendix C and D lines. These records carry `"conformance": false`. **They are not conformance results.** The JITC 110B procedure is one continuous run for the full duration, and full-length lines need 1.8–12 GB.

Excluded: full-length conformance runs (a separate host), the codec2 cross-check, and any RF. Application code stays in mARScom-modem.

## Reproduce one task

Source: `https://github.com/Alex-Pennington/mARScom-modem` at `0b815b7f7cd5ca82fa38e40ed5570984657f7009` (branch `integration/full-110-52`: the low-memory runner, the stepped known-bad pre-check of mARScom-modem PR #27 and the m110a_rx MMSE quality gate and speed fix; `conformance/` is the same as at `3ca1b7b`).

    git clone https://github.com/Alex-Pennington/mARScom-modem && cd mARScom-modem
    git checkout 0b815b7f7cd5ca82fa38e40ed5570984657f7009
    sudo apt install -y git python3-numpy python3-scipy cmake g++ make   # if the image lacks them
    JOBS=1 sh build.sh build      # about 1 GB while compiling m110a_rx: build once with swap, or cross-compile

### Admit a node

A node takes no task until every check passes. The same list is `target.admission_checks` in `job.yaml`.

| Check | How |
|---|---|
| ARM64 | `uname -m` prints `aarch64` |
| Python | `python3 -c 'import sys; assert sys.version_info >= (3, 11)'` |
| NumPy and SciPy | `python3 -I -c 'import numpy, scipy'` with NumPy 1.26 or later and SciPy 1.11 or later. Install prerequisite on the cluster side, not part of this workload: `sudo apt install -y python3-numpy python3-scipy` (Debian and Raspberry Pi OS package names). None of the 30 surveyed Pis has either package |
| Binaries | the seven pinned binaries exist in the build directory and start |
| Scratch | the scratch directory is on the node's own disk with at least 1024 MiB free (a task needs about 250 MiB) |
| Memory | `MemAvailable` at least 675 MiB with the node idle (see "Memory budget and admission threshold") |
| Swap | `SwapTotal` is 0, or `SwapFree` equals `SwapTotal`, before and after every task. The runner samples resident memory every 50 ms and cannot guarantee that a task never swapped, so the worker checks swap itself |
| Concurrency | one process group on one CPU per worker; no second task on the node |

Version floor for NumPy and SciPy: the pinned runner states no hard minimum. 1.26 and 1.11 are the versions its own `conformance/cluster.md` measured and the ones used for the figures below; its CI installs NumPy 2.3.5 and SciPy 1.17.0. The runner imports `scipy.io.wavfile`, `scipy.signal` (`resample_poly`, `firwin2`, `hilbert`), `scipy.stats` and `scipy.fft`. The cluster's single-node qualification run records the installed versions and the Python version (the pinned doc names Python 3.12).

Cross-compiling on an x86_64 host and copying the binaries to each node also works: `conformance/cluster.md` at the commit has the exact commands. The binaries are `build/bM/bin/{modem_tx_wav,m110a_rx,m110d_tx,m110d_rx}`, `build/dsp/{appc_tx,appc_rx}` and `build/conformance/m110d_chan`. Note that aarch64 TX audio differs from x86 by 1 LSB in about 0.05% of samples, so run the whole job on one architecture.

Run one task. Set `TMPDIR` and `CONF_SCRATCH` to the node's own disk. Every attempt gets a new directory, `ATTEMPT = OUTROOT/<group>/<row>/d<D>c<C>/a<N>`, that is never reused. The runner names its record `<row>__<record class>__d<D>c<C>.json`, so the smoke and zero tasks (same row, seeds and class) would overwrite each other in a shared directory.

    export TMPDIR=$SCRATCH CONF_SCRATCH=$SCRATCH
    mkdir -p "$(dirname ATTEMPT)" && mkdir ATTEMPT ATTEMPT/records   # mkdir fails if the attempt exists
    python3 -I conformance/run_line.py ROW --build build --out ATTEMPT/records --work ATTEMPT/work \
        --max-rss-mb 512 --data-seed 1 --chan-seed 1 GROUP_FLAGS
    echo $? > ATTEMPT/exit                   # outside records/

| Group | GROUP_FLAGS | Task ID |
|---|---|---|
| smoke | `--precheck zero --seconds 30` with ROW = `110B-C-3200VL-awgn` | `smoke/110B-C-3200VL-awgn/d1c1` |
| zero | `--precheck zero --seconds 30` | `zero/<row>/d1c1` |
| knownbad | `--precheck known-bad --seconds 30` | `knownbad/<row>/d1c1` |
| short | `--seconds 60` (rows `110A-*`, `110B-<rate>*`, `110D-<rate>*`) or `--seconds 300` (rows `*-C-*`, `*-D-*`) | `short/<row>/d1c1` |

ROW comes from `rows.txt`, 91 lines. The runner never sees the group name, so the attempt directory is what ties a record to its task. There are 1 + 91 + 91 + 91 = 274 tasks. Seeds are fixed by the task ID, never by the worker or the retry.

Exit codes: 0 pass, 1 BER fail, 2 run error (tool failure, simulator clipping, or the memory guard tripped above 512 MiB, with no valid result), 3 gap. With a pre-check, 0 means the pre-check is satisfied: for `zero`, no errors; for `known-bad`, the modem failed. A known-bad record whose result is `pass` exits 1 and is rejected.

### Check the row list

`rows.txt` is written by `gen_rows.py` from the `id` fields of the pinned tables, keeping the rows the pinned runner can plan (91 of 116; the other 25 are gaps). Never edit it by hand or copy it from a terminal listing. Extract the pinned tree and run the test:

    git -C mARScom-modem archive 0b815b7f7cd5ca82fa38e40ed5570984657f7009 conformance | tar -x -C PINNED_DIR
    MODEM_SRC=PINNED_DIR python3 -I test_rows.py       # exact table membership, uniqueness, no control characters, 91 = 33 + 58
    python3 -I gen_rows.py PINNED_DIR                  # rewrites rows.txt and row_table.tsv (id, rate, kind, max_ber, snr_db)

`test_rows.py` also checks `row_table.tsv` against the runner's own resolution of each row.

## Verify the result

    python3 -I verify_task.py --group GROUP --row ROW --data-seed D --chan-seed C --attempt-dir ATTEMPT

`verify_task.py` (this directory, standard library only) is told which task and attempt was dispatched, and accepts it only when the record says the same:
- `ATTEMPT/exit` is a number, and `ATTEMPT/records/` holds exactly the one expected record file (a missing or extra file is a rejection); exit 2 and 3 are rejected;
- the expected rate, kind, BER limit and row SNR come from `row_table.tsv` (the pinned table resolution, `runner_lib.py` `row_rate`, `kind`, `max_ber`, `snr_db`, written by `gen_rows.py` and tested against the runner), never from the record; the record must agree;
- the verdict is derived from the runner's scoring rules (`runner_lib.py` L1038-1063) and must equal the recorded one: for BER rows, acquired and `bit_errors` at most `floor(max_ber x bits_sent)`; for sync rows, acquired, EOM, and no missing or extra bits; for zero pre-checks, acquired, 0 errors and nothing missing. Disagreement in either direction is a rejection;
- the alignment agrees with the counts: `missing_bits` and `extra_bits` equal the shortfall and excess of `delivered_bits` against `bits_sent`, and `bit_errors` is at least their sum;
- `seeds.channel` is present, null for zero impairment;
- the modem repository and pinned commit match, the tree is clean, `row_id` and `record_class` (`precheck-zero`, `precheck-known-bad` or `short-run`) match, `conformance` is false and `run_status` is `complete`;
- the seed pair matches: the channel seed is null for the zero-impairment groups (smoke, zero) and the dispatched value otherwise;
- the duration matches: 30 s for smoke, zero and knownbad, 60 s for serial short rows and 300 s for Appendix C or D short rows; `bits_sent` is the exact bit count for that duration, positive, and `bit_errors` is an integer from 0 to `bits_sent`; every number is finite;
- `received_sha256` and `data.sha256` are present and well formed;
- `run_time.memory.peak_mb` is above 0 and at most 512, and the recorded guard limit is 512;
- the exit status maps to the verdict:
  - **smoke**: pre-check `zero` satisfied, 96,000 bits, 0 errors, exit 0;
  - **zero**: pre-check `zero` satisfied, 0 errors, row acquired, exit 0;
  - **knownbad**: pre-check `known-bad` satisfied, which means the modem failed as expected (`result` `fail`), process exit 0. A `pass`, or a record whose steps never fail, is a rejection. The `precheck.steps` list must be exactly the runner's ladder in order, stopping at the first failing step: each step's SNR is the table's row SNR (`row_table.tsv`) less its offset, the offsets are 10, 20, 30 (or, for sync rows and rows at 40 dB or more, the SNRs -10, -20, -30), each step's `result` follows from its `bit_errors` against the row's BER limit (sync rows: every step before the last passed, the last matches the record's verdict), no step follows a failing one, `offset_db` and `snr_used_db` equal the last step's, its `bit_errors` and `result` equal the record's, and `satisfied` is true exactly when the last step failed;
  - **short**: exit 0 with result `pass`, or exit 1 with result `fail`; no pre-check block.

The stepped known-bad rules were also run against the independent checker tests of mARScom-audit at `3b10deeb32e58464d3807908dff5f71e55d29348`, `pi-short/step-review` (`matrix.py`, `challenge.py`, `test_ref.py`: 456 valid and 455 malformed step histories over all 91 rows, plus a forged table SNR). Those files are not part of this workload.

On a retry, add `--expect-received-sha256 <digest of the first accepted attempt>` and `--expect-bit-errors <its error count>`: a retry on the same architecture must reproduce both.

Tests: `python3 -I test_verify_task.py` (set `TMPDIR` to scratch). It builds one rejected fixture for each case in the first intake review and the five named `test_second_review_*` mutations of the second, plus the other cases above. With `MODEM_SRC` set it also runs the 183 real pinned reference records (91 zero, 91 known-bad, the smoke row) through the same attempt-directory path. Those records were committed before the memory guard existed and carry an older revision, so that test passes their revision as `--commit` with `--legacy-reference`; the strict default rejects them.

- **Reference case:** the smoke task, checked 2026-12-20 at this commit on x86_64.
- **Negative control:** the knownbad group, which proves the counter detects errors.
- **Reference values:** the 91 zero and knownbad answers are in mARScom-modem `conformance/records/precheck-*` at the commit.
- **Raw artifacts:** the decision needs only the JSON records. No audio leaves the node; the runner deletes it.

## Memory budget and admission threshold

The task budget is 512 MiB (the runner's guard, `--max-rss-mb 512`). Peak resident memory of the whole process group, from the runner's own sampler (`run_time.memory.peak_mb`), measured on **x86_64** with the pinned runner and one task per group, `--max-rss-mb 512`:

| Group | Row | Peak MiB |
|---|---|---|
| smoke | 110B-C-3200VL-awgn, 30 s | 102.2 |
| zero | 110A-2400L-1fixed, 30 s | 385.4 |
| knownbad | 110A-2400L-2f-2ms-1hz, 30 s | 315.9 |
| short, serial | 110A-2400L-2f-2ms-1hz, 60 s | 357.7 |
| short, Appendix C | 110B-C-9600VL-poor, 300 s | 267.5 |
| short, Appendix D | 110D-C-9600VL-poor, 300 s | 285.1 |

The table is the earlier runner's measurement. At `b3d937d` (the runner before the stepped known-bad pre-check) the largest x86_64 peak measured was 449.4 MiB. These are x86_64 figures, not every row, and they do not apply to ARM64. ARM64 peaks must come from the cluster's own single-node qualification run of the runner on a Pi, which also decides the final threshold.

**Admission threshold: `MemAvailable` of at least 675 MiB.** That is 1.5 times the largest x86_64 peak measured at `b3d937d` (449.4 x 1.5 = 674.1, rounded up), as the suite owner asked. The 50% margin covers the unmeasured ARM64 difference and the page cache and kernel use that `MemAvailable` already nets out. It sits above the 512 MiB guard, so a task that runs up to the guard still fits. The survey of 30 eligible Pis found 734.30-745.89 MiB available (median 738.62), so every one of them clears 675 MiB with at least 59 MiB to spare. When the qualification run gives an ARM64 peak, the threshold becomes 1.5 times that peak, and never less than 512 MiB.

## Scale and recover

- **Tasks:** 274, each independent, one CPU, one at a time per node.
- **Resources:** peak memory measured on x86_64 is 101–449 MiB per task (see "Memory budget and admission threshold"). The one limit is 512 MiB, set in `job.yaml` (`peak_ram_mib`), in the command (`--max-rss-mb 512`) and in the verifier (`MAX_RSS_MB`). One process group on one CPU per worker. Scratch is up to about 250 MB, freed when the task ends; the output is one record of a few kB.
- **Duration:** on x86 a task took about 30 s to 4 min of compute. Allow 4× on a Pi 4. The longest are the 300 s Appendix C Poor short runs.
- **Duplicates:** a retry reruns the same task ID with the same seeds and must reproduce `bit_errors` and `received_sha256`. Two accepted records for one ID that disagree mean a fault: report both. A task with no record, or no `exit` file, is incomplete. Each attempt has its own directory, so a retry never overwrites the first.
- **Returning results:** return the records (not audio) to the requester; they go into mARScom-modem under `conformance/records/` with the node architecture noted.
- **Needs beyond the offline profile:** none for running. A one-time build or copy of binaries is needed. Building on the node needs `cmake`, `g++` and about 1 GB with swap.
