# sindri-appc-probe-arm64

Does #85 improve clean exact following-burst recovery without adding incorrect accepts on ARM64?

Use the public current buffered receiver. Panels 0-6 repeat the published 3200 and 6400 sweeps and decoy control. Repeat the seven cells with 16 fresh disjoint seed ranges (+1000000 per batch). Each panel pairs 12 seeds, ordinary and earlier-marker payloads, and stock (-1), direct (0), probe (1). No timing claim.

Verify all 72 ordered records, burst and flag consistency, wrong accepts and per-arm totals [clean exact second, wrong clean first, wrong clean second, extra clean]. Smoke additionally checks a frozen fingerprint of all decision flags from the public reference (3/5/15 exact seconds and one wrong first per arm). Retain adverse observations on new seeds. Compare paired gains and losses by rate and SNR, resampling seeds with both payloads together. Check reference counts separately against tests/sindri/85/expected.json, including seven shared incorrect firsts. Any new wrong or extra clean accept, changed first decision, paired loss or decoy recovery blocks a clean validation claim. Report residual shared errors even if gains replicate.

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
Measured peak RSS 28.1 MiB and 10.7 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 119 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52018754160)).
<!-- /measured -->
