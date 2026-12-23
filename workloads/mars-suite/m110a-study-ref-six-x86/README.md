# M110A six-case reference recovery on Linux x86_64

## Question and scope

Can we recover the [six Brain transmissions outside #48](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7984393052) without counting a whole-record fallback as live decoding? All six stopped with `inconsistent activation` on ARM64. Local native x86_64 replays reproduced that failure on all six. The [main reference job](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/9056850cfad768817357196e8198c713946d6159/workloads/mars-suite/m110a-study-ref-x86/job.yaml) and [648-case supplement](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/9056850cfad768817357196e8198c713946d6159/workloads/mars-suite/m110a-study-ref-fix-x86/job.yaml) keep their current assignments and hashes.

Every input carries 512 bytes through a fading channel. The [study ledger](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/9056850cfad768817357196e8198c713946d6159/workloads/mars-suite/m110a-study/plan.py) fixes the original ID, seed, payload and signal recipe. The transmitter is Brain in every case.

| ID | Seed | Panel | Mode | Simulator |
|---|---:|:---:|---|---|
| t1601 | 60002 | T | 600S | hfchansim |
| t1635 | 60008 | T | 600S | pathsim |
| t1648 | 60010 | T | 600S | signal_lab |
| t4233 | 70003 | T | 600S | pathsim |
| v0998 | 260332 | V | 2400S | m110d_chan |
| v1661 | 260553 | V | 2400S | m110d_chan |

Each input retains recording and paced live reception for KG7HF, mARScom and Brain, plus both mARScom short-mode comparisons. This restores **48 study observations** on this architecture. The separate qualification produces two more control observations. No study case overlaps #48.

## Reproduce one task

The [declaration](job.yaml) retains the [mARScom study pin](https://github.com/Alex-Pennington/mARScom-modem/commit/5c4f4722a19e0683be2f62ba05fc14476335211d), the #48 evaluator, verifier, channel models and all 13 native executables. Only the assignment check and its lock change. The target is Ubuntu 24.04 LTS x86_64 with CPython 3.12 and bundled NumPy 2.2.6. This reference workload uses the same local build arrangement as #48.

Use CPython 3.12, PyYAML and NumPy 2.2.6 for assembly. Set `KIT` to the separate reference helper directory, `STUDY` to the absolute `workloads/mars-suite/m110a-study` path in this checkout and `SUPPLEMENTS` to the directory with both registered #48 ZIPs. The helper checks both input SHA-256 values, member hashes, builds and declarations. Use fresh paths outside Git. On the matching target, run the verified package with isolated loopback.

```sh
set -eu
umask 077
cd "$KIT"
sha256sum -c SHA256SUMS
OUTPUT=$(mktemp -d)
python3 -I build_recovery.py "$STUDY" "$SUPPLEMENTS" "$OUTPUT"
PACKAGE="$OUTPUT/m110a-study-ref-six-x86.zip"
printf '%s  %s\n' 'c53f99862beefa603991590e711db589eabceddc864afd69cd06855322aeacd4' "$PACKAGE" | sha256sum -c -
D=$(mktemp -d)
mkdir "$D/code" "$D/attempt" "$D/scratch"
unzip -q "$PACKAGE" -d "$D/code"
cd "$D/code"
python3 -I worker.py qualification 990001 "$D/attempt" "$D/scratch"
python3 -I verify.py qualification 990001 "$D/attempt" 0
```

For one study case, substitute `t1601 60002` for `qualification 990001` in both commands and use new attempt and scratch directories.

## Memory and run time

One CPU per task, 640 MiB available before admission, 512 MiB peak process-tree RSS, 320 MiB scratch, 8 MiB output and a 3,600-second timeout. The mARScom live receiver uses local loopback. The study is offline with no physical RF, external network or soak.

All six tasks verified on a local native Linux x86_64 host. The peak on `v0998` was 266,148 KiB (259.9 MiB), sampled as summed resident memory of the worker and its children over 436 polls at a mean interval of 134 ms. Sampling can miss brief peaks. The same executables on an [earlier reference stress case](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/36#issuecomment-7949358926) reached 434.8 MiB, leaving 77.2 MiB to the cap. Sampled scratch peaked at 13,152,478 bytes and output at 63,253 bytes.

The six local cases took 53.2 to 91.2 seconds each, with one CPU per task. The expected cluster allowance is 900 seconds. The longest planning estimate is 1,500 seconds to allow for heavier hosts and about 24% margin over the [1,210-second reference measurement](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7942886945) on a larger task. Actual durations depend on load.

## Verify the result

Both reference profiles must recover the exact 64-byte 2400S qualification payload. A missing callback or a substituted byte fails the control. The verifier checks `input.json`, `observations.jsonl` and `receipt.sha256`. Reordered observations, wrong seeds, changed input hashes or a claimed live activation based only on a file fallback fail verification. A verified decoder miss remains evidence. For every case retain receiver identity, payload and waveform hashes, delivery, acquisition, EOM, quality, timing, fallback, CPU and memory evidence.

## Scale and recover

The manifest has one qualification and six primary tasks. Retries use the same package, ID and seed. Deduplicate identical results and flag conflicts. For these six IDs the recovery result supplies the observation. An accepted original copy serves as a comparison control. A missing recovery result remains a gap. Report input, delivery and timing differences separately on [#31](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31). The combined reference total stays at 80,402 observations per architecture. Cluster review, admission, placement and scheduling remain with the operator.
