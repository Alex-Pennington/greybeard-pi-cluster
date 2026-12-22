# MIL-STD-188-110 modem: full-length conformance pass on x86, both receive paths

## Question and scope

Roadmap M3 of the mARScom modem conformance plan ([mARScom-modem#2](https://github.com/Alex-Pennington/mARScom-modem/issues/2)): every runnable performance-table line of MIL-STD-188-110A, 110B (with Appendix C) and 110D, at **full length**, once, at data seed 1 and channel seed 1, on **both receive paths** (Alex, 2026-12-20: both paths count). A line goes: seeded known data, our transmitter, the `m110d_chan` Watterson simulator, our receiver, a bit-error count against the table's pass line.

- **File path** (task `<row>`): the file decoders `m110a_rx`, `appc_rx` and `m110d_rx`.
- **Stream path** (task `<row>__stream`): the live receivers the stations run, fed the same simulated signal as 48 kHz PCM: `m110_lan --rx-fast` (serial), `appc_rx --stream-48k` (Appendix C) and `m110d_rx --stream` through `tools/live_110d.py` (Appendix D). `conformance/README.md`, "The station's receive path".

91 of 116 lines run; 25 are gaps (mARScom-modem#18, #19, #20) and stay excluded. 91 rows x 2 paths = **182 tasks**. Each task is one line on one path and returns one record with `conformance: true`. A `fail` result is a finished result, not a fault. Results are x86-only (mARScom-modem#32): `m110d_chan`'s audio and the transmitters' differ in the last bit between architectures.

Excluded: the short and pre-check runs (`../modem-110-short/`), the codec2 cross-check, RF.

## Known blocker: the 33 serial stream tasks cannot run in a confined slot

`m110_lan` listens on a TCP data socket and delivers a decode only to a DTE that connects to it (`m110_lan/main.cpp`, `listen_tcp`; `stream_rx.py` `receive_serial` runs `live_110a.Dte`), and the runner hands it a datagram socket for the verdict (`--rx-verdict-fd`). A slot denies `socket()` and `socketpair()` for every family by seccomp (MANAGEMENT.md, x86 "Confinement"); that rule is kept, not relaxed. Measured on Saga, in a transient user unit with the slot's `x86.CONFINEMENT` properties (seccomp, `RestrictAddressFamilies=AF_UNIX`, `TasksMax`, `NoNewPrivileges`; not Landlock, which Saga's ABI 4 cannot apply), at modem 580ef30, `--seconds 60` `--rx-path stream`:

| Row | Receiver | Result under the slot's filter |
|---|---|---|
| 110D-D-wid10L-poor | `m110d_rx --stream` | runs: PASS, 0 errors in 576,000 bits, peak 132.5 MiB (unconfined 133.9) |
| 110D-C-9600VL-poor | `appc_rx --stream-48k` | runs: PASS, 0 errors, peak 116.0 MiB (unconfined 116.3) |
| 110A-4800Z-1fixed | `m110_lan` | `RUN ERROR: stream path: no free port triple for m110_lan`, exit 2 (`m110_lan` alone: `cannot listen on 127.0.0.1:21000: Operation not permitted`) |

So the 58 Appendix C and D stream tasks run, and **the 33 serial stream tasks fail with exit 2** (an attempt failure, three tries each) until one of these changes: a socket-free delivery in `m110_lan` and the runner (a modem change), or a confinement profile that allows loopback sockets (a cluster change). The cluster side is greybeard-pi-cluster#23 (loopback-only network namespace for slots). Until then the manifest marks exactly the 33 serial stream tasks with `network: "loopback"` (per task; `test_job.py` asserts the set), the key the loader must accept; `general_job.py check` refuses an unknown task key until #23 lands. The job lists all 182 tasks as briefed; the 33 are `conformance/110A-*__stream`, `110B-*__stream` and `110D-*__stream` with a serial family in `limits.tsv`.

## Run on the cluster (general runner, x86 slots)

`job.yaml` follows `workloads/_template/job.yaml` (schema_version 2) with `build.architecture` and `target.architecture` `x86_64`, the PR #19 shape. Source: `https://github.com/Alex-Pennington/mARScom-modem` at the commit in `modem_commit.txt` (the one place it is written): `integration/full-110-60` (5c4f472), the M2 final pin: integration/full-110-58 plus the debug-only fix of the `assert()` whose `__FILE__` made `m110a_rx` and `m110_lan` hash by build directory.

- **Tasks:** 182. ID `conformance/<row>/d1c1` (file) and `conformance/<row>__stream/d1c1` (stream), seed 1 (the data and the channel seed), `params` `row` and `rx_path`. Dispatch order (gen_job.py `order`): first a canary, the first Poor row of each family on each path, then every other task longest first; ties keep `rows.txt` order. Row list `rows.txt`; `row_table.tsv` holds the pinned table resolution (rate, kind, BER limit, SNR, family, duration).
- **Command:** `/usr/bin/python3 -I full_task.py {task_id} {seed} {attempt_dir} {work_dir}`, exit codes 0 (pass) and 1 (fail). Exit 2 (run error, memory guard) and 3 (gap) fail the attempt. `full_task.py` calls `conformance/run_line.py` in its own process, because a confined slot cannot start `/usr/bin/python3` again; the runner starts the pinned binaries by absolute path. It inserts `<bundle>/pylib` first on `sys.path`, passes `--rx-path file` or `--rx-path stream` to match the task name, `--modem-commit` from `modem_commit.txt` with `--no-git-metadata` (no git in the bundle) and `--max-rss-mb` from the task's limit. The row's full duration is the runner's default: no `--seconds`, `--bits`, `--sim` or `--stream-pace`.
- **Bundle:** `make_bundle.py` builds a pinned ZIP: `conformance/` (without committed records and findings), the two simulator sources the runner hashes, `tools/live_110a.py`, `tools/live_110d.py` and the modules they import (`tools/modem_payload.py`, `tools/content_check.py`; `test_rows.py` checks the list against the pinned imports), eight binaries under `build/` (the seven of the file path and `bM/bin/m110_lan`), NumPy 2.1.3 under `pylib/` from the hash-pinned wheel `numpy-2.1.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (sha256 `2312b2aa89e1f43ecea6da6ea9a810d06aae08321609d8dc0d0eda6d946a541b`, tests directories dropped), and this directory's `full_task.py`, `verify_full.py`, `modem_commit.txt`, `rows.txt`, `row_table.tsv`, `limits.tsv`. No SciPy: `live_110d.py`'s one `resample_poly` call is served by the runner's own bit-identical `resample_poly` (`stream_rx.py`). Same inputs give the same ZIP (built twice, same hash).
- **Binaries are static** (`build.static_only: true`): built on Ubuntu 24.04 with g++ 13.3, Release, `-static`. They need no libstdc++, run on any glibc, and the slot drops its `EXECUTE` right on `ld.so`. `make_bundle.py` refuses a binary that is not an x86-64 ELF and sets `static_only` only if none has a `PT_INTERP`.
- **Verifier:** `/usr/bin/python3 -I verify_full.py --task-id {task_id} --seed {seed} --attempt-dir {attempt_dir} --exit {exit}`. Standard library, read-only, exit status only. It binds the row, rate, kind, BER limit, duration, modem commit and memory limit to files in the bundle (never to the record), requires a full-length conformance record at the dispatched seed, derives the verdict from the runner's scoring rules and requires it to equal the recorded one. The receive path comes from the task ID: a file task needs the record `<row>__conformance__d1c1.json` with no `rx_path` (or `file`), no `rx_stream` and the file decoder in `mode_run.rx_tool`; a stream task needs `<row>__conformance__d1c1__stream.json` with `rx_path` `stream`, `rx_stream`, the live receiver in `mode_run.rx_tool` and `modem.rx_command` (`m110_lan` with `--rx-fast`, `appc_rx` with `--stream-48k`, `m110d_rx` with `--stream`). All 182 records are held to the one commit in `modem_commit.txt`.
- **Smoke:** `conformance/110D-D-wid10L-doppler-shift-p75/d1c1` (file path, 300 s). The verifier requires it to pass with 20 errors in 2,880,000 bits and `received_sha256` `e6d7476d62e35fd64e14e7babf139c5c1a56a6459d4339908cc32d9cc3bc5e04`: the Gangleri shakedown answer at a5ab69c, reproduced on this pin by the cluster lead.

## Limits

Each task declares its own limits as `resources` (`peak_ram_mib`, `timeout_seconds`, `scratch_mib`); the file's top-level `resources` is their envelope. `limits.tsv` is the full table (182 lines, key `task`), written by `limits.py` from `row_table.tsv`, `evidence.tsv` (the 32 measured Gangleri file rows) and `evidence_stream.tsv` (below) and nothing else; it is also in the bundle, where `full_task.py` takes the memory guard from it.

Margins and caps, for both paths: **memory x 1.20**, rounded up to 64 MiB, at most 16,384 MiB (16 GiB); **runtime x 2.00**, rounded up to 60 s, at least 120 s, at most 43,200 s (12 h); **scratch x 1.5** of the on-disk peak, rounded up to 64 MiB. Signal seconds s = duration + 11. The ceilings of the x86 contract are 24,576 MiB, 43,200 s and 8,192 MiB scratch (`general_job.X86_LIMITS`; Munin's budget 24,576 MiB, Gangleri's proposed 20,480 MiB, MANAGEMENT.md "Memory budget and task cap"). A run that hits a limit is killed and costs a rerun of hours, so the margins are wide.

### Serial rows: address space, not RSS

The slot limits address space (RLIMIT_AS = `peak_ram_mib` + 256 MiB), and the serial receivers reserve more than they touch. The nine attempts at the 2400L 5 Hz file rows that ended in `std::bad_alloc` ran under 8,256 MiB. Their fit came from RSS, and their wall times from a modem older than the fading fixes, which decode more slowly. `evidence_vmpeak.tsv` holds VmPeak at modem pin 60 for short runs of every serial mode on the stream path and of every mode but 600L and 150L on the file path. From it, serial tasks declare at least:

| Path | `peak_ram_mib` | `timeout_seconds` |
|---|---|---|
| file | 12,288 | 36,000 |
| stream | 8,704 | 7,200 |
| stream, 75L | 12,800 | 7,200 |

600L and 150L on the file path are inferred from their neighbours. Appendix C and D peaks are the channel program's, whose VmPeak equals its RSS, so their memory limits stand. The 12 Appendix D 18000 s stream rows get at least 14,400 s. The full-length values are scaled 4 to 28 times from the runs. The paragraphs below describe the fits; these floors override them for the serial rows.

### File path (91 tasks)

Unchanged from the intake, except the memory cap. The estimate per row is the larger of the measured peak and the `conformance/README.md` fit (serial 300 + 1.75 s, Appendix C 100 + 0.65 s, Appendix D 90 + 0.65 s); runtime is the longest measured wall of the same serial mode and channel in any edition (536 to 6047 s, Gangleri shakedown, three rows at a time), Appendix D 10 + 0.20 s, Appendix C AWGN 10 + 0.20 s, other Appendix C 10 + 0.85 s (TURBO.md); the 10 Appendix C 18000 s Poor lines run at least 36,000 s.

**Cap lifted from 13 GiB to 16 GiB.** The 22 Poor lines (10 Appendix C, 12 Appendix D, 18000 s) were capped at 13,312 MiB, which cut the 1.2 margin to 1.13 on an estimate extrapolated 30 times. The new short runs measure the channel stage, the peak of both paths on these rows, at 728.5 MiB at 972.5 s of signal, with a slope of 0.71 MiB per signal second between 489 and 973 s (the fit's 0.65 reaches 11.8 GiB at 18,022 s; the measured slope reaches about 12.8 GiB). A 13,312 MiB limit would be 1.04 of that. The cap is now 16,384 MiB, inside the contract and every proposed host budget, and those 22 file tasks declare 14,208 MiB (1.2 x the unchanged fit). Nothing else in the file path's limits changed; `test_job.py` anchors ten of them.

### Stream path (91 tasks), from `evidence_stream.tsv`

The stream path differs from the file path in what the receivers hold and how long they run:

- **Memory.** `m110d_chan` runs the same for both paths and holds the signal (0.72 MiB per signal second), so it is the peak on Appendix C and D. Serial rows peak in `m110_lan` once a burst is accepted, about 1.05 MiB per signal second (4800Z: 1,024 MiB at 971 s, 2,028 MiB at 1,931 s) with a floor near 500 MiB (75L: 476 MiB at 131 s); `m110a_rx`, which held 6.6 GB at 3600 s on the file path, is not used. Fits (MiB, a + b x s): serial 500 + 1.15 s, Appendix C 100 + 0.75 s, Appendix D 100 + 0.75 s.
- **Time.** `m110_lan --rx-fast` decodes a serial row faster than `m110a_rx` (4800Z, no equaliser: 24.7 s at 482 s; the file decoder took 116 s at 241 s at the previous pin). At the final pin it runs block-incremental MMSE on 600L, 1200L and 2400L, which costs 0.3 s per signal second: 110A-2400L-2f-2ms-1hz 42.8 s at 131 s, 78.7 s at 251 s, 150.4 s at 491 s, 294.6 s at 971 s (linear, 0.30 s per signal second), the 5 Hz row 0.37, 1200L and 600L about 0.28. `appc_rx --stream-48k` runs at 0.36 to 0.38 s per signal second on Poor and sweep rows (347 s at 968 s), 0.1 on AWGN, and 0.8 to 0.9 on Doppler shift rows (214 s at 243 s). `m110d_rx --stream` through `live_110d.Audio` has a start-up near 17 s and then 0.045 to 0.065 s per signal second (80 s at 973 s). Fits (s, c + d x s): serial 10 + 0.45 s, Appendix C AWGN 10 + 0.15 s, Appendix C Poor and sweep 10 + 0.45 s, Appendix C Doppler shift 10 + 0.95 s, Appendix D 20 + 0.10 s.
- **Disk.** The runner writes the 48 kHz stream as one file: 115.2 KB per signal second for every family (96 KB/s stream plus the 19.2 KB/s channel output it is made from; measured 111.6 KB/s at the peak, 210.4 MiB at 1,931 s), against 40 KB/s on the file path for Appendix C and D.

`test_job.py` checks that every stream point in `evidence_stream.tsv` lies at or under its fit for memory, time and disk. The fits are extrapolated 2 to 19 times beyond the longest measured run (1,931 s serial, 973 s Appendix C and D), as the file path's were; nothing over 1,931 s was timed.

| Group (stream) | Tasks | Peak RAM est / declared (MiB) | Runtime est / declared (s) | Scratch (MiB) |
|---|---|---|---|---|
| serial, 3600 s | 33 | 4653 / 5632 | 1635 / 3300 | 640 |
| Appendix C, 3600 s AWGN | 10 | 2808 / 3392 | 552 / 1140 | 640 |
| Appendix C, 3600 s sweep | 2 | 2808 / 3392 | 1635 / 3300 | 640 |
| Appendix C, 300 s Doppler shift | 4 | 333 / 448 | 305 / 660 | 64 |
| Appendix C, 18000 s Poor | 10 | 13608 / 16384 | 8115 / 16260 | 3072 |
| Appendix D, 300 s Doppler shift | 2 | 333 / 448 | 51 / 120 | 64 |
| Appendix D, 600 s static | 3 | 558 / 704 | 81 / 180 | 128 |
| Appendix D, 3600 s | 15 | 2808 / 3392 | 381 / 780 | 640 |
| Appendix D, 18000 s Poor | 12 | 13608 / 16384 | 1821 / 3660 | 3072 |

Total estimated work: 87 CPU-hours on the file path (as at intake) and 48 on the stream path. Two Appendix D Doppler shift tasks on each path fit the 448 MiB / 200 s small slot (4 tasks); the other 178 need a large slot. Over the caps: none; no task is flagged `tight-mem` or `tight-time`. The 44 Poor tasks (22 per path) declare 14,208 MiB (file) and 16,384 MiB (stream), each 1.2 x its estimate. The serial stream time is measured on accepted rows at this pin (the 2400L, 1200L and 600L rows pass at 240 s and longer), and the fit sits 20 to 50 percent above them; the 2x margin covers the rest. The canary at the head of the task list runs one Poor line of each family on each path first.

Peak RSS is checked by the slot against `peak_ram_mib`; the slot's address limit is `peak_ram_mib` + 256 MiB per process. The large rows were not run: the virtual size of `m110a_rx`, `m110_lan` and `m110d_chan` beyond their RSS is unmeasured.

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

A different compiler gives different binary hashes, so a rebuild needs a new pin. The ZIP is not in Git. Binaries built in two different build directories on Saga (g++ 13.3.0, Ubuntu 24.04) have identical hashes, and `modem_tx_wav`, `m110d_tx`, `appc_tx` and `m110d_chan` have the hashes the intake built from a5ab69c in an Ubuntu 24.04 container.

## Check

    python3 -I test_job.py                                   # job.yaml against limits.tsv, rows.txt, modem_commit.txt, evidence_stream.tsv; the runner contract if the loader knows x86
    python3 -I test_verify_full.py                           # the verifier against synthetic records of both paths, one mutation per rule
    python3 -I test_full_task.py                             # full_task.py's runner command line for a file task and a stream task
    MODEM_SRC=PINNED_DIR python3 -I test_rows.py             # rows.txt, row_table.tsv and the bundle's tools list against the pinned tree (PINNED_DIR holds conformance/ and tools/)
    python3 -B provision/general_job.py check workloads/mars-suite/modem-110-full-x86/job.yaml

`job.yaml` loads under the repository's runner contract unchanged: the x86 manifest ceilings (`peak_ram_mib` 24,576, `scratch_mib` 8,192, `timeout_seconds` 43,200) hold the largest task (16,384 MiB, 3,072 MiB, 36,000 s), and `test_job.py` runs `general_job.load` on the file.

## Validation

On Saga (Ubuntu 24.04, Python 3.12.3), from the extracted bundle, `taskset -c 4,5`, TMPDIR under the worktree, one job at a time: `evidence_stream.tsv` holds the stream and file short runs (Appendix C and D and 110A-4800Z-1fixed at 580ef30, whose binaries `appc_rx`, `m110d_rx` and `m110d_chan` and whose 4800Z `m110_lan` memory are the same at the final pin; the serial MMSE rows and 110A-2400L-1fixed file at d03f2db, whose decoded output 43cab0e keeps byte for byte) (`measure_stream.py` writes each line: `run_line.py` at `--seconds` 60 to 1920 (serial MMSE rows to 971) of the row, whose record says `conformance: false`). No full-length row and no pass over the lines was run. The three stream receivers' command lines, as the records show them, are `m110_lan --rx-in - --rx-fast --rx-max 0 ... --rx-verdict-fd 5`, `appc_rx --stream-48k --out-dir` and `m110d_rx --stream -v`.

The three file-path rows run at 240 s next to the same stream rows: 110A-4800Z-1fixed 115.7 s and 467.8 MiB (stream 12.2 s, 334.4 MiB), 110D-C-9600VL-poor 69.9 s and 213.5 MiB (stream 89.2 s, 210.1 MiB), 110D-D-wid10L-poor 23.3 s and 214.0 MiB (stream 28.6 s, 206.8 MiB).

At the final pin `m110a_rx` changed too; the file path's limits stand: 110A-2400L-1fixed at 240 s took 138.6 s and 445.6 MiB (0.55 s per signal second, 2,000 s at 3,611 s against its 3,060 s limit).

## Re-pin

Replace the commit in `modem_commit.txt`. Then: rebuild the eight binaries from that commit; rerun `gen_rows.py` (rows and `row_table.tsv` change only if the tables did) and `limits.py`; rebuild the bundle with `make_bundle.py`; rerun `gen_job.py`. `source.git_commit`, `bundle.sha256` and the binary hashes change; nothing else is edited by hand. A new pin needs its own selfcheck, and `SMOKE_ANSWER` in `verify_full.py` is checked against a cluster smoke at the new pin. Check the stream path at the new pin: `evidence_stream.tsv` is from 580ef30, and the stream receivers' gates (mARScom-modem#39, #40) change what they hold and how long they run; rerun `measure_stream.py` on a few rows (README "Validation") and `test_job.py` before trusting the fits. If the commit's `tools/` imports change, `test_rows.py` says so.
