# M110A reference supplement on Linux ARM64

## Question and scope

Can the reference run recover panel D white noise and live fallback observations while preserving every score the old evaluator accepted? This supplement covers both [short repeat](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7958871415) and [white noise](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7969511902). The [original reference job](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/8166ec5088b9258e232ca2e3fc63d08f8dbf63c3/workloads/mars-suite/m110a-study-ref-arm64/job.yaml) keeps its current pin.

The 104 short repeat cases and the 576 white noise cases share 32 IDs. The union has **648 distinct cases** across 4 clean C, 624 channel D and 20 truncated N inputs. All 264 Brain transmissions retain 28 observations each. The remaining 384 transmissions use KG7HF or mARScom transmitters and receive two reference observations each. All public receiver assignments for those transmissions remain in the public jobs.

## Reproduce one task

The [schema v2 declaration](job.yaml) pins the build, execution and verifier arguments. The input is the registered #31 reference matrix on Linux ARM64 with both verifier and fallback corrections. The expected ZIP SHA-256 is `356a969185a44ece9dd4dbf820784f3058105253328845fd7979db56fa758093`. The modem stays at [5c4f4722](https://github.com/Alex-Pennington/mARScom-modem/commit/5c4f4722a19e0683be2f62ba05fc14476335211d). The target is Raspberry Pi OS Lite 64-bit Trixie with CPython 3.13 and NumPy 2.2.6. The [study ledger](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/8166ec5088b9258e232ca2e3fc63d08f8dbf63c3/workloads/mars-suite/m110a-study/plan.py) supplies each original ID and seed. For example, `d0312` uses seed `220104`. The source pins and signal recipes stay fixed. This is a restricted workload.

Use the separate provider kit and the two registered, original reference ZIPs. The builder checks the original ZIPs and all member hashes before producing the two supplemental ZIPs. Use absolute paths and fresh output, attempt and scratch directories. In an isolated local environment on the matching architecture, verify the ZIP hash above before unpacking.

```sh
set -eu
umask 077
cd "$KIT"
sha256sum -c SHA256SUMS
python3 -I build_supplement.py "$STUDY" "$ORIGINAL_ZIPS" "$OUTPUT"
printf '%s  %s\n' '356a969185a44ece9dd4dbf820784f3058105253328845fd7979db56fa758093' "$OUTPUT/m110a-study-ref-fix-arm64.zip" | sha256sum -c -
D=$(mktemp -d)
mkdir "$D/code" "$D/attempt" "$D/scratch"
unzip -q "$OUTPUT/m110a-study-ref-fix-arm64.zip" -d "$D/code"
cd "$D/code"
python3 -I worker.py qualification 990001 "$D/attempt" "$D/scratch"
python3 -I verify.py qualification 990001 "$D/attempt" 0
```

## Memory and run time

One CPU, 640 MiB available before staging and a 512 MiB process-tree RSS limit. Scratch is bounded at 320 MiB and output at 8 MiB. The loopback-only profile supports the live receiver. No external network, RF or soak.

The final supplement passed qualification and both white noise checks `d0312` and `d0313` in an isolated Linux ARM64 guest under emulation. Their sampled peaks were 79.1, 131.1 and 111.6 MiB respectively. I summed the resident memory of the worker and its descendants. Sampling can miss brief peaks. For sizing, the [earlier 512-byte reference stress test](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/36#issuecomment-7949358926) reached 440.3 MiB with the heavier 75L input, leaving 71.7 MiB to the limit. That diagnostic extended the local receiver wait under emulation. Emulation does not establish native Pi timing or the largest full-matrix footprint.

The expected task time is 1,200 seconds. The planning estimate for the longest task is about 3,500 seconds, based on the [3,499 s Pi observation](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7958704693) on an earlier public job with serial receiver passes. The workloads differ. Native timing for this supplement is unknown and that estimate leaves little margin. The task ceiling is 3,600 seconds. A timeout leaves that case incomplete.

## Verify the result

The known-answer `qualification` task uses seed `990001`. Both reference paths must recover the exact 64-byte 2400S fixture. A substituted byte, lost callback or invalid clock fails the control. For `m110d_chan`, white noise requires `awgn` with zero explicit paths. Fading requires `custom` with two paths. Check the seed, sample rate, SNR, noise bandwidth and clipping. A verified miss in a study case is valid evidence. A whole-record fallback alone never counts as live activation or timely delivery.

## Scale and recover

One qualification and 648 primary cases produce 8,160 study observations. Use the supplemental copy for those cases and the main run for the remaining 17,521. The result is still 80,402 reference observations per architecture. A missing supplement leaves a gap. An accepted main copy supplies a comparison control only. Report changes on identical evidence separately from differences in inputs, delivery or timing between runs. Retries retain ID, seed and package. Count matching duplicates once and flag conflicts. The cluster team owns admission, scheduling and recovery.
