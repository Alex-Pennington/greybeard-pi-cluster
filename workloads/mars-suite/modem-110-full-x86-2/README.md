# MIL-STD-188-110 modem: conformance pass on x86, the replacement job

This job finishes the pass of [`../modem-110-full-x86/`](../modem-110-full-x86/README.md). Scope, segments, seeds, commands, verifier and pass rules are described there and are the same here: the same modem commit (`modem_commit.txt` there), the same eight binaries, the same `full_task.py` and `verify_full.py`.

## Why it replaces the first job

The serial file decoder `m110a_rx` takes more resident memory on the cluster than on Saga, where the first job's limits were measured: seed 101 of `110A-2400L-2f-2ms-5hz` peaked at 853 MiB on Saga and 1,067 MiB on a cluster host. Attempts of `110A-` and `110B-2400L-2f-2ms-5hz` (seeds 102 and 106 to 109) decoded within their limits and were rejected for peaking at 1,114 to 1,141.8 MiB against `peak_ram_mib` 1,088. The peak repeats per task to 0.1 MiB, so a retry does not help. The first job stopped with 62 of 1,436 tasks verified.

Every serial **file** task (7 classes, 75L included, 297 tasks) therefore declares `peak_ram_mib` 1408: 1.2 x 1,141.8 MiB resident, rounded up to 64 MiB, by the formula of `limits.py` (`SERIAL_FILE_CLUSTER_RSS_MIB`). The address space term is lower (1.2 x 1,102 - 256 = 1,067 MiB). No other limit differs from the first job's.

The new name keeps the first job's `job.yaml`, and with it the pin of its 62 receipts, unchanged.

## Files

| File | What | Written by |
|---|---|---|
| `verified.tsv` | the 62 tasks with accepted receipts: task ID, `received_sha256`, the memory limit the record carries | `gen_verified.py` |
| `limits.tsv` | all 1,436 tasks with this job's limits: the plan `combine.py` needs; the bundle carries it | `limits.py` |
| `job.yaml` | 1,375 tasks: the plan without the verified ones, plus the smoke task, which the runner always runs first | `gen_job.py` |

The scripts are in `../modem-110-full-x86/` and take this directory with `--job`.

- **Compute:** 108 hours at the measured walls (65 file, 43 stream).
- **Largest task:** `peak_ram_mib` 1664 (`110D-D-wid0L-awgn/d1c1`), `timeout_seconds` 1860. The unbroken 18000 s run is verified and does not run again.
- **Memory on a host:** five serial file tasks at once declare 7,040 MiB; their units' `memory.max` (each 64 MiB above) total 7,360 MiB.

## The verdict, from both jobs' receipts

From `../modem-110-full-x86/`:

    python3 -I combine.py --job ../modem-110-full-x86-2 FIRST_JOB/accepted THIS_JOB/accepted

A record of a task in `verified.tsv` may carry the limit listed there if its `received_sha256` is the listed one. Every other record must carry this job's limit. The smoke task has a record in each job; a second record of a task counts once if its commit, bits, bit errors, EOM, acquisition and `received_sha256` equal the first's, and otherwise makes the row `invalid`. A missing segment makes the row `incomplete`.

## Rebuild

From `../modem-110-full-x86/`, with the build of its README ("Build the bundle"):

    python3 -I gen_verified.py --job ../modem-110-full-x86-2 FIRST_JOB/accepted
    python3 -I limits.py --job ../modem-110-full-x86-2
    python3 -I make_bundle.py --job ../modem-110-full-x86-2 MODEM MODEM/out WHEEL BUNDLE.zip > pins.json
    python3 -I gen_job.py --job ../modem-110-full-x86-2 pins.json

## Check

`test_job.py` and `test_combine.py` of `../modem-110-full-x86/` cover this job. From the repository root:

    python3 -B provision/general_job.py check workloads/mars-suite/modem-110-full-x86-2/job.yaml

The 1408 MiB limit rests on the largest peak the first job's attempts showed. No task of this job has run.
