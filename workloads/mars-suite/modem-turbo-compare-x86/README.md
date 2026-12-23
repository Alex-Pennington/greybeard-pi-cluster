# The App C receiver before and after the fix of mARScom-modem#62

## Question and scope

Does the receiver of MIL-STD-188-110D Appendix C lose fewer blocks after the fix of [mARScom-modem#62](https://github.com/Alex-Pennington/mARScom-modem/issues/62) (each symbol's own feedback variance in the turbo equaliser's soft values), and does it lose any the old one decoded? Both builds decode the same simulated signals. This is a diagnosis, not a conformance pass: `test` runs 5 to 8 dB below each row's SNR, where blocks are lost.

| Build | Modem commit | Branch |
|---|---|---|
| `new` | `5e527ace0f2f09faaff7e17c37a8a75ca0399c27` | `pool/modem-62-turbo-llr-1223-ed02` |
| `old` | `d21093e09edf483f3a0c76d0a3e4131a3df69582` | `fix/appc-9600-poor` |

The schema takes one source commit: `source.git_commit` is `new`. The `old` commit is in `build.command` and `builds.tsv`, and the hashes of both builds' binaries are in `build.binaries` and `binaries.tsv`. `conformance/` and the sweep script come from `new` for both.

## Tasks

142, each a line of the modem's own `.scratch-62/sweep/runs.py` (`gen_tasks.py` parses them into `tasks.tsv`):

- **`test`, 120:** `110D-C-<rate>VL-poor`, 300 s, file path, at the row's SNR less an offset. Seeds 321 to 340 at 9600 bps (5 dB), 321 to 330 at 8000 (8 dB), 6400 (7 dB), 4800 (6 dB) and 3200 (5 dB), old and new. The runner is `sweep/one.py`, unmodified.
- **`short`, 22:** `appc_sim`, 10 messages of 30 s or more, 11 mode and channel pairs, old and new. The option `--records` is added to the listed command: it prints one line per detected trial on stderr and leaves stdout as it is.

The sets `train` and `accept` are not in this job. IDs are `test/<rate>VL/s<seed>/<build>` and `short/<mode>-<channel>/s5000/<build>`. `compare_task.py` takes the parameters and refuses any that are not the task's in `tasks.tsv`.

**A completed measurement exits 0 whatever it counted.** Exit 2 means it did not complete.

- **Verifier:** `verify_compare.py`. It refuses a record whose row, seed, offset, seconds, path, build, commit or binary hash is not the task's, and computes `blocks`, `lost`, `hard`, `exact` and the other counts again from the per-block and per-trial lists. It cannot check those lists themselves: the decoded bytes are not returned. `payload_ber` is checked for range only.
- **Smoke:** `test/9600VL/s321/new`. Known answer: 34 blocks, none lost, 2,880,000 bits delivered, no bit error.

## The comparison

    python3 -I compare.py ACCEPTED_DIR

It checks every receipt again and prints, per rate, runs, blocks, blocks lost and hard (lost, or more than 8 turbo rounds) by each build, blocks lost by only one of them, and the receiver's CPU time; for `short`, exact messages of 10 and bit error rate. It names every missing task. While one is missing or a receipt is refused, it gives no verdict and exits 1. The verdict states which build lost fewer blocks. It is a count, not a significance test.

CPU times are comparable only between tasks that ran on the same kind of host.

## Limits

Measured on Gangleri (i5-9500, 6 cores) with `measure.py` from the extracted bundle: one run of every class, old and new, one at a time, `nice -n 10`, load average 2.5 to 7 from other work. `evidence.tsv` holds all 32 runs. The table takes the larger of old and new.

| Class | Tasks | VmPeak, largest process (MiB) | Resident, all processes (MiB) | Time, old / new (s) | `peak_ram_mib` | `timeout_seconds` |
|---|---|---|---|---|---|---|
| test 9600VL | 40 | 218 | 249 | 287 / 140 | 320 | 1320 |
| test 8000VL | 20 | 219 | 245 | 197 / 198 | 320 | 960 |
| test 6400VL | 20 | 218 | 244 | 122 / 148 | 320 | 720 |
| test 4800VL | 20 | 219 | 244 | 118 / 128 | 320 | 660 |
| test 3200VL | 20 | 218 | 244 | 95 / 104 | 320 | 540 |
| short 9600S poor | 2 | 139 | 50 | 193 / 127 | 128 | 900 |
| short 9600VL static2 | 2 | 223 | 115 | 40 / 44 | 192 | 300 |
| short, the other nine | 18 | 203 | 84 | 59 at most | 128 | 300 or 360 |

- **Memory:** the formula of `../modem-110-full-x86/limits.py`, 1.2 x resident or 1.2 x VmPeak - 256, rounded up to 64 MiB, and at least 128 MiB.
- **Time** is the larger of wall and CPU seconds, because a slot has one core. `timeout_seconds` is 4 x that plus 120 s: 2 for a host half as fast, 2 for a signal that needs more turbo rounds than the measured one.
- **Keep this job off jafnhar.** The limits allow for a host half as fast as Gangleri. `ENGINEERING_LOG.md` (2026-12-22) puts jafnhar at about 5 times slower than Munin. At 5 times the measured time, 9600VL (1,435 s), 8000VL (990 s), 6400VL (740 s) and short 9600S poor (965 s) pass their limits. No task would pass one hour.
- **Scratch:** 11 MiB measured at most, 64 MiB declared.

Projected at the measured times: **5.7 compute hours** on Gangleri.

## Build the bundle

For each of the two commits, in its own checkout, g++ 13.3 on Ubuntu 24.04:

    cmake -S . -B OUT/dsp -DMODEM_AIR=ON -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static
    cmake --build OUT/dsp -j4 --target appc_tx appc_rx
    mkdir -p OUT/conformance && g++ -O2 -std=c++17 -static -o OUT/conformance/m110d_chan third_party/m110-modem/m110d_chan/main.cpp
    cd third_party/m110b-appc && g++ -std=c++17 -O3 -DNDEBUG -static -Isrc tools/appc_sim.cpp src/*.cpp -lpthread -o OUT/appc_sim

Then, with the NumPy wheel of `../modem-110-full-x86/README.md`:

    python3 -I make_compare_bundle.py NEW_SRC OLD_SRC NEW_OUT OLD_OUT WHEEL BUNDLE.zip > pins.json     # also writes binaries.tsv
    python3 -I gen_job.py pins.json

Builds from two separate checkouts of each commit gave the same ZIP. The binaries are static, so another version of the system's glibc gives other hashes (`libc6-dev` 2.39-0ubuntu8.12 here). The ZIP is not in Git.

## Check

    MODEM_SRC=NEW_SRC python3 -I -B test_compare.py
    python3 -B provision/general_job.py check workloads/mars-suite/modem-turbo-compare-x86/job.yaml

The smoke task and `short/4800VL-static2/s5000/old` ran from the unpacked bundle by `job.yaml`'s own commands under its address space, CPU and file size limits, and the verifier accepted both. No task has run in a confined slot.
