# flops on the x86 hosts

128 tasks: the portable and the tuned build of the eleven kernels, 64 repeats of each, one CPU per task.

What a task does, the operation counts, the verifier and the analysis are described in [`../flops/`](../flops/README.md). `job.yaml` is written by its `gen_job.py`.

**Not yet run on a cluster host, nor in a confined slot.** The limits are from the machine that wrote it and from a hosted runner.

The bundle is the one [CI built twice and attested](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51764062636) at source commit `7b0cb5ade34bedc71b7c002db4e4b9733e99883f`: `flops-x86.zip`, SHA-256 `bcb6d26b616435f7801524d4bba5ae12b03c39af135f7fe26189c9fefc7a0516`. That run's `measure` job ran the smoke task and its tuned twin from it on a hosted x86 runner, and the verifier accepted both ([figures](../flops/README.md#figures-so-far-no-cluster-machine)).

- Measured peak RSS 101 MiB (VmHWM 100.8 MiB, address space 101.3 MiB, polled from `/proc/PID/status`). `peak_ram_mib` is 160, one limit for all tasks.
- Longest task: 4 s on the build machine, 2.6 s on the hosted runner, about 35 s on jafnhar at the factor of 8 that receiver-timing uses for it. `timeout_seconds` is 600.
- Whole job: well under one slot-hour.
- The one binary is static, so `build.static_only` is set. No task needs the loopback class.

The controller chooses the host of each task, and **only hosts enabled during the pass are measured**. The analysis groups by CPU model and shows how many tasks each group got. The tuned build is `x86-64-v2` for every host; a task on a CPU without it records `unsupported-cpu` and passes.

A task's figure is that of one CPU while the host's other slots run tasks of the same job. It is not an idle-host figure.

`qualify/` holds the verifier's cases. `good` and `good-tuned` are the attempts of `flops/portable/r001` and `flops/tuned/r001` on the machine that wrote the workload, from a local build of the same sources ([why not CI's](../flops/README.md#pins)). The four others are `good` changed in one way each and must be rejected: `other-task` is offered for another task, `wrong-checksum` has one digit of one checksum changed, `wrong-value` one summary value, `other-build` the other architecture.
