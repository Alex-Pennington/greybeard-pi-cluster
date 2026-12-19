# A first workload for the 30-node Raspberry Pi cluster

> Historical proposal. See the [80-board delivery and network plan](../FLEET.md) for current hardware and rollout decisions.

**Recommendation.** Use the Pi 4 and Pi 5 boards for independent, offline modem trials. Start with four boards and a synthetic signal. Move to the Phoenix Nest modem once the team has verified the test procedure, calibrated the channel and measured how much memory a worker needs on each board.

The first useful result is a reliable estimate of how many valid trials the cluster can finish per day. The first modem deliverable is one reproducible performance measurement with its supporting evidence. Reserve a conformance claim for the point when every required condition has been checked against the applicable issued procedure.

## Work in priority order

| Priority | Work | First useful output |
|---|---|---|
| 1 | Measure bit error rate (BER) for MIL-STD-188-110 modes | One traceable result per required condition, with separate exploratory curves |
| 2 | Compare equalizer, synchronization and interleaver settings | Paired trials using the same data and impairment streams, followed by independent confirmation |
| 3 | Run ARM64 robustness regressions | Reproducible results from approved test fixtures and memory checks on each board type |
| 4 | Simulate automatic link establishment (ALE) and station traffic | One complete virtual network per batch job, with link success and delay distributions |
| 5 | Run release builds continuously | A 72-hour record of memory, audio drift, underruns and restarts on each model |
| 6 | Process speech, recordings and propagation predictions | Repeatable quality comparisons, decoded recordings and VOACAP coverage grids |

Keep real-time station experiments separate from batch work. A delayed packet, an audio buffer underrun or a throttled CPU can change a timing result. For speech comparisons, document corpus rights, sample rates and metric versions. Upsampling narrowband audio cannot restore lost bandwidth. Stage large recordings in bounded batches and measure share throughput.

## What the cluster can support

Thirty four-core boards provide at most 120 CPU slots. Reserve capacity for the OS, storage, scheduling and monitoring. Prefer an existing workstation for control services if the boards have only 1 GiB. On a worker, take the smaller of the CPU limit and the usable memory budget divided by the measured per-worker peak with headroom, rounded down. Confirm with concurrent runs. Zero slots is possible.

For example, with 600 MiB available for jobs and a 200 MiB budget per worker, three workers fit. At 250 MiB only two fit. These figures illustrate the calculation. Neither figure describes measured Phoenix memory use.

For a homogeneous mode, add each board's sustained simulated seconds per wall second at its selected concurrency. Divide required simulated hours by that total for an ideal elapsed time. Add startup, idle time, retries and the final partial wave. Recalculate separately for slower modes. Ten rows, eight points per row and five hours per point give 400 simulated hours. With 90 effective workers at real time the ideal is 4 h 27 min. With indivisible half-hour tasks, 800 tasks need nine waves or 4 h 30 min before overhead. If continuous five-hour tests are required, 80 jobs take at least five hours at real time.

## What constitutes evidence

Keep simulator tests separate from field trials. For each edition, trace every rate, interleaver, channel, SNR reference bandwidth, duration and acceptance threshold to a page and clause. Treat the draft table in the original proposal as a research lead. The [project test plan](https://github.com/Alex-Pennington/greybeard-ale-public/issues/77) gives precedence to published procedures and calls for a separately validated simulator.

Reproduce a clean loopback and a deliberately impaired failure before collecting measurements. Preserve the input stream, acquisition and loss events, compared bits, errors and elapsed simulated time. A missing decode must remain visible. Include the exact build and channel settings in the record. Publish the raw evidence alongside any summary so another operator can repeat the run.
