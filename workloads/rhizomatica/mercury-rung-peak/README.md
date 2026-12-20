# Mercury Pi 4 resource measurement

Use the [sweep build, controls and verifier](../mercury-rung-sweep/README.md).
This separate submission shares its bundle and needs its own registry review.
Check from the runner checkout with
`python3 -B provision/general_job.py check workloads/rhizomatica/mercury-rung-peak/job.yaml`.

Run through the approved general runner before requesting the matrix. One
board qualifies on the reference and negative control. The runner then
runs `datac1.ccir-flutter.s01` and `datac17.ccir-flutter.s01` with the same
arguments as the full sweep. Each runs 100 trials per integer S/N point from
−5 through +20 dB with seed 1. These were the two slowest cases in the
seed 1 native comparison on an i5-8600 (545 and 521 CPU seconds respectively).
There is no soak.

Each task has a 480 MiB process cap, requires 690 MiB available at admission
and uses the runner's maximum timeout of 3,600 s. Record process-tree peak
RSS, elapsed time and returned file sizes for each flutter task. Scratch
consists of the growing output and exit file. Include the ZIP and expanded
sizes in the board budget. Check both results against the sweep's 128 MiB
process cap, 1 MiB scratch and 3,600 s timeout before requesting the full run.
If the reference differs, retain the attempt for review and stop.
