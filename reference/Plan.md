# Rollout plan and decision gates

The stages below are proposed operating criteria. Record the operator, date, evidence directory and decision for each stage. Stop at a failed gate and repeat it after correction.

## 1 • Inventory and baseline — cluster operator

Collect the read-only snapshots in README.md. Use the [current fleet plan](../FLEET.md). Match all 80 expected boards by audited physical identity and check for duplicate hostnames and boot IDs. Record model, memory, architecture, image, kernel, network interface, cooling, supply, storage and controller placement. Resolve missing telemetry and existing warnings. Save the previous configuration and ensure one board can boot independently of the results share.

Use an initial Pi 4 canary, then cover each switch group and materially different hardware revision. Apply changes one at a time. Keep a recoverable image, tested headless recovery path and previous kernel. Test time synchronization, persistent remote logging and monitoring before making journals volatile. Verify the watchdog actually runs before relying on it. Roll back the last change if a canary develops resets, I/O errors or new network stalls. Repeat configuration automation and require zero unplanned changes.

## 2 • Calibrate capacity — operator and DSP engineer

Run the supervised test in README.md. Use 75 °C as an initial conservative ceiling and require clean flags throughout. Test the real executable separately at one through four concurrent jobs, increasing only if memory allows. Include 75, 600 and 2400 bps and one wideband case where supported. Record model, worker count, wall time, simulated time, cgroup peak memory, minimum available RAM, swap growth, temperature and error counters. Use a fixed input across board revisions. Reduce slots on thermal, memory or throughput regression.

On a controller with headroom, configure synchronized clocks, consistent UIDs, protected Munge credentials, Slurm and a restricted shared directory. Use slurmd -C as an inventory input. Reserve system memory explicitly. Configure select/cons_tres with CR_Core_Memory, task/cgroup and a tested cgroup v2 policy appropriate to the installed version. Check the live limits and test enforcement on a disposable job. Label only observed models, memory classes and verified link profiles. Keep unhealthy nodes drained.

## 3 • Prove scheduling and recovery — operator

Run the four-host pilot. Require 64 unique task records, 128 distinct seed values, four expected hosts, passing synthetic controls and no new health events. Compare against a local rehearsal using the same Python version. Run a separate recovery exercise on idle test nodes. First replay a completed task. Then requeue a sufficiently long test job with scontrol requeue and verify the restart count, same task identity and one accepted result. A controlled loss-of-node exercise requires an isolated worker, recoverable storage and explicit maintenance arrangements. Do not interrupt the controller or shared storage.

## 4 • Qualify one modem condition — DSP engineer and reviewer

Obtain the issued procedure and transcribe the row twice or have it independently reviewed. Record document ID, revision, page, clause, mode, interleaver, bit definition, required duration, allowed segmentation, SNR convention and decision rule. Block unattended execution for any missing field.

Keep a separate test runner. Generate known bits, modulate, apply the calibrated channel, receive, align and count. Derive independent data, noise and per-path streams from a versioned experiment ID, canonical row, parameter set and replicate. Exclude worker and retry IDs. Save commit, executable and configuration hashes, RNG version, seeds, node, clock, health flags, time, memory, sent and compared bits, errors, erasures, acquisition and loss events. Use distinct outcomes for invalid execution and measured failure.

Check path delays using impulses and characterize individual complex path coefficients before summing. Verify mean powers, envelope distribution, path independence, Doppler spectrum, two-sigma width and noise calibration against the procedure. Repeat over independent seeds and compare with an independent implementation. The proposed ±5% is a screening tolerance only where meaningful. Use absolute tolerances near zero. Reject unexplained deviations.

Require clean loopback, a known-bad failure and reproducible golden vectors. Run one reviewed condition for its full required duration. Have a second reviewer reproduce the verdict from raw records. Until then label results exploratory.

## 5 • Expand to 80 — release owner

Add workers in small groups. Run 24 hours at the measured slot counts. Track every boot ID, network timeout delta, kernel alert, temperature, throttle event, memory peak, failed task and missing telemetry interval. Require all expected hosts reporting, no unexplained restarts or missing records, and no new power, thermal, OOM or network failures. Drain affected nodes and repeat their burn-in after repair. Keep external backups of the manifest and validated records.

Run verified 110A conditions first, then 110B Appendix C and 110D as applicable. Keep additional SNR points in a research series. Publish the procedure references, calibration evidence, raw records, failures and reproduction commands together. Reserve one board of each model for soak tests. Defer real-time station experiments until a separate sustained network and audio timing trial succeeds. Field testing is a separate project stage.
