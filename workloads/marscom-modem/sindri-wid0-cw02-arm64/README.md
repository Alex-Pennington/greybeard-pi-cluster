# CW02 · Confirm WID 0 SHORT before attempting a filtered payload

Sindri · 2026-12-31 · ARM64 only. Can two separately decoded frames
preserve a stationary-tone repair while excluding false payload
attempts? This is a new receiver test following the
[CW01 hold](https://github.com/Alex-Pennington/mARScom-modem/blob/e3ad5b8ec7966e94ff1f1e70fe8eacdbaabd02d5/tests/wid0_integrity/cw01-results.md#stock-receiver-decision).
The [source and pilot](https://github.com/Alex-Pennington/mARScom-modem/blob/653844dd620cdf5041a69f88656325f8d8d867ca/tests/wid0_integrity/cw02.md)
describe two local blocks with 9 to 16 exact out of 16 tones, one wrong
repaired, six misses recovered and no new wrong or exact loss in
76 pairs. These observations do not establish a sensitivity gain.

## Job

Build on the cluster's ARM64 builder. Fetch only the public pinned
modem revision at build time. The C++17 program uses the same generated
audio in stock and trial order, alternating by seed. Both use stock
factor two. Trial fits and removes one stationary tone, checks two
separate parity-valid counts and WIDs at a common boundary before
payload, and falls back to unfiltered stock on refusal or missing EOM.
Stock skips this path. The pilot recipe uses +8 dB, two fading paths
2 ms apart, +75 Hz, +20 ppm, 300–2700 Hz, eight tone frequencies.
Synthetic buffered reception only.

- Clean smoke 26125200 must yield the known 15 bytes at bit 120 twice.
- Two positive controls on 26124805, tone WE and ordinary EE, plus
  the 26124703 tone-noise challenge. On that known CW01 failure,
  log whether the provisional WID 2 LONG returns, require no filtered
  attempt and an unchanged empty fallback. A missing provisional ID
  leaves direct coverage of this challenge inconclusive.
- Fresh seeds 26125100–131 each get stationary, ordinary and sweeping
  inputs. Then four clean, eight matched plain and tone-noise seeds,
  and four WID 1 SHORT ordinary and tone seeds. Total 128 tasks,
  124 fresh pairs. Exclude smoke and the three special controls.
  Stratify by mode. Seeds reused between conditions are dependent.

## Reproduction and criteria

From the unzipped bundle, with two empty folders outside it, run

~~~sh
mkdir -p ../result ../scratch
python3 -I task.py cw-26125100 26125100 ../result ../scratch
python3 -I verify.py cw-26125100 26125100 ../result 0
~~~

Each record contains the input digest, transmitted-payload digest and
both paths. The first and final results use counts in this order —
acquired, checksum valid, waveform, interleaver, constraint length,
attempt, EOM, EOM bit and decoded blocks. Payload length and digest
are separate. The mask uses bits 0–2 for the remaining frame count.
The fit is in millihertz. CPU is thread ns including fallback. Peak
KiB is shared process RSS. Resources are descriptive only.

The verifier reconstructs truth from the seed, checks task membership,
order, counters, masks, attempt and fallback consistency and the
known clean result. It preserves structurally valid adverse receptions.
Digests cannot independently authenticate the simulator or CPU cost.
Compare digests across all inputs and check truth within each seed.

An exact result E needs acquisition, valid expected SHORT ID (WID 0
or 1 as sent, K=7), payload attempt, a decoded block, EOM at eight
times the transmitted byte count, exact length and matching digest.
Other EOM results are W, the rest M. Require positive net exact gains
and a fresh WE with an EE ordinary twin. Report exact paired sign
test and binomial uncertainty on the 32 stationary seeds, separately
from all controls. Reject a new or changed wrong, exact loss, moved
marker, changed unresolved fragment, lost signal acquisition, clean
failure or activation outside stationary inputs. Reject a valid
header on fresh noise, any noise payload attempt or output, a filtered
non-target attempt or a changed WID 1 result. Check all arms including
provisional results for noise, and report locks separately.
No promotion, operational changes or field claims.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 22.3 MiB and 0.8 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 128 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/53001367355)).
<!-- /measured -->
