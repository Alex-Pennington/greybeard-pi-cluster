# WID 0 phase compensation in short messages

Does omitting carrier rotation only when saving the correlations used
in coherent rescoring improve exact delivery without integrity loss?
One ARM64 primary. Offline synthetic signals. No hardware or network
access in tasks. No change to receiver defaults.

[604ab frozen source and screen](https://github.com/Alex-Pennington/mARScom-modem/blob/42243c61b0ea142878ce9db5cbae7166e8651843/tests/wid0_integrity/flat604ab-results.md).
GCC C++17 and standard Python 3.13. The build fetches this exact source
and checks the m110d tree. The paired executable builds one waveform and
runs stock then flat on identical samples. Both use the native factor 2
and short WID 0 receiver. Flat sets the compensation phasor to unity in
every 40-symbol word. No truth or seed enters the receiver. Inputs come
from screen604ab.py. Draw order 1 is real first, 2 imaginary first.
61 and 71 combine order 1 with the two frozen additive noise masks.

## Decision and limits

79 tasks. Require both clean smoke outputs exact. Reproduce separately
the six Linux x86-64 GCC 14.2 checks. Mask 6 exact on both, mask 7 wrong
to exact, controls 1 and 3 exact on both, 2 identical wrong, 4 wrong
to exact. Selected exact 1/2 to 2/2 and disjoint controls 2/4 to 3/4.
The wrong payloads initially have 17, 24 and 27 errors respectively.
Check endpoint, length and payload digest against local reproduction.
Separate any architecture mismatch. No inference of a population rate.

Primary signals use 24 fresh seeds at −3 and +8 dB, with 24 noise-only
controls. Require at least one fresh exact gain, zero exact losses, zero
new or changed wrong deliveries, no lost deliveries, no changed endpoint
on a retained delivery and zero noise deliveries. Incomplete pairs or
reproduction mismatches are inconclusive. Report paired transitions,
including unchanged wrong digests, grouped by seed. Both SNR levels
share a seed. CPU and wall times cover sequential receivers. RSS is
the running process high-water mark. These are synthetic screens only.

## Reproduction

From this directory on Linux ARM64 with git, g++ and Python 3.13 run

```sh
D=$(mktemp -d)
OUT="$D" bash build.sh
cd "$D"
unzip -q sindri-wid0-flat-arm64.zip
mkdir out work
python3 -I task.py mask7 4804433 out work
python3 -I verify.py mask7 4804433 out 0
```

The verifier checks task identity, frozen truth length and digest,
well-formed sample and output hashes, integer fields and costs,
recomputes delivery class from the returned metadata and requires
the known clean answer. It cannot verify waveform identity across
architectures or recompute receiver decisions. Negative scientific
results must remain valid receipts. The longest payload in each group
is measured first. Low-SNR recovery work can vary across seeds.

<!-- measured: submit.py writes this part -->
Measured peak RSS 28 MiB and 2 s for the longest task measured, on GitHub's hosted arm64 runner: 5 of 79 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52639966679)).
<!-- /measured -->
