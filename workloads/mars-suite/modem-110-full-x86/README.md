# MIL-STD-188-110 modem: conformance pass on x86, both receive paths, in tasks of at most one hour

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

A segment runs the unmodified runner with `--seconds`, so its record is class `short-run` with an override and `conformance: false`. Its own pass or fail is not the row's verdict.

## The verdict: `combine.py`

    python3 -I combine.py DIR [DIR ...]      # accepted receipts (*.zip) or records (*.json)

One verdict per row and path. All segments are required, with no duplicate, on the one pinned commit; each record must meet `verify_full.py`'s rules for its task. Bits and bit errors are summed (missing and extra bits already count as errors); pass = total errors <= floor(max_ber x total bits), in the runner's exact decimal. A missing segment makes the row `incomplete`, a refused or duplicate record makes it `invalid`, and neither passes. Every segment's errors, acquisition and EOM are listed, and a segment that did not acquire or lost its EOM is flagged even when the row passes. A whole row's verdict is its record's result. A sync row (no BER line) is always a whole row.

## Run on the cluster (general runner, x86 slots)

`job.yaml` follows `workloads/_template/job.yaml` (schema_version 2) with `build.architecture` and `target.architecture` `x86_64`. Source: `https://github.com/Alex-Pennington/mARScom-modem` at the commit in `modem_commit.txt` (the one place it is written), `integration/full-110-60`.

- **Tasks:** 1434. ID `conformance/<row>[__stream]/d<S>c<S>`, seed S, `params` `row` and `rx_path`. Dispatch order (`gen_job.py` `order`): one canary, segment 1 of the heaviest row of each family on each path, then every other task longest first. The 297 serial stream tasks declare `network: loopback`, because `m110_lan` delivers over a TCP socket.
- **Command:** `/usr/bin/python3 -I full_task.py {task_id} {seed} {attempt_dir} {work_dir}`, exit codes 0 (pass) and 1 (fail). Exit 2 (run error, memory guard) and 3 (gap) fail the attempt. `full_task.py` calls `conformance/run_line.py` in its own process, because a confined slot cannot start `/usr/bin/python3` again. It takes the segment length and memory guard from `limits.tsv`.
- **Bundle:** `make_bundle.py` builds a pinned ZIP: `conformance/` (without committed records and findings), the two simulator sources the runner hashes, `tools/live_110a.py`, `tools/live_110d.py` and the modules they import, eight binaries under `build/`, NumPy 2.1.3 under `pylib/` from the hash-pinned wheel, and `full_task.py`, `verify_full.py`, `modem_commit.txt`, `rows.txt`, `row_table.tsv`, `limits.tsv`. Same inputs give the same ZIP.
- **Binaries are static** (`build.static_only: true`): Ubuntu 24.04, g++ 13.3, Release, `-static`.
- **Verifier:** `/usr/bin/python3 -I verify_full.py --task-id {task_id} --seed {seed} --attempt-dir {attempt_dir} --exit {exit}`. Standard library, read-only, exit status only. It binds row, rate, kind, BER limit, required duration, modem commit, segment length, seed and memory limit to files in the bundle, never to the record. A segment needs the `short-run` record of exactly its `--seconds` and rate x seconds bits; a whole row needs a full-length conformance record. It derives the verdict from the runner's scoring rules and requires the recorded one to match.
- **Smoke:** `conformance/110D-D-wid10L-doppler-shift-p75/d1c1` (file path, 300 s, whole). The verifier requires a pass with 20 errors in 2,880,000 bits and `received_sha256` `e6d7476d62e35fd64e14e7babf139c5c1a56a6459d4339908cc32d9cc3bc5e04`.

## Limits

Each task declares `peak_ram_mib`, `timeout_seconds` and `scratch_mib`; the top-level `resources` is their envelope. `limits.tsv` is the table (one line per task), written by `limits.py` from `row_table.tsv` and `evidence_vmpeak.tsv` and nothing else.

A slot caps each process's address space at `peak_ram_mib` + 256 MiB and the run's resident memory at `peak_ram_mib`. So:

