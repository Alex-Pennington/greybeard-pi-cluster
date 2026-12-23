# M110A six-case reference recovery on Linux ARM64

## Question and scope

Can we recover the [six Brain transmissions outside #48](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7984393052) without counting a whole-record fallback as live decoding? All six stopped with `inconsistent activation` on ARM64. Local native x86_64 replays reproduced that failure on all six. The [main reference job](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/9056850cfad768817357196e8198c713946d6159/workloads/mars-suite/m110a-study-ref-arm64/job.yaml) and [648-case supplement](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/9056850cfad768817357196e8198c713946d6159/workloads/mars-suite/m110a-study-ref-fix-arm64/job.yaml) keep their current assignments and hashes.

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

The [declaration](job.yaml) retains the [mARScom study pin](https://github.com/Alex-Pennington/mARScom-modem/commit/5c4f4722a19e0683be2f62ba05fc14476335211d), the #48 evaluator, verifier, channel models and all 13 native executables. Only the assignment check and its lock change. The target is Raspberry Pi OS Lite 64-bit Trixie with CPython 3.13 and bundled NumPy 2.2.6. This reference workload uses the same local build arrangement as #48.

Use CPython 3.12, PyYAML and NumPy 2.2.6 for assembly. Set `KIT` to the separate reference helper directory, `STUDY` to the absolute `workloads/mars-suite/m110a-study` path in this checkout and `SUPPLEMENTS` to the directory with both registered #48 ZIPs. The helper checks both input SHA-256 values, member hashes, builds and declarations. Use fresh paths outside Git. On the matching target, run the verified package with isolated loopback.

```sh
set -eu
umask 077
cd "$KIT"
sha256sum -c SHA256SUMS
OUTPUT=$(mktemp -d)
python3 -I build_recovery.py "$STUDY" "$SUPPLEMENTS" "$OUTPUT"
PACKAGE="$OUTPUT/m110a-study-ref-six-arm64.zip"
printf '%s  %s\n' '5021391470cf9b129e358c7c90dc130759583566fd18f5f995e65c2034ac3295' "$PACKAGE" | sha256sum -c -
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

The [original Pi reference run](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7984393052) with the same native binaries reached 449,964 KiB (439.4 MiB), leaving 72.6 MiB under the cap. This is the operator’s peak for the whole run. In a local Linux ARM64 emulator the 64-byte qualification passed at a sampled 78.4 MiB. Emulation does not establish Pi run time.

The expected allowance per task is 1,200 seconds. The [operator measured](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-7971616390) a maximum of 1,161 seconds over 248 other reference cases with a successful worker exit. For this smaller set of eight observations per case, the longest planning estimate is 1,500 seconds with about 29% margin over that observation. Actual Pi times for these corrected jobs are unknown.

## Verify the result

Both reference profiles must recover the exact 64-byte 2400S qualification payload. A missing callback or a substituted byte fails the control. The verifier checks `input.json`, `observations.jsonl` and `receipt.sha256`. Reordered observations, wrong seeds, changed input hashes or a claimed live activation based only on a file fallback fail verification. A verified decoder miss remains evidence. For every case retain receiver identity, payload and waveform hashes, delivery, acquisition, EOM, quality, timing, fallback, CPU and memory evidence.

## Scale and recover

The manifest has one qualification and six primary tasks. Retries use the same package, ID and seed. Deduplicate identical results and flag conflicts. For these six IDs the recovery result supplies the observation. An accepted original copy serves as a comparison control. A missing recovery result remains a gap. Report input, delivery and timing differences separately on [#31](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31). The combined reference total stays at 80,402 observations per architecture. Cluster review, admission, placement and scheduling remain with the operator.
