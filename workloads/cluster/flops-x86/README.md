# flops on the x86 hosts

128 tasks: the portable and the tuned build of the eleven kernels, 64 repeats of each, one CPU per task.

What a task does, the operation counts, the verifier and the analysis are described in [`../flops/`](../flops/README.md). `job.yaml` is written by its `gen_job.py`.

**Not yet run on a cluster host, nor in a confined slot.** The figures are from the machine that built it.

**The pins are of a local build**, source commit `a6e07e6f764d7aca441a73742e0c9a2e956afc00`, not of CI. They must be replaced by the CI run's commit and hashes before the job is registered ([Re-pin from CI](../flops/README.md#re-pin-from-ci)).

- Measured peak RSS 101 MiB (VmHWM 100.8 MiB, address space 101.3 MiB, polled from `/proc/PID/status`). `peak_ram_mib` is 160, one limit for all tasks.
- Longest task: 4 s on the build machine, about 35 s on jafnhar at the factor of 8 that receiver-timing uses for it. `timeout_seconds` is 600.
- Whole job: well under one slot-hour.
- The one binary is static, so `build.static_only` is set. No task needs the loopback class.

The controller chooses the host of each task, and **only hosts enabled during the pass are measured**. The analysis groups by CPU model and shows how many tasks each group got. The tuned build is `x86-64-v2` for every host; a task on a CPU without it records `unsupported-cpu` and passes.

A task's figure is that of one CPU while the host's other slots run tasks of the same job. It is not an idle-host figure.

`qualify/` holds the verifier's cases. `good` and `good-tuned` are the attempts of `flops/portable/r001` and `flops/tuned/r001` on the build machine. The four others are `good` changed in one way each and must be rejected: `other-task` is offered for another task, `wrong-checksum` has one digit of one checksum changed, `wrong-value` one summary value, `other-build` the other architecture.
