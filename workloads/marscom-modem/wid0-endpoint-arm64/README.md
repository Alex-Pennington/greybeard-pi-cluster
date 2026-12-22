# WID 0 endpoint study on arm64

[Attested build 51035953241](https://github.com/Alex-Pennington/mARScom-modem/actions/runs/51035953241) · [Pinned source](https://github.com/Alex-Pennington/mARScom-modem/tree/cfe6fb9130ac96556e3358390fef26f396f9be6f/tests/wid0_integrity) · [Design, scoring and private export analysis](https://github.com/Alex-Pennington/mARScom-modem/blob/5aecb54b4ee1d018245d029f54ecff6ba612c144/tests/wid0_integrity/POOL_ENDPOINT.md)

Review only. After merge the submitting project requests a single primary on each target through the managed FIFO. No soak, repeat, network, RF, peripherals or privilege. No changes to the earlier #34 run. No workload here targets other project queues.

The native static receiver generates synthetic audio per seed, applies the channel and runs both stock factor 2 and predictive recovery. The primary research decision accepts a payload change only at the stock EOM bit. Keep stock defaults unchanged. This is paired offline simulation. All raw outputs stay out of Git.

Build from the source pin using the cluster workflow with the exact manifest build command in an empty OUT, SRC the checkout. Consume the attested wid0-endpoint-arm64 artifact, endpoint.zip SHA256 471774ac6a3cef2e616690ac6dc58bb9bed8a5c6d4baa63c8404fb772593c04c, receiver SHA256 febd4448e483bf2a0259ec6d8791c14d16495cd9e93a8825bb1843f9379c423b. Verify both before staging. No package downloads or runtime compilation. From the extracted bundle use an existing private empty attempt directory. Run:

    /usr/bin/python3 -I pool_worker.py smoke 4540999 aarch64 "$ATTEMPT"
    /usr/bin/python3 -I pool_verify.py smoke 4540999 aarch64 "$ATTEMPT" 0

Smoke requires an exact 432-bit known payload and correct end on both arms. Next, batch-0000 through batch-0707 each generate 16 independent pairs from the listed first seed, with final nine batches shared across targets for diagnostic agreement only. Each manifest has 709 tasks. Keep all task IDs and examples fixed. Pilot x86 batch-0000 is excluded from the primary statistic.

One CPU per task, 256 MiB peak, 384 MiB free floor, 128 MiB scratch, 1 MiB evidence, 1800 s timeout. Local x86 pilot used about 26 CPU seconds and 11 MiB receiver RSS for 16 paired cases. Estimate 240 s per native batch pending operator qualification. Please check first-task capacity before releasing the full queue. Return request IDs, accepted receipts, digests, missing/conflicting tasks, timing, RSS, discrepancies and private task exports. The integrity checker validates receipt consistency, not scientific outcomes.
