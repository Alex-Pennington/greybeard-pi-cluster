# Engineering roadmap and acceptance checklist

Follow the [mission](MISSION.md). Check a box only for the scope supported by evidence. Record decisions in the [log](ENGINEERING_LOG.md) and update [readiness](READINESS.md). Milestones 1 and 2 are open. Milestones 3–9 are planned.

## Current operational handoff · 2026-12-20

- [x] Confirm persistent management and the read-only local viewer on the original controller.
- [x] Stop at checked wave 9. Verify the transferred 80 enrollments, one active ticket and 380 winning receipt links offline. Retain the disabled source for rollback.
- [ ] Verify fresh registrations, per-boot controls, indicator state and another checked wave on the [production controller](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/8).
- [ ] Finish the single [issue 6](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/6) pass and report the reviewed comparison on [issue 3](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3).
- [ ] Resolve [residual swap holds](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/9) without weakening worker admission.
- [ ] Verify [power indication timing](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/10) during long waves.
- [x] Check aggregate snapshots with the receiving application and synthetic inputs offline.
- [ ] Obtain operator approval and verify [live Cluster watch publication](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/11) with the desktop offline.

## Fresh administration release · 2026-12-20

The operator authorized a new 80-card campaign. See [commissioning](COMMISSIONING.md). Counts below the earlier decision refer to the previous image.

- [x] Preserve the earlier registry, independent workload results and three power holds.
- [x] Seal the corrected pilot-derived image with separate operator and Ansible public authorizations and the first red LED job.
- [x] Complete four 16-card trays with sync and ejection. Destination readback was waived by the operator.
- [x] Complete the final 15 worker cards and preserve the original pilot. All 79 delivery cards in the five trays were synced and safely ejected.
- [x] Provision the separately supplied replacement for the one missing delivery card. Verify 80 successful writes, syncs and ejections.
- [x] Verify 79 distinct headless boots, both login paths, all 635 package versions and actual LED states. Complete the 64-task pilot and both 1,024-task campaigns with eight supply holds.
- [x] Verify 64 distinct registrations, operator root logins and ordinary Ansible pings. Run both controls on all 57 eligible workers and verify seven flashing power exclusions.
- [x] Confirm root and ordinary logins and the healthy LED state on the first 16 boards. Verify installation, removal, a headless reboot and renewed admission on one board.
- [x] Complete the 64-task pilot, 1,024-task queued campaign and interrupted 1,024-task campaign on the first 16 boards.
- [x] Verify the flashing PWR indication on two physical Pis, one with a previous alert and one with a new undervoltage event. Both were excluded from the scheduler.
- [x] Record voltage events and restore workers automatically after 300 seconds of good power, four admission checks and a protected LED confirmation. Verify that a recurring drop restarts the wait.
- [x] Repeat Ansible configuration on 16 current boots with zero changes and 64 successful controls.
- [ ] Verify a real signed package version transition when an update is available. The canary was current after refreshing its indexes.
- [x] Reconcile 80 independent boot identities, both administrative and unprivileged access, current-boot admission controls and managed workload receipts.

## Earlier recovery decision · 2026-12-20

The [recovery plan](RECOVERY_PLAN.md) and [adversarial review](ADVERSARIAL_REVIEW.md) document a hold. No media or live work has been resumed by this review.

- [x] Recheck the sealed regular image files, local controller status and previous workload evidence. Separate ordinary SSH from administrative access.
- [ ] Establish an authorized, nonphysical administration path for an existing worker. Stop if it is absent.
- [ ] Verify dedicated root access, separation from ordinary jobs, recovery, role-based maintenance, actual installation, upgrade and rollback on one designated Pi.
- [ ] Prove a headless reboot, stable identity, renewed management, rejection of unauthorized root access and post-update workload evidence.
- [ ] Resolve the release, enrollment, power hold, targeting and media handoff defects in the plan before expansion.

## 1. Infrastructure acceptance

