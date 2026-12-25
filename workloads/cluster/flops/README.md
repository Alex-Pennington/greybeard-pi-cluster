# flops: floating-point rate of one CPU, Pi boards against x86 hosts

## Question

How much floating-point work does one CPU of a Pi 4 board do in a second, against one CPU of each x86 host, on loops shaped like a modem's? The answer says which preliminary DSP runs can go to the boards and what a board is worth beside an x86 slot.

Two jobs share this directory: [`flops-arm64`](../flops-arm64/) and [`flops-x86`](../flops-x86/). The source is here, in `flops.c`, `kernels.c` and `kernels.h`. Nothing comes from another repository.

**No Pi board and none of the cluster's x86 hosts has run this yet.** It has run on the machine that wrote it, under qemu-user, and on GitHub's hosted runners of both architectures, where the arm64 one is real arm64 hardware but not a Pi. The job files pin the bundles that [CI built and attested](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51764062636) at commit `7b0cb5ade34bedc71b7c002db4e4b9733e99883f` ([Pins](#pins)).

## What one task does

One static program, no library but glibc, no threads, no network, no input file. It runs eleven kernels on fixed data, each 7 times after one untimed warm-up, and writes `flops.json`. A rate is counted operations over elapsed seconds, where only the kernel call is timed. A counted operation is one floating-point add, subtract, multiply, divide or square root that the kernel's source executes. Negation, comparison, moves and integer work count nothing. Complex arithmetic is written out in real operations, so the count is of real operations.

| Kernel | What | Operations per iteration | Iterations per repeat |
|---|---|---|---:|
| `lu_d_1000` | Solve a 1000 x 1000 double system by LU with partial pivoting (Linpack's `dgefa` and `dgesl`). 8 MB, larger than a board's cache. | `(n-1) + n(n-1)/2 + (n-1)n(2n-1)/3` to factor, `2n(n-1) + n` to solve: 668,166,499 | 1 |
| `lu_d_100` | The same at n = 100. 80 kB, inside the cache. | 681,649 | 300 |
| `fir_cf_64` | Complex single-precision FIR: 4096 outputs of 64 taps, `y[k] = sum h[j] x[k+j]`. The modem's inner loop. | `8 x taps x outputs`: 2,097,152 | 100 |
| `chol_cd_33` | Solve a 33 x 33 Hermitian positive definite complex double system by Cholesky. The size of the mARScom MMSE equaliser's solve, one per symbol. | `4n(n-1)(n-2)/3 + 3n(n-1) + 2n` to factor, `8n(n-1) + 4n` to solve: 55,462 | 4000 |
| `fft_cf_1024`, `fft_cd_1024` | Radix-2 complex FFT of 1024 points, forward then inverse, single and double. | `2 x 10 x n/2 x log2(n)`: 102,400 | 2000 |
| `fft_cf_65536`, `fft_cd_65536` | The same at 65,536 points: 0.5 and 1 MB of data, beside tables of the same size. | 10,485,760 | 20 |
| `trans_d`, `trans_f` | `sin`, `cos`, `exp` and `atan2` of 2048 values, double and single: soft-decision code. Counted in calls, not in FLOPS. | `4 x n` calls: 8,192 | 500 |
| `triad_d` | STREAM triad `a[i] = b[i] + 3 c[i]` over three arrays of 32 MiB. Counted in bytes, reported in MB/s. | `24 x n` bytes: 100,663,296 | 10 |

- **The LU count** is of this implementation. Linpack's own convention, `2/3 n^3 + 2 n^2`, gives 0.07 % more at n = 1000 and 0.7 % more at n = 100. `lu_d_1000` is the figure to set beside a published "FLOPS" of the Linpack kind: one core, plain C, no BLAS.
- **The FFT count** is 10 per butterfly (4 multiplies and 6 adds), all stages alike. The bit-reversal pass is timed and counts nothing.
- **Copies** of the matrix or the signal before an iteration are not timed.
- **`test_flops.py`** counts the LU and Cholesky operations loop by loop and compares them with the formulas.

## Two builds of the kernels

`kernels.c` is compiled twice into the one binary, and a task runs one of the two.

| Variant | arm64 | x86_64 |
|---|---|---|
| `portable` | `-O2 -fno-fast-math -ffp-contract=off` | the same |
| `tuned` | `-O3 -mcpu=cortex-a72 -ffp-contract=fast` | `-O3 -march=x86-64-v2 -ffp-contract=fast` |

- **`portable`** is the fair comparison. The flags are those the request names as mARScom-modem's; that was not checked against the modem's build files here. No multiply-add is fused, so both architectures compute the same bits.
- **`tuned`** is the realistic one. `-mcpu=cortex-a72` runs on a Pi 4 and a Pi 5. `x86-64-v2` (SSE4.2, no AVX) is what every x86 host has, the Celeron N2930 of jafnhar included; no host gets a build of its own, so a host with AVX2 is not shown at its best. On arm64 multiply-adds fuse; `x86-64-v2` has no fused multiply-add, so there the gain is from `-O3` alone.
- **Never an instruction a host lacks.** Before a tuned kernel runs, the program asks the CPU (SSE3, SSSE3, SSE4.1, SSE4.2 and POPCNT on x86; CRC32 on arm64). A CPU without them gets `outcome: unsupported-cpu`, no kernels and exit 0: an observation, not a failure.
- **libm is not rebuilt.** Both variants call the static glibc 2.39. On x86 it picks its own FMA and AVX2 routines at run time where the CPU has them, so `trans_*` on x86 depends on the host and not on the variant.
- `flops.c`, which makes the data, the twiddle tables and the checks, is always built with the portable flags.

## What is recorded

Per kernel: the 7 times, their minimum, median and maximum, the coefficient of variation, the rate from the best and from the median repeat, a checksum of the result (FNV-1a over its 64-bit words), one summary value and a residual. The analysis uses the best repeat.

Host facts, each `null` when it cannot be read, and none of them needed for a task to pass:

| Fact | Source | On a board | In an x86 slot |
|---|---|---|---|
| architecture | `uname` | yes | yes |
| CPU model | `/proc/cpuinfo`: `model name`, or `CPU implementer` and `CPU part` | Cortex-A72 by its part number | yes |
| board model and revision code | `/proc/cpuinfo` `Model` and `Revision`, or `/proc/device-tree/model` | yes | no |
| CPUs listed, the CPU the task ran on | `/proc/cpuinfo`, `sched_getcpu` | yes | yes |
| frequency before and after | `cpufreq/scaling_cur_freq`, else `cpu MHz` | expected; not tried | `cpu MHz` only: the slot hides `/sys/devices/system/cpu` |
| temperature before and after | hottest of `/sys/class/thermal/thermal_zone*/temp` | expected; not tried | yes, the slot may read the thermal zones |
| 1-minute load before and after | `/proc/loadavg` | yes | yes |
| SSE4.2, AVX, AVX2, FMA, AVX-512F | `/proc/cpuinfo` `flags` | no | yes |
| compiler, glibc, flags, source hash | built in | yes | yes |

It never reads a serial number, a host name or an address. The bundle hash is in the receipt (`metrics.json`), the commit in the job file. "Expected; not tried" means no board has run it: [MANAGEMENT.md](../../../MANAGEMENT.md#general-runner) says a Pi task has no filesystem confinement, and the x86 column is from [its slot rules](../../../MANAGEMENT.md#general-runner-on-x86-slots).

## Tasks and placement

| Job | Tasks | Each variant |
|---|---:|---:|
| `flops-arm64` | 240 | 120 repeats |
| `flops-x86` | 128 | 64 repeats |

- Task IDs are `flops/VARIANT/rNNN`. The seed is the repeat number and only names the repeat: every task computes the same data, so every task has the same known answer. The variants alternate in the list.
- **A job file cannot send a task to a chosen host**; the controller places them. 240 tasks over 80 boards give each board about three. Of 128 x86 tasks the slowest host gets few: jafnhar, about 5 times slower than Munin with 2 slots against 8, would get about 6 when only those two take tasks. The analysis shows how many tasks and workers each figure rests on.
- **Every board is a Pi 4** ([FLEET.md](../../../FLEET.md)), so there is no Pi 4 against Pi 5 here. A board of another model would form its own group in the analysis by its `Model` line.
- **Only the x86 hosts enabled during the pass are measured.** [PROGRESS.md](../../../PROGRESS.md) of 2026-12-25 has Munin as the only x86 host taking tasks: Har and Gangleri are disabled, jafnhar is offline, thridi and Saga are disabled.

**One CPU per task, and no all-cores task.** The schema allows `cpus: 1` only, and both workers pin a task to one CPU. So:

- On a board the task runs with the other three cores idle: a true single-core figure. What four tasks on one board would do is **not measured**. Four times the single-core figure is an upper bound that memory-bound work will not reach; the triad row shows how much memory bandwidth one core already takes.
- On an x86 host the tasks of this job fill the host's slots side by side, one CPU each, so a task's figure already holds what its neighbours cost it. How many neighbours ran is the scheduler's choice. The load figure in the record tells the cases apart.
- A host's total is the sum of its concurrent single-core tasks: the median single-core rate times its slots.

## Memory and run time

Measured peak RSS 101 MiB (VmHWM 100.8 MiB, address space 101.3 MiB, polled from `/proc/PID/status` on x86_64; 100.7 MiB by `wait4`), the same for both variants: the three triad arrays are 96 MiB. `peak_ram_mib` is 160. The arm64 binary under qemu-user showed 108 MiB, emulator included. A board at the 512 MiB admission floor keeps 512 - 128 (health stop) - 101 = 283 MiB.

One task took 4 s on the build machine and 69 s under emulation. **No board time exists.** At the factor of 8 that [receiver-timing](../../mars-suite/receiver-timing/README.md) assumes for a board and for jafnhar, a task takes about 35 s. `timeout_seconds` is 600 and no task can come near the one-hour rule. The whole arm64 job is then about 2.5 board-hours, the x86 job well under one slot-hour.

## Verify the result

`verify.py` runs on the controller. It accepts an attempt when all of this holds, and rejects it otherwise:

- exit 0, and `flops.json` names this task, variant and seed, 7 repeats and full iterations;
- the architecture is that of the bundled binary, the source hash that of the bundled sources, the flags those of the variant;
- all eleven kernels are there, in order, with the expected size, iterations and operation count;
- each residual is within its limit: 100 for the two solvers (Linpack's normalised residual, about 12 at n = 1000), 1e-4 and 1e-12 for the single and double FFTs (the round trip, and four bins against a direct sum) and the FIR (16 outputs against double precision), 0 for the triad;
- each summary value is within its tolerance of the reference: 1e-9 for double kernels, 1e-5 for single, 1e-12 for the double FFTs, exact for the triad;
- **`portable`: each checksum equals the reference bit for bit**, on both architectures. The two `trans_*` kernels are excepted, because libm differs by a last bit between hosts;
- `tuned`: values and residuals only. On arm64 the fused multiply-adds change the last bits, so its checksums differ from the reference; the triad's do not, its data is chosen so that fusing changes nothing.

**Timing never fails a task.** Any positive times are accepted. The verifier only checks that the minimum, median and rates in the record are those of its own times.

`qualify/` of each job holds six cases: the smoke task's attempt and its tuned twin, which must be accepted, and four copies of the first changed in one way each (offered for another task, one checksum digit, one value, the other architecture), which must be rejected.

## Read the result

    python3 -I analyze.py [--pi-boards 80] [--pi-tasks 1] [--x86-slots MODEL=N ...] ACCEPTED_DIR [ACCEPTED_DIR ...]

Give it the `accepted/` folders of both requests. Groups are an architecture and a CPU model, as the tasks read them. It prints:

1. per group and variant, the median single-core rate of each kernel over the group's tasks, the lowest and highest task, and the variation inside a task;
2. each x86 group over each arm64 group, per kernel, with the geometric mean of the FLOPS kernels: how many Pi cores one x86 core is worth;
3. tuned over portable, per group;
4. the whole cluster per kernel: group rate times slots, summed. `--pi-boards` and `--pi-tasks` set the boards' slots, `--x86-slots N2930=2 --x86-slots i7-9700=6` those of the x86 groups by a part of the model name. An x86 group without the option counts the slots that returned a receipt.

Worker names are not printed. `--names` adds the x86 host labels.

**What the numbers say.** The ratio of two groups on a kernel says how many tasks of that shape one core finishes while the other finishes one. Choose the kernel nearest the work: `fir_cf_64` and `chol_cd_33` for a modem receiver, `fft_*_65536` and `triad_d` when the data does not fit the cache.

**What they do not say.**

- Not the speed of the modem. A receiver spends time in branches, tables, integer work and memory that no kernel here has.
- Not what four tasks on one board do, nor any all-cores figure.
- Not the best of an x86 host with AVX2: the tuned build stops at `x86-64-v2`.
- Not the speed of a station computer, or of any machine that is not in the table. Cluster timing sizes cluster work only.
- The cluster total is a sum of medians, not a measurement of the cluster.

## Figures so far: no cluster machine

Five tasks of each variant on one CPU of a shared 4-CPU cloud VM (`Intel Xeon Processor @ 2.10GHz`, as it names itself), other work running beside them. Median of the tasks' best repeats, and the range.

| Kernel | Unit | portable | range | tuned | range |
|---|---|---:|---|---:|---|
| `lu_d_1000` | GFLOPS | 4.35 | 3.50 to 4.68 | 4.34 | 4.16 to 5.66 |
| `lu_d_100` | GFLOPS | 4.10 | 4.00 to 5.25 | 5.25 | 5.22 to 6.57 |
| `fir_cf_64` | GFLOPS | 7.78 | 7.70 to 9.85 | 10.21 | 10.17 to 12.37 |
| `chol_cd_33` | GFLOPS | 7.14 | 7.12 to 9.12 | 9.22 | 7.56 to 9.71 |
| `fft_cf_1024` | GFLOPS | 5.85 | 5.84 to 7.46 | 9.28 | 7.95 to 10.18 |
| `fft_cd_1024` | GFLOPS | 7.07 | 5.65 to 7.20 | 6.88 | 6.83 to 8.74 |
| `fft_cf_65536` | GFLOPS | 5.59 | 5.04 to 6.40 | 5.98 | 5.79 to 7.54 |
| `fft_cd_65536` | GFLOPS | 4.97 | 4.40 to 5.75 | 4.82 | 4.64 to 6.32 |
| `trans_d` | Mcalls/s | 136.5 | 136.4 to 175.0 | 139.0 | 136.7 to 174.7 |
| `trans_f` | Mcalls/s | 165.2 | 161.6 to 207.6 | 165.7 | 164.7 to 204.6 |
| `triad_d` | MB/s | 24,318 | 15,595 to 26,326 | 23,794 | 15,971 to 26,592 |

The times inside one task varied by under 3 % for most kernels, while whole tasks differed by 25 %: the VM's CPU was not always equally fast. That is why the jobs repeat the task many times. These rates are of that machine and are here to show the counts are of the right size: a few operations per cycle, as plain scalar and SSE2 code gives.

Under qemu-user the arm64 binary gave the portable checksums of x86 bit for bit in all nine kernels that are compared, and `trans_d` as well; `trans_f` differed in the 11th digit.

**GitHub's hosted runners, one task of each variant.** The `measure` jobs of the [CI run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51764062636) ran the smoke task and its tuned twin from the attested bundles under the job files' limits, and the bundle's verifier accepted all four. So the portable checksums that the verifier compares bit for bit were accepted on arm64 hardware, not only under emulation. The arm64 runner names its CPU `ARM (implementer 0x41 part 0xd49)`, an Arm Neoverse N2 core; the x86 runner `AMD EPYC 9V45 96-Core Processor`. Both are shared virtual machines. Best of 7 repeats on one CPU:

| Kernel | Unit | arm64 portable | arm64 tuned | x86 portable | x86 tuned | x86 over arm64, portable | tuned |
|---|---|---:|---:|---:|---:|---:|---:|
| `lu_d_1000` | GFLOPS | 3.96 | 5.83 | 7.85 | 11.27 | 1.98 | 1.93 |
| `lu_d_100` | GFLOPS | 4.17 | 8.33 | 6.17 | 12.06 | 1.48 | 1.45 |
| `fir_cf_64` | GFLOPS | 6.18 | 7.65 | 8.99 | 18.25 | 1.45 | 2.39 |
| `chol_cd_33` | GFLOPS | 6.01 | 7.36 | 11.53 | 14.23 | 1.92 | 1.94 |
| `fft_cf_1024` | GFLOPS | 4.20 | 6.00 | 9.27 | 12.61 | 2.21 | 2.10 |
| `fft_cd_1024` | GFLOPS | 4.20 | 4.75 | 8.58 | 11.96 | 2.04 | 2.52 |
| `fft_cf_65536` | GFLOPS | 4.01 | 5.29 | 6.09 | 7.44 | 1.52 | 1.41 |
| `fft_cd_65536` | GFLOPS | 3.58 | 4.02 | 5.36 | 4.55 | 1.49 | 1.13 |
| `trans_d` | Mcalls/s | 110.8 | 111.1 | 202.6 | 202.8 | 1.83 | 1.83 |
| `trans_f` | Mcalls/s | 139.4 | 139.2 | 378.9 | 379.3 | 2.72 | 2.72 |
| `triad_d` | MB/s | 44,507 | 51,724 | 43,026 | 48,760 | 0.97 | 0.94 |

Geometric mean of the eight FLOPS kernels, x86 over arm64: 1.74 portable, 1.80 tuned.

A task took 4.4 s (portable) and 3.4 s (tuned) on the arm64 runner, 2.6 s and 2.0 s on the x86 one, with a peak RSS of 100.4 and 100.7 MiB. **A server-class Arm core is not a Pi 4's Cortex-A72**: these figures show that the program and its checks hold on arm64, and nothing about a board's speed. [`evidence.tsv`](evidence.tsv) has all the lines.

## Build and check

    OUT=/some/empty/dir bash build.sh flops-x86                                  # natively
    CC=aarch64-linux-gnu-gcc OUT=/some/empty/dir bash build.sh flops-arm64       # cross, for a trial only

`build.sh` compiles with the system's gcc, links statically with no build ID, and `make_bundle.py` packs the binary, the three sources and `verify.py` with sorted names and a fixed timestamp. It prints the pins. [`flops.yml`](../../../.github/workflows/flops.yml) builds both bundles through `build-bundle.yml` (two passes on fresh hosted runners, byte-identical, attested), natively on each architecture, and then runs the smoke task and its tuned twin under the job's limits with `ci_measure.py`.

The [CI run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51764062636) at commit `7b0cb5ade34bedc71b7c002db4e4b9733e99883f` built each bundle in two passes, found them identical and attested them:

| Bundle | SHA-256 | Bytes | Runner's gcc |
|---|---|---:|---|
| `flops-x86.zip` | `bcb6d26b616435f7801524d4bba5ae12b03c39af135f7fe26189c9fefc7a0516` | 424,490 | 13.3.0-6ubuntu2~24.04.1 |
| `flops-arm64.zip` | `80b3b8ce8d9963d6f4c9733e93d1dfb9cabe5dc071fecc0569bf5518d2f75207` | 347,915 | 13.3.0-6ubuntu2~24.04.2 |

Before that, both were built twice on the writing machine from clean exports at two paths and under two time zones, and the two ZIPs of each architecture were identical. Those hashes are not CI's: the x86 runner had another package revision of gcc, and the arm64 bundle was cross-compiled there.

    python3 -I -B test_flops.py            # the verifier, the counts, the committed cases
    python3 -B test_job.py                 # needs PyYAML; the loader, the intake check of the cases, the analysis
    python3 -B provision/general_job.py check workloads/cluster/flops-x86/job.yaml      # and -arm64
    python3 -I ci_measure.py x86 UNPACKED_BUNDLE OUT_DIR                                # one machine's evidence line

## Pins

`source.git_commit` in both job files is `7b0cb5ade34bedc71b7c002db4e4b9733e99883f`, the commit that [the CI run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51764062636) built, and `bundle.sha256` and the binary's hash are the ones both passes of that run printed and the run attested. The `measure` jobs ran those same bundles.

A change to a file in this folder other than a `.md` file or `evidence.tsv` starts a new run on a `claude/` branch, and then the pins must follow it:

1. Push. The run's commit is the one to pin.
2. `pins.json` is printed by both passes of each `bundle` job.
3. `python3 -I gen_job.py write x86 PINS.json COMMIT` and the same for `arm64`.
4. Run the two test files and commit. A changed job file or README starts no new run.

**The cases in `qualify/` are not CI's attempts.** `gen_job.py cases ARCH PORTABLE_DIR TUNED_DIR` writes them from two attempts, and the run uploaded its attempts as `measure-flops-x86` and `measure-flops-arm64`. They could not be fetched into the session that pinned the job files. The committed cases are therefore still the writing machine's attempts for x86 and qemu-user's for arm64. They are of the same sources, and the verifier that CI bundled gives the expected answer for each.

## Limits

- No board, no cluster host and no confined slot has run it. The limits are from one x86 machine, an emulator and two hosted runners.
- The arm64 checksums were confirmed under emulation and on one arm64 hosted runner, a Neoverse N2. A Cortex-A72 runs the same instructions, and IEEE arithmetic gives it the same bits. If a board's portable checksum differed all the same, the verifier would reject the task, and the cause would need a look before any figure is used.
- A board's worker polls the task's memory from the task's own CPU about 7 times a second. That takes a little of the CPU the kernels are timed on. The best repeat is the least disturbed.
- Temperature and frequency are read once before and once after. A board that throttles in between shows only as spread.
- The x86 groups are CPU models, not hosts: two hosts with the same model form one group.
