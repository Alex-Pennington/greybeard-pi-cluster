# Recording decode demonstration on the x86 hosts

99 tasks, one per mode: serial, Appendix C and Appendix D at 3 kHz. Each task makes two synthetic recordings of two bursts, one clean and one with noise, frequency offset and clock error, and decodes them.

What a task does, the segment format, the record, the verifier and the build are described in [`../recording-decode/`](../recording-decode/README.md). `job.yaml` is written by its `gen_job.py`. Bundle: [CI run 51482052535](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51482052535).

**Not yet run on a cluster host.** Measured on a hosted x86 runner, one CPU:

- **Memory:** measured peak of the largest task (`75L`): 239 MiB resident, the sum of all its processes, sampled every 20 ms from `/proc`. The largest address space of one process was 379 MiB. Limit: `peak_ram_mib` 256 to 320, per task, 1.2 times the measurement rounded up to 64, and at least 256.
- **Time:** the longest task (`2400L`) took 36 s, so 291 s on a node 8 times slower. The whole job is about 3.0 slot-hours at that factor. The factor is that of [receiver-timing](../receiver-timing/README.md#limits) for the slowest host. It is an estimate.
- **Cores:** 1. **Scratch:** 20 MiB of 64. **Output:** 390 kB of 1 MiB at most.
- **Network:** the 13 serial tasks use loopback, because `m110_lan` hands over its bits on a TCP socket.

The smoke task `decode/C3200S/s1` runs first and must decode without an error. It took 5 s on the hosted runner.
