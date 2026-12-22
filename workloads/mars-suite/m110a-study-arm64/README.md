# M110A on ARM64 · public receivers

## Question and scope

Does the short-interleaver equalizer improve delivery without additional live failures? This part of the [four-core study](../m110a-study/) covers mARScom recording MF, real-time ML and KG7HF file KF and paced KL on all 13,145 non-Brain transmissions. Every assigned stock profile includes all 4,752 historical cases on this architecture. See the [protocol](../m110a-study/PROTOCOL.md) for the complete matrix, controls and comparison boundaries. Offline primary only.

## Reproduce one task

[Schema v2 manifest](job.yaml) · Raspberry Pi OS Lite 64-bit Trixie and CPython 3.13 · NumPy 2.2.6 · mARScom-modem `5c4f4722a19e0683be2f62ba05fc14476335211d` · [all build pins](../m110a-study/pins.json).

Build the [public package](../m110a-study/README.md#reproducible-build). This package has no licensed reference executable. Set `JOB=m110a-study-arm64` and use the [exact local commands](../m110a-study/README.md#local-qualification) with a fresh attempt and scratch directory. The ZIP SHA-256 must be `9cdd1a5393ae39b6360a79f9868587daf9b758095e63dbb80a20f5e5520282bd`.

The Dockerfile now invokes [public_jobs.py](../m110a-study/public_jobs.py). To verify both public ZIPs from the toolchain environment with the full checkout mounted, use `python3 -I "$STUDY/public_jobs.py" "$PUBLIC" --audit /work/archive/110a-matrix-extension` where `PUBLIC` contains the two ZIPs. The public manifests and the counts below supersede the earlier public task table. The common packer counts recipes before partitioning. Its standalone audit and original aggregate reader assume one task per recipe and cannot verify this revision.

## Verify the result

Use `qualification` with seed `990001` and the common 2400S fixture. All four stock profiles plus short MF and ML must deliver the full 64 bytes. Verify mode, end condition and the short path markers. The negative controls include a changed clock trace and an unexpected decoder option. The verifier recomputes outcomes from `input.json`, `observations.jsonl` and `receipt.sha256` plus the task exit code. Keep the runner metrics and raw receipts private. A valid channel miss is an observation. Corrupted evidence fails verification.

For the [A-150S incident](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7958439986), ML can report a file activation when it falls back to a whole recording. The scorer keeps this evidence and its byte result. A file marker alone cannot establish live activation. Fallback disqualifies timely delivery. Impossible marker counts, paths and mode geometry fail validation. Run `python3 -I test_activation.py` in the common study directory for offline checks.

For [panel D white noise](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7969511902), the [AWGN preset](https://github.com/Alex-Pennington/mARScom-modem/blob/5c4f4722a19e0683be2f62ba05fc14476335211d/third_party/m110-modem/m110d_chan/main.cpp#L88) uses [one implicit unity path](https://github.com/Alex-Pennington/mARScom-modem/blob/5c4f4722a19e0683be2f62ba05fc14476335211d/third_party/m110-modem/src/channel/appe_channel.h#L291). The simulator [reports the explicit count](https://github.com/Alex-Pennington/mARScom-modem/blob/5c4f4722a19e0683be2f62ba05fc14476335211d/third_party/m110-modem/m110d_chan/main.cpp#L377). The verifier requires `awgn` with `paths=0` for white noise and `custom` with `paths=2` for fading.

After [local qualification](../m110a-study/README.md#local-qualification), use `python3 -I "$REPO/workloads/mars-suite/m110a-study/test_channels.py" "$D/code" "$D/channels"` on the matching native host. This separate offline test runs the worker and verifier on every simulator and condition pair, including both public transmitters at the first reported white noise setting. It also checks rejection of modified metadata after recomputing the receipt checksums. Add `--check-only` to recheck those saved local receipts.

## Scale and recover

26,619 primary tasks plus qualification cover 13,145 inputs and 216,170 study observations. One CPU, 640 MiB minimum available memory before staging, 512 MiB process-tree RSS ceiling, 320 MiB scratch, approximately 1,000 seconds per task, 3,600 second ceiling and at most 8 MiB returned. These are planning estimates and limits. The native executables are static. DTE requires the Pi’s isolated loopback class. No RF, remote service or worker download is needed.

We measured a peak of 377.1 MiB RSS on a Linux ARM64 guest with a synthetic 75L clean input of 512 bytes. The diagnostic let the paced KG7HF receiver finish under emulation by extending only its local wait. It does not establish native Pi timing. The [memory checks](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/36#issuecomment-7949358926) sampled the worker, harness and child processes together. The 512 MiB limit leaves 134.9 MiB above this sample. The maximum across the full matrix is unknown.

The [operator](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7958704693) measured 3,499 seconds for a successful Pi task. [The new partition](../m110a-study/parts.py) divides each of the 6,737 recipes with 26 observations into three independent tasks of 8, 8 and 10. Each part renders the full input with the original seed. The first keeps the primary stock and short comparison together. No audio or receiver state is divided. Repeated rendering adds work and does not guarantee a duration on a particular worker.

The base ID is the lower-case panel letter and its four-digit zero-based index in [the common ledger](../m110a-study/plan.py). Split tasks add `-a`, `-b` or `-c`, for example `h0434-c` with seed 60000. Unsplit IDs and `qualification` stay unchanged. The seed comes from that row. Panel indices can have gaps in the public subset. A retry preserves the task, input digests, seeds and bundle in a fresh directory. Review each task with its matching verifier. A comparison across parts requires matching payload, clean recording, master WAV, PCM and receiver input hashes. Keep incomplete pairs pending. Count identical outcomes once and flag conflicting outcomes for review. Keep receipts from different revisions separate. The cluster team owns distribution and recovery.
