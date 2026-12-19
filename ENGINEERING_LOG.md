# Engineering log

Append dated changes, evidence, limitations and the next decision. Keep raw identifiers and logs in restricted storage.

## 2026-12-18 · Pilot history and readiness review

- Reviewed mars-suite branch codex/pi-lab-handoff at 60c8935. Its x86 rehearsal and planning documents predate hardware measurements.
- 457b8ed through ee2005c established the initial image and pinned headless audit. The first station used offline host-key verification.
- f6039f2 added unique image-time host pins and corrected swap and clock detection. Offline validation passed. First boot of the revised image remains open.
- 54528e8 recorded the guarded functional and sustained test tooling. Two series exercised one through four workers. The second used the fan throughout.
- f5ad62e installed the single-node FIFO, verified collection and exercised a service restart. No cold boot or node failure was induced.
- Readiness review rechecked two trace pairs, three queue result bundles and live service state. Retained the working configuration. [Measured results and blockers](READINESS.md) support single-board trials. Four-host submission is pending three more verified workers and distributed infrastructure.

## 2026-12-18 · Workstation scale rehearsal

- Checked the active station read-only. Three prior jobs remain complete and the queue is idle. No deployment or configuration change.
- Added controller-side health summaries and a separate 1,024-task synthetic rehearsal. Rechecked saved results and reconciled the local attempts log. See [readiness](READINESS.md) for counts and scope.
- Retain both open milestones. Next gates are controlled endurance evidence and verified additional workers for distributed execution.

## 2026-12-18 · Single-station endurance launch

The 24-hour trial started at 11:15:26 UTC. The Pi user manager runs a transient four-worker service independently of SSH. The original queue remains enabled. The first minute of repeated BPSK controls passed. The workstation collector started and the result checker passed its fixture tests. This entry records launch only. Review the final private trace before changing acceptance status.

## 2026-12-19 · Endurance review

The 2026-12-18 trial failed the network guard after 21 minutes and 4 seconds. Both trace copies match. No completed endurance interval. The queue remains available. Preserve the acceptance rule and investigate receive drops before retrying. See [readiness](READINESS.md).

## 2026-12-19 · Diagnostic soak started

A fresh single-board trial began at 11:18:03 UTC after the network guard stopped the preceding run. The four-worker pool remains separate from the queue. Extra driver and backlog counters are recorded at checkpoints. Only growth of rx_dropped is observational for workload continuation. The original network acceptance rule still applies. The first two minutes completed 30 verified batches. No completion credit at launch.

## 2026-12-19 · First-hour observation

The first hour of the diagnostic trial completed 887 repeated batches with no additional receive drops. The active service requested 512 MiB but the Pi's cgroup v2 controller list omitted memory, and the service reported no memory accounting. Preserve the host memory and swap checks. Resolve and test enforcement separately on a recoverable canary. Added offline private reporting for trace inspection.

## 2026-12-19 · Scheduled zram writeback and fresh trial

The 11:18 UTC attempt stopped on one 4 KiB backing write coincident with the OS timer. The guard was too broad for distinguishing paging from maintenance. A new observation started at 14:19:50 UTC with independent paging and error checks. The kernel configuration, zram settings and queue are unchanged. Preserve both earlier failed traces. No endurance credit before terminal evidence review.

## 2026-12-19 · Hardware delivery

The operator reports 80 Pi 4s with 1 GB each and 100 Mb/s switches. Updated the [fleet plan](FLEET.md), mission and staged rollout. Added explicit full-duplex 100 Mb/s tests with a gigabit default. Verified with simulated links and offline fixtures. The pilot's membership and actual uplinks are unresolved. No board was contacted, provisioned or reconfigured for this update.

## 2026-12-19 · Common image and duplicator

The operator identified a 16-port duplicator and a shared UPS and shutdown input on BCM GPIO 21. Adopted a [common master](CLONING.md) with automatic first-boot identity and central inventory. Checked file duplication, signed package candidates and both saved preboot files. The [readiness report](READINESS.md) separates these observations from physical qualification. Added a read-only screen for trusted image files. No media write, board update or shutdown test was performed.
