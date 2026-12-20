# Intake review for modem-110-short · 2026-12-20 UTC

## Third review · 13:00 UTC

**Review only.** The [revised handoff at 1cacc57](https://github.com/Alex-Pennington/greybeard-pi-cluster/tree/1cacc5746b5d059eff5aaec45d5d065781924315/workloads/mars-suite/modem-110-short) resolves all five malformed-record cases from the second review. All eight submitted files matched their Git identities. The offline review used the existing pinned `a7594169` conformance tree. No project code ran on the Pis.

- All 71 verifier tests and seven row tests passed. The regenerated 91 IDs and resolved rate, kind and BER table matched both submitted files byte for byte.
- The verifier rejected the contradictory short and known-bad verdicts, the wrong rate, the impossible delivery count and the missing channel seed. The legacy test ran 183 checks on 182 distinct historical prechecks with one case reused for smoke. The short cases still use generated fixtures.
- The revised idle threshold is 579 MiB based on the supplied x86_64 measurements. The existing controller snapshots for the 80 ready boards showed 727.73–739.30 MiB available, median 732.69 MiB. All cleared that threshold. The task guard remains 512 MiB. Measure the real ARM64 process-group peak before choosing sustained capacity.
- The author is waiting for a new modem pin and corresponding reference records. NumPy and SciPy remain application prerequisites for cluster qualification. No packages were installed for this review. The [issue 5 replay](../../REPLAY.md) has different dependencies and measurement results. Its adapter cannot run this packet.

After the source update, recheck the actual runner against the reference records. Use the existing managed queue and Ansible for authorized ARM64 qualification and dispatch.

## 71-worker follow-up · 12:06 UTC

An idle probe of all 71 eligible Pis found 730.98–742.02 MiB available, median 736.23 MiB. None cleared the proposed 768 MiB minimum. Python was suitable everywhere. No worker had NumPy, SciPy, active swap use or a memory cgroup controller. The outstanding intake items are in the second review below. See [the direct submission response](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/2#issuecomment-7886426216).

## Second review · 11:10 UTC

The [revised handoff](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/003619759c5bbbf88d1c64d8f981cc2cc7ce932d/workloads/mars-suite/modem-110-short/README.md) resolves the original five malformed records and fixes row generation, output isolation and the inconsistent memory limit. **Keep this packet in review.** The revised checker still accepts several impossible results. The current memory rule also excludes all 30 eligible Pis we measured.

### What passed

- Verified the seven Git file identities, rebuilt the 91 row names from the pinned tables and obtained an exact byte match. All six row tests and 58 verifier tests passed.
- Checked the 182 distinct archived zero and known-bad records independently. All 182 passed in explicit legacy mode and all 182 were rejected in strict mode. The submitted smoke case reuses one of those zero records. Legacy records and generated short fixtures do not qualify the current ARM64 binaries.
- The [manifest](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/003619759c5bbbf88d1c64d8f981cc2cc7ce932d/workloads/mars-suite/modem-110-short/job.yaml#L17-L39) and verifier agree on 512 MiB. Per-attempt records are separate and the strict path rejects an extra file, a missing exit status and the five original negative cases.

### Remaining result checks

Use the submitted `good(group)` fixtures with exit 0 and default seeds. Each mutation below passed the [revised verifier](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/003619759c5bbbf88d1c64d8f981cc2cc7ce932d/workloads/mars-suite/modem-110-short/verify_task.py#L118-L205) in isolation. Test them against the [runner's scoring rules](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L1038-L1063).

| Fixture | Single scenario to reject | Reason |
|---|---|---|
| Short | Set `receiver.acquired` to false while keeping the pass verdict | The runner requires acquisition for a pass |
| Known-bad | Set bit errors to zero, keeping acquisition, a BER row, a nonnegative threshold and a failed modem verdict | The actual row passes under those facts, so the negative control did not demonstrate failure |
| Zero | Leave the 2,400 bps row ID but supply 1,200 bps and set sent, data and delivered counts to 36,000 | The expected rate must come from the row definition, independently of the record |
| Zero | Set delivered bits to zero, leaving 72,000 bits sent and zero missing | Alignment must agree with the counts |
| Zero | Omit the channel seed member | Require the field to be present with an explicit null for zero impairment |

Use the pinned [table resolution](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L78-L100) to bind the expected rate, kind and BER limit. Derive the verdict from acquisition and the computed limit for BER rows. For synchronization, require acquisition, end of message, and no missing or extra bits. Check both agreement and disagreement with the recorded verdict. On retry compare error count as well as the received digest.

### Capacity on the first 30 eligible workers

At 11:09 UTC, before the third tray joined, a lightweight ordinary SSH sample found 734.30–745.89 MiB of available RAM, median 738.62 MiB. **Zero of 30** met the proposed 768 MiB minimum. All had suitable Python versions and unused swap. None had NumPy, SciPy or a memory cgroup controller. The lowest measured root filesystem free space was 25,721 MiB. This was an admission survey only. No application was installed or executed on the workers.

Resolve the admission rule against measured ARM64 memory use before deployment. Keep the approved synthetic queue separate. The author is preparing an updated source pin and new reference records. Review those independently before a real run.

## Original review · 10:38 UTC

[Pull request 1](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/1) requests an offline review of 274 tasks. **Changes needed before dispatch.** The [submitted manifest](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/7604911aefb4cee83b1955b4d645599807afbba6/workloads/mars-suite/modem-110-short/job.yaml) and [pinned runner](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py) were examined together. Only the record checker ran on the controller, using disposable test cases. No modem deployment, build, RF activity or live modem task was requested or performed.

### Findings

1. **The runner cannot look up any of the 91 submitted row names.** The [row list](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/7604911aefb4cee83b1955b4d645599807afbba6/workloads/mars-suite/modem-110-short/rows.txt) contains ANSI terminal codes on every line. Zero lines match the 116 keys in the three pinned JSON tables. The [runner checks exact membership](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L925-L933). Removing only the control sequences gives 91 unique valid names, including the smoke case. Regenerate the file directly from structured data and test exact table membership, uniqueness and absence of control characters. The intended set gives 33 serial and 58 Appendix C or D short tasks, plus the two sets of 91 pre-checks and one smoke task.
2. **The [checker](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/7604911aefb4cee83b1955b4d645599807afbba6/workloads/mars-suite/modem-110-short/verify_task.py#L6-L26) can accept the wrong result.** Pass the expected task and attempt to the verifier. Require the pinned revision, row, record class, seed pair, duration, run status, receive digest and correct exit-to-verdict mapping. Validate finite values, positive bit counts and valid error counts. Check the pre-check kind and whether it was satisfied. The [runner](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L1049-L1097) sets the channel seed to null for zero impairment. A passing known-bad check means the modem failed as expected with process exit 0.
3. **The [manifest](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/7604911aefb4cee83b1955b4d645599807afbba6/workloads/mars-suite/modem-110-short/job.yaml#L22-L32) reserves 450 MiB while the command and verifier allow 600 MiB.** Reconcile those limits. The runner [samples process memory](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L423-L508) every 50 ms. That sampling cannot guarantee absence of swap. The first tested Pi lacked a memory cgroup controller, NumPy and SciPy. Check the ARM64 runtime, available scratch space and peak usage before admitting any task. Keep the worker limit at one process group on one CPU for initial qualification.
4. **Isolate each attempt's output.** Smoke and zero use the same row, seeds and record class on the smoke row. The [runner's output filename](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L1094-L1097) can collide. Use a new output directory for each attempt and check a single expected filename. Store exit status separately and reject absent or extra records. Compare result hashes across retries on the same architecture.

### Offline negative controls

The submitted verifier accepted the following malformed fixtures. It did reject a short task with exit code 2.

| Group | Invalid record accepted |
|---|---|
| Smoke | 96,000 bits and zero errors but no row ID, revision or seed values |
| Zero | Zero bits and a failed verdict with exit 0 |
| Known-bad | An unrelated short-run record with a failed verdict |
| Short | Negative error count with a failed verdict and exit 0 |
| Short | Missing receive digest |

Retest the corrected checker with these cases and the pinned reference records. A future deployment needs a reviewed ARM64 runner and measured resources. The cluster queue remains on its approved synthetic workload. Full-length conformance runs remain outside this handoff.
