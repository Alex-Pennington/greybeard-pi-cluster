# WID 0 adjacent finger, 603h

Does a blind positive leave-one-out prediction at the adjacent sample
repair wrong payloads without sacrificing exact deliveries? One ARM64
task runs both receivers against the same synthetic input. No RF.

[Source and frozen decision](https://github.com/Alex-Pennington/mARScom-modem/blob/d40e7696827bd6179b8625f0b6ada03b49046812/tests/wid0_integrity/adjacent603h-results.md).
GCC C++17, factor 2, width 24. Stock is the unchanged pinned header.
Only the second build adds EXTRA from adjacent603h.py before rescoring.
The transmitter is the synthetic 603b probe. NumPy 2.1.3 is bundled for
Python 3.13. Both arms use a ten-sample echo at 0.55 and −12 dB noise
except clean smoke and noise alone. The delay ramps use the pinned
Fourier interpolation. No receiver sees truth or the seed.

## Reproduce one task

On Linux ARM64 with Python 3.13, pip, git and g++, from this directory
in the build checkout run

```sh
D=$(mktemp -d)
OUT="$D" bash build.sh
cd "$D"
unzip -q sindri-wid0-adjacent-arm64.zip
mkdir out work
python3 -I task.py repro-29120113-neg 29120113 out work
python3 -I verify.py repro-29120113-neg 29120113 out 0
```

## Decision

87 tasks. Require exact clean smoke on both, six selected pairs and
16 reproduction pairs. Local x86 preliminary exact / wrong / missing
went from 1/4/1 to 3/2/1 on selected and 5/3/4 to 6/2/4 on 12 fresh
signal pairs, four clean null controls. Require the negative repairs on
29120102, 104 and 113 and unchanged negative 103 stop. Flag any
divergence. Separately require an exact gain among 48 independent signals
(29120201–216 with base and both signs) with 16 matched noise controls.
Reject on any exact loss, new wrong, changed wrong digest or noise
delivery. Missing evidence or no independent gain is inconclusive.
Report exact transitions per arm, uncertainty by independent seed,
wave hashes, task CPU and RSS. No production decision from this screen.

## Verify

Compare task identity, flags, end, length and packed payload digest
against fixed synthetic truth. Wrong EOM deliveries are legitimate
negative observations. The verifier cannot independently reconstruct
the waveform. Qualification checks clean smoke and rejects a false
score, changed task and missing file.

## Memory and time

The hosted ARM64 measurement covers the first task of each of six
groups. These are smoke, anchor-29120103-pos, repro-29120113-neg,
repro-29120114-pos, repro-29120111-base and repro-29120113-null.
Both shifted signs include the FFT, fractional interpolation, noise
and sequential receivers. All shifts use the same waveform length
and work arrays. The runner measures wall time and samples combined
RSS of the task and children. The maximum below spans all six paths.
The other 81 cases are unmeasured until fleet execution.

[ARM64 measurement](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52602098051/job/162771018505)
on the unchanged bundle, with all six verifier decisions accepted.

| Task | Peak MiB | Seconds |
|---|---:|---:|
| smoke | 44.8 | 2.4 |
| anchor-29120103-pos | 53.1 | 4.2 |
| repro-29120113-neg | 51.9 | 2.7 |
| repro-29120114-pos | 53.1 | 3.5 |
| repro-29120111-base | 48.7 | 4.1 |
| repro-29120113-null | 46.9 | 2.6 |

<!-- measured: submit.py writes this part -->
Measured peak RSS 53.1 MiB and 4.2 s for the longest task measured, on GitHub's hosted arm64 runner: 6 of 87 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52602098051)).
<!-- /measured -->

## Limits

One CPU, sequential receivers, one waveform and a temporary unpacked
wheel per task. Shared seeds across signs are dependent.