- `peak_ram_mib` = 1.2 x the larger of the largest VmPeak of one process and the summed resident peak, rounded up to 64 MiB.
- `timeout_seconds` = 2 x the measured wall + 120 s, rounded up to 60 s, at least 300 s, at most 3600 s. The 120 s keeps a host twice as slow as Saga off the limit.
- `scratch_mib` = 1.5 x the on-disk peak (115.2 KB per signal second on the stream path and serial rows, 40 KB on the Appendix C and D file path).

A class is serial by modem mode, or Appendix C or D by channel. Each class and path is measured on its longest-running or highest-rate row at the length its tasks run, and some on sibling rows too (`measure_vmpeak.py` `ROWS`, `ALSO`); the class takes the largest of each figure. A class whose measured wall passes 1500 s takes a shorter segment (`CLASS_SEGMENT_S`), so a host twice as slow still finishes within the hour.

| Class | Path | Segment (s) | Tasks | VmPeak / VmHWM of the largest process (MiB) | Resident, all processes (MiB) | Wall (s) | `peak_ram_mib` | `timeout_seconds` | `scratch_mib` |
|---|---|---|---|---|---|---|---|---|---|
| serial-4800Z | file | 400 | 54 | 1053 / 760 `m110a_rx` | 760 | 728 | 1280 | 1620 | 128 |
| serial-2400L | file | 400 | 108 | 1102 / 813 `m110a_rx` | 853 | 868 | 1344 | 1860 | 128 |
| serial-1200L | file | 400 | 27 | 1053 / 765 `m110a_rx` | 790 | 372 | 1280 | 900 | 128 |
| serial-600L | file | 400 | 27 | 1077 / 788 `m110a_rx` | 813 | 609 | 1344 | 1380 | 128 |
| serial-300L | file | 400 | 27 | 1076 / 787 `m110a_rx` | 817 | 658 | 1344 | 1440 | 128 |
| serial-150L | file | 400 | 27 | 1075 / 787 `m110a_rx` | 786 | 562 | 1344 | 1260 | 128 |
| serial-75L | file | 400 | 27 | 712 / 658 `m110a_rx` | 700 | 168 | 896 | 480 | 128 |
| appc-awgn | file | 1200 | 30 | 652 / 606 `appc_rx` | 648 | 48 | 832 | 300 | 128 |
| appc-poor | file | 1200 | 150 | 791 / 790 `m110d_chan` | 832 | 317 | 1024 | 780 | 128 |
| appc-shift | file | 300 | 4 | 215 / 50 `python3` | 244 | 229 | 320 | 600 | 64 |
| appc-sweep | file | 1200 | 6 | 787 / 787 `m110d_chan` | 828 | 268 | 1024 | 660 | 128 |
| appd-awgn | file | 1200 | 42 | 575 / 446 `m110d_rx` | 486 | 131 | 704 | 420 | 128 |
| appd-poor | file | 1200 | 180 | 795 / 794 `m110d_chan` | 834 | 136 | 1024 | 420 | 128 |
| appd-static | file | 600 | 3 | 398 / 398 `m110d_chan` | 439 | 67 | 576 | 300 | 64 |
| appd-shift | file | 300 | 2 | 246 / 116 `m110d_rx` | 247 | 29 | 320 | 300 | 64 |
| appd-sweep | file | 1200 | 3 | 791 / 791 `m110d_chan` | 830 | 142 | 1024 | 420 | 128 |
| serial-4800Z | stream | 400 | 54 | 919 / 483 `m110_lan` | 495 | 28 | 1152 | 300 | 128 |
| serial-2400L | stream | 400 | 108 | 532 / 163 `m110_lan` | 304 | 173 | 640 | 480 | 128 |
| serial-1200L | stream | 400 | 27 | 531 / 160 `m110_lan` | 298 | 139 | 640 | 420 | 128 |
| serial-600L | stream | 400 | 27 | 531 / 160 `m110_lan` | 298 | 141 | 640 | 420 | 128 |
| serial-300L | stream | 400 | 27 | 941 / 495 `m110_lan` | 495 | 55 | 1152 | 300 | 128 |
| serial-150L | stream | 400 | 27 | 983 / 501 `m110_lan` | 501 | 51 | 1216 | 300 | 128 |
| serial-75L | stream | 400 | 27 | 1525 / 814 `m110_lan` | 865 | 52 | 1856 | 300 | 128 |
| appc-awgn | stream | 1200 | 30 | 641 / 563 `appc_rx` | 602 | 143 | 832 | 420 | 256 |
| appc-poor | stream | 1200 | 150 | 791 / 790 `m110d_chan` | 832 | 442 | 1024 | 1020 | 256 |
| appc-shift | stream | 300 | 4 | 215 / 67 `python3` | 242 | 264 | 320 | 660 | 64 |
| appc-sweep | stream | 1200 | 6 | 787 / 787 `m110d_chan` | 829 | 372 | 1024 | 900 | 256 |
| appd-awgn | stream | 1200 | 42 | 343 / 323 `m110d_tx` | 363 | 91 | 448 | 360 | 256 |
| appd-poor | stream | 1200 | 180 | 795 / 794 `m110d_chan` | 834 | 120 | 1024 | 360 | 256 |
| appd-static | stream | 600 | 3 | 398 / 398 `m110d_chan` | 418 | 59 | 512 | 300 | 128 |
| appd-shift | stream | 300 | 2 | 215 / 65 `python3` | 247 | 32 | 320 | 300 | 64 |
| appd-sweep | stream | 1200 | 3 | 791 / 791 `m110d_chan` | 830 | 78 | 1024 | 300 | 256 |

