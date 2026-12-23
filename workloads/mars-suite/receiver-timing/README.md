# MIL-STD-188-110 receivers: time and memory per second of signal

## Question

How much processor time and memory do the live MIL-STD-188-110 receivers take on a Pi 4 board and on each x86 host? On-air recordings will be decoded on this cluster later, unpaced, so no host has to keep up live. The figures size those tasks ([PRIVATE-DECODE.md](PRIVATE-DECODE.md)).

Two jobs share this directory: [`receiver-timing-arm64`](../receiver-timing-arm64/) and [`receiver-timing-x86`](../receiver-timing-x86/). Modem: [mARScom-modem](https://github.com/Alex-Pennington/mARScom-modem) `60b761e02412290ef3103170ef14234890f1d859` (`modem_commit.txt`).

**No Pi 4 board and none of the cluster's x86 hosts has run this yet.** The figures below come from GitHub's hosted runners, on synthetic signals. They set the limits; the jobs give the answer.

## What one task does

`timing_task.py` runs the modem's unmodified `conformance/run_line.py ROW --rx-path stream`: known data, the modem's transmitter, the channel simulator, then the receiver the stations use, fed 48 kHz PCM as fast as it reads.

| Family | Receiver | Modes |
|---|---|---|
| serial | `m110_lan --rx-fast` | 75, 300, 2400 bps long; 4800 bps uncoded |
| Appendix C | `appc_rx --stream-48k` | 3200, 6400, 9600 bps very long |
| Appendix D | `m110d_rx --stream` | WID 0, 7, 10, 13 long |

- **Channels.** `clean` is the runner's zero-impairment pre-check. `poor` is the mode's fading line in the standard's table, at its SNR. For Appendix C and D that is the ITU Poor channel. The serial modes have their own fading lines: 5 ms and 5 Hz for 75 and 300 bps, 2 ms and 1 Hz for 2400 bps, 2 ms and 0.5 Hz for 4800 bps.
- **Lengths.** 120 s and 296 s of data, so that growth with length shows. On the boards 75 bps runs 120 s only; longer does not safely fit.
- **Seeds.** Two on the boards (84 tasks), four on x86 (176 tasks). The controller places tasks; a job file cannot send one to a chosen host. The summary shows which modes a host did not get.

## What is measured

Only the receiver process. The script notes when the runner starts it and reaps it with `wait4`, which returns that process's own processor time and peak memory. Making the signal, the channel and the scoring are separate steps and are not counted.

- **`cpu_s`** is the figure to size with. **`wall_s`** runs from start to end of the receiver. A task has one CPU, so `wall_s` also holds the Python that feeds it, and for `m110_lan` about 3 s of waiting.
- **Peak memory.** Linux starts a new process's `ru_maxrss` at the size of the process that started it, here about 65 MiB (`floor_mib`). Below that the figure would be the runner's, not the receiver's. Where `/proc` shows the receiver, as on a board, its `VmHWM` is used instead. A confined x86 slot hides `/proc`, so there a receiver under 65 MiB is reported as an upper bound (`<=`).
- **`bit_exact`**: acquired, no wrong, missing or extra bit. On `poor` a few errors are normal; the table's pass line is not judged here.
- **Host and load**: model, cores and load average before and after, plus the receipt's own samples.

A completed measurement exits 0 whatever was decoded, also when the receiver ran out of memory (`outcome: receiver-failed`). Exit 2 means that nothing was measured.

`verify_timing.py` checks that the record is of this task, modem commit, receiver binary and architecture, and that it agrees with the modem runner's own record. The smoke task, Appendix C 3200 clean at 120 s, must also decode without an error.

## Results so far: GitHub's hosted runners

Two CI runs, the larger figure of the two, one CPU, no other work. Memory repeated within 3 MiB. Processor time on x86 differed by up to 1.6 times, because GitHub gives out different processors; `evidence.tsv` names them. Full lines: [`evidence.tsv`](evidence.tsv).

| Mode | cpu/s arm64 | cpu/s x86 | MiB, 120 s | MiB, 296 s | bits wrong on `poor` | Fits a board by memory | 1 h at 8 x arm64 |
|---|---|---|---|---|---|---|---|
| 75 bps serial | 0.09 to 0.09 | 0.08 to 0.08 | 305 | 634 (x86) | 0 | 2 min | 43 min |
| 300 bps serial | 0.22 to 0.28 | 0.25 to 0.31 | 37 | 69 | 0 | 17 min | 16 min |
| 2400 bps serial | 0.25 to 0.28 | 0.27 to 0.30 | 37 | 69 | 0 | 17 min | 16 min |
| 4800 bps serial | 0.39 to 0.40 | 0.33 to 0.34 | 117 | 257 | 126 / 414 | 6 min | 11 min |
| App C 3200 VL | 0.10 to 0.25 | 0.09 to 0.19 | 76 | 158 | 0 | 9 min | 20 min |
| App C 6400 VL | 0.10 to 0.26 | 0.11 to 0.25 | 81 | 173 | 0 | 9 min | 18 min |
| App C 9600 VL | 0.10 to 0.33 | 0.12 to 0.31 | 93 | 198 | 0 | 8 min | 14 min |
| App D WID 0 L | 0.11 to 0.11 | 0.14 to 0.14 | 88 | 88 | 0 | 28 min | 44 min |
| App D WID 7 L | 0.11 to 0.11 | 0.15 to 0.15 | 92 | 92 | 0 | 28 min | 41 min |
| App D WID 10 L | 0.12 to 0.12 | 0.11 to 0.11 | 97 | 97 | 0 | 27 min | 38 min |
| App D WID 13 L | 0.11 to 0.11 | 0.14 to 0.15 | 90 | 90 | 0 | 28 min | 42 min |

`cpu/s` is processor seconds per second of signal, clean to poor. MiB is the receiver's peak on arm64, the larger channel. The last two columns are for one recording per task: how much fits a 1 GB board's memory, and how much one board would finish in an hour with a 1.5 margin **if** a board is 8 times slower than the hosted runner, which is an assumption.

- **Memory limits a recording on a board at least as much as time does**, at the assumed factor. The receivers' memory grows with the length of the signal: about 160 MiB per minute at 75 bps, 48 at 4800 bps, 27 to 35 for Appendix C on Poor, 11 at 300 and 2400 bps. Appendix D does not grow.
- **75 bps fits a board for about 2 minutes only.** Longer 75 bps recordings belong on x86, where 296 s took 634 MiB, or need a receiver whose memory does not grow. Why it grows was not looked into.
- **Appendix D** spends about 12 to 19 s of processor time on the first 120 s, then little per second, so its figure per second is too high for longer recordings.
- **All modes decoded bit-exact** except 4800 bps on its fading line: 126 wrong bits of 576,000 and 414 of 1,420,800, the same on both architectures. The mode has no error correction. An earlier run at 240 s ([51450486351](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51450486351)) decoded Appendix C 6400 bps on Poor with 7 wrong bits on arm64 and none on x86, at the same seed. The two builds do not always decode alike.

## Limits

`gen_job.py` derives them from `evidence.tsv`.

- **x86 memory**, per task: the larger of 1.2 x the measured resident peak of the task (the receiver and 70 MiB for its feeder, or making the signal: 162 MiB at 120 s, 255 at 296 s) and 1.2 x the largest measured address space - 256 MiB, rounded up to 64. The slot caps each process at `peak_ram_mib` + 256 MiB of address space.
- **arm64 memory**, one limit for all tasks: 448 MiB. The largest measured task needs 375 MiB resident: 75 bps at 120 s, 305 MiB for the receiver and 70 for its feeder. The largest address space, 559 MiB (same task), is under the 704 MiB cap. These were measured on a hosted arm64 runner with the bundle's own binaries in Debian Trixie with Python 3.13. That is the boards' instruction set and userland, not their processor or kernel. A board at the 675 MiB admission floor has 675 - 128 (health stop) - 77 (bundle ZIP and unpacked copy in RAM) - 34 (the 48 kHz stream and the channel output at 296 s) = 436 MiB for the task.
- **Guard.** The modem runner stops 16 MiB below the limit, so a receiver that grows too large still returns a measurement.
- **Time.** The longest task took 126 s on the hosted arm64 runner and 107 s on x86. Times 8, that is 1,011 s on a board and 852 s on jafnhar, under the 30 minutes allowed. The factor for x86: jafnhar is about 5 times slower than Munin (`ENGINEERING_LOG.md`, 2026-12-22), and the hosted runner took `110D-C-9600VL` 1.6 times faster than Gangleri took the 110B row; 5 x 1.6 = 8. That treats Munin and Gangleri as equal, which is unproven. **The factor for the boards, also 8, is an assumption**: no Pi 4 time of these receivers exists in this repository. The timeout is twice the projection plus 120 s.

## Read the result

    python3 -I summarize.py ACCEPTED_DIR [ACCEPTED_DIR ...]      # the requests' accepted/ folders; --anonymous for a public report

One table per host: processor and wall seconds per second of signal, memory and its growth, exact decodes, the longest recording for one hour (with a 1.5 margin), the longest whose receiver, feeder and files fit a 1 GB board, and whether the mode fits a board. All boards form one table. Lengths beyond 296 s are extrapolated in a straight line.

## Build and check

[`receiver-timing.yml`](../../../.github/workflows/receiver-timing.yml) builds both bundles through `build-bundle.yml` (two passes, byte-identical, attested) and then runs every mode under the job's limits.

The bundles in the job files, and the figures above, come from [run 51451561560](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51451561560):

| Bundle | SHA-256 | Bytes |
|---|---|---|
| `receiver-timing-x86.zip` | `31eb9c864712a449e6b7f2a13b38875baa58ddc1471b94762762aa7ba2bcc9fe` | 22,900,984 |
| `receiver-timing-arm64.zip` | `3058febb3b2458a40b39cebb002ba2670580e49cf61a00a94266ed7ed2512a6e` | 19,627,844 |

The artifacts expire 90 days after the run. [Run 51453316569](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51453316569) built the same two hashes again from a later commit. It ran under the job files' limits and stopped one x86 task, `110D-D-wid0L` on Poor at 296 s, while its signal was being made: the first run had sampled too low a peak there. Its limit, and those of other tasks sized the same way, went from 256 to 320 MiB. [Run 51455162627](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51455162627) then passed all 86 tasks of seed 1 under the limits now in the job files.

    python3 -I -B test_timing_task.py      # with Python 3.12 and 3.13
    python3 -I -B test_verify_timing.py
    python3 -B test_job.py                 # needs PyYAML
    python3 -B provision/general_job.py check workloads/mars-suite/receiver-timing-x86/job.yaml      # and -arm64

To change the modem: replace `modem_commit.txt`, push to a `claude/` branch, take the pins and the `EVIDENCE` lines from the run's logs, and run `gen_job.py write` for both jobs.
