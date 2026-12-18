# Local verification

Debian 13, x86-64, four local Python processes. The smoke run completed 64 tasks covering 6,400,000 bits. Each row below combines 16 tasks.

| Synthetic input | Errors / 1,600,000 bits | Observed BER | Theoretical BER |
|---|---:|---:|---:|
| Clean | 0 | 0 | 0 |
| 0 dB Eb/N0 | 125,898 | 0.07868625 | 0.07864960 |
| 3 dB Eb/N0 | 36,449 | 0.022780625 | 0.02287841 |
| 6 dB Eb/N0 | 3,848 | 0.002405 | 0.00238829 |

The unit tests exercised missing rows, concurrent retries, conflict detection, manifest mismatch and seed uniqueness. A stand-in for sbatch confirmed that the four array expressions partition 0 through 63. The audit identified missing Pi telemetry. The hardware-only gate and CPU test refused to accept this host.

No live SSH fleet, Raspberry Pi load, NFS durability, Slurm service, Phoenix executable, channel calibration or formal standards test was exercised. Counts are reference observations for this runtime.
