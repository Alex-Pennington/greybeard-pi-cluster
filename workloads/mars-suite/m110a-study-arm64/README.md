# M110A on ARM64 · public receivers

## Question and scope

Does the short-interleaver equalizer improve delivery without additional live failures? This part of the [four-core study](../m110a-study/) covers mARScom recording MF, real-time ML and KG7HF file KF and paced KL on all 13,145 non-Brain transmissions. Every assigned stock profile includes all 4,752 historical cases on this architecture. See the [protocol](../m110a-study/PROTOCOL.md) for the complete matrix, controls and comparison boundaries. Offline primary only.

## Reproduce one task

[Schema v2 manifest](job.yaml) · Raspberry Pi OS Lite 64-bit Trixie and CPython 3.13 · NumPy 2.2.6 · mARScom-modem `5c4f4722a19e0683be2f62ba05fc14476335211d` · [all build pins](../m110a-study/pins.json).

Build the [public package](../m110a-study/README.md#reproducible-build). This package has no licensed reference executable. Set `JOB=m110a-study-arm64` and use the [exact local commands](../m110a-study/README.md#local-qualification) with a fresh attempt and scratch directory. The ZIP SHA-256 must be `b888c921882925af9e6f59c14c498157a6d369e93d12d2b35d4d25284c2f9bae`.

## Verify the result

Use `qualification` with seed `990001` and the common 2400S fixture. All four stock profiles plus short MF and ML must deliver the full 64 bytes. Verify mode, end condition and the short path markers. The negative controls include a changed clock trace and an unexpected decoder option. The verifier recomputes outcomes from `input.json`, `observations.jsonl` and `receipt.sha256` plus the task exit code. Keep the runner metrics and raw receipts private. A valid channel miss is an observation. Corrupted evidence fails verification.

## Scale and recover

13,145 primary tasks plus qualification, giving 216,170 study observations. One CPU, 576 MiB peak RAM allowance, 320 MiB scratch, approximately 1000 seconds per task, 3,600 second ceiling and at most 8 MiB returned. These are planning estimates and limits. The native executables are static. Admission is pending the cluster team’s isolated loopback support for the ARM64 DTE. Do not run this declaration with unrestricted networking. No RF, remote service or worker download is needed.

A task ID is the lower-case panel letter and its four-digit zero-based index in [the common ledger](../m110a-study/plan.py). The seed comes from that row. Panel indices can have gaps in the public subset. A retry preserves the task, input digests, seeds and bundle in a fresh directory. [Review](../m110a-study/PROTOCOL.md#analysis) counts identical outcomes once, separates invalid and absent attempts, and holds conflicting decisions for review. Use the [canonical outcome digest](../m110a-study/PROTOCOL.md#comparing-repeat-passes) to compare verified passes of the same package. The cluster team owns distribution and recovery.
