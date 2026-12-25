# m110a-confirm-x86: the confirmation run on the x86 lane

The question, inputs, cells and decision rule are in [`../m110a-confirm/README.md`](../m110a-confirm/README.md). This
directory holds the x86 lane's job file, its evidence and its verifier cases. The same plan runs as
[`../m110a-confirm-arm64`](../m110a-confirm-arm64/README.md); `summarize.py` reads either job's results.
Offline simulation only.

## Reproduce

`.github/workflows/m110a-confirm.yml` builds the bundle twice on a GitHub-hosted runner of this architecture, requires
identical ZIPs and attests the result (`workloads/CI.md`). By hand, on Ubuntu 24.04 with g++ 13.3:

```bash
OUT=/tmp/out bash workloads/mars-suite/m110a-confirm/build.sh m110a-confirm-x86
```

```bash
python3 -I workloads/mars-suite/m110a-confirm/gen_job.py x86 /tmp/out/pins.json COMMIT
```

## Measured memory and time

CI run 51790346342 ran 15 tasks on a hosted runner, one at a time on one CPU (`evidence.tsv`): the smoke task, seven
ordinary inputs and seven long-message tasks. Each task records a bound on its resident memory: the task process plus
the largest of its children with the largest process that child ran beside it (`getrusage`).

| | Largest of the 15 tasks |
| --- | --- |
| Memory bound | 258.0 MiB (receiver alone: 112 MiB) |
| Wall time | 78.0 s |

Measured peak per task: at most 258.0 MiB by that bound; `peak_ram_mib` is 768. CI ran every sample task with the
address space of each process capped at 1,024 MiB, the cap an x86 slot applies at that limit, and all completed.

The job file assumes the slowest x86 host is 8 times slower than the hosted runner, as `../receiver-timing` does:
624 s for the slowest task, a 1,380 s timeout. No x86 host has run these tasks.

## Verify

`verify_screen.py`, the screening run's verifier, accepts a valid miss. It checks that the result belongs to the task
and to this bundle (plan, modem commit, patch, four binary digests), that the receipt covers it, that it holds exactly
the planned observations, and that each `exact` agrees with the delivered digest and length. The smoke task has a
known answer: a clean 64-byte 2400S message, exact in all nine cells, the study cells showing the equalizer's marker,
in at most 110 s. `qualify/` holds three cases from the CI smoke attempt: accepted as it is, rejected as another
task's, rejected with another build's binary digest.

## Scale

2,641 tasks (2,280 ordinary inputs, 120 long messages in 3 parts each, and the smoke task), 21,609 receiver runs.
Output is one `result.json` of a few kB per task.