- [x] Inventory one Pi 4 and verify ARM64, memory, Ethernet, clock, thermal and throttle telemetry.
- [x] Verify one-node headless user access, persistent service configuration and short guarded trials.
- [x] Verify on-demand controller health summaries and private append-only reporting for the pilot.
- [x] Record the operator-reported delivery of 80 Pi 4 boards, 1 GB per board, on 100 Mb/s switches.
- [x] Exercise 16 simultaneous file outputs and screen the saved OS images offline. See [cloning procedure](CLONING.md).
- [x] Capture the physical development pilot, sanitize the image and shrink with auto-expansion enabled.
- [x] Verify the entire image on all 16 physical destination cards after a single dcfldd write.
- [x] Demonstrate distinct headless boots, expansion and four installed updates on 14 identical copies.
- [x] Establish [user-level Ansible configuration](MANAGEMENT.md), strict SSH pins, checked-in worker health and repeat application with zero changes across 14 boards.
- [x] Automatically validate four reference results per configured boot before admitting workers. Exercise 14 live boards with zero additional configuration changes.
- [x] Complete the first 16-card batch with the managed seed. Confirm all 32 cards across two trays independently of the worker count.
- [x] Verify tray 3 using guarded write, sync, full readback, partition checks and ejection. Total 48 of 80.
- [x] Include the remaining 32 stock cards in the fresh administration release.
- [x] Verify automatic first boot, SSH registration and user-level Ansible configuration on a 16-card tray. Confirm 30 boards enrolled and 29 workload-tested.
- [x] Confirm 45 distinct ordinary SSH logins and four admission conditions on 42 workers.
- [ ] Reconcile the three written-card gaps through trusted inventory evidence.
- [x] Carry the three earlier power holds through reimaging and verify the automatic five-minute return policy on those boards. Physical wiring remains a separate hardware check.
- [ ] Verify the GPIO 21 button, UPS shutdown and restored power on isolated hardware.
- [ ] Reconcile 80 unique physical boards with the private inventory. Check pilot membership, image, kernel, RAM, boot, power, cooling and clock.
- [ ] Record switch ports, uplink paths and negotiated speed and duplex. Measure synchronized result bursts and idle/load drop counters per switch group. See [fleet plan](FLEET.md).
- [ ] Validate first-boot trust on a fresh board. Demonstrate repeatable provisioning, rollback and a second configuration pass with no unexpected changes.
- [ ] Establish centralized management, health alerts, durable logging, storage backup and restore. Verify CPU and memory enforcement.
- [ ] Demonstrate unattended cold start, worker failure recovery and safe draining on isolated recoverable hardware.
- [ ] Diagnose the receive drops that stopped the first endurance trial. Compare idle and loaded counters before retrying.
- [ ] Measure safe per-model concurrency and complete a monitored 24-hour sustained run at that load. Preserve counter deltas and account for every failure.

Exit when the fleet reliably sustains the measured load. Use the [rollout gates](reference/Plan.md) for escalation and rollback.

## 2. Distributed validation

- [x] Reconcile a 42-board pilot and a 42-board expanded run with 1,024 accepted tasks, 2,048 streams, no missing results and no observed endpoint counter growth.

- [x] Exercise a local FIFO, one through four workers, checked collection and service restart recovery.
- [x] Validate 64 synthetic tasks, 128 distinct streams per run, theoretical error controls and duplicate replay on one board. Test conflicting publication locally.
- [x] Rehearse 1,024 distinct IDs, 2,048 streams and four concurrent retries on the workstation.
- [ ] Establish controller capacity, matched identities, protected scheduler credentials, clock agreement, shared atomic publication and matching Python patch versions.
- [x] Run the original 64-task synthetic control across four and fourteen physical Pis with matching manifests, identities, health, all 128 streams and native validation.
- [x] Interrupt a disposable process, migrate the slice, retain the accepted retry winner, reject a conflict and reconcile every scheduled attempt.
- [x] Execute 1,024 distinct experiments through the distributed scheduler on 14 workers with 2,048 streams and zero missing results.
- [x] Submit a detached request and recover a second one after restarting the controller queue process. Verify retained evidence and one final report.
- [ ] Exercise the [Slurm reference](reference/README.md) in an isolated partition and demonstrate whole-worker and controller failure recovery.

Exit when every experiment has exactly one accepted result and all missing, failed and repeated attempts are accounted for.

## 3. HF channel qualification

- [ ] Implement or integrate a Watterson channel with AWGN, independent Rayleigh paths, adjustable delays and powers, Gaussian Doppler spectra, frequency offset and reproducible processes.
- [ ] Measure realized powers, delay, spectra, independence and noise against an independent implementation. Justify tolerances before comparison.

Exit with a qualified channel and versioned calibration evidence.

## 4. Production modem integration

- [x] Reproduce the eight historical KG7HF and Greybeard fixed-file pairs on 80 independent Pi 4 boards with the [reviewed Ansible job](REPLAY.md). This evidence covers receiver replay only.

- [ ] Connect known data, real TX/RX, decoder and comparison. Include clean and deliberately failing cases, acquisition and synchronization measurements.
- [ ] Reproduce across independent Pi 4 boards. Measure memory and processing speed by mode. Retain Pi 5 comparison as a separate target if that hardware becomes available.

Exit with one independently reproducible unattended modem experiment.

## 5. MIL-STD-188-110A baseline

- [ ] Trace issued clauses to machine-readable definitions covering every required rate, interleaver and condition.
- [ ] Report BER versus SNR, confidence intervals appropriate to dependence, acquisition failures, losses, all verdicts and supporting evidence.

Exit with a reproducible, traceable simulator-based 110A report.

## 6. DSP optimization

- [ ] Compare adaptive equalizers, timing, carrier recovery, synchronization thresholds, Doppler tracking, channel estimation, interleaving and decoding using matched trials and independent confirmation.

Exit with statistically supported improvements and no regressions in required modes.

## 7. Expanded coverage

- [ ] Establish repeatable baselines separately for 110B, 110B Appendix C, 110D wideband, 141A/B ALE and MELPe voice quality.

Exit with documented evidence for each supported implementation.

## 8. Distributed station laboratory

- [ ] Measure station density and exercise ALE, scanning, sounding, link quality, messaging, acknowledgments, congestion, interoperability, interruption recovery and long-duration operation over virtual channels.

Exit with repeatable scenarios and network and application metrics. Keep physical RF separately authorized.

## 9. Continuous engineering

- [ ] Trigger reproducible builds, functional tests, selected BER and ARM64 regressions, release comparisons and automated reports. Schedule long campaigns overnight or in idle capacity.

Exit with a reviewable engineering evidence package per release.
