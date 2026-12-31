# WID 0 buffered stationary tone removal on ARM64

Does the frozen CW01 filter recover whole SHORT messages without damaging
a stock delivery? [Source and pilot](https://github.com/Alex-Pennington/mARScom-modem/blob/e126ad23278986985c98f99a6aa54430a9394e34/tests/wid0_integrity/cw01-results.md).
Offline synthetic input only. No changes to defaults. One process gives the
same received samples to stock factor 2 and to factor 2 with blind spectral
subtraction. Arm 0 is stock even when arm 1 runs first. Thread CPU, wall
and shared process peak RSS are descriptive. No timing decision.

## Evidence and design

At +8 dB on x86_64 the pilot gave 24 to 25 exact signals of 26, recovering
a miss on 26124102. The independent transfer gave 25 to 26 of 26. It
repaired 35 payload errors at a correct 112-bit endpoint on 26124205.
Zero losses or new wrongs. In each test, acquisition rose from 0 to 2 of
2 noise plus tone inputs, with no correct identifier or EOM. These are
preliminary single-seed gains. No sensitivity claim.

121 tasks. Exclude one clean smoke and four reproduction tasks (each
positive and its ordinary twin) from fresh statistics. For 26124300–331
pair cw, dual and sweep within seed. Also run 4 fresh clean, 8 plain
noise and 8 noise plus tone controls. The SHORT signal has +75 Hz,
+20 ppm, equal paths at 0/2 ms and 0.5 Hz Doppler. Inject a stationary
tone or a 160 Hz sweep at 0 dB relative to active input power. Frequency
cycles over eight values, phase changes with seed. Treat seeds as the
independent units. Report signal and noise separately, stratify by mode.

## Decision

Require both CW reproductions to end exact with exact ordinary controls.
Flag platform or waveform differences before comparing gain identity.
Require a fresh cw W to E with a dual EE on the same seed and a positive
net exact gain. Reject any introduced or changed wrong, exact loss,
lost signal acquisition, moved or lost known marker, changed incomplete
fragment unless recovered exactly, control activation outside cw and
nullcw, clean failure, noise identification, decoded noise block or
noise EOM. Report every acquisition change. Incomplete coverage is
inconclusive. Report matched discordances and exact sign test on fresh
cw only. No promotion from this job.

## Reproduce one task

From the repository root on Linux ARM64 with GCC, Python 3.12 or newer,
git and unzip, use a disposable directory.

~~~sh
export OUT=$(mktemp -d)
bash workloads/marscom-modem/sindri-wid0-cw01-arm64/build.sh
cd "$OUT"
unzip sindri-wid0-cw01-arm64.zip
mkdir out work
/usr/bin/python3 -I task.py smoke 26124400 out work
/usr/bin/python3 -I verify.py smoke 26124400 out 0
~~~

## Verify

The verifier regenerates the transmitted bytes independently from stream
13, checks their digest, task, order, counters, unchanged bypass and both
verdicts. E requires acquisition, correct ID, exact EOM bit, byte count
and SHA-256. W is any other EOM. M has no EOM. Counters are acquisition,
ID, EOM, bit offset, blocks, recoveries, changes, blocked, thread ns,
wall ns, recovery ns, prediction ns and process peak KiB. The mhz field
is the fitted frequency in millihertz, zero on bypass. The verifier
checks consistency, not an independent analog decode. Negative scientific
outcomes must survive verification. Smoke requires EE and no activation.
Qualification includes an incorrect score, wrong task and absent result.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 22.7 MiB and 0.8 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 121 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52975629173)).
<!-- /measured -->
