# flops on the Pi boards

240 tasks: the portable and the tuned build of the eleven kernels, 120 repeats of each, one CPU.

What a task does, the operation counts, the verifier and the analysis are described in [`../flops/`](../flops/README.md). `job.yaml` is written by its `gen_job.py`.

**No Pi board has run this.** The arm64 binary has run under qemu-user and on a hosted arm64 runner (an Arm Neoverse N2 virtual machine). Its results were checked on both. Neither says how fast a board is.

The bundle is the one [CI built twice, natively, and attested](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51764062636) at source commit `7b0cb5ade34bedc71b7c002db4e4b9733e99883f`: `flops-arm64.zip`, SHA-256 `80b3b8ce8d9963d6f4c9733e93d1dfb9cabe5dc071fecc0569bf5518d2f75207`. That run's `measure` job ran the smoke task and its tuned twin from it on arm64 hardware, and the verifier accepted both, the portable checksums bit for bit ([figures](../flops/README.md#figures-so-far-no-cluster-machine)).

- Measured peak RSS 101 MiB on x86_64 (VmHWM, polled from `/proc/PID/status`); 100.4 MiB for the arm64 binary on the hosted arm64 runner (`ru_maxrss`); 108 MiB under qemu-user, emulator included. `peak_ram_mib` is 160, one limit for all tasks. `min_available_mib` is 512.
- Longest task: 69 s under emulation, 4.4 s on the hosted arm64 runner. About 35 s on a board **if** a board is 8 times slower than the build machine, which is an assumption. `timeout_seconds` is 600.
- Whole job at that factor: about 2.5 board-hours.

Every board is a Pi 4, so this job compares boards with each other and, with [`flops-x86`](../flops-x86/), with the x86 hosts. It has no Pi 5 to compare.

`qualify/` holds the verifier's cases. `good` and `good-tuned` are the attempts of `flops/portable/r001` and `flops/tuned/r001` **under qemu-user**, from a cross-compiled build of the same sources ([why not CI's](../flops/README.md#pins)); their times are an emulator's and the verifier does not judge times. The four others are `good` changed in one way each and must be rejected: `other-task` is offered for another task, `wrong-checksum` has one digit of one checksum changed, `wrong-value` one summary value, `other-build` the other architecture.
