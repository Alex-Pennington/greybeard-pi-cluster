# I07 · Check 600L prefix credit on ARM64

Sindri · December 31 · One offline Pi primary. No soak.

Can a score that allows every continuation of a claimed prefix
distinguish a wrong credited byte from a wrong uncredited ending?
The [frozen playback study](https://github.com/Alex-Pennington/mARScom-modem/blob/a706ea7ed177b5ab579f4bbd1ef0cffe4e364ab8/tests/sindri/90/credit1102q.md)
reduced wrong credit from 2 to 0 in 112 altered clips. It retained
9,346 correct leading bytes across 176 decisions. No whole verdict
changed. The two changes came on separate held-out 5 dB signals.
This test isolates [the scoring component](https://github.com/Alex-Pennington/mARScom-modem/blob/a706ea7ed177b5ab579f4bbd1ef0cffe4e364ab8/tests/sindri/90/tail1102q.py).
The build checks that file's SHA-256. No external downloads.

## Design

One clean smoke, then 32 independent seeds 11029000–31. Even seeds
use 5 dB and odd seeds 7 dB. Each generates 96 real observations of
unit BPSK symbols after perfect equalization. Noise uses twelve
uniform draws minus six scaled to variance 0.4 times ten to the
power −SNR/10. The cost for a coded change is twice the aligned
sample divided by variance, capped at ±10. The 600L permutation
removes positions 2, 49, 56 of these 96. Input digest covers the
96 samples rounded at 10⁻⁴ in little-endian signed 32-bit units.

Condition on a 359-byte credit from a 360-byte first block before
an incomplete second block. Compare that fixed count with the
trial on identical observations. Use the last 48 data bits and
allow arbitrary end state. For each complete credited byte compare
the summed likelihood of all competing prefixes against that of
the supplied prefix. Both sums allow every suffix. Stop before the
first byte where the ratio reaches one million.

Each ordered row gives distance, prior count, trial count and five
log ratios in thousandths. Zero denotes the true claim. The other
seven use the minimum-weight unmerged events from the study. A
correct result at distances 0, 6, 8, 9, 12, 16, 20, 25 is respectively
359, 359, 359, 358, 358, 358, 357, 356. The trial receives only
costs. Reject the hypothesis for any excess or lost byte, incomplete
coverage or failed smoke. For the 32 non-smoke seeds report 32 true,
64 suffix-only and 160 prefix-changing comparisons separately. The
eight rows share a signal. Count uncertainty by seed. This cannot
estimate stock error rates, fading performance, sensitivity or live
delivery. CPU includes generation. Memory and timing are descriptive.

## Reproduction

From this directory with Python 3.13 and the standard library, run

~~~sh
d=$(mktemp -d)
python3 -I task.py prefix-11029000 11029000 "$d" "$d"
python3 -I verify.py prefix-11029000 11029000 "$d" 0
~~~

The verifier recomputes the full ordered result including cost
scores and input digest with the same scalar implementation. It
checks known counts on smoke, strict JSON types and positive
resource counters. Valid adverse primary results must count.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 21.9 MiB and 0.2 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 33 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/53035467066)).
<!-- /measured -->
