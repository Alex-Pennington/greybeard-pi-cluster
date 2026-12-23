# MIL-STD-188-110 modem: complete conformance pass on x86 at modem pin 62

All 1,436 tasks of the plan of [`../modem-110-full-x86/`](../modem-110-full-x86/README.md) at one new modem commit. Nothing is taken over from the two earlier jobs. Scope, segments, seeds, commands, verifier and pass rules are described there and are the same here.

**Source:** `integration/full-110-62`, `6f356975890c8c88e1f98a892c98695283dd6328` (`modem_commit.txt` here). It adds the fixes of mARScom-modem#60, #61 and #68 (serial receivers) and #62, #64 and #66 (Appendix C receiver).

## Files

This job has its own modem pin, so the pin-bound files are here. The scripts are in `../modem-110-full-x86/`, take this directory with `--job`, and use a job's own pin files when it has a `modem_commit.txt` (`limits.py` `pin_dir`). The two earlier jobs have none and keep pin 61.

| File | What |
|---|---|
| `modem_commit.txt` | the modem commit |
| `rows.txt`, `row_table.tsv` | the 91 runnable rows, written by `gen_rows.py` from this commit; equal to pin 61's |
| `evidence_vmpeak.tsv` | the measurements behind the limits |
| `limits.tsv` | every task's limits, written by `limits.py`; the bundle carries it |
| `job.yaml` | the 1,436 tasks, written by `gen_job.py` |

## Limits

The formulas are those of `limits.py`, with two settings for this job:

- **Serial file tasks:** `peak_ram_mib` 1408, from the largest peak measured on the cluster, 1,141.8 MiB, as in the second job (`SERIAL_FILE_CLUSTER_RSS_MIB`).
- **Time margin 3 instead of 2** (`JOB_TIME_MARGIN`): `timeout_seconds` is 3 x the measured wall plus 120 s. In the last pass 300L file tasks came near their 1,440 s on the cluster, while the same task takes 322 s alone on Gangleri. They now have 2,100 s.

**Measured for this job** at this commit with `measure_vmpeak.py`, on Gangleri (i5-9500, 6 cores), `taskset -c 2,3 nice`, one run at a time, load average 1.4 to 10 from cluster tasks:

| Class | Path | Tasks | VmPeak / resident, all processes (MiB) | Wall (s) | `peak_ram_mib` | `timeout_seconds` |
|---|---|---|---|---|---|---|
| appc-awgn | file | 30 | 652 / 638 | 59 | 768 | 300 |
| appc-poor | file | 150 | 791 / 832 | 374 | 1024 | 1260 |
| appc-shift | file | 4 | 218 / 244 | 118 | 320 | 480 |
| appc-sweep | file | 6 | 787 / 828 | 128 | 1024 | 540 |
| appc-awgn | stream | 30 | 640 / 603 | 153 | 768 | 600 |
| appc-poor | stream | 150 | 791 / 832 | 375 | 1024 | 1260 |
| appc-shift | stream | 4 | 218 / 242 | 136 | 320 | 540 |
| appc-sweep | stream | 6 | 787 / 828 | 200 | 1024 | 720 |

`appc-poor` on the file path is the largest of four rows: 110B 9600VL (282 s), 110D 9600VL (374 s), 8000VL (292 s) and 6400VL (215 s).

**Serial classes** keep the measurements of `../modem-110-full-x86/`, which were made on a loaded Saga and are the slower ones. Three were checked at this commit, and all are inside their limits:

| Task | Wall (s) | `timeout_seconds` | Largest process, resident (MiB) | `peak_ram_mib` |
|---|---|---|---|---|
| `110D-300L-2f-5ms-5hz/d101c101` | 322 | 2100 | 715 | 1408 |
| `110D-75L-2f-5ms-5hz/d101c101` | 134 | 660 | 658 | 1408 |
| `110D-150L-2f-5ms-5hz__stream/d101c101` | 162 | 660 | 160 | 384 |

The other serial classes were not run at this commit. **Appendix D** keeps its measurements: its two binaries, `m110d_tx` and `m110d_rx`, are the same files at both commits.

**The unbroken 18,000 s run**, `110B-C-3200VL-poor/d1c1`, reserves 14,592 MiB and has the cap of 3,600 s as its limit. At this commit its 600 s cut took 107 s and its 1,200 s cut 200 s, which gives about 3,000 s for the whole run. A host more than 1.2 times slower than Gangleri ends it at the cap, and the row's unbroken line then reads `INCOMPLETE`.

**No task projects over one hour** on a host like Gangleri or Saga. On a slower host the unbroken run would. Keep this job off jafnhar, which `ENGINEERING_LOG.md` (2026-12-22) puts at about 5 times slower than Munin.

- **Tasks:** 1,436. **Compute:** 123 hours at the walls in `limits.tsv` (81 file, 42 stream).
- **Largest limits:** 14,592 MiB and 3,600 s (the unbroken run). Next are 1,664 MiB (`110D-D-wid0L-awgn/d1c1`) and 2,760 s (serial 2400L, file path).

## Against pin 61

Both pins ran back to back on Gangleri at the same load (7.4 to 8.0). Receiver changes cut the CPU time of four classes by more than 20 percent:

| Class | Path | CPU at pin 61 (s) | CPU at pin 62 (s) | Change |
|---|---|---|---|---|
| appc-shift | file | 289 | 147 | -49 % |
| appc-shift | stream | 333 | 171 | -49 % |
| serial-75L | file | 333 | 236 | -29 % |
| serial-300L | file | 705 | 521 | -26 % |

`appc-poor` live moved by 6 percent. The other App C classes and the 150L live task moved by 12 percent or less in single pairs of wall time. No memory figure moved by more than 11 percent. The serial classes not named here were not run at pin 62.

The wall time depends on the host's load: the 300L file task takes 322 s at load 3.7 and 547 s at load 7.8.

## Rebuild

From `../modem-110-full-x86/`, with the build of its README ("Build the bundle") at this job's commit:

    python3 -I limits.py --job ../modem-110-full-x86-3
    python3 -I make_bundle.py --job ../modem-110-full-x86-3 MODEM MODEM/out WHEEL BUNDLE.zip > pins.json
    python3 -I gen_job.py --job ../modem-110-full-x86-3 pins.json

Builds from two separate checkouts gave the same ZIP. They were made on Gangleri with g++ 13.3 and `libc6-dev` 2.39-0ubuntu8.12. The binaries are static, so another glibc package gives other hashes.

## The verdict

    python3 -I combine.py --job ../modem-110-full-x86-3 THIS_JOB/accepted

Only this job's receipts count. A record at another commit is refused.

## Check

    python3 -I -B test_job.py && python3 -I -B test_combine.py                 # in ../modem-110-full-x86/
    python3 -B provision/general_job.py check workloads/mars-suite/modem-110-full-x86-3/job.yaml

From the unpacked bundle, by `job.yaml`'s own commands under its address space, CPU and file size limits, the verifier accepted the smoke task (its known answer, 20 errors in 2,880,000 bits and the same `received_sha256` as at the earlier pins) and `110B-C-9600VL-doppler-shift-p75__stream/d1c1` (no error in 2,880,000 bits). No task has run in a confined slot, no serial live task has run with the loopback network class at this commit, and the full unbroken runs have not run.
