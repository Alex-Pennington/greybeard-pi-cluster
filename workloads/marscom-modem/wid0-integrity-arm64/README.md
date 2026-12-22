# WID 0 integrity replay on arm64

Request one offline primary through the general runner after review. This target requires Linux aarch64. No RF, network, privileged access, repeats or soak. The paired workload uses the same ZIP on both architectures. No native executables ship in it.

Follow the [pinned build and verification guide](https://github.com/Alex-Pennington/mARScom-modem/tree/dca8e9586885960c457e2ebf9ec98e56e0521f5b/tests/wid0_integrity) and [frozen design](https://github.com/Alex-Pennington/mARScom-modem/blob/dca8e9586885960c457e2ebf9ec98e56e0521f5b/tests/wid0_integrity/PLAN.md). Use a clean x86_64 Debian build host with GCC 14.2 and glibc 2.41 for fixture preparation. Verify wid0.zip SHA-256 `19f1d746c41fefde737674bc56593ad99e2c27a4182d6e3af4c1f954baebf8bb` before staging. Never update a pin to work around a mismatch.

The known-answer task must deliver 432 correct bits in both receivers without a veto. Each of the 24 remaining tasks runs one seed across both interleavers and eight channel conditions. Retry only with identical parameters. Each worker uses one CPU, up to 256 MiB RSS and 128 MiB scratch. Expect roughly 12 seconds per group pending worker measurements, with a 180 second cutoff and at most 1 MiB of evidence. The checker recomputes the ordered record and rejects mismatches.

Please report the primary request ID, task counts, accepted receipts, input and output digests, missing or conflicting IDs, measured CPU, elapsed time and peak RSS. Return result.json by task ID through the usual private evidence route. Compare both verified exports with report.py. The pool checks first-pass decoding and final delivery accounting on fixed observations. The C++ frontend runs during fixture preparation. These are paired observations of one synthetic panel.
