# Tyr modem issue 85 on ARM64

Does opt-in buffered acquisition improve recovery on the current modem without losing correct deliveries or introducing false completions? Synthetic, offline, one primary run. This is a comparison against mARScom-modem 8441166b4dd64f29d19ceba52734959649945981. The older Sindri study used different receiver sources. Historical recovery counts are context only.

## Source and controls

The local copies of tests/sindri/85/paired.cpp and current.patch are from mARScom-modem cdab4c6c0a2fe6ecba311b61937d9d4733a50b28. Patch SHA-256 is 9ce9cde323f7ea070cba540ceb10ff4e363904b2663cebc8c12f478e7ca78a8c. Build the unpatched Appendix C receiver first. Rebuild all its objects with that patch alone. The probes CLI sets the supplied enum in the caller. adapt.py substitutes a full event reporter for the fixture scorer and exposes following mode and trial count. The same generated panel source builds against both versions. No historical receiver overlay or channel edits. GCC C++17, O2, contraction off. Observation wrappers, one-worker limits, byte reconstruction and CLI parsing derive from the earlier Sindri completion and probe jobs in this repository. The two worker limits select existing serial branches.

## Tasks and interpretation

* 99 profile tasks follow tools/air.py at 3 kHz. Each sends 64 seeded bytes and checks both whole-file and streaming delivery against truth. The 13 serial and 55 Appendix D controls share their unchanged executables between revisions because neither links Appendix C. These are coverage controls only. All 31 Appendix C profiles run stock, patched default and patched probes on the same audio, also with genuine eight-byte messages and half captures. Require exact clean complete messages and identical reports between builds for each path, including matching cut behavior. Inspect any clean cut reports separately, since cutting a long padded capture can leave a complete message.
* 21 pair tasks use the public seven cells with the original seed starts and two new offsets of 21 and 22 million. Each covers 12 seeds with ordinary and embedded-marker payloads, 6400S first. These yield 216 trials each for 3200S and 6400S following bursts, and 72 truncated decoys. SNR 24/27/30, 27/30/33 and 24 dB respectively. The channel is Poor with continuous fading for real pairs.
* 31 grid tasks vary the following profile across every Appendix C interleaver at 30 dB, four new seeds and two payload variants each. This is a small sensitivity check, insufficient to establish an improvement in every cell. The grid uses the fixture's continuous_ label for all profiles, with the requested mode determined by the task ID.

The verifier checks the task, seed, byte counts, execution evidence, payload truth and exact smoke result. It reconstructs the first payload using MT19937 and checks the 64 bytes of A5 for valid following trials. A report starting before join minus 480 samples belongs to the first interval. The verifier checks matching audio fingerprints, the complete arm order, output boundaries and aggregates. An accepted panel is a valid measurement even when the effect is adverse. Its traces retain all events including unclean results. At least one exact first decode per arm per panel is required as a positive control. Qualification cases include a changed payload, a wrong task and a changed recovery total.

## End report requested

Please report accepted counts by group, all failures, profile coverage and any clean cut reports. Sum panel summary fields separately for pair batch 0 and pooled fresh batches by following rate or decoy, then separately for the grid by mode and overall. Array order is unmodified main, patched default, direct, probes. Count a recovery only with correct mode, bit length, EOM, exact bytes and clean status. Report gains and paired losses, all first/default changes, new false EOM events (including unclean ones), extra clean, wrong accepts and decoy changes. Identify task IDs and seeds of adverse changes. Report CPU totals and maxima separately by arm and family. cpu_us sums process clock microseconds inside decode_audio and worst_us holds the largest per arm. Fixed order, no timing threshold. One board per task for timing. RAM and scratch limits include the longest control profiles. Each process runs synchronously. An execution error must fail the task.

A positive result needs a gain over direct and stock on the primary and fresh 3200S panels, no paired losses, default or first changes, new incorrect accepts, false completions or decoy regressions. Check all cells before drawing conclusions. Record shared defects separately. No RF, real-time or interoperability claim.

## Reproduce from unpacked bundle

```sh
mkdir -p out work
python3 -I task.py --task-id profile/C3200VL --seed 8500018 --attempt-dir out --work-dir work
python3 -I verify.py --task-id profile/C3200VL --seed 8500018 --attempt-dir out --exit 0
```

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 158.6 MiB and 52.1 s for the longest task measured, on GitHub's hosted arm64 runner: 6 of 151 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52280523739)).
<!-- /measured -->
