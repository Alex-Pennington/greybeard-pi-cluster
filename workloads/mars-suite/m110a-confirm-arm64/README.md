# m110a-confirm-arm64: the confirmation run on the Pi lane

The question, inputs, cells and decision rule are in [`../m110a-confirm/README.md`](../m110a-confirm/README.md). This
directory holds the Pi lane's job file, its evidence and its verifier cases. The same plan runs as
[`../m110a-confirm-x86`](../m110a-confirm-x86/README.md); `summarize.py` reads either job's results.
Offline simulation only.

## Reproduce

`.github/workflows/m110a-confirm.yml` builds the bundle twice on a GitHub-hosted runner of this architecture, requires
identical ZIPs and attests the result (`workloads/CI.md`). By hand, on Ubuntu 24.04 with g++ 13.3:

```bash
OUT=/tmp/out bash workloads/mars-suite/m110a-confirm/build.sh m110a-confirm-arm64
```

```bash
python3 -I workloads/mars-suite/m110a-confirm/gen_job.py arm64 /tmp/out/pins.json COMMIT
```

## Measured memory and time

CI run 51790346342 ran 15 tasks on a hosted runner, one at a time on one CPU (`evidence.tsv`): the smoke task, seven
ordinary inputs and seven long-message tasks. Each task records a bound on its resident memory: the task process plus
the largest of its children with the largest process that child ran beside it (`getrusage`).

| | Largest of the 15 tasks |
| --- | --- |
| Memory bound | 249.0 MiB (receiver alone: 111 MiB) |
| Wall time | 68.8 s |

Measured peak per task: at most 249.0 MiB by that bound. The screening run's bound was 1.5 times larger on a Pi than
in CI (328 against 218.5 MiB, under an older and looser bound). Allowing that ratio gives about 375 MiB on a Pi, and
1.2 on top gives 448, so `peak_ram_mib` is 512. `min_available_mib` stays at the screening run's 675: the controller's
reading of the 80 boards on 2026-12-25 found none with 720 MiB available and 77 with 675 or more. A board at that
floor keeps about 300 MiB beyond the projected peak. If that proves too little, the long messages get shorter; the
floor does not go up.

The job file assumes a Pi 4 is 8 times slower than the hosted runner. The screening run measured about 6 (447 s
against 73.7 s for its longest task). That projects 550 s for the slowest task here and a 1,260 s timeout.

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
