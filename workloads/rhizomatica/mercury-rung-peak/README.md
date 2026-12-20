# Mercury Pi 4 resource measurement

Use the [sweep build, controls and verifier](../mercury-rung-sweep/README.md).
This separate submission shares its bundle and needs its own registry review.
Check from the runner checkout with
`python3 -B provision/general_job.py check workloads/rhizomatica/mercury-rung-peak/job.yaml`.

Run through the approved general runner before requesting the matrix. One
board qualifies on the reference and negative control. One assignment then
runs `qam64c2.ccir-poor.s01` with 100 trials per point from −5 through +20 dB.
The runner may reuse the qualifying board. No more than two boards are needed
for a successful first pass. There is no soak.

Record the worker's process-tree peak RSS, elapsed time and returned file sizes
for the heavy assignment. Scratch consists of the growing output and exit file.
Include the ZIP and expanded sizes in the board budget. The measurement ceiling
is 640 MiB, with 700 MiB available at admission. Review the result against the
sweep's 128 MiB process cap, 1 MiB scratch and 3,600 s timeout before requesting
the full run. If the reference differs, retain the attempt for review and stop.
