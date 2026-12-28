# sindri-completion-arm64
## Memory and time

<!-- measured: submit.py writes this part -->
Measured peak RSS 33.1 MiB and 0.6 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 896 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52261382579)).
<!-- /measured -->

## Question and coverage

How widely do I16 (truncated completion) and I15 (phase reversal, wrong release or false end) reproduce on the public receiver before any fix? Offline, synthetic PCM only. The source pin is in submission.json. No receiver edits. The build adds block logging to the serial test driver and compiles a second transmitter with include_eom disabled.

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

For each compare the full message, valid half-length transmission, serial-only marker-free short transmission, and cuts at 57% and 85% of nominal signal duration. Cross full and both cuts with abrupt inversion, a 50 ms approximate phase ramp using a quarter-carrier delay, and an amplitude-only dip. The two special controls use the known turn and cut positions in task.py. A cut in padding can still recover the full message. Require comparison with transmitted bytes. Fractions are not guaranteed block boundaries. Do not infer that the marker was removed from the cut position alone.

## Reproduce and verify

Run build.sh with OUT set to an absolute directory, unpack the ZIP and chmod +x the seven programs listed in job.yaml. In the unpacked directory run

    mkdir -p out work
    python3 -I task.py --task-id check --seed 6530101 --attempt-dir out --work-dir work
    python3 -I verify.py --task-id check --seed 6530101 --attempt-dir out --exit 0

Use fresh directories for each id and seed in job.yaml. The verifier regenerates transmitted truth, checks the arm set, sample positions, block sizes, byte counts and scores, and requires the smoke payload and concatenated blocks exactly. It cannot independently replay native DSP on the controller. Retain all adverse measurements.

## Analysis contract

Report per mode, condition, arm and path, keeping special controls separate. For each endpoint count seeds with any event once over verified seeds, list failed or missing cells separately. Give two-sided 95% Wilson intervals and the one-sided exact 95% zero-event upper bound 1-0.05^(1/n). List failing IDs and PCM digests. Compare exact accepted deliveries lost versus paired full and same-cut controls. Count overlaps once in unions. Do not combine paths as independent observations.

Serial ok is final API success. Tabulate shortened successful prefixes separately from corrupt successes, strict EOM successes, and rejected partial bytes. For C and D use tools/air.py mode-matched EOM as a proxy only, retain every returned burst, quality or sync, and count EOM even when the mode mismatches. Compare each serial block with the corresponding truth slice at the cumulative offset, count passing wrong blocks among the first early blocks before finish, and report LAST and block EOM independently. Inspect contiguous complemented spans using hex. Inverted-byte counts alone do not prove polarity. Wrong EOM outputs are candidates for false markers. Trace fallback separately on follow-up replay where needed. Internal fallback is not exposed by these public CLI results and ended-early does not identify it. C/D do not expose equivalent serial block callbacks. Do not score unavailable observations as passes.
