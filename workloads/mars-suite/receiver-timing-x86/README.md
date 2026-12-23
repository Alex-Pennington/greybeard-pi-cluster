# Receiver timing on the x86 hosts

176 tasks: 11 modes, clean and fading, 120 s and 296 s of signal, 4 seeds.

What a task does, how it measures, the limits and the build are described in [`../receiver-timing/`](../receiver-timing/README.md). `job.yaml` is written by its `gen_job.py`. Bundle: [CI run 51451561560](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51451561560), modem `60b761e02412290ef3103170ef14234890f1d859`.

**Not yet run on a cluster host, nor in a confined slot.** Limits are per task, measured on a hosted x86 runner:

- Measured peak of the largest task (75 bps, 296 s): 634 MiB for the receiver, 704 MiB with its feeder, 902 MiB of address space. Its limit is 896 MiB; most tasks have 256 or 320.
- Longest task: 101 s on the hosted runner, 811 s on jafnhar at the factor of 8 explained there.
- Whole job at that factor: about 14 slot-hours, on faster hosts much less.

The controller chooses the host of each task. The summary shows `not run` where a host got no task of a mode.

`qualify/` holds the verifier's cases. `good` is the smoke task's attempt from CI on a hosted runner. `other-task` is the same attempt offered for another seed. `other-build` is the same attempt with the other architecture's receiver hash written in. The last two must be rejected.
