# Greybeard Pi Cluster mission

Build a permanent, automated DSP engineering laboratory for Phoenix Nest and the MARS Suite. A developer should be able to submit an experiment, leave it unattended, and return to a reproducible report with measurements, plots, comparisons and traceable evidence. Independent verification and regression detection matter as much as speed.

The operator reports 80 Raspberry Pi 4 computers with 1 GB each on 100 Mb/s switches. That gives a nominal 320 physical cores with memory local to each board. Follow the [fleet plan](FLEET.md) for measured admission. Inventory and measure each hardware class before assigning slots. See [current readiness](READINESS.md), [milestones](ROADMAP.md) and the [engineering log](ENGINEERING_LOG.md).

## Responsibilities

| Repository | Responsibility |
|---|---|
| [greybeard-pi-cluster](https://github.com/Alex-Pennington/greybeard-pi-cluster) | Infrastructure, provisioning, scheduling, management and experiment execution |
| [mars-suite](https://github.com/Alex-Pennington/mars-suite) | Suite coordination, engineering documentation and [original handoff](https://github.com/Alex-Pennington/mars-suite/tree/codex/pi-lab-handoff/tools/pi-lab) |
| [phoenix_nest_mars](https://github.com/Alex-Pennington/phoenix_nest_mars) | Station software and integration tests |
| [greybeard-ale](https://github.com/Alex-Pennington/greybeard-ale) | ALE and related DSP development |

## Workload priorities

1. Monte Carlo HF modem BER testing for MIL-STD-188-110A, 110B and 110D.
2. DSP optimization against controlled baselines.
3. Native ARM64 regression testing.
4. ALE network simulation.
5. Multi-station Phoenix Nest integration.
6. Long-running stability, timing and memory tests.
7. MELPe speech quality evaluation.
8. Batch IQ and recorded audio processing.
9. VOACAP propagation studies.

Each independent experiment generates deterministic data, runs the production transmitter, applies a calibrated HF channel with noise, fading, multipath and Doppler, then demodulates, decodes and compares against the input. Record acquisition, synchronization, failures, runtime and resource use. Preserve raw evidence separately from derived reports.

An illustrative 110A study could use 2400 bps, long interleaving, two Rayleigh paths separated by 2 ms, 1 Hz Doppler spread, 18 dB SNR and 30 simulated minutes. Define the SNR reference and path powers before running. Only applicable issued requirements and procedures can establish formal criteria. Synthetic controls establish software behavior only. Initial work uses virtual audio and simulated channels. Physical RF transmission requires separate authorization.

## Architecture and capacity

Centralize scheduling, experiment definitions, monitoring and durable results. Prefer Slurm and Ansible. Run native, reproducibly built ARM64 DSP binaries locally with enforced CPU and memory limits. Minimize SD writes. Retry interrupted work under stable experiment IDs and accept exactly one validated result per experiment. Measure sustainable throughput after retries, storage overhead and maintenance.

For planning, simulated hours per day equal 24 times the sum of effective real-time factors across active workers. These ideal ceilings assume four simultaneous single-core workers on each of 80 boards, zero downtime and no scheduling overhead. Divide by four for one worker per board. No production modem rate is established.

| Speed per worker | Simulated hours/day | Simulated days/day |
|---|---:|---:|
| 0.5× | 3,840 | 160 |
| 1× | 7,680 | 320 |
| 2× | 15,360 | 640 |
| 5× | 38,400 | 1,600 |
| 10× | 76,800 | 3,200 |

## Experiment record contract

Retain the following fields for every production experiment. Specify units, seed derivation and substreams, build flags, channel calibration revision, SNR convention, stopping rule, comparison boundaries, exclusions and failure reasons. Use explicit unknown or inapplicable values with reasons. Preserve failed attempts and link retries to the same experiment. Keep execution identifiers private.

```yaml
experiment_id:
software_repository:
git_commit:
binary_sha256:
compiler_version:
test_definition_version:
modem_standard:
data_rate:
interleaver:
channel_model:
channel_parameters:
snr_db:
random_seed:
simulated_duration:
bits_transmitted:
bits_compared:
bit_errors:
bit_error_rate:
acquisition_failures:
synchronization_losses:
execution_node:
hardware_model:
peak_memory:
wall_clock_duration:
thermal_status:
result_status:
```

Use independent confirmation trials to decide whether changes improve difficult links, preserve other modes, support days of reliable station operation and reproduce on another developer's system.
