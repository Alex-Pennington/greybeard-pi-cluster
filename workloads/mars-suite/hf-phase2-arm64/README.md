# HF Phase 2 | ARM64 Raspberry Pi fading trials

## Question and scope

Where do decision-feedback errors outweigh the benefits of cancelling delayed energy? Compare raw coherent slicing, finite ZF, complex linear MMSE and a one-echo DFE on the same noisy BPSK samples. A DFE fed true past symbols isolates propagation. This follows #21 and #25. See the [paired protocol](../hf-phase2/README.md) for the exact model, counts and five-pass nomination. This is offline research with ideal channel snapshots. No RF, network, coding or conformance claims.

## Reproduce one task

Use Raspberry Pi OS Lite 64-bit Trixie, CPython 3.13 and the standard library. No pip installs or external inputs. [CI run 51179789191](https://github.com/Alex-Pennington/mARScom-modem/actions/runs/51179789191) produces `bundle-hf-phase2-arm64` with hf-phase2.zip SHA-256 `cfd92b03430889e93deed6a25df13f3ba2d0251b615f523497213343710f8d0b`. Reproduce from a clean checkout as follows.

```sh
set -eu
git clone --branch workload/hf-phase2 https://github.com/Alex-Pennington/mARScom-modem.git modem
cd modem
git checkout --detach 8adef19deff11b134a6d6ab35a067cbd4f0b4146
cd experiments/hf-phase2
OUT=$(mktemp -d)
python3 -I build.py "$OUT/hf-phase2.zip"
sha256sum "$OUT/hf-phase2.zip"
python3 -m zipfile -e "$OUT/hf-phase2.zip" "$OUT/code"
mkdir "$OUT/attempt"
cd "$OUT/code"
/usr/bin/python3 -I trial.py d1/f5/s4/r0 202612325040 "$OUT/attempt"
/usr/bin/python3 -I verify.py d1/f5/s4/r0 202612325040 "$OUT/attempt" 0
```

Stable ID dD/fF/sS/rR encodes delay D in symbols, Doppler F in tenths of Hz, Es/N0 S in dB and replicate R. Use 202612220000 + 100000D + 1000F + 10S + R. Generate signals in memory. Write only result.json to a fresh attempt directory. No work directory files.

## Verify the result

Qualify sequentially on two distinct boards before expansion. The command pair above must exit zero. Require the exact line below plus LF. The smoke ID counts once.

```json
{"bits":65536,"db":4,"delay":1,"dfe":6960,"fd10":5,"genie":5966,"longest":10,"mmse":3467,"propagated":1532,"raw":8938,"rescued":538,"seed":202612325040,"zf":4680}
```

Negative control on the disposable local copy only. Change 6960 to 6961 and rerun verify.py with the same arguments. Require exit 1. Reject any byte difference, wrong task or seed, missing file or nonzero worker status. The controller checks a SHA-256 fixture generated with a separate receiver implementation. Preserve accepted result.json, attempt receipt, manifest and bundle pins, worker exit and verifier decision privately. No tolerance on counts.

## Scale and recover

512 unique tasks, one CPU each, 65,536 scored bits per trial. Expected 4 s on a Pi (projection), timeout 90 s. Measured peak RSS on Linux x86-64 using Python resource.getrusage(RUSAGE_CHILDREN).ru_maxrss after each fresh isolated trial.py subprocess for d10/f50/s20/r7, three runs per interpreter, was 16,896 KiB on CPython 3.13.5 and 17,280 KiB on 3.12.14. The 32 MiB cap leaves about 15 MiB for runtime variation. Confirm memory and duration on native smoke. 192 MiB admission floor, 2 MiB scratch, expected result under 1 KiB with 1 MiB output cap.

Retry through the controller only with unchanged ID, parameters and seed. Retain first verified winner per request and ID. Never count retries or multiple smoke receipts twice. Flag incomplete coverage, preserve conflicting evidence, and pause on any disagreement. Request one primary and then five fresh idle passes in this lane at priority 100 under the shared protocol.
