# Greybeard hardware and network plan

**All 80 worker cards released, including one separately supplied replacement.** The original development pilot is separate. See [current commissioning](COMMISSIONING.md) for operator access, power indication and previous campaign isolation. Counts for the original 48 cards are historical.

Follow [the 16-port duplicator procedure](CLONING.md) for a common image, automatic first-boot identity and staged admission. Keep the original test card available for rollback.

## Reported delivery · 2026-12-19

The operator reports **80 Raspberry Pi 4 boards, each with 1 GB, connected through 100 Mb/s switches**. The [Pi 4 Model B product brief](https://pip-assets.raspberrypi.com/categories/545-raspberry-pi-4-model-b/documents/RP-008344-DS-7-raspberry-pi-4-product-brief.pdf?disposition=inline#page=3) lists a quad-core processor. The working estimate is 320 physical cores and 80 GB installed across separate memory domains. Each process must fit its own host alongside Linux, monitoring and other workers.

The previous 30-board mixed-model scenario is historical. The original [gigabit pilot](READINESS.md) supplies one hardware data point. Verify whether it belongs to the delivered set before counting it. Switch count, topology, uplink speeds, board revisions, storage and OS state remain unverified. No host names or addresses follow from the board count.

## Managed fleet

Use the [Ansible controller](MANAGEMENT.md) for the current rollout. Newly imaged workers announce their identity and address. The management service applies the released role on first enrollment and each new boot. The first delivery group uses an operator-lease bootstrap. Dynamic inventory and SSH pins remain private. One provisional synthetic slot per healthy Pi is the measured distributed test profile. The control path uses GNU Parallel for independent slices. Slurm and cgroup qualification remain planned.

## x86 hosts

Two estate x86 hosts are planned as a separate [x86 worker class](MANAGEMENT.md#x86-worker-class): Saga (6 cores, 15 GB) and Munin (8 cores, 31 GB). Saga remains the controller and its record stays disabled until its services are reviewed. Munin is planned for 4 slots. Each slot runs under the operator's user service manager with CPU and memory caps. x86 hosts never count toward the 80 Pi boards, the Pi `ready` count or the issue 5 and 6 rosters. They take only the synthetic control until a submitting project accepts x86 results. No x86 KG7HF binaries are built. Each host is measured before its cap is raised.

## Work placement

Use the workstation for scheduling, authoritative manifests, acceptance and durable result storage. Keep the tested one-node service intact. Its private station file selects one endpoint. Do not install it 80 times as a distributed scheduler.

Transfer code and immutable definitions once per revision. Generate symbols, noise, channel realizations and waveforms on the worker from deterministic streams. Process bounded blocks in memory and write compact summaries. Stage large captures only for selected failures and reproducibility samples. Bound retries and local scratch use. Publish and validate results by experiment ID. Stagger initial software distribution and burst collection.

Start qualification with one worker on a designated board. Increase one through four for each candidate workload. Measure available RAM, per-process proportional memory, swap, backing I/O, throttling and throughput. Verify actual cgroup enforcement before relying on configured limits. The original pilot exposed no memory controller. Four synthetic workers are a data point for that workload. Production DSP slots remain unassigned.

## What 100 Mb/s means

A single 100 Mb/s path carries at most 12.5 MB/s in one direction before overhead. A switch with multiple independent paths can carry more in aggregate. Map the controller port, switch-to-switch links and shared uplinks before treating any one rate as the entire cluster limit.

| Planning case | Payload calculation | Implication |
|---|---|---|
| Completed synthetic jobs | Two previously collected four-worker JSON bundles measured 55,536 and 55,523 bytes, with 9.410 and 9.399 seconds of processing | If 80 nodes sustained the same pace, their combined return payload would average about 3.78 Mb/s |
| Synchronized returns | 80 × 55,536 bytes = 4.44 MB | One shared 100 Mb/s path would need about 0.36 s at line rate before overhead |
| Live complex samples | 48,000 samples/s × 2 components × 4 bytes × 80 boards | One float32 I/Q stream per board would require 245.76 Mb/s across a common path |
| Local buffering | 48,000 × 2 × 4 × 1,800 seconds | A single 30-minute stream occupies 691.2 MB before intermediate arrays. Process in blocks |

Sizes are decimal. These are application payload estimates. They exclude SSH setup, status polling, shared filesystem metadata, retransmissions and competing traffic. Repeated synthetic bits measure local computation. They never need to traverse the switch. Measure goodput, transfer tail latency, controller load and drop deltas before spending on upgrades.

## Admission and expansion

1. Reconcile physical assets privately. Record unique board identity, switch and port, uplink group, negotiated rate and duplex, power and cooling group, boot media, OS build, RAM, designated SSH destination and trusted pin. Reserve a separate row per physical asset. Keep missing evidence blank. Never infer a host from a row number.
2. Use only an explicitly designated, trusted Pi. Audit read-only, verify ARM64 and synchronized time, then compare idle and loaded counters. Test a board per switch group and hardware revision. Validate headless recovery before expanding.
3. For the [short tests](README.md#single-station-follow-up) declare the intended **access port** rate with `--expected-mbps 100` on both functional and soak runs. Default is 1000. New traces require full duplex. Reject mixed profiles, 10 Mb/s, missing evidence, changes in link state and unaccounted counter growth. A 100 Mb/s uplink alone does not imply the board port has that rate.
4. For future long tests, stage the matching `cluster/ethernet.py` beside `cluster/endurance.py` if the deployed station predates that module. Use the same expected rate. Preserve historical traces and the independent strict network verdict. Do not replace files in an active trial.
5. After qualification, exercise four distinct designated hosts across switches. Measure local-only work, simultaneous result publishing and a representative software distribution separately. Confirm that the controller can accept every result exactly once under interruption. The Slurm reference requires a shared path and cannot use a collection-only directory as a substitute.
6. Expand by switch group after each gate passes. Keep unhealthy boards drained. Complete the [roadmap](ROADMAP.md) at measured sustainable load, including recovery, full-duration endurance and 1,000 distinct distributed experiments.