Projected at the measured walls: **114 compute hours** (78 file, 37 stream), and the longest task is 868 s (serial-2400L, file path). No class reaches 1500 s, so none takes a shorter segment. 1407 tasks declare 1500 MiB or less; the 27 serial 75L stream tasks declare 1856 MiB.

**Reserved against touched.** The serial receivers reserve far more address space than they touch: `m110_lan` 531 against about 160 MiB on 2400L, 1200L and 600L, and 920 to 1525 against 480 to 815 MiB on 4800Z, 300L, 150L and 75L; `m110a_rx` about 1100 against 810 MiB. So those tasks are sized by VmPeak and use much less memory than they declare. The channel program's VmPeak equals its resident peak.

**What the measurements are.** Saga (i5-8600, 6 cores), `taskset -c 2,3 nice`, one run at a time, with a load average of 4 to 11 from other work, so walls include contention. Each run is segment 1's seed (101), whole rows included. Several serial stream segments failed their own pass line at this seed (4800Z and 2400L on the fading row, 300L, 150L). For 4800Z and 2400L, sibling rows that decode gave no larger VmPeak; 300L and 150L have only the one row each, so their memory and time on a segment that decodes are unmeasured. Full-length receipts of 87 row and path pairs from cluster hosts (same pin), divided by the segment count, project at most 713 s and fit inside each task's timeout at least 1.7 times.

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

prints `evidence_vmpeak.tsv` lines from the extracted bundle. No full-length row, no pass over the tasks and no confined slot is part of these measurements.

## Validation

From the extracted bundle on Saga, unconfined, each accepted by `verify_full.py`: `110D-D-wid10L-awgn/d101c101` (0 errors in 11,520,000 bits), `110D-4800Z-1fixed__stream/d102c102` (51 errors in 1,920,000 bits) and the smoke task (its known answer). No task has run in a confined slot, no row has all its segments, and no host slower than the cluster hosts of the receipts is measured.

## Re-pin

Replace the commit in `modem_commit.txt`. Then: rebuild the eight binaries; rerun `gen_rows.py`; rebuild the bundle; rerun `measure_vmpeak.py` for every class and replace the lines of `evidence_vmpeak.tsv`; rerun `limits.py` and `gen_job.py`. A new pin needs its own selfcheck, and `SMOKE_ANSWER` in `verify_full.py` is checked against a cluster smoke at the new pin.
