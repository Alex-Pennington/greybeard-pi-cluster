# appc-gate-arm64: the Appendix C tuning sets again, and receiver time on a Pi 4

## Question and scope

The `clean` flag's limits were calibrated before the receiver gained its turbo equaliser and carrier tracker. This
job runs the tuning set and held-out set 1 with the present receiver, the same for the interleavers US, VS, M and VL,
repeats a few points of held-out set 2, and measures `appc_rx` decode time on a Pi 4. A new limit is chosen from the
records; it is not tested here. Pi lane only. Scripts and plan: [`../appc-gate/`](../appc-gate/README.md).

| Set | What | Seeds | Trials or runs | Tasks |
| --- | --- | --- | --- | --- |
| `calib` | 10 modes (S, L), awgn good moderate poor, SNR 3..33 step 3 | 1-30 | 13,200 | 280 |
| `heldout1` | same modes and channels, SNR 9 15 21 27 33 | 100001-100100 | 20,000 | 335 |
| `calib_other` | as `calib` for US, VS, M, VL | 1-30 | 26,400 | 611 |
| `repeat` | 8 points of held-out set 2, compared record by record with the modem's | 200001-200100 | 800 | 6 |
| `timing` | `appc_tx --channel` to a 48 kHz WAV of about 60 s, then `appc_rx`; 10 modes S and L, good moderate poor and awgn, SNR 21 27 33 | 500001-500008 | 960 | 73 |
| `smoke` | a clean point and one short decode | 900001 | | 1 |

The sim options are those of the modem's `results/run_calib.sh` and `run_heldout.sh`, with `--threads 1`. The timing
signal is written at 48 kHz, the rate the stations record at. Only `appc_rx` is measured (`wait4`: user + system CPU,
wall time, peak resident memory), one program at a time, one board to itself.

## Memory and run time

Measured peak per task: 92.9 MiB, the task's Python process plus `appc_rx` on a 60 s recording (`getrusage`, CI run
51808060810, `evidence.tsv`); `appc_rx` alone 66.4 MiB, `appc_sim` alone at most 59.2 MiB over every mode, channel and
SNR of the cost probe (CI run 51797530488). `peak_ram_mib` 192 is twice the task's peak; admission at 512 MiB free.

No Pi 4 has run these tasks. The projection takes a Pi 4 as 5.5 times the hosted arm64 runner; 4.0 to 5.0 was
measured on the cluster's other receivers.

| | Projected at 5.5 |
| --- | --- |
| Tasks | 1,306 |
| Whole job | 290 board-hours |
| Median task | 815 s |
| Slowest task | 1,499 s |

The projection rests on two trials a point. The slowest sampled task took 342 s on the runner, 31 minutes at 5.5 and 1.26
times its projection. Timing tasks run further over, up to 1.72 times when sampled (1,547 s against 899 s), because
their projection counts `appc_rx` only, not making the signal. `timeout_seconds` is 3600. The smoke task must end in 20 s (1.1 s on the
runner).

## Verify

`verify_gate.py` accepts a valid miss, a wrong pass and a record unlike the modem's. It checks that the result is of
this task and bundle (plan, modem commit, three binary digests, seed), that the receipt covers it, that it holds the
planned items in order, that record seeds are in range and unique, and that each point line's counts agree with the
records. The smoke task has a known answer: both trials of 3200S at 33 dB exact and clean, and one clean burst from
`appc_rx`. `qualify/` holds the CI smoke attempt as it is (accepted), offered as another task's, with another build's
binary digest, and with one record missing (all rejected).

## Reproduce and recover

`.github/workflows/appc-gate.yml` builds the bundle twice, requires identical ZIPs and attests it
([`../../CI.md`](../../CI.md)). Task IDs and seeds are fixed by the plan; a retry repeats them. One task, from the
unpacked bundle:

```bash
/usr/bin/python3 -I gate_task.py --task-id smoke --seed 900001 --attempt-dir A --work-dir W
```
