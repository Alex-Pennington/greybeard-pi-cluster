# 300S repeat agreement at release · ARM64

## Question

Does a streaming decoder replay using repeat agreement remove wrong
bits without damaging any correct bits or moving the end marker?
Validate the [694 preliminary result](https://github.com/Alex-Pennington/mARScom-modem/blob/1f38838b370d1a6e14ae8ce45dbfa8bf98ebaf77/tests/sindri/90/windows694-results.md).
This is an offline shadow. It never grants acceptance, suppresses a
rejection or modifies file decoding. It does not establish live timing.

## Cases and decision

All jobs use one CPU. Smoke checks a known trellis and interval. The separate replay group starts with rep/0 for native resource measurement.
Four replication tasks repeat 6940101–104 on a new architecture.
Report them separately. Among the 32 new-seed tasks, fresh/15 is a local
sizing control. The other 31 seeds are independent of local sizing.
Each task pairs a 240-byte payload at 48 kHz with matched intact, step,
ramp and amplitude-only dip arms. See core.py JOBS for the exact grid.
Gaussian sigma is 900 or 9000 before clipping. Delays range from 0 to
200 ms after 36% of active audio. The ramp lasts 50 ms.
Do not pool treatment arms as independent payloads.

Native baseline 8441166b4dd64f29d19ceba52734959649945981 is the same
as the survey. observe.py adds diagnostics, records fallback and caps
helper threads. core.py freezes the rolling shortest-minimum rule, the
90-position minimum and 35-step decoder from 694. The model replays the
same native soft inputs in order. Each window can affect current and
later decisions only. Report CPU separately for the shadow analysis.
It recomputes history and is not intended to run in real time.

Require all expected cases, paired accepted exact improvement, zero
new wrong bits, no changed prior deliveries, false endings, wrong passing
records or exact losses. Report all nonzero prior-change attempts too.
For delivery use header.stream_ok unchanged and require marker at 1920
with zero bit errors. Cross-tabulate result.stock_bits vs shadow_bits,
including rejects. Check bad_records against records field 6 for wrong
passes. Count gains, losses and new wrong deliveries, with uncertainty
by seed. Report file results separately against the regenerated truth.
Give failures by seed, arm, sigma and shift, peak RAM and CPU. Compare
the four replications to the linked report. Keep receipts private.
No benefit follows from finishing tasks. Missing evidence blocks passage.

## Reproduce

With the bundle unpacked on ARM64 and binaries executable, run

```sh
mkdir -p out work
python3 -I task.py --task-id rep/0 --seed 6940101 --attempt-dir out --work-dir work
python3 -I verify.py --task-id rep/0 --seed 6940101 --attempt-dir out --exit 0
```

## Verification

The controller regenerates truth, all perturbations and waveform digests
from the returned synthetic clean signal. It verifies native file and
stream lengths, hashes, block bytes, pass floors, expected permutation,
re-encoded mismatch counts and all stock payload bits from the soft
observations. It reruns selection and replay, including adverse candidate
outcomes. It does not independently regenerate TX audio or rerun the
native front end. Non-300S, fallback, incomplete observations, missing
native sequence markers and irregular record counts fail coverage.
These are missing evidence, never decoded misses. Smoke qualification
uses compact deterministic answers. No raw logs belong in Git.

## Memory and time

Local x86_64 sizing for fresh/15 used about 20 MiB maximum individual
process RSS, 8 s for the task and 5 s for verification. Worker peak_kib
is the larger of parent and largest child, not a concurrent sum.
The private output is about 1.3 MB. Four arms run sequentially.
Each native process has a 60 s limit. Five serial calls can use 300 s.
The 420 s task alarm raises TimeoutError so subprocess.run kills and
reaps an active child before unwinding. The external timeout is 480 s.

For a local timeout test, copy task.py and core.py to a temporary
folder. Substitute a slow test program for tx that records its PID
and sleeps for 30 s. Run rep/0 as above in that folder, send SIGALRM
to the Python task after tx starts and check that the task exits with
the deadline exception and the recorded PID no longer exists.
Repeat with the real tx and a slow rx. No failure may write result.json. No network or devices at runtime.

<!-- measured: submit.py writes this part -->
Measured peak RSS 44.0 MiB and 7.7 s for the longest task measured, on GitHub's hosted arm64 runner: 2 of 37 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52364214999)).
<!-- /measured -->
