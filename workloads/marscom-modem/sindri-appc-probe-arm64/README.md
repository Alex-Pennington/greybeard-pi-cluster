# sindri-appc-probe-arm64

Does #85 improve clean exact following-burst recovery without adding incorrect accepts on ARM64?

Use the public current buffered receiver. Panels 0-6 repeat the published 3200 and 6400 sweeps and decoy control. Repeat the seven cells with 16 fresh disjoint seed ranges (+1000000 per batch). Each panel pairs 12 seeds, ordinary and earlier-marker payloads, and stock (-1), direct (0), probe (1). No timing claim.

Verify all 72 ordered records, burst consistency, wrong accepts and per-arm totals [clean exact second, wrong clean first, wrong clean second, extra clean]. The build applies payload_trace.patch to the pinned scorer only, emitting decoded first and second bytes, presence, bit lengths and EOM flags; it changes no decoder, policy, or waveform. The verifier computes following exactness from those bytes (64 bytes of 0xa5, 512 bits, EOM; no actual second payload in decoys); it recomputes first exactness with an independent standard mt19937 reconstruction of the exact transmitted first bytes and earlier-marker insertion. Task-reported exactness must match these independent checks for every panel. Clean is recorded as the receiver verdict, not inferred from exactness. A false-clean delivery is retained as adverse evidence, not treated as invalid merely because it is wrong.

For panels 0-6 the bundle includes the pinned public tests/sindri/85/expected.json. The verifier checks all three per-arm clean-exact following totals, all three wrong-clean-first totals, and direct-to-probe gain identities/count and no paired loss for each reference cell. Smoke additionally checks the original full decision fingerprint (3/5/15 exact seconds and one wrong first per arm). A reference discrepancy is a rejected receipt that requires investigation, not a decoder miss or an accepted result. Report the reference wrong firsts (the 3200 primary three cells include seven shared incorrect firsts); do not call them gains. Panels 7-118 have independent seeds with no requirement that their totals match the reference. Retain adverse observations on new seeds. Compare paired gains and losses by rate and SNR, resampling seeds with both payloads together. Any new wrong or extra clean accept, changed first decision, paired loss or decoy recovery blocks a clean validation claim. Report residual shared errors even if gains replicate. Qualification includes actual deterministic panel 0 and disjoint panel 7, rejected following-byte mutations with flags/totals unchanged, wrong task and missing receipt. The fresh panel is a verifier fixture, not an independent additional statistical observation.

## Cross-platform fixture

[First ARM64 run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52018389466) failed smoke with 6/8/20. The fading simulator passed two stateful Gaussian draws as constructor arguments. Explicit real-first draws locally reproduced the ARM decision fingerprint 5525ddf7633f9f5000e05a29247f6260e071ace027cd2f9db01e1370968ff2b8. The build now specifies imaginary first to reproduce the public reference, leaving the receiver and acceptance fingerprint unchanged.

## Reproduce panel zero

From the job folder on Linux with Git, GCC C++, patch and Python 3. The build fetches only the pinned public mARScom-modem source in submission.json. Workers run offline on synthetic data.

```sh
export OUT=$(mktemp -d)
bash build.sh
cd "$OUT"
unzip -q *.zip
chmod +x paired
mkdir out work
python3 -I task.py --task-id panel/0 --seed 0 --attempt-dir out --work-dir work
python3 -I verify.py --task-id panel/0 --seed 0 --attempt-dir out --exit 0
```

## Memory and time

<!-- measured: submit.py writes this part -->
Measured peak RSS 28.2 MiB and 10.7 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 119 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52024441247)).
<!-- /measured -->
