# M110A upgrade check

Does the upgraded mARScom receiver keep the gains of the [four-core study](../m110a-study/) and remove its three faults? This is one offline primary pass. It runs the upgrade beside the study's own receivers on the study's inputs, with the same seeds. [Protocol, groups and pass or fail rules](PROTOCOL.md) · [Pins](up_pins.json) · [Arms](up_arms.csv) · [Groups](up_groups.csv) · [Exact coverage](up_coverage.csv).

> **Candidate pinned, bundles pending.** The candidate is `Alex-Pennington/mARScom-modem@0756941e67569557872488b9a9a776c9dd163a66`. The four job files still hold zero hashes for the bundles, which need the registered study ZIPs to build. A job file with a zero hash loads and cannot be staged. [`repin COMMIT --bundles DIR`](#set-the-pin) writes the hashes. Do not register these jobs before that.

| Schema v2 workload | Inputs | Tasks | Observations | Target |
|---|---:|---:|---:|---|
| [m110a-upgrade-arm64](../m110a-upgrade-arm64/) | 5,994 | 7,221 | 58,002 | Raspberry Pi OS 64-bit Trixie |
| [m110a-upgrade-ref-arm64](../m110a-upgrade-ref-arm64/) | 3,285 | 4,114 | 37,212 | Same, licensed reference |
| [m110a-upgrade-x86](../m110a-upgrade-x86/) | 2,996 | 3,328 | 29,240 | Ubuntu 24.04 x86_64, cross-check |
| [m110a-upgrade-ref-x86](../m110a-upgrade-ref-x86/) | 1,507 | 1,673 | 17,664 | Same, licensed reference |

The ARM64 jobs hold the whole check. The x86_64 jobs are a cross-check: they run only the inputs of the named, locked, timing and cut-off groups, with the same task IDs, seeds and observations as on ARM64.

Each job also has one `qualification` task. The lanes part at the licensed reference boundary exactly as in the study: the public bundle has no Brain code and takes the `kg7hf` and `mars` transmissions; the licensed bundle takes the `brain` transmissions and adds BF and BL. Both lanes are part of this check. Goal (ii) and the locked rule need the Brain transmitter, so a public pass alone leaves them open.

## How it is built

A bundle is the registered study bundle of the same lane and architecture with a small overlay:

- every member of the study ZIP, each checked against the study's own lock (so `stock`, `short`, `repeat`, KG7HF, the simulators and NumPy are the files that the finished study ran);
- the files of this directory whose names start with `up`, plus `upgrade.py` and `candidate.py`;
- `bin/candidate_rx` and `bin/candidate_lan`, the upgrade's `m110a_rx` and `m110_lan`, built with the study's compiler and flags;
- a new `lock.json`. The study's lock is kept as `study-lock.json`.

The worker ([up_worker.py](up_worker.py)) uses the study's renderer, receiver harness and byte scorer from the bundle. The render and each receiver run in a child process, and the task's own process does not import NumPy, because the cluster's memory ceiling is the summed resident memory of the process tree. [candidate.py](candidate.py) with [up_arms.csv](up_arms.csv) is the only place that knows how an arm is started.

### Set the pin

```sh
python3 -I workloads/mars-suite/m110a-upgrade/up_package.py repin COMMIT
```

`COMMIT` is the full 40-character commit of `Alex-Pennington/mARScom-modem`. The command writes `up_pins.json` and the four `job.yaml` files. Then build the bundles and run it again with `--bundles DIR` to write the ZIP and executable hashes of each bundle found in `DIR`:

```sh
set -eu
umask 077
UP=workloads/mars-suite/m110a-upgrade
STUDY_ZIPS=/path/to/registered/study/zips      # m110a-study-arm64.zip, m110a-study-x86.zip
OUT=$(mktemp -d)
docker build --platform linux/amd64 -f workloads/mars-suite/m110a-study/Dockerfile \
  --target toolchain -t m110a-study-tools .
docker build --platform linux/amd64 -f "$UP/Dockerfile" \
  --build-context study="$STUDY_ZIPS" --output "type=local,dest=$OUT" .
python3 -I "$UP/up_package.py" repin COMMIT --bundles "$OUT"
python3 -I "$UP/up_package.py" audit --bundles "$OUT"
python3 -I "$UP/test_upgrade.py"
```

The packager refuses a study ZIP whose SHA-256 is not the one in that study job's registered `job.yaml`. It also compares each selected row of the offline ledger with the pinned `plan.jsonl` of the study bundle (SHA-256 `00f5aad8caba82e629a280d9adf9bf2f8f5f87927217fcbbac950c7311773dc5`).

### Licensed lane

Build it on an authorized host from the two registered licensed study ZIPs, with the same candidate executables:

```sh
python3 -I "$UP/up_package.py" build "$PRIVATE_OUT" --lane reference \
  --study-zips "$PRIVATE_STUDY_ZIPS" --candidate "$CANDIDATE_BUILD"
python3 -I "$UP/up_package.py" repin COMMIT --bundles "$PRIVATE_OUT"
```

`CANDIDATE_BUILD` is the `upgrade` directory that `up_package.py compile` wrote (`upgrade/arm64`, `upgrade/x86_64`). No file of this directory reads provider source. The licensed ZIPs, their receipts and the provider kit stay private, as in the study. The change that registers the two licensed jobs must also add `mars-suite/m110a-upgrade-ref-arm64` and `mars-suite/m110a-upgrade-ref-x86` to `REFUSE` in `provision/ci_bundle.py`.

## To confirm at pin time

These are read from the upgrade's documents while its interface can still change. The qualification task fails when the first three are wrong.

1. **Trace switch.** `m110a_rx --trace` and `m110_lan --rx-trace` (`docs/m110a-mmse-stream.md`, "Trace"). They must print the `study file`, `study block` and `observer ...` lines on stderr and change no decision.
2. **Techniques off.** `--short-dfe --repeat-dfe` and `--rx-short-dfe --rx-repeat-dfe` (`docs/m110a-poor-channel.md`). The `off` arm must show no marker in 600S, 1200S, 2400S, 150S or 300S. It still uses the equalizer of the parent branch for 150L and 300L.
3. **Trace format.** The study's harness in the bundle parses the trace. A new line kind (for example for a slow-host safeguard or a stricter acceptance gate) stops the harness with an error, and the observation is recorded as `failed`. Add the line to the harness or keep it off the trace.
4. **Live command line.** The study's `tools/live_110a.py` starts `m110_lan` with `--rx-in - --rx-fast --rx-max 0 --bind --port --rci-port --udp-port --tx-out --rx-verdict-fd`. The upgrade must still accept them.
5. **Build targets.** `up_package.py compile` builds the CMake targets `m110a_rx` and `m110_lan` of `third_party/m110-modem` as static executables.
6. **New behaviour to attribute.** If the upgrade has a safeguard that switches a technique off on a slow host, its trace must say so, or goal (iv) cannot tell a safeguard from a fault. [up_score.py](up_score.py) `attribution()` is the one function to extend.
7. **Docker package pins.** The toolchain stage is the study's. Its Debian package versions may no longer be in the archive.

## Local qualification

After the build, on the matching native host (Linux x86_64 with CPython 3.12, or ARM64 with CPython 3.13), with no network:

```sh
JOB=m110a-upgrade-x86
D=$(mktemp -d); mkdir "$D/code" "$D/attempt" "$D/scratch"
python3 -c 'import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$OUT/$JOB.zip" "$D/code"
chmod +x "$D"/code/bin/*
(cd "$D/code" && /usr/bin/python3 -I up_worker.py qualification 990001 "$D/attempt" "$D/scratch"; echo $? > "$D/exit")
(cd "$D/code" && /usr/bin/python3 -I up_verify.py qualification 990001 "$D/attempt" "$(cat "$D/exit")")
```

The qualification input is the study's 2400S fixture. KF, KL and each MF and ML arm must deliver the 64 bytes. `short` and `cand` must show the 2400S technique marker on the correct path. `stock` and `off` must show none.

## Review

```sh
python3 -I "$UP/up_review.py" "$REPORT" \
  --lane m110a-upgrade-arm64.zip RECEIPTS_ARM64 --lane m110a-upgrade-x86.zip RECEIPTS_X86 \
  --lane m110a-upgrade-ref-arm64.zip RECEIPTS_REF_ARM64 --lane m110a-upgrade-ref-x86.zip RECEIPTS_REF_X86 \
  --provider PROVIDER_KIT
```

A receipts directory holds the controller's receipt ZIPs or plain `TASK/attempt/` directories. The review verifies each receipt again, joins the `-a` and `-b` parts of an input, and writes `report.json` (the five goals, the locked rule, paired counts, panel L, delivery paths), `arms.csv`, `costs.csv`, `problems.csv` and one list per kind of event. It needs NumPy and PyYAML. `--provider` is necessary only to read the licensed lane.

## Totals

| Job | Tasks | Planned core-hours | Planned median / longest task |
|---|---:|---:|---|
| Public, ARM64 (Pi 4) | 7,221 | 284 | 122 s / 423 s |
| Licensed, ARM64 (Pi 4) | 4,114 | 188 | 143 s / 475 s |
| Public, x86_64 | 3,328 | 85 | 87 s / 243 s |
| Licensed, x86_64 | 1,673 | 51 | 103 s / 262 s |

With one task per board, the public Pi lane is about 3.6 hours on 80 boards and 9.5 hours on 30 boards. Both Pi lanes together are about 5.9 hours on 80 boards and 15.7 hours on 30. On an x86 host with 4 slots the public lane is about 21 hours and the licensed lane about 13 hours. The whole matrix on x86_64 would be 193 and 127 core-hours (48 and 32 hours on 4 slots), which is why it is cut.

**These are planning figures, not measurements.** The model is in `upgrade.estimate()`. A live receiver takes the length of the audio plus about 8 s, because it is paced at 1×: that part cannot go faster on any host, and it is about half of the planned Pi total. The CPU parts use the study's Pi 4 medians, rounded up; x86_64 is taken as a third of them. For comparison, the study's median Pi task was 136 s. The split keeps the planned longest task below 8 minutes. The study's longest Pi parts were 945 to 1,447 s; a split task here has at most three paced receivers.

Memory and time limits are in each job's README.

## What ran before submission

On a Linux x86_64 development host, with local builds of the study's sources, a reconstruction of the study's renderer and an in-flux build of the upgrade (not a pinned commit):

- 41 different tasks end to end (render, receive, score, verify), each accepted by the verifier: qualification in both lanes; the named cases V-Q543.kg7hf, V-Q401.mars, D-D048.mars, D-D416.mars, D-D272.brain and D-D416.brain; panel L 2400S clean and fading and 150L clean, both parts; cut-off 2400S and 150S; silence, noise and tone; panel D white and fading with 75L; panel T with PathSim and HFChanSim in fading and in white noise; panel S clean, white and fading; the Brain transmitter with BF and BL in a private stand-in of the licensed lane.
- Each simulator and condition pair but the two of `signal_lab`, with negative controls on the channel metadata, the seed, the cut point, the payload digest and the outcome. All were rejected.
- The qualification task also with the study's own experimental build in the place of the upgrade, through a changed `up_arms.csv`.
- The review on both lanes, from folders and from receipt ZIPs.
- `up_package.py compile x86_64`, `build` on a stand-in study ZIP, `repin` with and without `--bundles`.

Not run: a registered-format bundle, ARM64, the `Dockerfile`, panel X and any other `signal_lab` input (no renderer on that host), and the stratum B inputs with their real payloads (Paul Decker's payload files could not be downloaded there; stand-in bytes were used, so the third target is not reproduced locally). The comparison of the offline ledger with the pinned `plan.jsonl` runs first at build time.
