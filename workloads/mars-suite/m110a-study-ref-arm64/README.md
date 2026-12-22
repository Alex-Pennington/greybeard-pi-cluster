# M110A on ARM64 · licensed reference

## Question and scope

Does the short-interleaver equalizer improve delivery without additional live failures? This part of the [four-core study](../m110a-study/) covers Brain Core BF and BL on all 18,169 inputs plus MF, ML, KF and KL on the 5,024 Brain transmissions. Every assigned stock profile includes all 4,752 historical cases on this architecture. See the [protocol](../m110a-study/PROTOCOL.md) for the complete matrix, controls and comparison boundaries. Offline primary only.

## Reproduce one task

[Schema v2 manifest](job.yaml) · Raspberry Pi OS Lite 64-bit Trixie and CPython 3.13 · NumPy 2.2.6 · mARScom-modem `5c4f4722a19e0683be2f62ba05fc14476335211d` · [all build pins](../m110a-study/pins.json).

Build the [authorized reference package](../m110a-study/README.md#reference-build-for-authorized-systems) with provider `cm110s-linux-qt-compat-v1`. Keep the provider and all resulting artifacts private. The reference is a Linux compatibility build. Set `JOB=m110a-study-ref-arm64` and use the [exact local commands](../m110a-study/README.md#local-qualification) with a fresh attempt and scratch directory. The ZIP SHA-256 must be `36fd373e56602214978f0a1579009fcc8bcff4cfda04e2dce7566d13b1e0e81c`.

## Verify the result

Use `qualification` with seed `990001` and the common 2400S fixture. BF and BL must each deliver the complete 64-byte payload with the correct EOM. The reference TX must emit 13,440 native samples with its pinned SHA-256. The negative controls include a missing callback. The verifier recomputes outcomes from `input.json`, `observations.jsonl` and `receipt.sha256` plus the task exit code. Keep the runner metrics and raw receipts private. A valid channel miss is an observation. Corrupted evidence fails verification.

## Scale and recover

18,169 primary tasks plus qualification, giving 80,402 study observations. One CPU, 576 MiB peak RAM allowance, 320 MiB scratch, approximately 420 seconds per task, 3,600 second ceiling and at most 8 MiB returned. These are planning estimates and limits. Local DTE needs isolated loopback. No RF, remote service or worker download is needed.

A task ID is the lower-case panel letter and its four-digit zero-based index in [the common ledger](../m110a-study/plan.py). The seed comes from that row. Panel indices can have gaps in the public subset. A retry preserves the task, input digests, seeds and bundle in a fresh directory. [Review](../m110a-study/PROTOCOL.md#analysis) counts identical outcomes once, separates invalid and absent attempts, and holds conflicting decisions for review. The cluster team owns distribution and recovery.
