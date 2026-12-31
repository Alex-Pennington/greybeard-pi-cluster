# I28 · 1200S two-bit challenge on ARM64

Sindri · December 31 · One offline Pi validation. No soak.

Can a second check stop supplied two-bit errors accepted by a
single-bit check? The [paired playback study](https://github.com/Alex-Pennington/mARScom-modem/blob/274745064fd345a08fb4324b3726e2bfdbdea815/tests/sindri/90/support1102s.md)
found one held-out false approval in 36 two-bit challenges at
8 dB, 9 dB and clean. The added check stopped it without losing
any of ten true approvals across 12 signals. Two truths stayed
partial. [Modem issue #99](https://github.com/Alex-Pennington/mARScom-modem/issues/99).

## Frozen design

The [single check](https://github.com/Alex-Pennington/mARScom-modem/blob/274745064fd345a08fb4324b3726e2bfdbdea815/tests/sindri/90/scalar1102r.py)
and [added pair check](https://github.com/Alex-Pennington/mARScom-modem/blob/274745064fd345a08fb4324b3726e2bfdbdea815/tests/sindri/90/pair1102s.py)
are copied byte for byte. Build checks both hashes. Unlike the
single changes in #109, this new study tests the residual risk from
a pair of bits. It uses different signals and a different baseline.

One clean smoke 11033032, then 32 new seeds 11033000–31, even at
8 dB and odd at 9 dB. Start in true equalized coordinates. Add
approximate Gaussian noise from twelve uniforms minus six, scaled
to variance 0.4 times ten to the power −SNR/10 on each axis. Draw
uniform dibits. Hash the observations in units of 10⁻⁴ as signed
little-endian 32-bit real and imaginary parts followed by one byte
per dibit. Reuse each waveform for the true claim, a single change
at block 3 bit 413, and three pairs in each of four blocks. Change
27 and 28, 29 and 32, or 413 and 416. Each changes seven visible
bits after encoding. Include one prior refusal with no samples.

Condition on prior approval for the waveform comparisons. Apply
the 317 single alternatives per block first. Only survivors face
the added 16 pairs per block, the minimum visible weight among
remerged pairs at offsets one to six. Both checks use the frozen
threshold ln(1268 / 10⁻⁶). Each output row gives block, bit list,
single approval, combined approval, single and pair peaks in
thousandths. Null means not evaluated. Blocks −1 and −2 are truth
and prior refusal.

Require the clean smoke, complete coverage, 32/32 true retained,
all 32 single errors blocked and 32 refusals preserved. Of 384
two-bit claims, report baseline approvals and how many were newly
withheld by the added test. Require zero remaining false approvals
and an incremental prevention at both levels. Reject any loss,
new wrong or missing input. Group by 32 seeds, not rows. Report
CPU including generation and peak RSS. This synthetic check cannot
measure spontaneous errors, sensitivity, fading or live decoding.

## Reproduction

From this directory with Python 3.13 and the standard library run

~~~sh
d=$(mktemp -d)
python3 -I task.py admit-11033000 11033000 "$d" "$d"
python3 -I verify.py admit-11033000 11033000 "$d" 0
~~~

The verifier recomputes the full result with the same components,
checks strict types and order, positive resource counters and known
smoke scores. Count valid adverse primary decisions as results.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 21.9 MiB and 0.3 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 33 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/53050742668)).
<!-- /measured -->
