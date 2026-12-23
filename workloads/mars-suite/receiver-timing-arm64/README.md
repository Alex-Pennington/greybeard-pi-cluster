# Receiver timing on the Pi 4 boards

84 tasks: 11 modes, clean and fading, 120 s and 296 s of signal (75 bps: 120 s only), 2 seeds.

What a task does, how it measures, the limits and the build are described in [`../receiver-timing/`](../receiver-timing/README.md). `job.yaml` is written by its `gen_job.py`. Bundle: [CI run 51451561560](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51451561560), modem `60b761e02412290ef3103170ef14234890f1d859`.

**Not yet run on a Pi 4 board.** Memory was measured on a hosted arm64 runner:

- Measured peak of the largest task (75 bps, 120 s): 375 MiB resident for receiver and feeder. Limit: `peak_ram_mib` 448, admission at 675 MiB free.
- Longest task: 126 s on the hosted runner, 1,011 s on a board that is 8 times slower. The factor is an assumption. `timeout_seconds` 2,160 holds up to a factor of 17.
- Whole job at that factor: about 7.4 board-hours.

Run the smoke task alone first. It took 12 s on the hosted runner; if a board needs more than about 170 s, 14 times that, the longest tasks will pass 30 minutes and the 296 s tasks should be shortened first.

`qualify/` holds the verifier's cases. `good` is the smoke task's attempt from CI on a hosted runner. `other-task` is the same attempt offered for another seed. `other-build` is the same attempt with the other architecture's receiver hash written in. The last two must be rejected.
