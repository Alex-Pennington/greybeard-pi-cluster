# sindri-viterbi-ring-arm64

Does the #84 survivor ring preserve decisions and reduce ARM64 cost?

Panels 0-11 repeat the public transcript and four 40-repeat benchmarks on exclusive boards in ABBA or BAAB order. Verify both 257285-byte digests and all four known checksums. Report median paired reduction (one minus ring time divided by base time) separately per depth and length. No speed claim if the paired confidence interval includes zero.

Panels 12-79 compare whole and streaming output on the same synthetic WAV in opposite orders for each of 34 cases. All 13 modes get clean and Gaussian noise trials, plus four short modes under Poor and Moderate fading. Gaussian noise uses Python's generator instead of NumPy, so this is an independent panel. Compare CPU seconds by path separately from kernel timing. Verify both payloads, lengths, exact flags against the transmitted bytes, reports, block lines and status across builds. Require clean recovery. Investigate any rejected pair before drawing conclusions. The task groups measure kernel panel/0, clean 75L panel/16, noisy 75L panel/18, and fading panel/64 (first of its distinct code path). The two 75L panels exercise the longest waveform mode and use the unchanged paired input. Re-measure on hosted ARM64; do not infer end-to-end memory or runtime from the kernel benchmark. Check the longest measurements against resources before review. Reordered cases are timing repeats, not independent channel draws.

## Reproduce panel zero

From the job folder on Linux with Git, GCC C++, patch and Python 3. The build fetches only the pinned public mARScom-modem source in submission.json. Workers run offline on synthetic data.

```sh
export OUT=$(mktemp -d)
bash build.sh
cd "$OUT"
unzip -q *.zip
chmod +x rx-* bench-* property-* tx channel
mkdir out work
python3 -I task.py --task-id panel/0 --seed 0 --attempt-dir out --work-dir work
python3 -I verify.py --task-id panel/0 --seed 0 --attempt-dir out --exit 0
```

## Memory and time

<!-- measured: submit.py writes this part -->
Measured peak RSS 199.4 MiB and 18.8 s for the longest task measured, on GitHub's hosted arm64 runner: 4 of 80 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52024441247)).
<!-- /measured -->
