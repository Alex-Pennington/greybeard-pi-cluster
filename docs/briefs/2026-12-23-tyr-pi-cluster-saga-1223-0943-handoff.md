# Handoff: tyr-pi-cluster-saga-1223-0943 to the cloud session "Greybeard workload PR review" (2026-12-23)

Alex, 2026-12-23: "handoff your workload to the cloud agent and standby for it to use you". He chose the cloud session "Greybeard workload PR review" in the question dialog. This Tyr stays up on Munin and does every step that needs Saga when the cloud session asks: merge, register, stage, queue, read results, post reports. State below was read at 13:55Z; recheck it.

## 1. Division of the work
- **Cloud session:** reviews each workload PR (job check, code at the pinned commit, memory measurement, one-hour rule, CI bundle) and posts "CLOUD REVIEW: READY" or "CHANGES NEEDED" with the registry lines. It drafts the reports owed below from data this Tyr sends it.
- **This Tyr:** after a READY review, confirms the PR head equals the reviewed commit, rechecks the findings, merges `--no-ff`, registers (`provision/registry.json`, `GENERAL_ISSUES` in `viewer/server.py`), fast-forwards the live checkout from its `saga` remote (its `origin` is the lagging GitHub mirror), stages (CI bundles through `ci_bundle.py fetch`; local builds by an independent byte-for-byte rebuild), queues and sets priority. It reads results on Saga and posts or hands over the aggregates. Raw receipts and per-seed data never leave Saga.

## 2. Queue (lower number runs first)
| Workload | State | Priority | Report owed on |
|---|---|---|---|
| `modem-110-full-x86-3` (PR #58) | running, 114 of 1,436 | 98 | #58: exit-1 conformance failures as they land (a loop on Munin posts them every 10 minutes), the end, then jafnhar's booking headroom back to 0 |
| `hf-phase4-arm64`, `hf-phase4-x86` (PR #59) | running | 99 | the execution issue if filed, else #59: the aggregate from `analyse.py` after both lanes end |
| `m110a-study-ref-x86`, `m110a-study-arm64`, `m110a-study-x86` (#31) | running, running, queued | 100 | #31 as each ends |
| `wid0-endpoint-x86` (#39) | queued | 101 | #39 |

Done today and reported: the four #48 and #52 redo jobs (#31), `hf-phase3-*` (#54), `modem-turbo-compare-x86` (#57).

## 3. Open points
- `110B-C-3200VL-poor/d1c1` (14,592 MiB) cannot be placed until bookings on Munin or Gangleri free enough room; said on #58.
- The two folders of the earlier full passes are kept (`1797973313402148538-8c6a3f63f329-1/accepted`, `17979765383574*`).
- Controller runs `a4234e1` code: crediting beside dispatch plus the carried/progress lock. Pi gap median 22.8 s after deploy, against 50 to 56 s before.
- Follow-up, not filed: the x86 ramp can briefly count a receipt a slice has linked before it is saved in `carried` (PROGRESS.md, carried-lock entry).
- Held: `fix/x86-handout`, not reassessed yet.

## 4. Rulings in force
"pool workers must land there own work"; the no-merge line is relaxed (Alex, 2026-12-23). "stop running the test suites on saga". No task projected over one hour without his exception; every submission justifies its memory with a measurement. First passes interrupt soaks. Keep jafnhar out of the full 110 pass. Saga stays out of the x86 pool.
