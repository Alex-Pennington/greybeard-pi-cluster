# Off-line decoder: demonstration on the Pi 4 boards

99 tasks, one per mode: serial, Appendix C and Appendix D at 3 kHz. Each task makes two synthetic recordings of two bursts, one clean and one with noise, frequency offset and clock error, and decodes them.

What a task does, the segment format, the record, the verifier and the build are described in [`../recording-decode/`](../recording-decode/README.md). `job.yaml` is written by its `gen_job.py`. Bundle: [CI run 51482052535](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51482052535).

**Ran on 76 Pi 4 boards on 2026-12-24:** 99 of 99 tasks accepted, 396 of 396 bursts, no wrong, missing or extra bit. Longest task `2400L`, 153 s. Largest `75L`, 234 MiB resident. The limits were set beforehand from these figures, measured on a hosted arm64 runner, one CPU:

- **Memory:** measured peak of the largest task (`75L`): 238 MiB resident, the sum of all its processes, sampled every 20 ms from `/proc`. The largest address space of one process was 379 MiB. Limit: `peak_ram_mib` 320, 1.2 times the measurement rounded up to 64.
- **Time:** the longest task (`2400L`) took 40 s, so 280 s on a node 7 times slower. The whole job is about 2.3 board-hours at that factor. The factor is the upper end of the 5 to 7 stated for a Pi 4. It was not measured here.
- **Cores:** 1. **Scratch:** 20 MiB of 64. **Output:** 390 kB of 1 MiB at most.
- **Network:** the 13 serial tasks use loopback, because `m110_lan` hands over its bits on a TCP socket.

The smoke task `decode/C3200S/s1` runs first and must decode without an error. It took 6 s on the hosted runner.
