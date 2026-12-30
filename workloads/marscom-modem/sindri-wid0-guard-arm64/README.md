# WID 0 short · first-pass agreement before restoring a word

Can a guarded phase comparison preserve otherwise lost exact messages
without changing other incomplete or wrong results? One offline ARM64
primary. No RF or production change. This differs from the unconditional
flat receiver in #102.

[Public source, baseline and preliminary screen](https://github.com/Alex-Pennington/mARScom-modem/blob/84c6346579bcbc09f3bd9ebd0539ff409c6552ed/tests/wid0_integrity/guard604ew-results.md).
The build checks the m110d tree and compiles a temporary paired probe
with C++17 and finger factor 2. It runs stock then guarded on one synthetic
waveform. For 40-bit short words, restore the initial word only on a
nonweak disagreement without a changed recovery decision, with a flat
score advantage above 1e-9 and all flat bits matching the initial word.
No seed or truth enters the receiver.

## Frozen decision

Keep all 60 task IDs separate. First reproduce the Linux x86_64 GCC
14.2 screen. Smoke must be exact at 352 bits on both. repro0 through
repro8 follow the public CASES list. Require 3/9 to 4/9 exact, only
repro1 missing to exact at 384, identical incomplete 5 bytes on repro3,
four unchanged wrongs (repro0, 2, 5, 7) and three retained exacts.
Both null-repro controls must be empty. Local summed receiver CPU
was 17.53 to 20.56 seconds, peak process RSS 15300 KiB.

Fresh seeds 34126401 through 34126416 each have two dual-path signals
at -3 and +8 dB and one filtered noise input. Half a millisecond delay,
+6 dB second path, 300 to 2700 Hz. Alternate signed 75 Hz and 20 ppm.
Use real-first then imaginary-first random draws in pairs of seeds.
Require at least one fresh exact gain. Reject any exact or delivery
loss, new or changed wrong, changed retained fragment, or noise output.
Compare acquisition, WID, endpoint, blocks, length and digest within
each pair. Separate architecture discrepancies. Missing receipts or
unreproduced controls are inconclusive. Report transitions by seed,
both CPU and wall times in ns and cumulative peak process RSS in KiB.
Levels share seeds. A selected repair alone cannot establish benefit.

## Reproduce on ARM64 Linux

Use Git, GCC, Python 3.13 and unzip. From this directory run

~~~sh
D=$(mktemp -d)
OUT="$D" bash build.sh
cd "$D"
unzip -q sindri-wid0-guard-arm64.zip
mkdir out work
python3 -I task.py repro1 4802604 out work
python3 -I verify.py repro1 4802604 out 0
~~~

The verifier checks task, seed, truth digest, receiver fields and costs,
recomputes exact, wrong or missing from the metadata and demands the
clean smoke answer. It cannot independently decode the signal or verify
cross-platform waveform equality. Negative outcomes are valid receipts.
Longest payload per group first. Low-SNR costs can vary.

<!-- measured: submit.py writes this part -->
Measured peak RSS 27.8 MiB and 2 s for the longest task measured, on GitHub's hosted arm64 runner: 5 of 60 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52786031670)).
<!-- /measured -->
