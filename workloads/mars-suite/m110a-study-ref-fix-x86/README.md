# M110A reference supplement on Linux x86_64

## Question and scope

Can the reference run recover panel D white noise and live fallback observations while preserving every score the old evaluator accepted? This supplement covers both [short repeat](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7958871415) and [white noise](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7969511902). The [original reference job](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/8166ec5088b9258e232ca2e3fc63d08f8dbf63c3/workloads/mars-suite/m110a-study-ref-x86/job.yaml) keeps its current pin.

The 104 short repeat cases and the 576 white noise cases share 32 IDs. The union has **648 distinct cases** across 4 clean C, 624 channel D and 20 truncated N inputs. All 264 Brain transmissions retain 28 observations each. The remaining 384 transmissions use KG7HF or mARScom transmitters and receive two reference observations each. All public receiver assignments for those transmissions remain in the public jobs.

## Reproduce one task

The [schema v2 declaration](job.yaml) pins the build, execution and verifier arguments. The input is the registered #31 reference matrix on Linux x86_64 with both verifier and fallback corrections. The expected ZIP SHA-256 is `b627a80b92812cd08b5b93291f7e6aed9611feeed33c5787f38ef043a4d2f313`. The modem stays at [5c4f4722](https://github.com/Alex-Pennington/mARScom-modem/commit/5c4f4722a19e0683be2f62ba05fc14476335211d). The target is Ubuntu 24.04 LTS x86_64 with CPython 3.12 and NumPy 2.2.6. The [study ledger](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/8166ec5088b9258e232ca2e3fc63d08f8dbf63c3/workloads/mars-suite/m110a-study/plan.py) supplies each original ID and seed. For example, `d0312` uses seed `220104`. The source pins and signal recipes stay fixed. This is a restricted workload.

Use the separate provider kit and the two registered, original reference ZIPs. The builder checks the original ZIPs and all member hashes before producing the two supplemental ZIPs. Use absolute paths and fresh output, attempt and scratch directories. In an isolated local environment on the matching architecture, verify the ZIP hash above before unpacking.

```sh
set -eu
umask 077
cd "$KIT"
sha256sum -c SHA256SUMS
python3 -I build_supplement.py "$STUDY" "$ORIGINAL_ZIPS" "$OUTPUT"
printf '%s  %s\n' 'b627a80b92812cd08b5b93291f7e6aed9611feeed33c5787f38ef043a4d2f313' "$OUTPUT/m110a-study-ref-fix-x86.zip" | sha256sum -c -
D=$(mktemp -d)
mkdir "$D/code" "$D/attempt" "$D/scratch"
unzip -q "$OUTPUT/m110a-study-ref-fix-x86.zip" -d "$D/code"
cd "$D/code"
python3 -I worker.py qualification 990001 "$D/attempt" "$D/scratch"
python3 -I verify.py qualification 990001 "$D/attempt" 0
```

## Memory and run time

One CPU, 640 MiB available before staging and a 512 MiB process-tree RSS limit. Scratch is bounded at 320 MiB and output at 8 MiB. The loopback-only profile supports the live receiver. No external network, RF or soak.

On native Linux x86_64, white noise task `d0314` (1200L, 512 bytes, Brain TX) took 342.5 seconds and verified all 28 observations. Its sampled process-tree peak was 231.7 MiB over 2,007 samples at a mean interval of 171 ms. For white noise task `d0794` (2400S), the peak was 253.5 MiB with 28 verified observations in 131.1 seconds. With the earlier build and identical binaries, task `c0017` (150S, 512 bytes, clean) took 624.9 seconds and peaked at 313.0 MiB. Task `d0074` (150S, 256 bytes, fading) took 537.9 seconds and peaked at 210.3 MiB. Each verified all 28 observations. The earlier tests summed resident pages over the worker and its descendants every 55 to 58 ms on average. Sampling can miss short peaks. The [earlier 75L reference stress test](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/36#issuecomment-7949358926) reached 434.8 MiB, leaving 77.2 MiB to the limit.

The expected task time is 900 seconds. The planning estimate for the longest task is 1,500 seconds, allowing about 24% above the [operator’s 1,210 s heavy reference measurement](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7942886945). Duration varies with host load and decoding. The task ceiling is 3,600 seconds. A timeout leaves that case incomplete.

## Verify the result

The known-answer `qualification` task uses seed `990001`. Both reference paths must recover the exact 64-byte 2400S fixture. A substituted byte, lost callback or invalid clock fails the control. For `m110d_chan`, white noise requires `awgn` with zero explicit paths. Fading requires `custom` with two paths. Check the seed, sample rate, SNR, noise bandwidth and clipping. A verified miss in a study case is valid evidence. A whole-record fallback alone never counts as live activation or timely delivery.

## Scale and recover

One qualification and 648 primary cases produce 8,160 study observations. Use the supplemental copy for those cases and the main run for the remaining 17,521. The result is still 80,402 reference observations per architecture. A missing supplement leaves a gap. An accepted main copy supplies a comparison control only. Report changes on identical evidence separately from differences in inputs, delivery or timing between runs. Retries retain ID, seed and package. Count matching duplicates once and flag conflicts. The cluster team owns admission, scheduling and recovery.
