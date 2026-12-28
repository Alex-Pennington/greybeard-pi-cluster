# sindri-completion-arm64
## Memory and time

<!-- measured: submit.py writes this part -->
Measured peak RSS 196.8 MiB and 55.0 s for the longest task measured, on GitHub's hosted arm64 runner: 6 of 896 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52268462415)).
<!-- /measured -->

The six groups start with check, fade/75L/0, marked/150L/0, fade/C3200VL/0,
fade/D0L/0 and fade/D12L/0. Hosted ARM64 measurement covers each first task,
including its children, and tests the verifier. These are sizing samples.
Other seeds can take longer. No measurement on the hosted runner counts
as a Pi result.

The native build sets workers to one in m75_parallel.h and appd_rx.h.
observe.py stops the build if either original expression is missing or
ambiguous. This runs the existing serial branch of each search. All
transmitters and receivers run synchronously, one process at a time.
The per-call cap is 210 seconds or the remaining time to a shared
3,300-second monotonic deadline, whichever is smaller. An alarm at 3,360
seconds covers Python processing too, leaving 240 seconds before the
slot limit. A timeout is a failed task. Never count it as a decode miss.

Local sizing used separate seed-1 tasks on Linux x86_64. Sample the
Python task and its direct child via /proc/PID/status every 25 ms, sum
VmRSS at each sample and take the maximum. Each sampled process had one
thread. Elapsed seconds use a monotonic clock. Sampling can miss short
peaks and double count shared pages. Use the hosted run for ARM64 limits.

| Task | Sampled peak MiB | Seconds |
|---|---:|---:|
| fade/75L/1 | 187.09 | 94.28 |
| marked/150L/1 | 66.5 | 19.89 |
| fade/C3200VL/1 | 26.79 | 28.15 |
| fade/D0L/1 | 47.31 | 70.49 |
| fade/D12L/1 | 45.81 | 59.61 |

The request reserves 320 MiB for execution plus 64 MiB of scratch.
The 900-second estimate allows about 1.5 times the longest local sample
after multiplying by six for Pi sizing. This is a planning allowance,
subject to the hosted ARM64 checks and actual board receipts.

Hosted ARM64 sizing from the linked run covers each task and its children.

| First task | Peak MiB | Seconds |
|---|---:|---:|
| check | 35.9 | 1.1 |
| fade/75L/0 | 196.8 | 55 |
| marked/150L/0 | 76.5 | 13.4 |
| fade/C3200VL/0 | 35.8 | 24.3 |
| fade/D0L/0 | 57.3 | 48.7 |
| fade/D12L/0 | 55.9 | 42.8 |

## Question and coverage

How widely do I16 (truncated completion) and I15 (phase reversal, wrong release or false end) reproduce on the public receiver before any fix? Offline, synthetic PCM only. The source pin is in submission.json. The build instruments temporary copies only. It logs serial block bytes, explicit marker flags, stream fallback entry, native payload checksums and C/D receiver summaries. It fixes the worker counts at one and compiles a second serial transmitter with include_eom disabled. The decisions and receiver thresholds are unchanged.

The grid in common.py follows tools/air.py at that pin (99 rows, both file and streaming, no forced receive mode).

| Family | Rates or WIDs | Interleavers |
|---|---|---|
| Shared 110A/B/D serial | 75,150,300,600,1200,2400 | S,L |
| Serial | 4800 | S |
| Appendix C | 3200,4800,6400,8000,9600 | US,VS,S,M,L,VL |
| Appendix C | 12800 | US |
| Appendix D | WID 0 | S,M,L |
| Appendix D | WID 1 through 13 | US,S,M,L |

896 tasks including one known-answer check, two marked 150L controls (6510101–2), two clipped 1200S controls (6530101–2), and 891 independent ordinary payloads. Each grid row gets three fixed seeds per condition (clean, additive Gaussian noise sigma 900 PCM units, or a 2 ms sinusoidally varying echo). Treat each seed as one paired trial. These are screening data, not estimates of field prevalence.

For each compare the full message, valid half-length transmission, serial-only marker-free short transmission, and cuts at 57% and 85% of nominal signal duration. Cross full and both cuts with abrupt inversion, a 50 ms approximate phase ramp using a quarter-carrier delay, and an amplitude-only dip. The two special controls use the known turn and cut positions in common.py. A cut in padding can still recover the full message. Require comparison with transmitted bytes. Fractions are not guaranteed block boundaries. Do not infer that the marker was removed from the cut position alone.

## Reproduce and verify

Run build.sh with OUT set to an absolute directory, unpack the ZIP and chmod +x the seven programs listed in job.yaml. In the unpacked directory run

    mkdir -p out work
    python3 -I task.py --task-id check --seed 6530101 --attempt-dir out --work-dir work
    python3 -I verify.py --task-id check --seed 6530101 --attempt-dir out --exit 0

Use fresh directories for each ID and seed in job.yaml. Every task first
requires exact marked delivery of its first 32 seeded bytes through both
paths of a clean family control (1200S, C3200S or D1S). This witness does
not enter any study denominator. A native C/D summary must also match
the path, input frame count and number of returned events on each arm.
An observed zero-event stream is different from missing tool output.

The verifier regenerates truth, arm membership and cuts. It compares
whole and stream payloads with driver byte counts and hashes for serial,
reassembles block data and requires agreement with the driver's own
concatenation digest, length and equality flag. An independently logged
block mismatch remains evidence. It checks common PCM prefixes, each
cut against the matching uncut segments and the digest of the required
silent suffix. The special marked late cut physically removes the suffix.
A canonical digest binds the metadata, PCM and native summaries to the
seed and arm. This checks internal consistency, not authenticity. The
controller cannot regenerate native PCM or prove a waveform from hashes
alone. Replay discrepancies from the pinned source before drawing conclusions.

The qualification suite includes real smoke and ordinary A/C/D controls.
It rejects empty fabricated output, missing native evidence or arms,
a payload from a different seed even with recalculated scores, damaged
blocks, changed cuts, substituted PCM digests and invalid controls.
Retain evidenced decoder failures and wrong deliveries.

## Analysis contract

Report per mode, condition, arm and path, keeping special controls separate. For each endpoint count seeds with any event once over verified seeds, list failed or missing cells separately. Give two-sided 95% Wilson intervals and the one-sided exact 95% zero-event upper bound 1-0.05^(1/n). List failing IDs and PCM digests. Compare exact accepted deliveries lost versus paired full and same-cut controls. Count overlaps once in unions. Do not combine paths as independent observations.

Serial ok is final API success. Tabulate shortened successful prefixes separately from corrupt successes, strict EOM successes, and rejected partial bytes. For C and D use tools/air.py mode-matched EOM as a proxy only, retain every returned burst, quality or sync, and count EOM even when the mode mismatches. Compare each serial block with the corresponding truth slice at the cumulative offset, count passing wrong blocks among the first early blocks before finish, and report LAST and block EOM independently. Inspect contiguous complemented spans using hex. Inverted-byte counts alone do not prove polarity. Wrong EOM outputs are candidates for false markers. Report I16 first. Distinguish a passing LAST without an explicit marker from an incorrect explicit marker under I15. The sequence flag records native serial marker detection, while eom can include heuristic detection. Report legacy padding extensions separately. Exclude fallback from live success. The serial fallback counter records entry only and ended-early cannot prove on-time delivery. These are unpaced tests. C/D do not expose equivalent serial block callbacks. Do not score unavailable observations as passes.
