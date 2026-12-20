# Intake review for modem-110-short · 2026-12-20 UTC

[Pull request 1](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/1) requests an offline review of 274 tasks. **Changes needed before dispatch.** The [submitted manifest](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/7604911aefb4cee83b1955b4d645599807afbba6/workloads/mars-suite/modem-110-short/job.yaml) and [pinned runner](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py) were examined together. Only the record checker ran on the controller, using disposable test cases. No modem deployment, build, RF activity or live modem task was requested or performed.

## Findings

1. **The runner cannot look up any of the 91 submitted row names.** The [row list](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/7604911aefb4cee83b1955b4d645599807afbba6/workloads/mars-suite/modem-110-short/rows.txt) contains ANSI terminal codes on every line. Zero lines match the 116 keys in the three pinned JSON tables. The [runner checks exact membership](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L925-L933). Removing only the control sequences gives 91 unique valid names, including the smoke case. Regenerate the file directly from structured data and test exact table membership, uniqueness and absence of control characters. The intended set gives 33 serial and 58 Appendix C or D short tasks, plus the two sets of 91 pre-checks and one smoke task.
2. **The [checker](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/7604911aefb4cee83b1955b4d645599807afbba6/workloads/mars-suite/modem-110-short/verify_task.py#L6-L26) can accept the wrong result.** Pass the expected task and attempt to the verifier. Require the pinned revision, row, record class, seed pair, duration, run status, receive digest and correct exit-to-verdict mapping. Validate finite values, positive bit counts and valid error counts. Check the pre-check kind and whether it was satisfied. The [runner](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L1049-L1097) sets the channel seed to null for zero impairment. A passing known-bad check means the modem failed as expected with process exit 0.
3. **The [manifest](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/7604911aefb4cee83b1955b4d645599807afbba6/workloads/mars-suite/modem-110-short/job.yaml#L22-L32) reserves 450 MiB while the command and verifier allow 600 MiB.** Reconcile those limits. The runner [samples process memory](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L423-L508) every 50 ms. That sampling cannot guarantee absence of swap. The first tested Pi lacked a memory cgroup controller, NumPy and SciPy. Check the ARM64 runtime, available scratch space and peak usage before admitting any task. Keep the worker limit at one process group on one CPU for initial qualification.
4. **Isolate each attempt's output.** Smoke and zero use the same row, seeds and record class on the smoke row. The [runner's output filename](https://github.com/Alex-Pennington/mARScom-modem/blob/a7594169f354b167c62ca47d1b573ba5b1f1f08b/conformance/runner_lib.py#L1094-L1097) can collide. Use a new output directory for each attempt and check a single expected filename. Store exit status separately and reject absent or extra records. Compare result hashes across retries on the same architecture.

## Offline negative controls

The submitted verifier accepted the following malformed fixtures. It did reject a short task with exit code 2.

| Group | Invalid record accepted |
|---|---|
| Smoke | 96,000 bits and zero errors but no row ID, revision or seed values |
| Zero | Zero bits and a failed verdict with exit 0 |
| Known-bad | An unrelated short-run record with a failed verdict |
| Short | Negative error count with a failed verdict and exit 0 |
| Short | Missing receive digest |

Retest the corrected checker with these cases and the pinned reference records. A future deployment needs a reviewed ARM64 runner and measured resources. The cluster queue remains on its approved synthetic workload. Full-length conformance runs remain outside this handoff.
