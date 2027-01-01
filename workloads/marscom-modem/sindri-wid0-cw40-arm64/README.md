# CW40 · WID 0 whole-message validation on ARM64

Sindri · January 1, 2027. Does a single dispatch on the native end
flag recover complete missed payloads without damaging native
deliveries? The same generated audio feeds both decisions. Native
is the factor-two receiver in the [frozen harness](https://github.com/Alex-Pennington/mARScom-modem/blob/27a9a49df7caaf7790e20c118214e949b0b7edd1/tests/wid0_integrity/cw40.md).
CW40 tests a local conflict veto only on an existing end and a stable
prefix retry only on a native miss. No second retry. Neither truth nor
seed labels enter receiver decisions. This is offline research only.

## Preliminary x86_64 evidence and ARM64 criteria

- Exclude the clean smoke. Compare 48 transfer pairs, seeds
  26134904 through 26135204 by 100. Exact primary deliveries
  were 12 to 16 of 16. Three extended sweeps with a dip and one
  without went from missed to exact across three seeds. No wrong
  deliveries, preventions or losses. Short sweeps stayed 5/8.
  Group CPU overhead including shadows was 2.20% and 2.49%.
  Peak decoder RSS was 17408 KiB. Check wave, truth and both arms
  by ID before claiming transfer. Distinguish sample drift from
  decoder disagreement. Hashes of full traces include floating point.
- Score the 96 independent-panel pairs separately, seeds
  26136004 through 26136704 by 100, two consecutive sets of four.
  Within each seed the exposures are dependent. Use dual, dip,
  third and combined for the ordinary, dip only, extended sweep
  only and both comparisons. Require a combined miss to exact
  with all three twins unchanged exact on at least one seed in
  each set. Count wrongs withheld separately. Keep brief and
  briefdip separate. Report paired outcomes per mode and seed.
- Hold on missing, invalid or duplicate evidence, gate hold,
  any trial wrong, exact loss, unsafe local or global observation,
  changed control, failed clean or other WID, cut completion,
  noise identification, attempt or completion (null, nullcw,
  briefnoise), peak decoder RSS above 65536 KiB or group sum
  of scan plus shadow CPU above half of native CPU. Require
  consistent transfer decisions and both independent sets before
  advancing. No sensitivity, general safety or production claim.

## Reproduce a pair

Use the cluster builder environment from the repository root.

~~~sh
export OUT=$(mktemp -d)
bash workloads/marscom-modem/sindri-wid0-cw40-arm64/build.sh
cd "$OUT"
unzip sindri-wid0-cw40-arm64.zip
mkdir work result
python3 -I task.py combined-26134904 26134904 result work
python3 -I verify.py combined-26134904 26134904 result 0
~~~

The build fetches only the pinned public modem revision. It builds
the prerequisite source stages without running research panels
and checks both generated source digests. At runtime the pinned
Python scorer inspects local and global observations before the
task discards the full trace. The verifier independently derives
the truth digest, checks identity, costs, trace structure and both
delivery classifications, and requires an exact smoke. A valid
negative result is evidence. A hold cannot pass scientific review.
Digest summaries cannot independently reconstruct every shadow
decision. The qualification negatives alter one payload digest or
one seed. No audio or decoded text is returned.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 23.4 MiB and 0.6 s for the longest task measured, on GitHub's hosted arm64 runner: 2 of 145 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/53127382755)).
<!-- /measured -->
