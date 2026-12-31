# I28 · 1200S QPSK false-approval check on ARM64

Sindri · December 31 · One offline Pi primary. No soak.

Does comparing the changed QPSK points with a supplied claim stop
false approvals without withdrawing true ones? The [paired playback
study](https://github.com/Alex-Pennington/mARScom-modem/blob/56455b63b656812f00d534185a27bc667d769ae6/tests/sindri/90/qpsk1102r.md)
prevented one held-out false approval at 8 dB among 224 altered claims.
It retained all 12 whole approvals among 14 true controls. Two partial
results stayed partial. [Modem issue #99](https://github.com/Alex-Pennington/mARScom-modem/issues/99).
This new QPSK comparison is separate from the earlier 600S BPSK study.

## Frozen design

Test the [same scalar component](https://github.com/Alex-Pennington/mARScom-modem/blob/56455b63b656812f00d534185a27bc667d769ae6/tests/sindri/90/scalar1102r.py).
Build checks its SHA-256. No downloads. One clean smoke followed by
32 fresh equalized signals, seeds 11031000–31, even at 8 dB and odd
at 9 dB. Start in the true coordinate system with unit points and
independent approximate Gaussian noise on both axes, twelve uniforms
minus six scaled to variance 0.4 times ten to the power −SNR/10.
Draw independent uniform Gray labels after the noise. Hash the
complex observations rounded in units of 10⁻⁴ as little-endian
signed 32-bit pairs followed by the dibits, one byte each.

Condition on prior approval. Use the same signal for the true claim
and a change at bits 364, 413 and 3 in each of four blocks, one at a
time. Rotate data into each claim's coordinates. The first two
changes affect seven visible quarter turns, the third eight.
The trial compares 317 remerged alternatives per block in the first
34 of 36 frames using probe gain and noise. Withhold if a clipped
sum of residual improvements reaches ln(1268 / 10⁻⁶). Preserve two
prior refusals even with absent observations.

Each ordered row records block, bit, prior approval, trial approval
and peak score in thousandths. −1 means true and −2 a prior refusal
with the input frame count instead of bit. Exclude smoke. Require
32/32 true approvals retained, 384/384 supplied wrong approvals
stopped and 64/64 refusals preserved. Reject on any miss, missing
task or smoke failure. Group uncertainty by 32 seeds, not rows.
Report CPU including generation and peak RSS. Artificial post-
equalizer controls cannot measure natural stock errors, decoding,
fading, live performance or sensitivity.

## Reproduction

Use Python 3.13 with the standard library from this directory.

~~~sh
d=$(mktemp -d)
python3 -I task.py admit-11031000 11031000 "$d" "$d"
python3 -I verify.py admit-11031000 11031000 "$d" 0
~~~

The verifier recomputes the full result using the same component,
checks order, strict types, resource counters and known smoke
scores. Count valid adverse primary decisions as results.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 21.9 MiB and 0.3 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 33 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/53042802707)).
<!-- /measured -->
