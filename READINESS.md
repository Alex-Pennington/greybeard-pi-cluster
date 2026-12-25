# Readiness review · updated 2026-12-25 UTC

**80 worker cards released.** The five trays supplied 32 stock cards and 47 earlier copies. One of the earlier 48 copies was missing. Its original board checked in with a different card. The operator supplied a separate replacement for worker 80. The original development pilot was preserved. The [commissioning guide](COMMISSIONING.md) covers management and first-boot status. The section headed “Earlier headless fleet” records the superseded image. Each returning worker needs fresh enrollment and its own current-boot evidence.

## Pi board slots · 2026-12-25 UTC

A designated Pi can run several one-CPU tasks of one named workload at once ([board slots](MANAGEMENT.md#board-slots)), admitted by memory on the board. It is off without a private file on the controller, and the plain worker and its digest are unchanged.

Measured on one board (Tyr, 2026-12-25, `rhizomatica/mercury-rung-sweep`): 2 and 3 tasks at once ran clean, with 3 at about 2.8 times the work of a one-task board. **Four at once has not run:** the board refused the fourth task for memory by the declared figures. Heat and supply under four busy cores are not measured, and one board with 20 tasks is not evidence for the fleet.

The second version (the board alone decides on memory, a refusal frees its slot at once and gives its reason, and an optional measured figure in the slots file) has offline evidence only: `test_board_slots.py`, 41 tests, four of them the play run by Ansible against the local machine. It is not deployed. Done requires its review and deploy by the cluster agent and the canary at 4 tasks.

## Pi loopback class · 2026-12-22 UTC

An arm64 task that declares `network: loopback` can now run on a Pi, in a [network namespace of its own holding only `lo`](MANAGEMENT.md#pi-loopback), under a seccomp filter that allows `AF_INET` TCP and UDP and `socketpair` and refuses `socket(AF_UNIX)`, every other family and any new namespace. The task's own process makes the namespace before exec, unprivileged: no root helper, role privilege or image change. A board takes loopback tasks only after its probe passes for its current boot and worker code (one canary board first); a board that fails is held for loopback tasks only and keeps every other task. Pi tasks without `network` run as before.

Evidence is offline, on Saga: `test_pi_loopback.py` (40 tests), and 30 mutants over the worker, filter, play and controller paths, all killed (two survived a first pass and were killed by a test added for the child's own exit before exec). On Saga, whose kernel restricts unprivileged user namespaces, the real entry and the real probe fail closed: the task is refused and never runs. **Nothing has run on a Pi.** Whether the 6.18 `+rpt-rpi-v8` kernel allows the namespace for the worker account is unmeasured until the first probe. Deploying moves the arm64 worker digest (`general_worker.py`, `general.yml`) once, so earlier Pi receipts stop crediting, and moves every general request's fingerprint. The submitting project still has to add `network: loopback` to `mars-suite/m110a-study-arm64` and get it registered.

## x86 staging, booking headroom, failed tasks · 2026-12-22 UTC

Three fixes found by the live backfill ([staging on a busy host](MANAGEMENT.md#x86-restage), [booking headroom](MANAGEMENT.md#x86-headroom), [failed tasks](MANAGEMENT.md#failed-tasks)). A registered x86 bundle that no host lists makes its request wait, and the lane stages it on busy hosts with a stage-only play. The lane leaves 3,072 MiB per host for bookings (`./fleet x86 set NAME --booking-headroom MIB`), and a refused booking makes the soak give way on that host. A task that uses up its attempts is closed failed and the request completes with failed tasks, creditable; the whole-batch rule, a new failure-ratio stop and the smoke task still end a broken build as `InvalidEvidence`.

Evidence is offline: `test_x86_restage.py` (including a real Ansible run of `x86_bundles.yml` on this machine), `test_task_failures.py`, updated `test_stow`, `test_x86_lane`, `test_x86_large` and `test_x86_bundle` cases, the viewer's `test_server_partial.py`, and a mutation pass over the new paths. **Nothing has run on the fleet.** Deploying moves every general request's fingerprint (`general_job.py`, `spool.py`, `stow.py` in `CODE`; `x86_lane.py`, `x86_book.py` in `PIN_FILES`); no `WORKER_FILES` or role file changed.

## x86 soak backfill · 2026-12-21 UTC

On the x86 lane a soak now runs beside the running primary in the capacity the primary cannot use ([soak backfill](MANAGEMENT.md#x86-backfill), Alex 2026-12-21). The primary plans first every pass; the soak backfills what is left, shortest tasks first, and never starts on a host where one of the primary's unplaced tasks would fit but for the soak, so it delays a primary task by at most one soak task length. Stop, pin change, hand-over, restart, bookings and admission work per request as before. The Pi lane is unchanged. `"x86_backfill": false` in `soaks.json` turns it off.

Evidence is offline: `test_x86_backfill.py` (simulated host behind the real `LaneRoute`, two workloads, the admission invariant checked after every pass), the updated `test_lanes.py` and the viewer's `test_server_lanes.py`, and a mutation pass of 15 mutants over `spool.py` and `x86_lane.py`, all killed. **Nothing has run on the fleet.** Deploying changes `spool.py` (`general_job.CODE`) and `x86_lane.py` (`x86_general.PIN_FILES`), so every running and queued general request's fingerprint moves: a running x86 primary is handed over at once and its receipts carry (no `WORKER_FILES` file changed, so the worker digest stays), a running soak pass drains and a fresh pass follows. Done requires one live pass in which a soak unit runs on Munin beside a primary task that the leftover could not hold, and the primary's next task starting within one soak task length.

## x86 continuous dispatch · 2026-12-21 UTC

An x86 request no longer runs in waves. The lane repeats one short step: it polls the running units, accepts each finished receipt at once, plans the free slots with the wave rules (smoke first and alone) and takes the x86 lock only to audit and launch ([continuous dispatch](MANAGEMENT.md#x86-continuous)). A short task that finishes starts the next task while a long one runs, the x86 lock is held for seconds, `./fleet x86 apply` re-admits an idle host while the other host runs, and a stop drains the running units instead of waiting for a wave. The probe vouches for the manager's own units, so a probe during a run no longer holds the host.

Evidence is offline: `test_x86_lane.py` (about 110 tests including the review proofs, a simulated host behind the real route), the ported lane, stow, bundle and large-task suites, and a mutation pass over `x86_lane.py`, `x86_probe.py` and the drain paths in `spool.py`. **Nothing has run on the fleet.** No unit has been launched, polled or collected by the new step on Munin or Gangleri, the new probe has not been run on a host, and the adoption of a blocking wave's detached units has been exercised only against the simulator. Done requires one live request to refill a slot while a long task runs, `./fleet x86 apply` to apply an idle host during a run, and a stop to drain. The pin effects, risks and deploy order are in the [engineering log](ENGINEERING_LOG.md).

## x86 memory bookings · 2026-12-21 UTC

Agent jobs (Claude and Codex) on the shared x86 hosts can now book memory through cluster admission ([memory bookings](MANAGEMENT.md#x86-bookings), the estate's Sindri plan P5, approved by Alex 2026-12-21). `./fleet x86 book|release|bookings` write and read one file per booking; the general runner's planning and live audit subtract live bookings from a host's free budget, and a booking is refused unless it fits beside the other bookings and the running wave's declared peaks. A booking never displaces a running task. Bookings last at most 7 days and expire on their own. `provision/x86-book-gate` is the forced SSH command for remote callers.

Evidence is the offline suites (`test_x86_book.py`, the viewer's `test_server_x86.py`) and a mutation pass over the fit check, expiry, locking and the forced-command parser. **Nothing is deployed or exercised on the fleet:** no booking has been made on a live host, no key is installed for the gate, no host has been re-applied for the new role fingerprint and no agent job runs under a booked `MemoryMax`. Deploying changes the x86 role fingerprint and the x86 general pin, so every host needs `./fleet x86 activate` and `./fleet x86 apply` and queued x86 requests are requeued ([pin effects](MANAGEMENT.md#x86-bookings)). The caller, not the controller, enforces the memory limit.

## General runner stop and resume · 2026-12-21 UTC

A stopped or failed general-runner primary now keeps its verified receipts for a later request of the same workload, manifest pin, bundle, worker code and architecture. [Stop, stow and resume](MANAGEMENT.md#stop-stow-and-resume) gives the rules. Every carried receipt is verified again under the current code before it counts. The smoke task always runs fresh. Soak passes never carry. Within a lane, soak priority orders only each entry's first pass and the entries then take turns round robin, oldest last pass first, with the same rule for the x86 lane ([Soaks](MANAGEMENT.md#soaks)); the evidence is the offline suite and a mutation pass over the selection, and no rotation has run on the fleet yet. Requests that stopped for invalid evidence are never a source. Evidence so far is the offline test suite and a mutation pass over the credit path. No resumed request has run on the fleet yet. Requests started before this release record no worker digest, so they carry nothing.

## Controller handoff · 2026-12-20 UTC

The desktop stopped [issue 6](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/6) after wave 9 at 14:29 UTC. There were no outstanding assignments. Each of 380 distinct bases had one verified receipt, covering 2,280 waveforms and 4,560 receiver records. The remaining 412 bases belong to the same ticket. Eleven attempts had failed on swap (nine) or power (two). All ten affected bases later verified on other boards. Through wave 7, 80 same-boot network counter comparisons showed no increases in errors, drops or collisions. Final coverage, counters and the historical comparison remain pending.

The destination owner accepted the private copy. Offline checks confirmed 80 enrollments, the pinned build and all 380 original receipt links. Live check-ins, admission, indicator state and continued progress on the destination are separate checks under [issue 8](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/8). Follow the [handoff](MANAGEMENT.md#unattended-handoff) for current status. These are checkpoint counts, with no sustained capacity or modem conformance claim.

## x86 worker class · 2026-12-20 UTC

[Issue 12](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/12) adds a separate [x86 class](MANAGEMENT.md#x86-worker-class) for two estate hosts. It has its own records, admission, role fingerprint and synthetic control. The code and its offline tests are in the repository. Nothing is deployed, no x86 record exists on the production controller and no x86 host has passed admission or run a slot.

| Host | Planned record | Cores, memory | Purpose |
|---|---|---|---|
| Saga | `enabled: false` | 6, 15 GB | Controller and estate services. Stays disabled until its services are reviewed |
| Munin | `enabled: true`, 4 slots | 8, 31 GB | Worker, keeping half its cores for its own services |

A read-only pinned probe of Munin from an isolated checkout, before deployment, reported x86_64, 8 CPUs, about 31 GiB memory with about 25 GiB available, a synchronized clock, a 1 Gb/s full-duplex default-route link, a 53 °C sensor reading, a degraded but working user manager with the `cpu` and `memory` controllers delegated, and no running slots. Every check that does not depend on the role passed. Boot receipt, role, code hash and smoke test are pending until the role is applied. Swap was in use and is recorded only. The probe installed nothing and ran no workload.

The issue 5 and 6 adapters and the 80-board counts stay Pi-only. Done still requires `./fleet status` to report Munin admitted and a synthetic control run to use at least one Munin slot and verify. No x86 capacity or modem claim follows from this class.

## Verified 80-board fleet · 2026-12-20 UTC

**All 80 registered Pi 4 Model B boards ran the issue 5 replay.** Each had an independent boot, physical card, board, machine and wired network identity. The controller verified both login paths, four admission controls per current boot, 80 red LEDs off and no active holds. The 320 visible ARM64 cores describe the hardware. The [tested replay](REPLAY.md) used one CPU per assignment with a 16-fork Ansible limit.

A read-only Ansible comparison of all 80 current boots matched all 635 installed packages and versions against the maintenance canary. All four pinned updates matched. All package audits were clean. All roots were writable with no failed system units or reboot requests. The earlier 79-board snapshot below predates the last enrollment.

From 12:48:17 to 12:54:33 UTC the FIFO processed [issue 5](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/5) in one attempt. Two qualification pairs preceded 80 distributed pairs. All ten repetitions per case agreed on decoded bytes and outcomes, and all 16 unique receiver records matched the historical reference. Peak sampled process-tree RSS was 94.84 MiB and peak temperature was 61.835 °C. Five historical alerts persisted with stable voltage logs. There was no active warning, swap use, reboot or increase in interface errors, drops or collisions. See [per-case results, limits and reproducibility](REPLAY.md).

This establishes a short, bounded receiver workload on all 80 boards. Full-fleet endurance, sustained concurrency, channel qualification and formal performance remain open.

## New physical release · 2026-12-20 UTC

All counts in this table require a successful write, sync and safe ejection of each selected output. Four trays had 16 delivery cards. The last tray had 15 plus the original physical pilot, which was identified and ejected separately. The operator then designated one separate replacement card. The operator waived destination readback. Each card received the same 3,428,360,704-byte sealed image. Enrollment and administrative access are counted separately.

| Tray | Ejected | Start UTC | Synced UTC | Write duration | Throughput | Cumulative |
|---|---:|---|---|---:|---:|---:|
| 1 | 16 | 09:45:52 | 10:06:22 | 1,229.9 s | 44.60 MB/s | 16/80 |
| 2 | 16 | 10:21:44 | 10:42:12 | 1,227.4 s | 44.69 MB/s | 32/80 |
| 3 | 16 | 10:45:21 | 11:05:50 | 1,229.1 s | 44.63 MB/s | 48/80 |
| 4 | 16 | 11:08:21 | 11:28:50 | 1,229.0 s | 44.63 MB/s | 64/80 |
| 5 | 15 | 11:37:48 | 11:56:59 | 1,151.3 s | 44.67 MB/s | 79/80 |
| Replacement | 1 | 12:19:51 | 12:22:11 | 139.8 s | 24.53 MB/s | 80/80 |

### Managed fleet expansion

Each row is cumulative and represents one successful managed run at a specific fleet size. Both operator root login and ordinary Ansible ping were checked for every enrolled board. The power columns count red LEDs confirmed through the kernel. Each flashing board was excluded. Dispatch time runs from placement through acceptance. A pilot can use at most 64 boards for its 64 tasks. The 1,024-task run must have an accepted result from every scheduled worker.

| Complete UTC | Enrolled | Root | Off | Flashing | Pilot workers | Queue workers | Accepted | Dispatch | Peak |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10:52:22 | 32 | 32 | 30 | 2 | 30 | 30 | 1,024 | 17.626 s | 39.433 °C |
| 11:16:21 | 48 | 48 | 44 | 4 | 44 | 44 | 1,024 | 12.425 s | 46.738 °C |
| 11:37:52 | 64 | 64 | 57 | 7 | 57 | 57 | 1,024 | 11.791 s | 56.478 °C |
| 12:04:46 | 79 | 79 | 71 | 8 | 64 | 71 | 1,024 | 10.190 s | 56.965 °C |

#### Installed software

All 79 enrolled boards, including the power holds, had the same 635 installed packages and versions as the maintenance Pi after its signed index refresh and package restoration. The comparison used sorted installed-package names, architecture, status and version from `dpkg-query` on each current boot. All four pinned image updates matched everywhere. All 79 returned a clean `dpkg --audit`, writable root filesystems, zero failed system units and no reboot request. This checks installed state against the canary. Only the canary refreshed repository indexes for this comparison.

#### Short-run capacity

Each run processed the same 1,024 independent synthetic tasks in 128 batches of eight. Every task produced the same error count across the runs, including runs with different placement. Each participating Pi had one execution slot. The controller verified all 2,048 streams and published exactly one result per task. No participating worker's error, drop or collision counters increased in any of these intervals.

| Finished UTC | Workers | Dispatch tasks/s | Submit to result | Overall tasks/s | Mean simultaneous simulations | Batch p95 | Returned bytes |
|---|---:|---:|---:|---:|---:|---:|---:|
| 10:34:45 | 16 | 39.79 | 39.215 s | 26.11 | 9.70 | 2.888 s | 681,357 |
| 10:52:22 | 30 | 58.10 | 52.843 s | 19.38 | 14.25 | 3.213 s | 681,316 |
| 11:16:21 | 44 | 82.41 | 46.946 s | 21.81 | 20.16 | 3.400 s | 681,333 |
| 11:37:52 | 57 | 86.85 | 48.384 s | 21.16 | 21.29 | 3.598 s | 681,271 |
| 12:04:46 | 71 | 100.49 | 69.487 s | 14.74 | 24.54 | 4.147 s | 681,285 |

Submission time includes queue delay, preflight and collection. Mean simultaneous simulations divide the sum of per-task simulation durations by the dispatch interval. This excludes time in the SSH client, scheduler and health checks. Batch p95 is the 122nd shortest of the 128 GNU Parallel job durations. Returned bytes are the sum of the job log’s `Receive` column, excluding SSH overhead.

Mean simulation time ranged from 243.82 to 245.28 ms per task. The highest process RSS was 21,356 KiB. The lowest sampled available memory during these jobs was 624,156 KiB. Setup and collection account for much of the elapsed time on short jobs. These observations apply to the synthetic control only. Sustained capacity and modem throughput remain unmeasured.

#### Power and management observations

At 79 boards, all 316 ARM64 cores were visible on Pi 4 Model B Rev 1.1 hardware. Each worker had four cores, a distinct physical card, machine, boot, board, Ethernet and pinned host identity, synchronized time, matching Python 3.13.5 and a full-duplex 100 Mb/s link. The final 15 boots brought the initial number of flashing boards to eight. Of 45 cards with older registrations, 44 returned by physical card ID. The one missing card was absent from all 79 new boots.

The first 71-worker recovery exercise interrupted one disposable process after publishing its first result. Another Pi replayed that result and finished the remaining seven tasks in the slice. The conflicting duplicate was rejected. All 1,024 results reconciled in 14.271 seconds with no counter increases and a peak of 56.965 °C.


At 64 boards, 256 ARM64 cores had checked in. All 64 passed ordinary Ansible and direct operator root access. The latest 16 included three more boards with undervoltage and throttling flags. Their journals showed five, one and one voltage drops respectively, with matching recovery messages at inspection. The four earlier holds had clean current flags. All seven boards were flashing and excluded. None of the seven showed storage faults in that check.

At 32 registered boards, all 32 reported synchronized clocks, four ARM64 cores, verified image installation, active check-in and 100 Mb/s full-duplex Ethernet. The first 16 completed a second Ansible configuration pass with zero changes and all 64 admission checks passing again.

One returning board had a power hold from the previous campaign but clean flags on this boot. A different Pi recorded undervoltage and throttling during this boot. Its kernel logged two drops, each with 4.032 seconds between detection and recovery. The four-condition admission check stopped on that Pi. The second drop occurred while the board was already excluded, 639 seconds after the first detection. The flags were historical at inspection. Neither held board logged a storage fault during that check. Both timers read back 400 ms on and 600 ms off with alternating brightness. The physical supply paths remain unverified.

### First 16 new boots · 10:36 UTC

All 16 Pi 4 Model B Rev 1.1 boards enrolled automatically over wired Ethernet. The interval from the first to last registration was 253 seconds. The controller checked distinct hardware serials, MAC addresses, machine IDs, boot IDs, card IDs, SSH host keys and names. All 16 returned a pinned direct operator root login and an ordinary Ansible ping. The first Ansible job confirmed red PWR off in the kernel on each board. No current power flags were set. The three earlier power holds remain in force on boards outside this group. No visual check is implied.

| Check | Result |
|---|---|
| Capacity | 64 observed ARM64 cores, 927,312–927,316 KiB visible memory per board, 16 provisional synthetic slots |
| Baseline | 16 expanded filesystems, four required package versions, active check-in, GPIO 21 configured, Python 3.13.5 |
| Health | 16 synchronized clocks and 100 Mb/s full duplex. Zero swap use. Lowest sampled available memory 693,236 KiB |
| Admission | Each current boot returned four accepted synthetic controls against controller replay |
| Pilot | 16 contributors, 64 tasks, 128 streams, 6.4 million bits, native validation passed. Error totals 0, 125,898, 36,449 and 3,848 |
| Managed queue | 16 contributors, 64 tasks each. All 1,024 accepted in one attempt, 2,048 streams. Dispatch through acceptance took 25.736 s. Submission through publication took 39.215 s. Peak 36.511 °C, maximum process RSS 21,356 KiB |
| Interruption | Interrupted a single process after its first result. A different Pi replayed that result and completed the slice. The conflicting duplicate was rejected. All 1,024 accepted in 29.827 s, peak 36.998 °C |
| Cross-check | Both 1,024-task runs produced the reference error totals 0, 2,013,622, 585,448 and 60,891. No increase in RX or TX errors, drops or collisions during either run |

The drained maintenance Pi refreshed signed indexes and had no outstanding package upgrades. Ansible installed `pv` 1.9.31-1, confirmed the executable, applied an upgrade request with zero changes and restored the original 635-package state. The package database check was clean. This demonstrates installation, removal and a no-op upgrade. A version transition still needs a newer candidate. The [reboot fix](ENGINEERING_LOG.md) and renewed admission were verified on this same Pi.

All 16 clocks synchronized despite the known cloud-init warning about the missing netplan patch module. One other board changed boot during installation, then rejoined with unchanged identity. The prior boot journal was unavailable. No cause was established. Keep watching this board. The short synthetic controls establish dispatch and result handling only. Sustained load, full-fleet acceptance, GPIO wiring and modem performance remain open.

## Earlier headless fleet · 2026-12-20 UTC

**Controller snapshot at 09:28 UTC.** This review used existing receipts. No new remote probes, card handling or workloads were performed for the plan.

| Evidence | Result |
|---|---|
| Media | 48 distinct delivery records through tray 3. All 48 copies previously passed full readback and ejection. No tray 4 write receipt. |
| Identity | 45 checked in. Unique board serials, wired MACs, cards, boot IDs, names and machine IDs. 14 original lease registrations and 31 image registrations. |
| Access | 45 pinned Ansible pongs under the ordinary account. One earlier direct root login was refused and its noninteractive elevation test failed. Zero proven root-managed workers. |
| Runtime | All 45 report Pi 4 Model B Rev 1.1, four ARM64 cores, 927,316 KiB visible memory, expanded roots, four bundled package versions and the GPIO 21 overlay. No memory controller in the reported cgroup set. |
| Network and startup | 45 synchronized clocks and 100 Mb/s full-duplex links. All 45 reported the known cloud-init module warning. The last group added 15 registrations over 115.7 seconds. |
| Workload | 42 admitted, three held with historical undervoltage and throttling. All three previously returned `0x50000` over pinned SSH. No active flag at that check. |
| Outstanding | 35 of the 80 boards have no matched registration. There are 32 unwritten cards and a three-card gap among the 48 written. The three power holds are separate, registered machines. |

The private controller records include the most recent SSH receipts, per-boot admission results, pilot summary, detached request, accepted results and before/after counters. The controller's `ready` field is synthetic workload eligibility. No proof of administrative access, physical slot mapping or stable operation over 24 hours follows from it.

Both sealed files matched their release digests. Both include `PermitRootLogin no`, disable root in cloud-init and contain no root authorized-keys file. The first derivative lacks the automatic check-in client. The second adds it. The [one-time installer](cluster/clone_firstboot.py) performed the four local updates. The [Ansible role](provision/apply.yml) operates without elevation. The previous release tests did not prove ongoing maintenance.

### Earlier group of 30 workers

**30 physical Pis enrolled. 29 passed workload admission. One held for a power event.** The first fully managed tray booted on wired Ethernet. All 16 new boards announced themselves and completed pinned SSH registration within a 152-second window from first to last registration. No manual hostname or lease assignment was needed for this group. The first two trays account for 32 verified cards. Two original first-tray worker identities remain unconfirmed.

| Measured across 30 distinct workers | Observation |
|---|---|
| Hardware and runtime | Raspberry Pi 4 Model B Rev 1.1, four ARM64 cores and 927,316 KiB visible RAM per board. Python 3.13.5 and matching kernel |
| Provisioning | 30 expanded roots, 30 complete package sets, GPIO 21 present, active check-in services and the same recorded cloud-init module warning |
| Network and clock | 30 synchronized clocks and 100 Mb/s full-duplex Ethernet links |
| Active pool | 29 admitted synthetic slots. One worker held after a recorded undervoltage and throttling event |
| Workload | All 29 healthy nodes participated in 128 slices of eight tasks. Exactly 1,024 accepted, 2,048 streams and zero missing or retried tasks |
| Resources | 18.017 s dispatch through acceptance. 40.407 °C peak and 21,352 KiB maximum process RSS. No increase in RX or TX errors, drops or collisions |

The 29-worker trial reused the expanded manifest. Its four error totals matched the workstation and 14-worker runs. These are short synthetic measurements. The hardware has 120 observed cores across the enrolled boards. Production concurrency still requires a separate workload-specific qualification.

One worker repeatedly returned [firmware flag 0x50000](https://www.raspberrypi.com/documentation/computers/os.html#get_throttled). The historical undervoltage and throttling bits were set. Neither current condition bit was set at inspection. Exclude this board from work until the physical supply path is checked and a clean boot passes admission. The controller now holds flagged boots before retrying configuration. It re-evaluates a changed boot on the next authenticated check-in. Never actuate the shared shutdown input to test individual nodes.

### First enrollment group

The first 16 destination cards passed full readback. Fourteen were matched to live, distinct Raspberry Pi 4 Model B Rev 1.1 workers. Two cards still lack a confirmed endpoint. The first 14 used the operator's DHCP assignments, local Ethernet verification, forward and reverse name resolution and stable public key observations. One supplied MAC was partial. This was constrained first-use trust. No independent physical pin was obtained for these boots. All subsequent logins use the stored pins. No subnet search or legacy password is needed.

| Live evidence | First 14 workers |
|---|---|
| Identity | 14 distinct board serials, cards, machine IDs, boot IDs, MACs, SSH keys and names |
| Compute | Four ARM64 cores per board, 56 observed cores, 927,316 KiB visible RAM each, one provisional synthetic slot per board |
| Runtime | Trixie, kernel 6.18.65+rpt-rpi-v8, Python 3.13.5, matching pilot source |
| Boot | Root filesystem expanded to 30,916,050,944 bytes, four verified package versions installed on all 14, GPIO 21 overlay present |
| Initial health | Synchronized clocks, 100 Mb/s full duplex, 30.180–36.024 °C, zero throttle flags or swap in use |
| Ansible Core 2.20.12 | 14 pongs, active user services, automatic address check-in, 14 configuration receipts, repeat pass with zero changes, unreachable nodes or failures |

All 14 reported [cloud-init exit 2](https://docs.cloud-init.io/en/latest/explanation/return_codes.html) with no fatal errors. The only recoverable warning was the unshipped cc_netplan_nm_patch module. The release's cloud.cfg matched its package record and the cloud-init file list omitted that module. The [health check](provision/worker_health.py) recognizes only that exact warning alongside successful networking, update and identity checks. Keep it visible for the next OS release. The GPIO declaration cannot establish physical shutdown or UPS behavior.

Each worker now also exercises the installed batch runner during Ansible admission. The four results per board matched independent controller replay on all 14. The current policy requires these receipts before scheduling. Checked the normal deployment pass with zero configuration changes.

The second tray's initial write stopped on operator instruction. All 16 original destinations were matched again by port, insertion sequence, partition layout and original master prefix. A full replacement write with [automatic enrollment](MANAGEMENT.md) began after a real Pi passed isolated new-member registration and verified renewal. The managed derivative passed both filesystem checks. It retained the original boot record and byte-identical Linux partition.

### Managed physical trays · 2026-12-20 UTC

The managed image is 3,428,360,704 bytes. Each full tray transfers 54,853,771,264 bytes in each direction. All counts below require complete SHA-256 and length matches, partition verification and successful ejection. Live enrollment is tracked separately.

| Tray | Matched and ejected | Write including sync | Full readback | Released total |
|---|---:|---:|---:|---:|
| 2 | 16/16 | 1,220.9 s at 44.93 MB/s | 1,324.7 s at 41.41 MB/s | 32/80 |
| 3 | 16/16 | 1,229.1 s at 44.63 MB/s | 1,507.1 s at 36.40 MB/s | 48/80 |

## Infrastructure evidence

### Physical master · 2026-12-20 UTC

The actual development card matched the trusted pilot host key, partition sizes, Trixie release and 635-package inventory. The original SSH session could sync storage but could not authorize shutdown. The FAT dirty flag was the sole difference between boot sectors. The working copy passed filesystem checks after correction. The original card was read and safely ejected.

Captured 31,914,983,424 bytes with a 4 KiB block size. Applied the [physical master procedure](CLONING.md). PiShrink v26.12.18 enabled systemd expansion. Cleared residual key data from six unused blocks and confirmed all 185,693 unallocated ext4 blocks contain zeroes. The 3,428,360,704-byte master passed FAT, ext4, raw key, identity, firmware and boot reference checks. The 100 Mb/s test profile is available. Four verified ARM64 updates are included for local installation on first boot. The headless fleet table records subsequent boot checks. UPS and GPIO 21 operation remain untested.

### First physical tray · 2026-12-20 UTC

**16 of 16 cards matched.** The pilot reader had been safely ejected before the one 16-output dcfldd run. The verified set includes the interrupted destination from the earlier attempt. Each card has the expected partition boundaries and a matching SHA-256 over exactly 3,428,360,704 bytes. All 16 were released after readback. The private ledger retains per-port results. No destination backups were made for this batch.

| Operation | Quantity | Elapsed time | Aggregate throughput |
|---|---:|---:|---:|
| Write and sync 16 cards | 54,853,771,264 bytes | 20 min 25 s | 44.79 MB/s |
| Flush buffers and read back four at a time | 54,853,771,264 bytes | 25 min 06 s | 36.42 MB/s |

The tray took 45 min 47 s from write start through verification, excluding capture, preparation, physical handling and ejection. These measurements apply to this hub and card set. Worker counts require separate boot evidence.

### Duplicator and image review · 2026-12-19

The controller enumerated 16 USB card readers sharing a 480 Mb/s upstream path. They reported the same serial value. Match physical USB paths and logical units for each operation. A private dcfldd 1.9.1 file-only test produced 16 identical outputs, including a partial final block. Physical write speed and readback were unmeasured at that point. With a 3,120,562,176-byte image, a full write and readback for 16 cards would carry about 99.9 GB across that path. Its ideal lower bound is 27 minutes 44 seconds before overhead.

The saved preboot pilot file has a fixed hostname. Its Linux partition is byte-identical to the stock image and contains no SSH host key. The newer single-board builder seeds one. Both saved preboot files lack the reported GPIO 21 shutdown configuration. The operator selected the physical development card as the source for the current rollout.

Signed Trixie indexes and the stock ARM64 package database yielded four candidate upgrades, zero new installations and zero removals in both the workstation and emulated ARM64 APT simulations. Four downloaded packages matched their signed-index SHA-256 values and passed an offline installation simulation. This finding applies to the stock file on the review date. The shipped cards' package versions remain unknown. Follow [the cloning procedure](CLONING.md) before physical rollout.

### Existing station before card capture

The verified Pi 4 Model B Rev 1.1 has four cores, 927,316 KiB visible RAM, ARM64 Trixie, kernel 6.18.65+rpt-rpi-v8 and full-duplex gigabit Ethernet. The live recheck found synchronized NTP, clean throttle flags and an enabled, active queue. Its systemd configuration requests 512 MiB and 32 tasks. The Pi did not expose the memory controller during the diagnostic trial, so the requested memory cap cannot be relied on. Four concurrent workers are an application limit. CPU isolation and enforced per-experiment budgets remain unverified.

The watchdog was active at 60 seconds. Zram has a loop device backed by /var/swap. Both differ from the inherited 10-second and RAM-only preferences. No backing I/O appeared during the short trials. Later endurance testing observed a scheduled backing write. Keep the current settings pending recovery and storage testing. A temporary 8 MiB file and three 8 MiB SSH round trips passed integrity checks. Full media endurance and supply margin remain unknown.

## Measured capacity

Each functional run processes 6.4 million uncoded BPSK bits in 64 tasks. Times include task startup and local publication. Each column represents one run per worker count.

| Workers | Initial seconds | Fan connected seconds |
|---:|---:|---:|
| 1 | 27.47 | 27.35 |
| 2 | 14.82 | 14.86 |
| 3 | 11.04 | 11.13 |
| 4 | 9.05 | 8.94 |

Four workers achieved 3.06× speedup in the second series. Two complete four-worker queue jobs took 9.41 and 9.40 seconds from scheduler start to finish, about 0.68 million synthetic bits/s excluding queue wait and workstation collection.

| Four-worker in-memory run | Seconds | Repeated batches | Peak °C | Minimum available KiB |
|---|---:|---:|---:|---:|
| Cooling changed during trial | 301.15 | 75 | 60.374 | 741,240 |
| Fan connected throughout | 303.68 | 76 | 58.426 | 751,652 |

The second run processed 486.4 million synthetic bits at about 1.60 million bits/s with a persistent process pool. It omits per-task publication. The two cooling conditions were uncontrolled and fan RPM was unavailable. Neither trial triggered observed throttle flags, swap use, link errors or the selected kernel alerts. Four workers are provisional for short synthetic runs only. No 24-hour rating, modem real-time factor or fleet throughput is established.

## Scheduling and result evidence

The workstation rechecked three completed queue jobs against the source digest and task manifest. Each contained 64 accepted records and 128 distinct seed values on Python 3.13.5. The jobs reused the same streams. This yields 64 distinct experiments across 192 executions. Service restart resumed partial work, duplicate retries preserved the original output, and local tests rejected conflicting records.

| Control | Errors per 1,600,000 compared bits | BER |
|---|---:|---:|
| Clean | 0 | 0 |
| 0 dB Eb/N0 | 125,898 | 0.07868625 |
| 3 dB Eb/N0 | 36,449 | 0.022780625 |
| 6 dB Eb/N0 | 3,848 | 0.002405 |

All noisy totals passed the pilot's six-standard-deviation check against 0.5 erfc(√(Eb/N0)) with linear energy ratio. This checks synthetic plumbing only. Production record fields, channel qualification and formal test procedures remain outstanding.

## Distributed execution · 2026-12-20 UTC

The [Ansible role](provision/apply.yml) maintains the private worker pool. The workstation hosts authoritative manifests, independent receipts and atomic acceptance. The original [Slurm reference](reference/submit.sh) was not used. The controller and ARM Python patch versions differ. Validation reran the original checker on the Pi runtime, including strict four-host mode. The four-, fourteen-, twenty-nine- and forty-two-host pilots used identical tasks and produced exactly the error counts in the control table above.

| Workers | Distinct tasks per run | Streams | Bits | Observed worker window | Dispatch through collection | Peak °C |
|---:|---:|---:|---:|---:|---:|---:|
| 4 | 64 | 128 | 6,400,000 | 4.168 s | 7.703 s | 36.998 |
| 14 | 64 | 128 | 6,400,000 | 1.602 s | 5.631 s | 36.511 |
| 29 | 64 | 128 | 6,400,000 | 2.931 s | 9.607 s | 46.738 |
| 42 | 64 | 128 | 6,400,000 | 4.274 s | 10.860 s | 45.764 |

The later detached run on 42 scheduled workers produced accepted results from all 42, with 24–32 tasks per worker. The controller replayed the ledger validation from the saved files and matched the published receipt and per-boot counters. There were 128 successful slices, 1,024 distinct accepted results, 2,048 streams, no retries, no missing results and no increases in endpoint RX or TX drops, errors or collisions. The four error totals were 0, 2,013,622, 585,448 and 60,891. Dispatch through acceptance took 13.756 seconds. Submission through publication took 47.869 seconds. Peak recorded temperature was 46.738 °C and maximum task RSS was 21,292 KiB.

### Earlier interruption and recovery trials

GNU Parallel then dispatched the [expanded synthetic manifest](cluster/rehearse.py) in eight-task slices. An isolated process was deliberately terminated after returning one valid record. The controller reissued the same slice on a different Pi, preserved the original result, accepted the other seven, and rejected an injected conflicting retry. Revalidation confirmed 129 slice attempts including the planned failure, 1,024 accepted task IDs, 2,048 distinct streams, 102,400,000 bits and zero missing tasks. Every worker contributed 72–80 accepted tasks. The four error totals matched the workstation rehearsal below. The campaign took 33.826 s including recovery and ledger verification, excluding preflight and final health collection. Peak temperature was 38.459 °C and maximum reported process RSS was 21,288 KiB. No observed increase in RX/TX drops, RX/TX errors or collisions occurred between endpoint checks. Accepted task records occupied 680,342 bytes.

An independent normal submission through `./fleet submit` completed 128 batches with 1,024 accepted results in 29.836 s. It needed no retries, matched the same totals and showed no network counter increases. The normal job and the recovery job used the same experiment IDs. Count 1,024 distinct experiments across those executions.

The persistent FIFO completed an independent detached request on the 14-board pool in 30.381 seconds of dispatch and acceptance. A separate controller recovery trial restarted only the queue service during its own disposable request, after 14 slices completed. The controller retained the first attempt, automatically ran the request again and published exactly one final report. The second attempt took 30.395 seconds of dispatch and acceptance. Both reported 1,024 accepted, zero missing, matched controls and no endpoint counter growth. These timings exclude controller restart, preflight and follow-up health checks. This was a process restart with intact storage and powered workers. A host outage or storage loss still requires separate testing.

Remaining work includes physical worker and switch mapping, cold boot and UPS verification, controller backup and recovery, enforced aggregate memory limits, failure of an entire node, sustained-load acceptance and the planned Slurm partition. These results characterize synthetic tasks only.

## Reproduction

Use the commands in [README](README.md). Compare each functional/soak pair with compare_station.py. Use cluster/control.py status and fetch for retained jobs. Raw traces, connection details and audit records remain in private local/ storage. Keep generated reports separate. The source [risk review](reference/Review.md) documents statistical and standards limitations.

## Workstation expansion rehearsal · 2026-12-18

Four local processes exercised 1,024 unique experiments with 2,048 streams distinct from the earlier pilot. The ledger reconciled 1,024 scheduled IDs with exactly one publication each. Four concurrent replays preserved the original accepted record. An independent check of saved results passed the synthetic bounds. The clean, 0, 3 and 6 dB groups returned 0, 2,013,622, 585,448 and 60,891 errors respectively over 25,600,000 bits each.

The independent distributed trial above reused this manifest definition. Its controller-owned storage is distinct from a shared filesystem. The new on-demand controller check saw three complete jobs with no alerts. Continuous alert delivery and a 24-hour endurance run remain outstanding.

## Endurance gate failed · reviewed 2026-12-19

The four-worker trial started at 11:15:26 UTC on 2026-12-18 and stopped at 11:36:30 UTC that day. The terminal trace showed 1,264.047 seconds, 307 verified batches and 57.939 °C peak. The station and workstation copies matched byte for byte.

The first changed network counter was eth0 rx_dropped, from zero at 1,202 seconds to three at 1,264 seconds. The guard stopped the run. The next-day reading was eleven. Link speed remained 1 Gbps, carrier count was unchanged and CRC and missed packet counters were zero. The cause is unresolved. A nonzero driver-specific mdf_err_cnt had no matched starting sample. Do not infer a physical fault from this evidence alone.

Collect time-aligned driver, interface and kernel backlog deltas at idle and under controlled traffic before another trial. Retain the failed evidence. Require a fresh uninterrupted 86,400-second run for acceptance.

## Diagnostic trial stopped · 2026-12-19

The attempt starting at 11:18:03 UTC stopped after 8,344.052 seconds and 2,055 verified batches. The peak was 58.913 °C. One receive drop occurred. The terminal condition was a zram backing write. The rpi-zram-writeback timer ran successfully at 13:36:32 UTC, inside the last checkpoint interval. Kernel swap-in, swap-out and OOM kill counters remained at zero when checked after the stop.

The [kernel zram documentation](https://docs.kernel.org/admin-guide/blockdev/zram.html) defines the third backing statistic in 4 KiB units. One such unit was recorded. The service schedule and counters are consistent with idle writeback. They provide no evidence of workload memory exhaustion.

## Fresh diagnostic trial · 2026-12-19

A new four-worker run began at 14:19:50 UTC with no elapsed time carried over. Observe backing writes separately while stopping on swap use, paging, OOM kills, zram I/O errors and backing reads. Any receive drop or backing activity requires review and prevents strict acceptance.

## Pilot stopped by operator · 2026-12-19

The operator ended the diagnostic soak at 23:39:31 UTC. The service was inactive and the regular queue remained active with three complete jobs. The last complete checkpoint preceded the stop by 39 seconds. Its trace matched the Pi byte for byte. Only the measured interval below is credited. No 24-hour qualification was achieved.

| Partial result | Observation |
|---|---|
| Verified duration | 33,540.762 seconds across 561 checkpoints, longest gap 61.753 seconds |
| Work | 8,209 repetitions of the 64-task synthetic control, 52,537,600,000 repeated bits, 1.566 Mbit/s |
| Resources | 16,418 health samples, 58.913 °C peak and 710,008 KiB minimum available |
| Memory and storage | No observed paging, OOM kills, zram I/O failures or backing writes |
| Ethernet | 15 additional receive drops, no recorded link change, RX or TX errors, CRC errors, missed packets or kernel backlog drops |

The strict network criterion failed. The drop cause is unresolved. The run was intentionally stopped early. Repeated synthetic controls do not establish modem performance.
