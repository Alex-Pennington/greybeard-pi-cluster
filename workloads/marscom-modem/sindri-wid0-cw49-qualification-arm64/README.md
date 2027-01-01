# CW49 independent ARM64 qualification

January 1, 2027. Offline only. Keep the [pilot receiver](https://github.com/Alex-Pennington/mARScom-modem/blob/bff88ce0fbdb87de885618e00ab4d04073f5b9c6/tests/wid0_integrity/cw49.md) and task scorer unchanged. The [pilot](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/112#issuecomment-8286321281) had only four fresh channel draws. Exclude all pilot observations and the clean smoke 27439904 from inference. No tuning or production changes.

## Frozen comparison

Compare native, CW40 prefix retry with veto, CW46 split recovery and CW49 with header screening on matched audio. Alternate process order and require equal wave digests. Do not select paths by mode, truth or seed.

- Each of 256 channel draws uses base 27400004 + 100i, i = 0 through 255. Pair 15 and 14 bytes at base and base + 1. Each draw has eight stressed signals (dual, dip, third, combined at each length), four clean or other WID positives, four cuts (cut, partial) and four noise cases (null, nullcw).
- Separately use 64 bases 27430004 + 100i, i = 0 through 63. For each of two genuine header types require exact single and nine-vote positives plus a cut with no completion.
- Require all 5505 unique task IDs with matching seeds, verified rows and one successful smoke. Score 2048 stressed signals, 1280 positives, 1152 cuts and 1024 noise controls. A valid adverse row is evidence. Any hold, invalid or missing row blocks qualification. Keep private exports separate from controller totals.

## Decision before seeing results

Report paired transitions by mode and length. Count a correct delivery only with right ID, end, size and payload. Separate avoided wrong ends from exact recoveries. Hold on any CW49 wrong delivery, exact loss against any comparator, changed signal under the guard, failed positive, completed cut or trial noise ID, attempt or completion. Report guard rejections separately from IDs and attempts prevented. Zero interventions leave rejection efficacy unresolved.

For each draw sum the eight stressed exact indicators per arm. Test CW49 against native, then CW40 only if the first passes. Use the two-sided exact sign test over non-tied draws at 0.05 in that fixed order. Require positive net gains against both in each consecutive half, with all CW46 exacts preserved. Treat the draw as the independent unit. Report the one-sided 95% upper bound for a draw with any trial wrong, even with zero events.

Run alone per board. Hold above 65536 KiB decoder peak RSS or a ratio of summed trial CPU including scan and shadow to summed native CPU above 1.5 in any successive 16-draw block, channel and header series separately. No promotion from this panel alone. Challenge inherited wrong prefixes and parity-passing noise separately.

## Reproduce one pair in the builder environment

~~~sh
export OUT=$(mktemp -d)
bash workloads/marscom-modem/sindri-wid0-cw49-qualification-arm64/build.sh
cd "$OUT"
unzip sindri-wid0-cw49-qualification-arm64.zip
mkdir work result
python3 -I task.py combined-27400004 27400004 result work
python3 -I verify.py combined-27400004 27400004 result 0
~~~

The verifier regenerates truth independently. Its negative fixtures alter the payload digest or seed. Digests cannot reconstruct every local observation. Return no audio or decoded text.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 31.5 MiB and 2.3 s for the longest task measured, on GitHub's hosted arm64 runner: 3 of 5505 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/53175912367)).
<!-- /measured -->
