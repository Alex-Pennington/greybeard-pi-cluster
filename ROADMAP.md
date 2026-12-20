# Engineering roadmap and acceptance checklist

Follow the [mission](MISSION.md). Check a box only for the scope supported by evidence. Record decisions in the [log](ENGINEERING_LOG.md) and update [readiness](READINESS.md). Milestones 1 and 2 are open. Milestones 3–9 are planned.

## 1. Infrastructure acceptance

- [x] Inventory one Pi 4 and verify ARM64, memory, Ethernet, clock, thermal and throttle telemetry.
- [x] Verify one-node headless management, persistent service configuration and short guarded trials.
- [x] Verify on-demand controller health summaries and private append-only reporting for the pilot.
- [x] Record the operator-reported delivery of 80 Pi 4 boards, 1 GB per board, on 100 Mb/s switches.
- [x] Exercise 16 simultaneous file outputs and screen the saved OS images offline. See [cloning procedure](CLONING.md).
- [x] Capture the physical development pilot, sanitize the image and shrink with auto-expansion enabled.
- [ ] Verify the entire image on all 16 physical destination cards after a single dcfldd write.
- [ ] Demonstrate distinct headless boots from two identical copies. Verify the bundled updates, GPIO 21 button, UPS shutdown and restored power.
- [ ] Reconcile 80 unique physical boards with the private inventory. Check pilot membership, image, kernel, RAM, boot, power, cooling and clock.
- [ ] Record switch ports, uplink paths and negotiated speed and duplex. Measure synchronized result bursts and idle/load drop counters per switch group. See [fleet plan](FLEET.md).
- [ ] Validate first-boot trust on a fresh board. Demonstrate repeatable provisioning, rollback and a second configuration pass with no unexpected changes.
- [ ] Establish centralized management, health alerts, durable logging, storage backup and restore. Verify CPU and memory enforcement.
- [ ] Demonstrate unattended cold start, worker failure recovery and safe draining on isolated recoverable hardware.
- [ ] Diagnose the receive drops that stopped the first endurance trial. Compare idle and loaded counters before retrying.
- [ ] Measure safe per-model concurrency and complete a monitored 24-hour sustained run at that load. Preserve counter deltas and account for every failure.

Exit when the fleet reliably sustains the measured load. Use the [rollout gates](reference/Plan.md) for escalation and rollback.

## 2. Distributed validation

- [x] Exercise a local FIFO, one through four workers, checked collection and service restart recovery.
- [x] Validate 64 synthetic tasks, 128 distinct streams per run, theoretical error controls and duplicate replay on one board. Test conflicting publication locally.
- [x] Rehearse 1,024 distinct IDs, 2,048 streams and four concurrent retries on the workstation.
- [ ] Establish controller capacity, matched identities, protected scheduler credentials, clock agreement, shared atomic publication and matching Python patch versions.
- [ ] Run the [four-host pilot](reference/README.md) on an isolated partition. Verify the expected four identities, common manifest, all 64 IDs, 128 streams, health and theoretical controls.
- [ ] Interrupt, requeue and migrate work. Reject conflicting duplicates and reconcile scheduler accounting with accepted results and unresolved failures.
- [ ] Scale the distributed scheduler to at least 1,000 distinct tasks with unique streams, stable retries and a complete acceptance ledger.

Exit when every experiment has exactly one accepted result and all missing, failed and repeated attempts are accounted for.

## 3. HF channel qualification

- [ ] Implement or integrate a Watterson channel with AWGN, independent Rayleigh paths, adjustable delays and powers, Gaussian Doppler spectra, frequency offset and reproducible processes.
- [ ] Measure realized powers, delay, spectra, independence and noise against an independent implementation. Justify tolerances before comparison.

Exit with a qualified channel and versioned calibration evidence.

## 4. Production modem integration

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
