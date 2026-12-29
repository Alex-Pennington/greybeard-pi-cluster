# 150S stream gain validation on ARM64

Does doubling the complex input to the tracking DFE after pretraining
reduce wrong accepted 150S streams without damaging correct messages?

[Preliminary experiment and source](https://github.com/Alex-Pennington/mARScom-modem/blob/72968ff82a6b89bee603ba4fd01e2350adfff01f/tests/sindri/90/stream807-results.md).
On Linux x86_64 the four discovery payloads gave three accepted gains,
and four held-out payloads gave one (32 errors cleared), with no exact
loss, new errors or remaining wrong passing records. One fresh discordant
pair gives p = 1 on the two-sided sign test. This requires replication.

## Comparison

Build the pinned modem 8441166b4dd64f29d19ceba52734959649945981.
observe.py adds the same evidence traces and auxiliary thread limits
to both builds. The trial alone scales all 150S complex data and probes
entering the streaming DFE by two, leaving pretraining, file decoding
and quality thresholds unchanged. It copies the growing vector each
call for this test. Measure CPU and memory before considering integration.

Smoke checks a known two-bit error. Eight rep tasks replicate 8030101–104
then 8070101–104. The primary comparison uses 24 new independent seeds
8080101–124, eight each at Gaussian sigma 28000, 30000 and 32000 counts.
Transmit 240 deterministic bytes. On each seed test intact, locally
noisy and matched clean input. At 48 kHz the interval [254400,283200)
uses the same RMS as the rounded 0.16 times clipped noisy mixture.
The tested mixture itself is scaled before quantization. The matched
clean twin scales only clean signal. Noise RNG seed is payload seed plus
9000000. Each input goes through both builds, serially, with 480-sample
chunks. No external files, RF, live timing or interoperability claim.

Require all 33 tasks verified. Count stock and trial accepted exacts,
matched gains and losses, bit errors and newly wrong bits, wrong accepts
and wrong passing blocks by arm and cohort. Require at least one fresh
noisy accepted gain, zero losses, new errors, wrong accepts or passing
wrong records under trial, and exact accepted intact and pure controls.
Report a two-sided paired sign test for fresh noise only. Do not count
related arms as independent. Unexpected marker, fallback, record shape
or missing task fails coverage. A negative result with complete evidence
is valid. Compare process CPU by path and maximum worker peak KiB (larger
of parent and largest child, not simultaneous RAM). No automatic adoption.

## Reproduce one task

From this folder on Linux ARM64 with Git, Bash, GNU sed, GCC with C++17,
Python 3.12 and unzip, use a private temporary location.

```sh
d=$(mktemp -d)
OUT="$d" bash build.sh
cd "$d"
unzip -q sindri-150s-gain-arm64.zip
chmod +x rx trial tx
mkdir out work
python3 -I task.py --task-id rep/0 --seed 8030101 --attempt-dir out --work-dir work
python3 -I verify.py --task-id rep/0 --seed 8030101 --attempt-dir out --exit 0
```

Expect exit zero and three matched observations. The verifier regenerates
truth and the waveforms from returned synthetic TX, checks digests,
replays the Viterbi decisions, checks the first marker at 1920 and
recomputes all 22 record gates and paired scores. It cannot independently
rerun TX, the analog front end or file decode. Keep receipts private.
The task uses a 420 s alarm, 60 s per child and a 480 s external budget.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 54.1 MiB and 4.8 s for the longest task measured, on GitHub's hosted arm64 runner: 2 of 33 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52484725354)).
<!-- /measured -->
