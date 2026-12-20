# MIL-STD-188-110 modem: ARM64 peak-memory measurement

## Question and scope

What is the peak resident memory of the 110 short-run tasks on a Raspberry Pi, natively? `../modem-110-short/` sets its limits from x86_64 measurements. The cluster's general runner records each task's peak RSS in its receipt (`metrics.json`, `rss_kib`), so this small job returns the native ARM64 figures without changing that workload's manifest hash.

It reuses `../modem-110-short/` and copies nothing from it: the same source pin, the same bundle (byte for byte, so the same bundle SHA-256 and the same binary hashes, staged under this workload's own name), the same command argv and the same verifier. `gen_job.py` imports that workload's `gen_job.py`; `make_bundle.py` runs that workload's `make_bundle.py`. Only the task list and the resources are written here.

## Tasks (5)

| Task | What |
|---|---|
| `selfcheck/selfcheck/d1c1` | the runner's stored-vector numerics check, `/usr/bin/python3 -I conformance/selfcheck.py` (no arguments, no record). Exit 0 is accepted. Exit 1 is declared so the log with the FAIL line comes back, and the verifier rejects it |
| `short/110A-2400L-1fixed/d1c1` | 60 s short run |
| `short/110A-2400L-2f-2ms-1hz/d1c1` | 60 s short run: the smoke task |
| `knownbad/110A-2400L-2f-2ms-5hz/d1c1` | known-bad pre-check, 30 s steps |
| `knownbad/110B-2400L-2f-5ms-1hz/d1c1` | known-bad pre-check, 30 s steps |

Seeds 1 and 1. **Smoke:** `short/110A-2400L-2f-2ms-1hz/d1c1`, one board, expected exit 0. It is the heaviest 110A short row that is a known pass (exit 0 on x86_64 with 0 errors, so it is a known answer, and its x86_64 peak is within 3% of the other 60 s row). The selfcheck is the first task in the list; the smoke still runs first and alone on the board, before any task.

## Limits

`peak_ram_mib` 640 (the runner's maximum, so a task that is heavier than expected is measured rather than killed), `--max-rss-mb 640` in the commands, `--max-rss-mb 640` in the verifier. Scratch 64 MiB, `timeout_seconds` 3600, `expected_seconds` 600, `min_available_mib` 700.

The memory budget of `../modem-110-short/` (bundle ZIP 12.4 MiB, unpacked 40.8 MiB, scratch up to 17 MiB, the worker's 128 MiB stop) leaves about 536 MiB for a task on the lowest surveyed board (734 MiB), not 640. A task whose resident size rises above that ends with a worker health stop instead of a result, and its receipt still shows the peak it reached. The floor is 700 because the surveyed boards offer 734.30-745.89 MiB; a floor at the full 640 MiB budget (about 840 MiB) would admit none.

## Use

    python3 -B provision/general_job.py check workloads/mars-suite/modem-110-peak/job.yaml    # 5 tasks
    python3 -I make_bundle.py MODEM MODEM/out WHEEL BUNDLE.zip > pins.json    # same arguments and output as modem-110-short
    python3 -I gen_job.py pins.json                                           # rewrites job.yaml
    python3 -I test_job.py

Read the result from each task's receipt: `rss_kib` is the peak resident size of the process group as the worker samples it; the record's `run_time.memory.peak_mb` is the runner's own sample. Compare both with the x86_64 table in `../modem-110-short/README.md`.
