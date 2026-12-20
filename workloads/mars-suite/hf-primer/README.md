# HF primer | Paired BPSK equaliser trials

## Question and scope

Can the cluster reproduce the error counts of a fixed HF channel simulation across boards and over time? How often does one filter correct a bit the other misses? The scientific baseline is HF_Channel_Equalisation_Primer.pdf, December 2026, §§4.2–4.3 and §12, Figure 4 and Table 8, pp. 22–23. Version 1 covers the three tabulated points. The added replications and soak policy are project proposals.

Use independent equiprobable BPSK symbols, real white Gaussian noise and the printed h = [0.868, 0.434, −0.241] at consecutive symbol lags. Keep the rounded energy 0.999861. Do not convert Figure 1’s physical delays into new sample indices. The known static channel isolates inter-symbol interference. Exclude time variation, Watterson, coding, modem conformance, RF and device access.

For each Es/N0 of 10, 16 and 20 dB use variance 0.5 × 10^(−dB/10). Compare the main-tap slicer, seven-tap least-squares zero forcing (ZF) and seven-tap minimum mean-square error (MMSE) on identical received samples. H is 9 × 7 with shifted channel columns. Use target row 3 counting from zero. Solve with the pseudoinverse for ZF and add the real noise variance to the Gram diagonal for MMSE. At 10 dB the variance is 0.05.

## Reproduce one task

Use [the pinned application source](https://github.com/Alex-Pennington/mARScom-modem/tree/fb969a592cc7356f8a230531a66c4708e5ac0143/experiments/hf-primer) on Trixie ARM64 with CPython 3.13.5 and NumPy 2.2.4. No compiled project binaries. All inputs are generated offline.

```sh
git clone -b workload/hf-primer-soak https://github.com/Alex-Pennington/mARScom-modem.git application
cd application
git checkout --detach fb969a592cc7356f8a230531a66c4708e5ac0143
cd experiments/hf-primer
/usr/bin/python3 -I reference.py > ../reference.json
cmp expected.json ../reference.json
/usr/bin/python3 -I build.py
sha256sum ../worker.zip
out=$(mktemp -d)
/usr/bin/python3 -I trial.py 10 20261218 "$out"
/usr/bin/python3 -I verify.py 10 20261218 "$out" 0
```

The worker ZIP must hash to 434631ca61e2c250164eef8655d23f925f47a98bc1febc9a791c7c15bd5d0a24. Run from the extracted bundle root in production. Only result.json goes in the fresh attempt directory. No external scratch files.

Use PCG64 seed 20261218 + 1000i + j with i = 0,1,2 in ascending SNR order and j = 0…31. Draw 200,008 symbols followed by 200,010 standard normals. Score exactly 200,000 symbols starting at index 5, raw at 5 and filtered at 8. Guard symbols supply the full nine-sample response. The primer gives a base seed but leaves the random generator and edge handling open. Its rounded BERs are comparison points.

## Verify the result

Run bpsk/10db/20261218 first on two distinct boards sequentially. Both must exit 0 and produce this exact sorted JSON line with a final LF.

```json
{"bits": 200000, "db": 10, "mmse": 642, "mmse_only": 94, "raw": 9760, "seed": 20261218, "zf": 740, "zf_only": 192}
```

At 10 dB check every coefficient against the primer’s three-decimal vectors within 0.000501 absolute. The controller requires exact integer counts from a separate sliding-window and augmented least-squares implementation. The *_only counts are errors exclusive to that receiver. Require zf − mmse = zf_only − mmse_only. Reject missing, malformed, altered or misassigned results and nonzero exits. As a negative control change 642 to 643 and require verifier exit 1. Keep the receipt, result.json, pinned manifest, source, dependency versions and verifier decision for replay. Fixtures detect regressions, not adversarial workers.

## Scale and recover

96 unique tasks including smoke, 32 per SNR, 19.2 million scored bits per receiver. ID bpsk/<dB>db/<seed>. One CPU, estimated 3 seconds per trial, 160 MiB RAM cap, 8 MiB scratch, under 1 KiB expected output with 1 MiB cap, 120 seconds maximum and 320 MiB admission floor. Confirm NumPy availability, single-thread operation, runtime and memory on ARM64 before scaling. Use the general runner’s 1, 4, 16, eligible-board ramp. Preserve health checks.

Retry unchanged on a different board, at most three attempts under runner policy. Keep first verified receipt per ID per request. Reject incomplete coverage and conflicting results. Count smoke once. Report aggregate errors divided by bits per SNR, paired differences, retries and resource use. Separate scientific findings from repeatability. A filter losing a comparison is a valid outcome.

## Soak nomination

Request five idle passes at priority 100, behind higher-priority nominations, after a successful primary with this same manifest and explicit operator approval. Use the private controller soak file and a fresh request per pass. Yield to primary work at wave boundaries. Compare all 96 result.json files by task ID with the primary on each pass, excluding receipt metadata. Record retries, refusals, time and peak RSS separately. Stop after five passes or on a failed pass. Investigate any mismatch even if a retry succeeds. Preserve the original receipts, check software and hardware health and obtain operator review before resuming. The 480 repeat comparisons measure reproducibility. Count only the primary toward BER estimates.
