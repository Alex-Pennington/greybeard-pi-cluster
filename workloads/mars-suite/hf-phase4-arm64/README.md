# Phase 4 | Guarded 4800S file retry on ARM64

## Question and scope

Does limiting MMSE feedback during fades improve correct, accepted delivery without extra streaming latency? See the [paired protocol](../hf-phase4/) and [modem #72](https://github.com/Alex-Pennington/mARScom-modem/issues/72). Use the existing general runner on Pi 4, Raspberry Pi OS Lite 64-bit Trixie. Offline primary only. No radio, device, privileges or network.

## Reproduce one task

[CI run 51337543837](https://github.com/Alex-Pennington/mARScom-modem/actions/runs/51337543837) built and attested artifact `bundle-hf-phase4-arm64`. Use the signed artifact for intake. Native Ubuntu 24.04 arm64 CI uses g++ with static C++17 runtime and Python 3.12 standard library. Only the static trial binary runs on the worker. The controller verifier requires Python 3.10+. From a fresh native Linux checkout:

```sh
set -eu
git clone -b enhancement/72-phase4 https://github.com/Alex-Pennington/mARScom-modem.git modem
cd modem
git checkout --detach 0e2ea51229ec8b82153283721a0e6d657eb8f7e3
export OUT=$(mktemp -d)
bash experiments/hf-phase4/build.sh
cd "$OUT"
sha256sum trial hf-phase4.zip
mkdir attempt
./trial 2400L clean 100 attempt
/usr/bin/python3 -I verify.py 2400L clean 100 attempt 0
```

A different compiler or libc can change the local hashes. The job pins the exact CI files. Generate all audio in RAM. Channel seed is payload seed plus 1,000,000. For ordinary tasks use the manifest mode, profile and seed from the [design](../hf-phase4/design.py). The only worker output is attempt/result.tsv. No external scratch input.

## Memory and run time

Measured peak RSS 284,052 KiB on Linux x86-64 using getrusage(RUSAGE_SELF).ru_maxrss after each replay in a fresh static trial process, largest of final development runs including 150L bad seed 101 (no acquisition). The 384 MiB cap leaves roughly 106 MiB of margin. Each task uses one CPU, 8 MiB scratch, 1 MiB output limit and 560 MiB admission floor. Typical output is below 25 KiB. Estimate 360 seconds per task and up to 1,200 seconds for difficult scans, with a 1,800-second stop. Pi timings are projections. Confirm on smoke and the first difficult tasks. Split or revise if these estimates fail.

## Verify the result

Run smoke/2400L/clean/100 on two different boards sequentially. Expected exit 0. Require 889440 samples, six distinct path/policy records, correct 1800-byte stock payload and EOM with acceptance on both paths, all policies active and guided attenuation observed, with identical stock and guarded decisions. Timing and RSS need not match. The binary rotates policy order by seed. The verifier checks identity, structure, counters and timing bounds, then scores the generated reference payload. It accepts valid negative experimental outcomes. It does not predict the exact BER of unseen fading trials.

`python3 -B experiments/hf-phase4/check_smoke.py "$OUT/smoke"` from the modem root must reject a changed stock byte, wrong profile, duplicate, missing and unknown rows. The build runs these controls automatically. Retain result.tsv, receipt and verifier status privately.

## Scale and recover

161 stable task IDs including smoke. Retry an infrastructure failure through the controller with the same ID, seed and parameters. Count one verified winner per ID. Require all six rows or reject the record. No hand dispatch, repeats or soak requested. Report aggregate outcomes using [analyse.py](../hf-phase4/analyse.py) after both lanes finish.
