# 300S terminal repeat trial on ARM64

Does a final repeat interval trial recover accepted wrong messages
when an intact end marker made the earlier offline replay return
before record 9? This is a separate boundary test with 239 bytes,
not a repeat of the 240-byte study in PR #95. No live timing, RF,
production or conformance claim.

## Frozen comparison

Use landed modem 7277795f3b98a300d80f2be224141048cc38aed0, both
optional features off. Compare the stock stream, the unmodified
interval selector and replay from cluster 18d28ef, and the
[terminal trial](https://github.com/Alex-Pennington/mARScom-modem/blob/73b7f95e099da6e1ca9f76988774014c40c58136/tests/sindri/90/terminal796.py).
The replay uses decided bits without flushing. Only native payload
verification uses the optional flush to check an overlong stream.
The terminal trial takes the observed prefix on first EOM with no
previous action, before the twelfth feed. It tests the shortest
minimum interval of at least 90 positions (abstains if the shortest
is too narrow). It preserves all previous releases and the first
marker position. Use the same native pass flags for all arms.

[Preliminary measurements](https://github.com/Alex-Pennington/mARScom-modem/blob/73b7f95e099da6e1ca9f76988774014c40c58136/tests/sindri/90/terminal796-results.md)
found two gains and zero losses on eight fresh signals, both gains
on one payload. The disjoint 24 payloads here are the primary test.
Report the four local replications separately. Smoke is a known
trellis and interval check. Each replay task uses a seeded 239-byte
prefix and matched intact, polarity step, 50 ms ramp and amplitude
dip signals at 48 kHz. Shift from 36 percent of active audio is
3780, 3800 or 3820 ms, at Gaussian sigma 900 or 9000. See core.py
JOBS. Arms of one seed are paired, not independent.

## Decision

Require all tasks, fresh accepted exact improvement over original
replay, zero exact losses, newly wrong deliveries, new payload bit
errors versus either comparator, changed earlier releases, displaced
original markers and wrong passing payload records. Count every
attempt with nonzero prior changes separately. No acceptance credit
without native success, 239 native bytes, sequence EOM at 1912 and
zero payload errors in the arm being scored. A rejected native
270-byte output with no marker remains rejected and separately
reported, even if the prefix is repaired. Any accepted overrun,
false ending or missing evidence fails the study. Report native
file results separately. Compare replication by seed and arm,
tabulate paired gains/losses, errors and actions by shift and noise,
include uncertainty by independent seed, CPU and memory. Report
adverse results even when the verifier accepts the evidence.

## Reproduce one task

Unpack the built bundle on ARM64 and make tx and rx executable.
Run from the bundle directory with empty work and output folders.

```sh
mkdir -p work out
python3 -I task.py --task-id rep/0 --seed 7950201 --attempt-dir out --work-dir work
python3 -I verify.py --task-id rep/0 --seed 7950201 --attempt-dir out --exit 0
```

The observer caps auxiliary threads and records soft inputs, record
creation, fallback and output bytes. The verifier regenerates truth
and the four channels from returned synthetic TX audio. It checks
digests, permutation, stream payload via re-decoding, record bytes
and quality flags, native FEC counts including partial record 10,
and recomputed replay outcomes. It cannot independently regenerate
TX or prove native file decoding. Unexpected output shapes fail
coverage. Only offline synthetic evidence is returned. Do not post
private receipts. Four arms are serial. The 420 s alarm unwinds
subprocess.run before the 480 s external limit. Each native call
has a 60 s timeout. Worker peak_kib is the larger of parent and
largest child peak, not simultaneous memory.

<!-- measured: submit.py writes this part -->
Measured peak RSS 44 MiB and 8 s for the longest task measured, on GitHub's hosted arm64 runner: 2 of 29 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52475429337)).
<!-- /measured -->
