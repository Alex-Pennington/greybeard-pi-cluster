# MIL-STD-188-110 modem: conformance pass on x86, both receive paths, in tasks of at most one hour

**This job is replaced by [`../modem-110-full-x86-2/`](../modem-110-full-x86-2/README.md)**, which runs the tasks this one has not verified, with a higher memory limit for the serial file tasks. `job.yaml`, `limits.tsv` and the figures below describe this first job. The scripts here serve both and take the other job's directory with `--job DIR`.

The pass at modem pin 62 is [`../modem-110-full-x86-3/`](../modem-110-full-x86-3/README.md), with its own commit, row and measurement files.

## Question and scope

Roadmap M3 of the mARScom modem conformance plan ([mARScom-modem#2](https://github.com/Alex-Pennington/mARScom-modem/issues/2)): every runnable performance-table line of MIL-STD-188-110A, 110B (with Appendix C) and 110D, over its full required time, on **both receive paths**. A line goes: seeded known data, our transmitter, the `m110d_chan` Watterson simulator, our receiver, a bit-error count against the table's pass line.

- **File path** (task `<row>`): the file decoders `m110a_rx`, `appc_rx` and `m110d_rx`.
- **Stream path** (task `<row>__stream`): the live receivers the stations run, fed the same simulated signal as 48 kHz PCM: `m110_lan --rx-fast` (serial), `appc_rx --stream-48k` (Appendix C) and `m110d_rx --stream` through `tools/live_110d.py` (Appendix D). `conformance/README.md`, "The station's receive path".

91 of 116 lines run; 25 are gaps (mARScom-modem#18, #19, #20) and stay excluded. Results are x86-only (mARScom-modem#32): `m110d_chan`'s audio and the transmitters' differ in the last bit between architectures. Excluded: the pre-check runs (`../modem-110-short/`), the codec2 cross-check, RF.

## Segments

MIL-STD-188-110D C.6.1 fixes the time measured per condition: "Each condition shall be measured for at least 60 minutes" (AWGN) and "at least 5 hours" (Poor). It fixes the total, not one unbroken transmission. The Doppler sweep test (C.6.4, D.6.5) sets "a period of (300/3.5) seconds. Over a test duration of 1 hour". **A segmented verdict is a measurement over independent transmissions, and `combine.py` says so in its output.**

| Rows | Required | Task length | Tasks per row and path |
|---|---|---|---|
| serial (110A, 110B, 110D) | 3600 s | 400 s | 9 |
| Appendix C and D, AWGN and Doppler sweep | 3600 s | 1200 s (sweep: 14 whole periods) | 3 |
| Appendix C and D, Poor | 18000 s | 1200 s | 15 |
| Doppler shift, static | 300 s, 600 s | whole row | 1 |

Each segment holds a whole number of bytes at its row's rate, and a row's segments carry exactly rate x required time.

**Seeds.** Segment k of a row takes data seed and channel seed `100 + k` (task IDs `.../d101c101`, `.../d102c102`, ...), on both receive paths, so the two paths decode the same signal. A whole row takes seed 1. The rule is fixed in `limits.py` before any segment runs, and no segment reuses seed 1, the seed of the earlier full-length runs of this job.

### The unbroken run

A segment restarts the transmitter, the channel and the receiver, so segments cannot show a fault that builds up over a long transmission or appears only late in one. Two rows therefore also have one task each that runs the row's full required time in a single transmission, file path, seed 1. Each is a conformance record of the whole row and no part of the row's summed verdict. `limits.py` `UNBROKEN` names them, with each one's own figures; another such row is one more entry.

| Task | Signal | Why |
|---|---|---|
| `110D-D-wid0L-awgn/d1c1` | 3600 s | [mARScom-modem#56](https://github.com/Alex-Pennington/mARScom-modem/issues/56) was a fault that built up over a long transmission. |
| `110B-C-3200VL-poor/d1c1` | 18000 s | [mARScom-modem#54](https://github.com/Alex-Pennington/mARScom-modem/issues/54): this exact run lost the burst at 3828 s on a cluster host. The earlier pin does not fail on 4300 s and 4800 s cuts of the same signal at six output levels, so only the full run can test the fix. This is what its memory is spent on. |

**The 2x time margin does not hold for `110B-C-3200VL-poor/d1c1`.** Its `timeout_seconds` is the 3600 s cap, against a projected 3400 s: 2800 to 3300 s in the receiver (880 s for 4800 s of signal on a loaded Saga; 92.5 to 93.5 CPU seconds for 600 s) and about 100 s of transmit and channel. The 967 s of the earlier pin's cluster receipt is no basis, because that run lost most of the burst. A host slower than this projection ends the task at the cap, and the row's unbroken line then reads `INCOMPLETE`. The slot also limits each process's CPU time to `timeout_seconds` (`provision/x86_task.py:255`).

It reserves `peak_ram_mib` above 14 GiB, so only a host whose memory budget holds that much can take it.

A segment runs the unmodified runner with `--seconds`, so its record is class `short-run` with an override and `conformance: false`. Its own pass or fail is not the row's verdict.

## The verdict: `combine.py`

    python3 -I combine.py [--job JOB_DIR] DIR [DIR ...]      # accepted receipts (*.zip) or records (*.json)

One verdict per row and path. All segments are required, on the one pinned commit (a second record of a segment counts once if its commit, bits, bit errors, EOM, acquisition and `received_sha256` equal the first's); each record must meet `verify_full.py`'s rules for its task. Bits and bit errors are summed (missing and extra bits already count as errors); pass = total errors <= floor(max_ber x total bits), in the runner's exact decimal. A missing segment makes the row `incomplete`, a refused or differing duplicate record makes it `invalid`, and neither passes. Every segment's errors, acquisition and EOM are listed, and a segment that did not acquire or lost its EOM is flagged even when the row passes. A whole row's verdict is its record's result. A sync row (no BER line) is always a whole row. The unbroken run has its own line, marked `UNBROKEN`, after the rows, and its own counts (`unbroken_pass`, `unbroken_fail`, ...): a `fail` is printed as `FAIL`, and a missing one is `INCOMPLETE` and makes `combine.py` exit 1.

## Run on the cluster (general runner, x86 slots)

`job.yaml` follows `workloads/_template/job.yaml` (schema_version 2) with `build.architecture` and `target.architecture` `x86_64`. Source: `https://github.com/Alex-Pennington/mARScom-modem` at the commit in `modem_commit.txt` (the one place it is written), `integration/full-110-61`.

- **Tasks:** 1436. ID `conformance/<row>[__stream]/d<S>c<S>`, seed S, `params` `row` and `rx_path`. The 297 serial stream tasks declare `network: loopback`, because `m110_lan` delivers over a TCP socket.
- **Dispatch order:** the x86 lane decides it, not `job.yaml`. It runs the smoke task first and then sorts the pending tasks by `timeout_seconds`: longest first for the request that is first in line, shortest first for one that runs behind another (`provision/x86_lane.py:276-281`, `provision/x86_general.py:308-310`, line numbers of `main`). The sort is stable (`provision/general_job.py:879`), so the order in `job.yaml` (that of `limits.tsv`) only breaks ties. A run therefore gives no early warning from any particular row.
- **Command:** `/usr/bin/python3 -I full_task.py {task_id} {seed} {attempt_dir} {work_dir}`, exit codes 0 (pass) and 1 (fail). Exit 2 (run error, memory guard) and 3 (gap) fail the attempt. `full_task.py` calls `conformance/run_line.py` in its own process, because a confined slot cannot start `/usr/bin/python3` again. It takes the segment length and memory guard from `limits.tsv`.
- **Bundle:** `make_bundle.py` builds a pinned ZIP: `conformance/` (without committed records and findings), the two simulator sources the runner hashes, `tools/live_110a.py`, `tools/live_110d.py` and the modules they import, eight binaries under `build/`, NumPy 2.1.3 under `pylib/` from the hash-pinned wheel, and `full_task.py`, `verify_full.py`, `modem_commit.txt`, `rows.txt`, `row_table.tsv`, `limits.tsv`. Same inputs give the same ZIP.
- **Binaries are static** (`build.static_only: true`): Ubuntu 24.04, g++ 13.3, Release, `-static`. Builds from two separate source directories give the same eight files.
- **No AVX is needed.** No build flag selects an instruction set (`-march`, `-mavx` and `-mfma` appear in none). In `objdump -d` of the eight binaries, every function with a VEX, `ymm` or `zmm` instruction is one of glibc's runtime-selected variants (names ending `_fma`, `_fma4`, `_avx`, `_avx2`, `_evex`, `_avx512`, and `_dl_runtime_*`). NumPy 2.1.3's compiled baseline (`numpy._core._multiarray_umath.__cpu_baseline__`) is SSE, SSE2, SSE3; SSSE3 and everything above it is dispatched at run time.
- **Verifier:** `/usr/bin/python3 -I verify_full.py --task-id {task_id} --seed {seed} --attempt-dir {attempt_dir} --exit {exit}`. Standard library, read-only, exit status only. It binds row, rate, kind, BER limit, required duration, modem commit, segment length, seed and memory limit to files in the bundle, never to the record. A segment needs the `short-run` record of exactly its `--seconds` and rate x seconds bits; a whole row and the unbroken run need a full-length conformance record. It derives the verdict from the runner's scoring rules and requires the recorded one to match.
- **Smoke:** `conformance/110D-D-wid10L-doppler-shift-p75/d1c1` (file path, 300 s, whole). The verifier requires a pass with 20 errors in 2,880,000 bits and `received_sha256` `e6d7476d62e35fd64e14e7babf139c5c1a56a6459d4339908cc32d9cc3bc5e04`, the answer the earlier pins gave and the one the bundle of this pin gives on Saga through `full_task.py`.

## Limits

Each task declares `peak_ram_mib`, `timeout_seconds` and `scratch_mib`; the top-level `resources` is their envelope. `limits.tsv` is the table (one line per task), written by `limits.py` from `row_table.tsv`, `evidence_vmpeak.tsv` and its own `UNBROKEN` figures.

A slot caps each process's address space at `peak_ram_mib` + 256 MiB (`RLIMIT_AS`, `provision/x86_task.py:252-254`). Resident memory has two limits: the unit's `memory.max` is `peak_ram_mib` + 64 MiB (`provision/x86_slot.py:124-126` and `341`), a margin that also holds the launcher and runner; and a finished task whose largest process was ever resident above `peak_ram_mib` is refused (`provision/x86_task.py:347-358`). The runner's own guard stops a row whose processes together pass `peak_ram_mib`. So:

- `peak_ram_mib` = the larger of 1.2 x the summed resident peak and 1.2 x VmPeak - 256, rounded up to 64 MiB.
- `timeout_seconds` = 2 x the measured wall + 120 s, rounded up to 60 s, at least 300 s, at most 3600 s. The 120 s keeps a host twice as slow as Saga off the limit.
- `scratch_mib` = 1.5 x the on-disk peak (115.2 KB per signal second on the stream path and serial rows, 40 KB on the Appendix C and D file path).

A class is serial by modem mode, or Appendix C or D by channel. Each class and path is measured on its longest-running or highest-rate row at the length its tasks run, and some on sibling rows too (`measure_vmpeak.py` `ROWS`, `ALSO`); the class takes the largest of each figure. A class whose measured wall passes 1500 s takes a shorter segment (`CLASS_SEGMENT_S`), so a host twice as slow still finishes within the hour.

| Class | Path | Segment (s) | Tasks | VmPeak / VmHWM of the largest process (MiB) | Resident, all processes (MiB) | Wall (s) | `peak_ram_mib` | `timeout_seconds` | `scratch_mib` |
|---|---|---|---|---|---|---|---|---|---|
| serial-4800Z | file | 400 | 54 | 1053 / 760 `m110a_rx` | 760 | 728 | 1024 | 1620 | 128 |
| serial-2400L | file | 400 | 108 | 1102 / 813 `m110a_rx` | 853 | 868 | 1088 | 1860 | 128 |
| serial-1200L | file | 400 | 27 | 1053 / 765 `m110a_rx` | 790 | 372 | 1024 | 900 | 128 |
| serial-600L | file | 400 | 27 | 1077 / 788 `m110a_rx` | 813 | 609 | 1088 | 1380 | 128 |
| serial-300L | file | 400 | 27 | 1076 / 787 `m110a_rx` | 817 | 658 | 1088 | 1440 | 128 |
| serial-150L | file | 400 | 27 | 1075 / 787 `m110a_rx` | 786 | 562 | 1088 | 1260 | 128 |
| serial-75L | file | 400 | 27 | 712 / 658 `m110a_rx` | 700 | 168 | 896 | 480 | 128 |
| appc-awgn | file | 1200 | 30 | 652 / 606 `appc_rx` | 638 | 47 | 768 | 300 | 128 |
| appc-poor | file | 1200 | 150 | 791 / 790 `m110d_chan` | 832 | 348 | 1024 | 840 | 128 |
| appc-shift | file | 300 | 4 | 215 / 50 `python3` | 244 | 257 | 320 | 660 | 64 |
| appc-sweep | file | 1200 | 6 | 787 / 787 `m110d_chan` | 828 | 108 | 1024 | 360 | 128 |
| appd-awgn | file | 1200 | 42 | 575 / 446 `m110d_rx` | 485 | 142 | 640 | 420 | 128 |
| appd-poor | file | 1200 | 180 | 795 / 794 `m110d_chan` | 834 | 130 | 1024 | 420 | 128 |
| appd-static | file | 600 | 3 | 398 / 398 `m110d_chan` | 440 | 67 | 576 | 300 | 64 |
| appd-shift | file | 300 | 2 | 246 / 116 `m110d_rx` | 247 | 30 | 320 | 300 | 64 |
| appd-sweep | file | 1200 | 3 | 791 / 791 `m110d_chan` | 830 | 126 | 1024 | 420 | 128 |
| serial-4800Z | stream | 400 | 54 | 983 / 512 `m110_lan` | 535 | 375 | 960 | 900 | 128 |
| serial-2400L | stream | 400 | 108 | 596 / 165 `m110_lan` | 305 | 293 | 512 | 720 | 128 |
| serial-1200L | stream | 400 | 27 | 531 / 161 `m110_lan` | 298 | 150 | 384 | 420 | 128 |
| serial-600L | stream | 400 | 27 | 531 / 161 `m110_lan` | 298 | 163 | 384 | 480 | 128 |
| serial-300L | stream | 400 | 27 | 532 / 160 `m110_lan` | 305 | 223 | 384 | 600 | 128 |
| serial-150L | stream | 400 | 27 | 531 / 160 `m110_lan` | 305 | 180 | 384 | 480 | 128 |
| serial-75L | stream | 400 | 27 | 1525 / 810 `m110_lan` | 863 | 55 | 1600 | 300 | 128 |
| appc-awgn | stream | 1200 | 30 | 640 / 563 `appc_rx` | 603 | 134 | 768 | 420 | 256 |
| appc-poor | stream | 1200 | 150 | 791 / 790 `m110d_chan` | 832 | 405 | 1024 | 960 | 256 |
| appc-shift | stream | 300 | 4 | 215 / 67 `python3` | 242 | 260 | 320 | 660 | 64 |
| appc-sweep | stream | 1200 | 6 | 787 / 787 `m110d_chan` | 820 | 168 | 1024 | 480 | 256 |
| appd-awgn | stream | 1200 | 42 | 343 / 323 `m110d_tx` | 363 | 89 | 448 | 300 | 256 |
| appd-poor | stream | 1200 | 180 | 795 / 794 `m110d_chan` | 834 | 70 | 1024 | 300 | 256 |
| appd-static | stream | 600 | 3 | 398 / 398 `m110d_chan` | 398 | 57 | 512 | 300 | 128 |
| appd-shift | stream | 300 | 2 | 215 / 65 `python3` | 247 | 31 | 320 | 300 | 64 |
| appd-sweep | stream | 1200 | 3 | 791 / 791 `m110d_chan` | 831 | 76 | 1024 | 300 | 256 |

Projected at the measured walls (the unbroken 18000 s run at its projection): **123 compute hours** (80 file, 43 stream). The longest segment or whole-row task is 868 s (serial-2400L, file path); the unbroken tasks are 546 s and 3400 s. No class reaches 1500 s, so none takes a shorter segment. 1407 tasks declare 1500 MiB or less. The 29 above it are the 27 serial 75L stream tasks (1600 MiB), `110D-D-wid0L-awgn/d1c1` (1664 MiB) and `110B-C-3200VL-poor/d1c1` (14592 MiB).

**Reserved against touched.** The serial receivers reserve more address space than they touch: `m110_lan` about 530 to 600 against 160 MiB on 2400L to 150L, 983 against 512 MiB on 4800Z and 1525 against 810 MiB on 75L; `m110a_rx` about 1100 against 810 MiB. The address space cap is `peak_ram_mib` + 256 MiB, which is why the 75L stream tasks, sized by VmPeak, declare more than they touch. The channel program's VmPeak equals its resident peak.

**What the measurements are.** Saga (i5-8600, 6 cores), `taskset -c 2,3 nice`, one run at a time, with a load average of 2 to 11 from other work, so walls include contention. A segment run takes segment 1's seed (101); a row that runs whole takes seed 1. Every run passed its own line, the 300L and 150L stream rows included.

**Two pins in the evidence.** The eight serial FILE lines were measured at pin `5c4f472`; every other line at `b9ffb65`. They are kept because the file decoder's path is the same at both: between the pins the serial changes are in the streaming receiver, the file path's equaliser was only refactored for it, and the added path-jump setting defaults to none. Measured: the two pins' `m110a_rx` give the same error count and the same `received_sha256` on `110D-4800Z-2f-2ms-0p5hz`, `110D-2400L-2f-2ms-5hz` and `110D-150L-2f-5ms-5hz` (48 s each, seed 101). The `m110a_rx` binary itself differs.

**The unbroken rows** have their own figures (`limits.py` `UNBROKEN`), not their class's. Their resident peak is the cluster receipt of the earlier pin; their VmPeak is scaled by signal length from 600 s and 1200 s runs on Saga (`measure_vmpeak.py ... unbroken:600 unbroken:1200`), since no full-length run is made on Saga. 

| Task | VmPeak, scaled (MiB) | Resident, receipt (MiB) | Wall (s) | `peak_ram_mib` | `timeout_seconds` | `scratch_mib` |
|---|---|---|---|---|---|---|
| `110D-D-wid0L-awgn/d1c1` | 1325 | 1378 | 546 | 1664 | 1260 | 256 |
| `110B-C-3200VL-poor/d1c1` | 11869 | 12144 | 3400 | 14592 | 3600 | 1088 |

For `110B-C-3200VL-poor` the 1200 s run took 163 s of wall (158 s in the receiver) at a load of about 4, which scaled by length is near 2450 s; the limits take the slower projection above.

## Build the bundle

    git clone https://github.com/Alex-Pennington/mARScom-modem MODEM && git -C MODEM checkout $(cat modem_commit.txt)
    # native static build, g++ 13.3 on Ubuntu 24.04, from the MODEM tree:
    cmake -S . -B out/dsp -DMODEM_AIR=ON -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static
    cmake --build out/dsp -j3 --target appc_tx appc_rx
    cmake -S third_party/m110-modem -B out/bM -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static
    cmake --build out/bM -j3 --target m110a_rx modem_tx_wav m110d_tx m110d_rx m110_lan
    mkdir -p out/conformance && g++ -O2 -std=c++17 -static -o out/conformance/m110d_chan third_party/m110-modem/m110d_chan/main.cpp
    pip download numpy==2.1.3 --no-deps --only-binary=:all: --platform manylinux_2_17_x86_64 --python-version 3.12 -d WHEELS
    python3 -I make_bundle.py MODEM MODEM/out WHEELS/numpy-2.1.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl BUNDLE.zip > pins.json
    python3 -I gen_job.py pins.json                  # rewrites job.yaml

A different compiler gives different binary hashes, so a rebuild needs a new pin. The ZIP is not in Git.

## Check

    python3 -I test_job.py          # job.yaml and limits.tsv: segment plan, seeds, coverage, limits against the measurements
    python3 -I test_verify_full.py  # the verifier against synthetic records, one mutation per rule
    python3 -I test_full_task.py    # full_task.py's runner command line
    python3 -I test_combine.py      # combine.py: missing, duplicate, mixed commit, pass/fail boundary, flags
    MODEM_SRC=PINNED_DIR python3 -I test_rows.py             # rows and bundled tools against the pinned tree
    python3 -B provision/general_job.py check workloads/mars-suite/modem-110-full-x86/job.yaml

## Measure

    python3 -I measure_vmpeak.py BUNDLE_DIR SCRATCH 2,3 [CLASS:PATH ...]

prints `evidence_vmpeak.tsv` lines from the extracted bundle; `unbroken:SECONDS` runs each `UNBROKEN` row for SECONDS, for its VmPeak. No full-length row, no pass over the tasks and no confined slot is part of these measurements.

## Validation

From the extracted bundle on Saga, each under an address space cap of its `peak_ram_mib` + 256 MiB (`prlimit --as`) and each accepted by `verify_full.py`: the smoke task (its known answer), `110B-C-9600VL-awgn/d101c101` (0 errors in 11,520,000 bits), `110D-75L-2f-5ms-5hz__stream/d101c101` (0 errors in 30,000 bits) and `110D-4800Z-1fixed__stream/d102c102` (26 errors in 1,920,000 bits). No task has run in a confined slot, no row has all its segments, neither unbroken task has run at this pin, and no host slower than those of the cluster receipts is measured.

## Re-pin

Replace the commit in `modem_commit.txt`. Then: rebuild the eight binaries; rerun `gen_rows.py`; rebuild the bundle; rerun `measure_vmpeak.py` for every class and replace the lines of `evidence_vmpeak.tsv`; replace the figures of `UNBROKEN` in `limits.py`; rerun `limits.py` and `gen_job.py`. A new pin needs its own selfcheck, and `SMOKE_ANSWER` in `verify_full.py` is checked against a cluster smoke at the new pin.
