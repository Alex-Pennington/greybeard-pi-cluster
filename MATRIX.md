# Dispatching the submitted full 110A matrix

[Issue 6](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/6) requests one historical regression pass against the [matrix supplied by KG7HF](https://github.com/Alex-Pennington/mars-suite/issues/27#issuecomment-7803947635). It defines 792 base cases, two transmitters and three channel simulators. Each of the 4,752 final WAVs goes to both receivers, yielding 9,504 receiver records. Greybeard whole and streaming are two fields of one receiver record. A valid miss remains an observation. This experiment makes no standards acceptance claim.

## Resume the existing primary

The 2026-12-20 primary pass for issue 6 has one ticket. Check it from the [authoritative controller](MANAGEMENT.md#unattended-handoff). The frozen desktop copy ends at checked wave 9. Its ledger can still say `running` while dispatch is stopped. Check service state, fresh registrations and new `wave-*/checked` files before reporting progress.

```sh
./fleet status
./fleet jobs
./fleet result --job "$(cat local/controller/latest-issue6-request)"
```

- **Running or queued**. Preserve the existing ticket. During a transfer, only the designated controller owner may resume it. Do not enqueue a second pass. A wave can take several minutes. The controller accepts evidence after the Ansible play returns. Keep the controller awake and preserve the pinned build and private storage.
- **Completed**. Check the immutable result, 792 unique winning base receipts, 4,752 waveforms, 9,504 receiver records and all 18 comparison groups. Review failed attempts separately from expected decoder misses. Check cleanup and postflight coverage before interpreting counter deltas. Follow [Inspecting results](#inspecting-results) and publish the reviewed comparison on [issue 3](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3) with a link from [issue 6](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/6). The manager writes evidence locally. It does not post to GitHub.
- **Failed or missing**. Preserve all files. Check the ledger, build fingerprint, health and the last plan and receipts. A missing private pointer in a new checkout does not imply a missing ticket. Reconcile before considering a retry. The manager stops a request after three invalid assignments for a base or an entirely unsuccessful multi-board wave.

The transferred run contains an additional private reviewer at `review/verify.py` inside the attempt directory. Run it after the result exists to cross-check the raw audio, payloads and both receiver logs. This step does not contact the fleet.

```sh
set -eu
umask 077
run=$(cat local/controller/latest-matrix)
test -f "$run/summary"
ref=local/controller/workloads/mars-suite/kg7hf-110a-matrix-full/cases.csv
python3 -I -B "$run/review/verify.py" "$run" "$run/review" "$ref"
```

## Operator commands

Run from the trusted cluster checkout. First check for an existing ticket. A completed issue that remains open for discussion does not request another pass.

```sh
./fleet status
./fleet jobs
./fleet enqueue --issue 6
./fleet result --job REQUEST_ID
```

Use the enqueue command once for an authorized primary pass. The existing manager keeps running when the terminal closes. It verifies the bundle and dispatch code, serializes campaigns, performs an Ansible preflight and schedules whole base cases through the private pinned inventory. No GitHub text is interpreted as a command. There is no periodic rerun. [Soak nominations](workloads/README.md#primary-runs-and-soak-nominations) belong to the submitting projects and need explicit operator approval.

- The first assignment is the submitter's example base `B-2400S-poor-+16-70000` with all six arms. The next waves allow four boards, 16 boards and then up to 80. These are parts of the same primary pass. The remaining cases are ordered by the sum of historical waveform lengths to keep similar durations together.
- Each wave uses the current eligible members of the preflight roster. The controller yields between waves for power recovery and enrollment. The same FIFO ticket stays at the head. A request restart rechecks the existing wave ledger. An original verified receipt is linked once per base and cannot be overwritten by a retry. An unverified base can be retried on another eligible board, up to three assignments in total. A failed multi-board wave with no valid receipts stops the request for investigation.
- Ansible caches the 18 MiB transport in a private executable tmpfs directory. It throttles file transfers separately from computation. Each unprivileged assignment uses the supplied `matrix.py run` with one base ID and `--jobs 1`. The script handles all six arms. Scientific settings, code and original seeds come from the submitted ZIP. No package is installed on a worker.
- The worker pins the group to one CPU, sets single-threaded numerical libraries, limits each process to 640 MiB virtual address space and samples total resident memory about every 150 ms. It stops at 512 MiB observed group RSS, 900 seconds elapsed, 75 °C, swap use, loss of carrier, unacceptable power or 128 MiB or less available. RAM samples can miss short peaks and can double-count shared pages. They do not provide memory cgroup isolation.
- The controller checks assignment and boot, six distinct IDs, exit codes, expected payloads, the clean PCM16 and final WAV digests, raw tool logs and both receiver records. It keeps a verified input change separate from a receiver comparison on identical audio. Failed and incomplete attempts remain private.

## Provenance and restoration

Use the [issue 5 toolchain and source pins](REPLAY.md#rebuild-on-the-controller). The submitted archive is `110a-matrix-extension.zip` with SHA-256 `28e6700e1703f8ec82040e75abbbaf1edbedbf6d4470a26dd4ae0a27086a679f`. Its `data/cases.csv` must hash to `d98ceb94ee681c6c2ad145146eff33e09b1a708b59bb4d5f3436a03471641198`. Run the supplied `reproduce/verify.py` from the archive root. The controller uses the supplied `matrix.py plan` with `--design reproduce/base-cases.csv` to check all cases and payloads against the pinned campaign. The frozen rules match after normalizing Windows line endings.

In addition to the six tools in issue 5, build `signal_lab_render` using the submitter's `reproduce/build_signal_lab.py` and the same ARM64 cross environment. Catch2, tinyusb, fatfs and sdmmc are pinned to the four Git links under `waveform-generator/third_party`. The manifest for this second build records their commits. The replay uses the historical magnitude-only hfchansim. A complex-tap correction is outside this submission.

The [controller adapter](provision/matrix_job.py) pins the seven executable hashes, the unmodified submitted script and the ARM64 CPython 3.13 NumPy 2.2.6 wheel. The wheel and binaries are extracted locally in RAM. Keep the ZIP, sources, notices, dependency trees, wheel, build manifests, compiler flags and all raw results in private storage.

To restore the approved bundle, set WORK to the private directory holding `build/bin/`, `wheels/` and the generated `design/`. The latter holds the rules, base CSV and 22 distinct payloads. The staging check rejects any different transport digest.

```sh
python3 -B provision/matrix_job.py stage "$ARCHIVE" "$WORK"
```

Transport SHA-256 is `b7e8c619168498a8060781cfbfd6d2c5008cca662c305e75ba8dff1a9742cdae`. The runtime sources live under `local/controller/workloads/mars-suite/kg7hf-110a-matrix-full/`. The original ZIP and cross toolchain remain in the private issue 5 provenance directory.

## Inspecting results

The private path in `local/controller/latest-matrix` identifies the attempt. Inspect `progress`, each `wave-*/checked`, the original Ansible plans, returned ZIPs, the 792 `accepted/` links, `records.jsonl`, `differences.jsonl` and the final `summary`. Reject a result that omits a base, an arm, either receiver or any required observation. Preserve per-ID differences even if exact-delivery totals agree.

The submitter's `reproduce/tables.py` takes `--records "$RUN/records.jsonl" --cases "$WORK/design/base-cases.csv" --out "$REPORT"`. Keep the original generated tables in private storage. Public reports use only reviewed comparison fields and aggregates with no station identifiers, private paths or raw logs.
