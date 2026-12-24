# Off-line decoder

**This is the off-line decoder** (Alex, 2026-12-24). It decodes recordings after they are finished. It is not real-time signal processing and does not listen to a live signal. It replaces what was called the "big brain": munin, which decoded a station's recordings.

**Not yet wired like the big brain.** That one found closed recordings on the station's store by itself and wrote its results back beside them. Here a person cuts, packs and queues each batch, and the segment must name its receiver.

Decodes recorded test signals on both kinds of node, the Pi 4 boards (arm64) and the x86 hosts, with the receivers the live stations use. A radio sends known test signals, a receiver records them, and the cluster decodes afterwards. The design comes from [PRIVATE-DECODE.md](../receiver-timing/PRIVATE-DECODE.md).

Two public demonstration jobs share this directory: [`recording-decode-arm64`](../recording-decode-arm64/) and [`recording-decode-x86`](../recording-decode-x86/). Their recordings are synthetic and made inside each task. Modem: [mARScom-modem](https://github.com/Alex-Pennington/mARScom-modem) `60b761e02412290ef3103170ef14234890f1d859`.

**Pi 4 boards: all 99 tasks passed on 2026-12-24.** 76 boards decoded 396 of 396 bursts, 24,177,184 bits, without a wrong, missing or extra bit. The longest task (`2400L`) took 153 s and the largest (`75L`) held 234 MiB resident. **x86 hosts: the same, 99 tasks and the same bits**, the longest 62.5 s and the largest 178 MiB. The first x86 bundle failed there at its smoke task ([why](#no-program-from-outside-the-bundle)). **No real recording has been decoded.** The figures below, unless they say otherwise, are from synthetic signals on GitHub's hosted runners.

## Segment format

One recording segment is two files:

- `NAME.wav`: 48 kHz, 16-bit, mono PCM.
- `NAME.json`, with exactly these keys:

| Key | Value |
|---|---|
| `schema` | `recording-segment/1` |
| `receiver` | `serial`, `appc` or `appd` |
| `mode` | the expected mode as the tools name it (`600S`, `3200VL`, `D3S`), 2 to 8 capital letters and digits, or null |
| `known` | null, or a list, not empty, with one `{"generator": "conformance", "seed": N, "bytes": N}` per burst, in the order sent. `seed` is an integer of at least 0, `bytes` of at least 1 |
| `signal_s` | seconds of signal, a number of at least 0 and below 1,000,000 |

Nothing in it says when, where or on which frequency. `conformance` data is `numpy.random.Generator(PCG64(seed)).bytes(bytes)`, what the modem's conformance runner sends for a row without a test pattern. `mode` is only recorded: each receiver finds the mode by itself. `4800S` names a serial and an Appendix C mode, and `receiver` tells them apart.

## Decode one segment

From the unpacked bundle:

    python3 -I decode_task.py --segment NAME.wav --task-id ID --out RECORD.txt --work-dir DIR

It calls the unmodified receive functions of the bundle's `conformance/stream_rx.py`, which drive the receivers as the stations do. Those return only the longest burst, so `decode_task.py` listens in and keeps all of them. A segment may hold several bursts, silence, noise before and after, and a low level.

Exit 0 means that a record was written, whatever was decoded. Exit 2 means that there is none: a bad input, or a receiver that did not run.

## The record

One text file per segment, `KEY VALUE` lines, no audio:

1. **Head:** format, task ID, segment name, input SHA-256, receiver and its SHA-256, modem commit, machine, expected mode, `signal_s`, length, known data.
2. **Each `burst N`:** `start_s` and `end_s` as the receiver gives them, mode found, `eom`, the receiver's own lines unchanged behind `rx.`, and `bits` (count and hex). With known data also `known_burst`, `compared`, `wrong`, `missing` and `extra`. Without it, the line `no error count`.
3. **Each `lost N`:** a burst that was sent and not received. All its bits are `missing`.
4. **Each `unread N`:** something the receiver detected and did not read as a burst.
5. **`total`** of all bursts, processor seconds and peak memory of the receiver.

- **Matching.** Received bursts are matched to sent ones in order, so that the sum of wrong, missing and extra bits is smallest.
- **Counting** is by position from the first bit, as the conformance runner counts. A slip therefore shows as many wrong bits.
- **Appendix C** delivers bits only for a burst that it calls clean. Any other counts as found, with all bits missing.
- **Times.** `m110_lan` gave a burst's end 0.5 to 2 s late on the synthetic segments. The other two were within 0.1 s.
- **Memory.** `peak_mib` ends with how it was read (`maxrss`, `vmhwm`, or `upper-bound` where a confined slot hides the receiver), as in [receiver-timing](../receiver-timing/README.md#what-is-measured).

The record holds the received bits. For private recordings it is as private as the recording.

## The demonstration

One task per mode, 99 on each kind of node. A task makes two segments of two bursts each, with 3 s between the bursts and 2 s of silence around them, then decodes each with the command above:

| Segment | Signal |
|---|---|
| `clean` | nothing added |
| `noisy` | noise 10 dB above the mode's requirement, 20 Hz offset, 50 ppm clock error |

- **Requirement:** the mode's line in the bundle's `110D.json`, in 3 kHz: the line with one fixed path where the rate has one, else its line with the lowest SNR. The table has such lines for one interleaver per rate, so a rate's other interleavers take the same line. `demo.json` names the line used.
- **Rates without a fixed-path line:** 75 to 1200 bps serial. Their lines are for fading channels, so 10 dB above them is an easier test than for the other modes.
- **SNR correction.** The simulator averages the signal's power over the silent gap too. The task corrects for that, and stops if its own figure for the bursts' level and the simulator's differ by more than 0.25 dB.
- **Data per burst:** 8, 12 or 24 s, by interleaver.

**The 99 modes** are those the bundle's `tools/live_110a.py` and `conformance/summary_page.py` name: 13 serial, 31 Appendix C and 55 Appendix D at 3 kHz.

- 4800 bps serial exists as `4800S` only (no data path for `4800L`).
- 12800 bps Appendix C exists with the ultra-short interleaver only.
- `summary_page.py` also names `D0U`. It does not exist: `m110d_tx` answers "WID 0 has no ultra-short".
- `live_110a.py` can also report `600H` and `1200H`. No transmitter for them is in the bundle, so they are not tested.

Task names carry the station's `C` for Appendix C: `decode/C3200VL/s1`.

## No program from outside the bundle

**No task may start a program that is not in the bundle**, not even `/usr/bin/python3`. In an x86 slot, Landlock allows `execve` only for files inside the bundle, and the slot runs `demo_task.py` itself in a forked child, never by `exec` ([MANAGEMENT.md](../../../MANAGEMENT.md), "General runner on x86 slots"). The first version started its steps with `sys.executable`, and every x86 host refused it in 0.15 s with `PermissionError`.

- **Python steps are forked.** `demo_task.py` runs making, `clean` and `noisy` in three `os.fork()` children, one after the other. They stay separate processes because `decode_task.py` replaces `os.waitpid` and `subprocess.Popen` and changes directory.
- **A failed step fails the task.** An exception, an exit code other than 0 or a signal ends the task with exit 2, and the log names the reason.
- **The modem's programs** are pinned files under the bundle's `build/`. Starting those is allowed.
- **CI checks it.** `slot_check.py` runs the smoke task and one task of each receiver under the slot's own rules, with the code of `provision/`. It fails, and does not skip, on a kernel without Landlock. All 99 tasks passed under the same rules in [run 51487807306](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51487807306), the longest in 39 s.

## Results on hosted runners

[CI run 51487088111](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51487088111), all 99 modes on x86 and arm64, 396 segments: **every mode decoded both segments without a wrong, missing or extra bit**, with the right mode and every EOM found.

| Modes | Number | Bursts found | Bits sent | Wrong, missing, extra | Longest task, arm64 / x86 | Largest task, arm64 / x86 |
|---|---|---|---|---|---|---|
| Serial `S` | 7 | 56 of 56 | 609,600 | 0 | 22 s / 23 s | 186 MiB / 188 MiB |
| Serial `L` | 6 | 48 of 48 | 907,200 | 0 | 40 s / 41 s | 233 MiB / 235 MiB |
| Appendix C | 31 | 248 of 248 | 19,251,200 | 0 | 14 s / 15 s | 100 MiB / 101 MiB |
| Appendix D `U`, `S`, `M` | 41 | 328 of 328 | 14,851,968 | 0 | 14 s / 18 s | 94 MiB / 96 MiB |
| Appendix D `L` | 14 | 112 of 112 | 12,734,400 | 0 | 27 s / 24 s | 141 MiB / 143 MiB |

Both kinds of node are counted together. One line per segment is in [`evidence.tsv`](evidence.tsv): both architectures from the first bundles, run 51482052535, and x86 again from this run. This shows that the chain works. Four bursts per mode are too few to measure an error rate.

The same run also tried 600S, C3200S and D3S under harder conditions, on both architectures:

| Noisy segment | Result |
|---|---|
| +75 Hz, +100 ppm, 40 dB lower level | no errors |
| -75 Hz, -100 ppm, 40 dB lower level | no errors |
| -20 dB SNR | no burst found, and all bits counted as missing |
| no known data | both bursts found, `no error count` |

The noise was lowered together with the signal, so a receiver's own noise at low level was not tested.

## Memory, time and limits

- **How memory was measured.** `ci_run.py` adds up the resident memory of a task's processes from `/proc` every 20 ms, on one CPU, in Debian with the node's Python version. The largest task is `75L`: 238 MiB on arm64 and 239 MiB on x86 with the first bundles, 233 and 235 MiB with forked steps. The largest address space of one process was 379 MiB.
- **Forked steps do not change a receiver's `peak_mib`.** A forked child starts with the 19 MiB or less of `demo_task.py`, but the receiver it starts is a new program with memory of its own. In the 41 segments per architecture where the receiver is larger than the process that starts it, `peak_mib` in this run is within 0.1 MiB (x86) and 0.3 MiB (arm64) of the first bundles' records. Only `75L` varies more from run to run, by up to 9 MiB, with and without the fork.
- **Small receivers.** A new program's measured peak starts at the size of the Python process that started it. A receiver smaller than that shows the Python process instead, about 38 MiB, unless `/proc` shows the receiver's own figure. This was so before the steps were forked, and the number changes from run to run. Of 198 segments per architecture, these were more than 2 MiB above their lowest reading: 16 and 30 on x86 and 0 and 1 on arm64 in two runs before the fork, 2 and 0 on x86 and 0 and 6 on arm64 in two runs after it.
- **In an x86 slot** `/proc` is hidden, so every `peak_mib` up to about 44 MiB is only an upper bound, also where the record says `maxrss`. Larger figures are the receiver's own.
- **`peak_ram_mib`** is 1.2 times the largest measurement, rounded up to 64 and at least 256: 320 MiB for all arm64 tasks, 256 or 320 MiB per task on x86. A worker caps a process at that plus 256 MiB of address space.
- **Time.** On hosted runners the longest task took 40 s on arm64 (`2400L`) and 41 s on x86 (`1200L`). The limits assume a Pi 4 is 7 times slower (280 s) and an x86 host 8 times (327 s). On the boards `2400L` took 153 s, 3.8 times the hosted figure. On the x86 hosts the longest task took 62.5 s. All of these are under the 10 minutes allowed.
- **Cores:** 1. **Scratch:** 20 MiB at most, limit 64. **Output:** 390 kB at most, limit 1 MiB.
- **Longer recordings.** The receivers' memory grows with the length of a burst or segment, 75 bps most. [receiver-timing](../receiver-timing/README.md#results-so-far-githubs-hosted-runners) has the figures for choosing segment lengths.

## Verifier and summary

`verify_decode.py` accepts a decode whatever it found. It rejects a record of another task, seed, build, modem commit or machine, and one made under other conditions. It also makes the known data again from the seeds, compares it with the received bits in the record and requires every count to be the same. The smoke task, Appendix C 3200S, must have decoded all four bursts without an error.

`qualify/` in each job folder holds its cases: `good`, a real attempt from CI, and one change each in `other-task`, `other-build`, `tampered-counts` and `tampered-bits`.

    python3 -I summarize.py ACCEPTED_DIR [ACCEPTED_DIR ...]      # the requests' accepted/ folders

It prints one table per kind of node: bursts found, EOM, bits, errors, the receiver's own quality figure, processor time and memory for each mode. The three receivers do not measure quality alike.

## Build and check

[`recording-decode.yml`](../../../.github/workflows/recording-decode.yml) builds both bundles through `build-bundle.yml` (two passes, byte-identical, attested) and runs every task on hosted runners under the job files' limits. `build.sh` takes the bundle of [receiver-timing](../receiver-timing/) and adds the scripts of this directory. The eight modem binaries have the same hashes as in the reviewed receiver-timing jobs.

**The two job files pin different sources.** The arm64 job was already queued when the steps were forked, so its folder is unchanged and it stays on the older source until its next pin. On a Pi 4 board starting `python3` is allowed. The decodes are the same.

| Bundle | Source commit, run | SHA-256 | Bytes |
|---|---|---|---|
| `recording-decode-x86.zip` | `85a476e08616c9f2e757d4cc79cb5236fbc1c35a`, [51487088111](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51487088111) | `e2a90d65b54304a34e09d0a2323b8497a80dca54af1b1dc04d206ce5f3cb40e7` | 22,913,272 |
| `recording-decode-arm64.zip` | `63c9cd7af112a1fd8aedd6f3cc074571e7f422ac`, [51482052535](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51482052535) | `439b828bf8d9fdd3f673c5a7807230bea0a906be7ac524a706f9b823e5f55e30` | 19,639,646 |

The artifacts expire 90 days after the run.

**The decodes are the same as before the fork.** `ci_run.py ARCH OLD NEW compare`, run by hand on 2026-12-24 on the artifacts of runs 51483303719 (before) and 51487088111 (after), compared every line of all 198 records and 99 `demo.json` per architecture, leaving out processor time, memory and how long a decode took: no bit, count or other result differs. What varies is when a serial receiver notices the end of a burst: `150S` and `300S` `noisy` can end up to 1.2 s earlier or later, on `EOM` or on `signal gone`. Runs of the unchanged code differ from each other in the same way, and the bits are the same.

To compare with an earlier run again, start the workflow by hand with that run's number as `compare`. It fails if any line of any record differs, apart from processor time, memory and how long a decode took. When a burst ended is printed as a note.

    python3 -B test_record.py
    python3 -B test_demo.py
    python3 -B test_verify.py
    python3 -B test_job.py                 # needs PyYAML
    python3 -B provision/general_job.py check workloads/mars-suite/recording-decode-x86/job.yaml      # and -arm64

To run one task by hand, from the unpacked bundle:

    python3 -I demo_task.py --task-id decode/D3S/s1 --mode D3S --seed 1 --attempt-dir out --work-dir work
    python3 -I verify_decode.py --task-id decode/D3S/s1 --mode D3S --seed 1 --attempt-dir out --exit 0

## Not part of this

- **Cutting and packing recordings** into segments: the [tools](tools/README.md) do that. The segment format above is the interface.
- **Private recordings.** On the boards each goes to one task as its [private input](../../../MANAGEMENT.md#private-task-input). On x86 they are in a restricted bundle that every host receives. Never put a recording into a public bundle.
