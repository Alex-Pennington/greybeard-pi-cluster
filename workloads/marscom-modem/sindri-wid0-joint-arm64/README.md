# WID 0 Short joint word scoring on ARM64

Does requiring agreement between gain and phase in two correlation
views repair wrong EOM payloads on independent draws without losing
exact messages or damaging incomplete output? One offline Pi primary.
No RF, soak or production changes. This compares a new proposal list
and joint decision, distinct from the flat and guarded phase studies.

[Preliminary results, baseline and test code](https://github.com/Alex-Pennington/mARScom-modem/blob/bce9ad115b232ca8b42e412805cc0cdc069da42f/tests/wid0_integrity/screen604ht-results.md).
The build checks the receiver tree and uses the C++17 temporary
kit604ht.py patch. Stock and trial share one input and threshold
2.0. Weak and pending blocks and actual delay recovery are preserved.
The trial admits measured zero delay. A split or tie keeps stock.

## Scoring

Reproduction comprises smoke and 14 more tasks. The expected clean
39126409 result is two exact 43-byte deliveries in ten blocks.
Six selected pairs yielded 2 to 4 exact, with wrong to exact on
4805684 and 4804745. Seven disjoint signals yielded 3 to 4 exact
including smoke, gaining 39126404. Two noise controls were empty.
CPU ratios were 4.83 and 1.48 including the two noise controls in
the second group. Check all rows against the linked table. Keep
the two residual wrongs and the partial repair visible.

The independent primary consists of 48 low tasks, seeds 40126401
through 40126448, half at -5 and half at -3 dB. Each seed also
has a matched +8 dB and a noise-only control. Treat each trio as
one unit, never three independent draws. Use the literal inputs
in task.py. The first reproduction task after smoke had the
highest measured local cost. Longest payload first in fresh groups.

Report coverage once per ID after retries, exact/wrong/missing
tables and paired gains and losses by stratum, exact two-sided
discordance test on the 48 low pairs only, and CPU, wall and
process high-water RSS. Costs are descriptive, stock runs first
and RSS is shared. Timing does not affect acceptance. Compare
hashes before interpreting cross-host changes. Report every
adverse ID and both arm summaries. Do not publish raw outputs.

Require 159 valid tasks, reproduction of all three gains and
independent net exact gain. Reject on any exact loss, new wrong,
increased payload errors, changed acquisition, WID, endpoint,
block count, fragment or noise output. A noise EOM also fails.
Flag changed wrong bytes with equal error count for review.
Missing or irreconcilable evidence blocks promotion. No field,
interoperability or live performance conclusion from this panel.

## Diagnostic limits

The build adds gain gap logging after the decision. Each vote records
word index, shared count, agreement, replacement, minimum phase gap
and minimum gain gap. Empty or singleton lists have null gaps. Count
singletons and singleton replacements separately. A singleton can win
without competition. Larger lists only need gaps above 1e-8 in all
four columns. Inspect narrow margins and any architecture differences.
Replacement precedes EOM search, so preservation must be tested.

## Reproduce smoke

From the cluster checkout root on Ubuntu 24.04 ARM64 with git,
g++, Python 3.12 and unzip, use a new temporary folder.

~~~sh
export OUT="$(mktemp -d)"
bash workloads/marscom-modem/sindri-wid0-joint-arm64/build.sh
cd "$OUT"
unzip -q sindri-wid0-joint-arm64.zip
mkdir out work
python3 -I task.py smoke 39126409 out work
python3 -I verify.py smoke 39126409 out 0
~~~

The verifier checks task, seed, expected synthetic truth hash,
receiver fields, costs, lengths and error bounds. It recomputes
exact, wrong or missing using the endpoint and digests and
requires the clean smoke answer. A valid adverse observation must
be retained. It cannot check the waveform or recompute nonzero
bit distances from hashes. Error count -1 means incomparable.

## Memory and time

<!-- measured: submit.py writes this part -->
Measured peak RSS 28.8 MiB and 8 s for the longest task measured, on GitHub's hosted arm64 runner: 5 of 159 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52845697378)).
<!-- /measured -->
