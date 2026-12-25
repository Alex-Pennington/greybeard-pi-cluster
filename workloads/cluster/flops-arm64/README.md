# flops on the Pi boards

240 tasks: the portable and the tuned build of the eleven kernels, 120 repeats of each, one CPU.

What a task does, the operation counts, the verifier and the analysis are described in [`../flops/`](../flops/README.md). `job.yaml` is written by its `gen_job.py`.

**No Pi board has run this.** The arm64 binary has run only under qemu-user on an x86 machine: its results were checked there, its speed was not.

**The pins are of a local cross-compiled build**, source commit `a6e07e6f764d7aca441a73742e0c9a2e956afc00`, not of CI. They must be replaced by the CI run's commit and hashes before the job is registered ([Re-pin from CI](../flops/README.md#re-pin-from-ci)).

- Measured peak RSS 101 MiB on x86_64 (VmHWM, polled from `/proc/PID/status`); 108 MiB for the arm64 binary under qemu-user, emulator included. `peak_ram_mib` is 160, one limit for all tasks. `min_available_mib` is 512.
- Longest task: 69 s under emulation. About 35 s on a board **if** a board is 8 times slower than the build machine, which is an assumption. `timeout_seconds` is 600.
- Whole job at that factor: about 2.5 board-hours.

Every board is a Pi 4, so this job compares boards with each other and, with [`flops-x86`](../flops-x86/), with the x86 hosts. It has no Pi 5 to compare.

`qualify/` holds the verifier's cases. `good` and `good-tuned` are the attempts of `flops/portable/r001` and `flops/tuned/r001` **under qemu-user**; their times are an emulator's and the verifier does not judge times. The four others are `good` changed in one way each and must be rejected: `other-task` is offered for another task, `wrong-checksum` has one digit of one checksum changed, `wrong-value` one summary value, `other-build` the other architecture.
