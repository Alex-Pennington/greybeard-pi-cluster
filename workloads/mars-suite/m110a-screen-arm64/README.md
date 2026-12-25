# m110a-screen-arm64: which short-interleaver equalizer settings deliver more

Phase A of the `m110a-c5` design on [issue 31](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31).
Offline simulation only: synthetic signals, no RF, no recordings, no network beyond loopback.

## Question

The first study (`m110a-c4-v1`) found that sending the short-interleaver modes through the probe-anchored turbo
equalizer (`short`) lifts exact delivery on 2 ms / 2 Hz fading from about 0% to about 97%. This job asks which
settings of that equalizer deliver more messages still, on 600S, 1200S and 2400S, before any of them is confirmed.

It differs from the design as posted in one respect. The posted selection rule had a CPU limit for the live receiver
on a Pi 4. Real-time use on a Pi 4 is not a goal, and the production hosts have at least 6 cores and 16 GB, so the
grid here is the settings that can change delivery, and CPU is recorded only to compare cells on the same board.

**Factors**, all on top of `short` (`M110_STUDY` values; `modem.patch` adds the flags):

| Factor | Levels | Receiver paths |
| --- | --- | --- |
| Tap span | as now; `wide`: at least 14 taps each side, as the live path already keeps | recording |
| Passes | 4; `p6`: six equalise-and-decode passes | recording, live |
| Noise diagonal | 1.0; `d50`: 0.5; `d25`: 0.25 | recording, live |

That is a full grid of 12 cells on the recording path (`m110a_rx`, 96 kHz IQ) and 6 on the live path (`m110_lan`, fed
48 kHz audio as fast as it reads, delivery read through its DTE port). Three single-flag cells per path record what
the cheaper forms cost: `p2` (two passes), `track` (only the taps holding power) and `avg` (one solve per frame).
With the stock receiver that is 26 observations per input.

**Inputs**: 516, one transmitted message through one channel realisation, every cell decoding the same audio.

| Condition | Channel | SNR in 3 kHz (600S / 1200S / 2400S) | Seeds per mode |
| --- | --- | --- | --- |
| `clean` | none | | 4 |
| `awgn-lo`, `awgn-hi` | white noise | 1, 3 / 4, 6 / 8, 10 dB | 24 each |
| `f2ms2hz-lo`, `f2ms2hz-hi` | two paths, 2 ms, 2 Hz | 7, 10 / 10, 13 / 16, 20 dB | 24 each |
| `f2ms1hz-lo` | two paths, 2 ms, 1 Hz | 7 / 10 / 16 dB | 24 |
| `f5ms2hz-hi` | two paths, 5 ms, 2 Hz | 10 / 13 / 20 dB | 24 |
| `f0p5ms1hz-hi` | two paths, 0.5 ms, 1 Hz | 10 / 13 / 20 dB | 24 |

Payloads are SHAKE256 of the seed (512, 1024 and 2048 bytes, about 7 s on air each). The transmitter is the modem's
own `modem_tx_wav`; the channel is its `m110d_chan` at 9.6 kHz. The outcome is exact delivery: the delivered bytes
equal the sent bytes.

**Reading the result** (`summarize.py`). A cell goes forward to confirmation if, against `short` on the same inputs:
losses minus gains are at most 0.5% of inputs; no mode-and-condition row loses more than 2 points; and it adds no
accepted-but-wrong delivery on clean or white-noise inputs. Among those, the one with the most gains. This is a
screening run: 24 seeds per row cannot separate cells a few points apart, and whatever it selects still needs the
locked confirmation the design describes.

**Limits of this job**
- One transmitter. The first study's 2400S gap was on G4GUO Brain transmissions; this job does not test them.
- The Pi lane only. No x86 run, so no cross-architecture comparison.
- `modem.patch` is not in mARScom-modem. It applies to the first study's experiment commit `4293d72`.
- CPU figures compare cells on one board. They say nothing about real-time on any machine.

## Reproduce

`.github/workflows/m110a-screen.yml` builds the bundle twice on GitHub's arm64 runners, requires identical ZIPs and
attests the result (`workloads/CI.md`). By hand, on arm64 Ubuntu 24.04 with g++ 13.3:

```bash
OUT=/tmp/out bash workloads/mars-suite/m110a-screen/build.sh m110a-screen-arm64
```

```bash
python3 -I workloads/mars-suite/m110a-screen/gen_job.py /tmp/out/pins.json COMMIT
```

One task, from the unpacked bundle:

```bash
/usr/bin/python3 -I screen_task.py --task-id smoke --seed 990001 --attempt-dir A --work-dir W
```

## Measured memory and time

CI run 51761238558 (the build before the final one; same binaries and plan) ran 14 tasks on a hosted arm64 runner, one at a time on one CPU (`evidence.tsv`). Each task records
its own bound on resident memory: the task process's peak plus its largest observation child's plus that child's
receiver's (`getrusage`), which is more than was ever resident at once.

| | Largest of the 14 tasks |
| --- | --- |
| Memory bound | 218.5 MiB (receiver alone: 67.4 MiB) |
| Wall time | 73.7 s |

Measured peak per task: at most 218.5 MiB by that bound; `peak_ram_mib` 448 is twice it. No Pi 4 time of these tasks exists. The job file assumes a Pi 4 is 8 times
slower than the hosted runner, as `../receiver-timing` does: 590 s for the slowest task, 354 s for the median, a
1,320 s timeout. `verify_screen.py` rejects a smoke task that takes more than 110 s (8 times the runner's 13.7 s), so on a slower
board the smoke task fails and the other tasks are not handed out.

## Verify

`verify_screen.py` accepts a valid miss. It checks that the result belongs to the task and to this bundle (plan,
modem commit, patch, four binary digests), that the receipt covers it, that it holds exactly the planned
observations, and that each `exact` agrees with the delivered digest and length. The smoke task has a known answer:
a clean 64-byte 2400S message, exact in all six cells, the study cells showing the equalizer's marker.
`qualify/` holds three cases from the CI smoke attempt: accepted as it is, rejected as another task's, rejected with
another build's binary digest.

## Scale

1,549 tasks (516 inputs in 3 parts each, and the smoke task), 13,422 receiver runs. At the assumed 354 s median
that is about 150 board-hours. Output is one `result.json` of about 5 kB per task.
