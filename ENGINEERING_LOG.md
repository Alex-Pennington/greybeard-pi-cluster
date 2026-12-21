# Engineering log

Append dated changes, evidence, limitations and the next decision. Keep raw identifiers and logs in restricted storage.

## 2026-12-21 · General runner: stop, stow and resume

- Ruling: Alex, 2026-12-20: jobs get stopped and requeued freely, and "stopping only loses the work that's incomplete". Before this change, a general request that stopped (`reviewed build changed` on a code pin or policy change, the restart limit, the verifier unreachable) kept its accepted receipts under `local/controller/jobs/<id>-N/accepted/`, and a requeue started from zero.
- Change: new module [`provision/stow.py`](provision/stow.py), with small hooks in `spool.py` and `general_job.py`, documented in [MANAGEMENT.md](MANAGEMENT.md#stop-stow-and-resume). `./fleet stop --job ID` ends a general request at its next wave boundary as `operator stop`. Every failed general primary gets a `stowed` index of the receipts its own waves accepted, and nothing is deleted. A new primary with the same workload, manifest pin, bundle hash, worker digest and architecture credits those receipts before its first wave. Each one is first re-checked under the current code: the receipt shape and metrics, the arch and class, and the project verifier again in the sandbox. The smoke task always runs fresh and gates completion. The ramp counts only fresh receipts. Soak passes never carry and are never a source.
- Adversarial review (Tyr), fixed on the branch:
  - A receipt recorded nothing about the worker code that produced it. A request's `context` now records a worker digest over `general.yml`, `general_worker.py`, `power_window.py` and `worker_health.py`. Only an origin with the same digest is credited, so a change to controller code alone still resumes.
  - The first version credited only an allowlist of failures, so a play timeout or an Ansible fault lost every receipt. Repeated invalid evidence and the board refusal cap now raise `InvalidEvidence(ValueError)`. The spool records the class as `failure` and the message as `failure_reason`. Every other failure credits, because each receipt is verified again.
  - One malformed origin ledger (a bad plan, or a non-integer `attempts`) stopped every new primary. `sources()` now skips and logs such an origin, and bounds the attempt range.
  - The accepted file could be swapped between verification and the link. It is now opened once, those bytes are verified, and the same inode is linked through `/proc/self/fd` and compared after linking. `os.link` calls link(2), which does not follow the `/proc` link, so the link passes `src_dir_fd` to get linkat(2) with `AT_SYMLINK_FOLLOW`.
  - Power tolerance for a re-check comes from today's marks. A stray stop marker on a non-general request is removed with a log line.
- Tests: `provision/test_stow.py` covers each case in the brief: stop then requeue, a code pin change then requeue, tampered, rejected and copied receipts, a manifest or bundle change, the architecture, soaks, the smoke, the credit time budget and a verifier outage during credit. It also covers the review cases and holds Tyr's five review tests, ported. `viewer/test_server_resume.py` checks that a resumed row counts carried tasks as completed, that throughput counts each receipt once, and that feeds v3 to v5 validate. A hand-run mutation pass of 50 mutants over `stow.py`, the spool hooks and the `general_job.py` hooks ended with no survivors.
- Pin effect: `stow.py` is added to `general_job.CODE`, and `general_job.py`, `spool.py` and `manage.py` change. So the general-runner fingerprint changes, and every queued or running general request fails `reviewed build changed` on the next controller pass. Those requests have no worker digest in their context, so they are stowed but carry nothing: their requeue runs from zero. Resume applies to requests started after this release. `spool.py` and `manage.py` are inputs to `kg7hf.fingerprint` and `matrix_job.fingerprint`, so a queued or running issue 5 or issue 6 request also fails `reviewed build changed`. The synthetic `spool.build` pin, `manage.policy()`, the Pi role and the x86 role are unchanged, so `./fleet activate` is not needed. Restart the manager service to load the new code.

## 2026-12-20 · x86 slot account setup script

- Ruling: Alex ruled Saga ready for cluster work. Saga's record (`x86-saga`, designated, disabled, 2 slots) leaves `disabled` through the new host setup sequence in [MANAGEMENT.md](MANAGEMENT.md#x86-host-setup).
- Script: [`provision/setup-x86-account`](provision/setup-x86-account) replaces the hand setup that gave Munin its `gbx86`. It is root-run and idempotent, and plans everything first. It refuses an existing account or home it would have to destroy to fix, refuses while `/etc/cron.allow` exists, and makes every change through no-follow directory descriptors. The user-unit masks are worked out on each host from its enablement links, and linger is enabled last. `--dry-run` runs without root.
- Saga dry run, unprivileged, against its real state: 15 masks (dirmngr, the five gpg-agent sockets and `gpg-agent.service`, keyboxd, `pk-debconf-helper`, `launchpadlib-cache-clean`, snapd's session agent; socket, timer and the service each activates), against Munin's 27 desktop units. No `gbx86` user or group, no `/etc/cron.allow` or `/etc/cron.deny`, `at` not installed. Sudoers files are unread without root. systemd 255 `user@.service` delegates `pids memory cpu`, so no drop-in is needed.
- Open: Saga's environment generators give a fresh user manager `QTWEBENGINE_DICTIONARIES_PATH` (from `libqt6webengine6-data`'s `/etc/environment.d` file) and no `GTK_MODULES`, `GSM_SKIP_SSH_AGENT_WORKAROUND` or `SSH_AUTH_SOCK`, read from `30-systemd-environment-d-generator` with an empty home. `x86.MANAGER_ENV` is Munin's environment, so Saga's probe is expected to hold the host on `hooks.environment` until that difference is settled. The script does not change the system environment.
- Offline tests only (`provision/test_setup_x86_account.py`). Nothing was run as root; no account, host or service state changed.

## 2026-12-20 · x86 bundle slot: fixes for the adversarial review

- Orphans (HIGH): a task that forked or setsid-forked and exited left a process in the unit, the launcher refused with 71 and held the host, and the FIFO stalled. The runner is now a child subreaper (`PR_SET_CHILD_SUBREAPER`) before it forks the task. After the leader exits, or on a timeout, it kills every pid in the unit's `cgroup.procs` but the launcher and itself, through the descriptor the launcher opened before Landlock, and loops (at most about 2 s) until only those two remain and are reaped. Survivors fail the attempt as `Task left processes running` and do not hold the host; 71 stays for a process the runner could not remove. The review's PoC, run on Saga in a private user scope against the real `cgroup.procs`: exit 2, the orphan dead, the scope empty. Packing and the launcher's cleanup now come after the sweep, which closes the packer and cleanup races (5, 6); a test shows a file an orphan appended to every 10 ms is fixed once `run()` returns.
- Found while mutation-testing the timeout path: `wait4(pid, WNOHANG)` fills its rusage even while the child runs, so the old timeout branch (`if usage is None`) never killed or waited for the leader after the first poll and left it running. It now keys on whether the leader was reaped; the sweep is the second net.
- A task faster than the first `wait4` left `polls` at 0, and `verify()` requires `polls > 0`. Every check now counts.
- ld.so (MEDIUM): `EXECUTE` on the ELF interpreter lets the slot run any file it can read as `ld.so FILE`, because Landlock checks the `execve`, not `ld.so`'s `mmap`. The rule stays for PR #19's dynamic binaries, and the claims are corrected in `x86_task.py`, `x86_slot.py` and MANAGEMENT.md: that code still runs inside the slot's Landlock domain, seccomp, `NoNewPrivileges` and cgroup, and can do no more than `ctypes`. New optional `build.static_only` (boolean, x86 only, default false) puts `static_only: true` in the assignment, so it is in the gated argv. An assignment without it is unchanged. The child then drops the interpreter rule. The review's ld.so PoC on Saga (ABI 4): with the rule, `ld.so work/x` exits 0; without it, `ld.so` itself is denied (126).
- Disk (MEDIUM): the task process applies a second, scope-only Landlock ruleset (`LANDLOCK_SCOPE_SIGNAL`) before any bundle code, so it cannot signal or stop its runner; the runner fails the attempt (`Signal scope`) if that call fails, and the receipt records `landlock_abi` and `scope`. The launcher parent polls once a second and measures `work/` (allocated blocks, each inode once, plus deleted files still open in unit processes), counting a unit process it may not read (non-dumpable) or a mapped deleted file as unbounded (both measured on Saga: `/proc/PID/fd` and `maps` are hidden, `map_files` needs `CAP_SYS_ADMIN`). Past `scratch_mib + output_mib` it kills the unit and exits 73, an attempt failure (outcome `scratch`). On SIGTERM it kills the unit and removes the scratch. It re-reads `cgroup.procs` for survivors before its cleanup kill.
- Yama (LOW): `CONFINEMENT` adds `SystemCallFilter=~process_vm_readv` and `~process_vm_writev` (`@system-service` allows both through `@ipc` on systemd 255). The self-check calls each with a pid that does not exist and one valid byte each way, so an allowed call answers ESRCH and only the filter answers EPERM; on Saga both ways, the EPERM case in a transient user unit built from the same entries. The probe reads `/proc/sys/kernel/yama/ptrace_scope`, and admission holds a host below 1 or without Yama (`yama`). `expected_confinement()` adds `process_vm`.
- Staging (INFO): a request whose bundle digest no enabled host's receipt lists now fails at submit with that reason, instead of waiting forever on `Route.ready()` returning nothing.
- Mutation testing (`.tmp/mut/mutate2.py`, local, not committed): 83 mutants over `x86_slot.py`, `x86_task.py`, `x86.py`, `x86_general.py` and `general_job.py`, all killed on the final code. That is the earlier worker's 36 verify-step and ruleset mutants, adjusted to the current text, and 47 new ones for the subreaper, sweep, reaping and leader kill, the task's scope, the poll, the disk measure, the unit kill, SIGTERM cleanup, `static_only`, `process_vm`, Yama and staging. Of the new ones, one survived the first sweep (no leader kill, made equivalent by the sweep). It exposed the dead timeout branch above and is killed now.
- Pin effect: the x86 role fingerprint changes (`CONFINEMENT`, `x86_slot.py`, `x86_task.py`, `x86_general.py`), as does `x86.code_hash()` (`x86_task.py`): hosts are `pending` until `./fleet x86 activate` and `./fleet x86 apply`. Every x86 request fingerprint changes (`x86_general.py`, `x86.py`, `x86_slot.py`, `x86_task.py`), and every general request of either class with `general_job.py`, which this branch already changed. The synthetic pin changes with `x86.py`. `manage.POLICY`, the Pi role and the issue 5 and 6 pins are unchanged.
- Unverified until Munin: the task's real scope-only `landlock_restrict_self` (Saga has ABI 4; the test skips here), the survivor sweep and disk poll inside a real slot unit, and Munin's Yama value. The first bundle receipt there must show `landlock_abi` 6 or more and `scope` `signal`. Offline tests and local user units on Saga only; no host, Pi or service was touched.

## 2026-12-20 · General runner on the confined x86 slots (PR #19 bundle interface)

- Schema: `general_job.load()` accepts `build.architecture` and `target.architecture` `x86_64`, and refuses a build and target that differ. An x86 manifest is refused above one slot's limits: `peak_ram_mib` 448 and `timeout_seconds` 200, since `MemoryMax=512M` holds the launcher too and `RuntimeMaxSec=240` includes staging. The slot confinement is unchanged.
- Routing: an x86_64 manifest's tasks go only to x86 slots (`x86_general.Route`), and an arm64 manifest's only to Pis. There is no fallback in either direction. `spool.consume` skips the two-ready-Pi minimum and power tolerance for an x86 request. One FIFO and one request at a time, so either class at the head blocks the other behind it.
- Staging: the controller computes a canonical manifest (path, mode 0500 for pinned binaries and 0400 otherwise, SHA-256, sorted, canonical JSON) from the registry-pinned ZIP. `./fleet x86 apply` copies the verified extraction to `bundles/DIGEST/` and `DIGEST.json` in the slot account's staging directory, and the role receipt lists the digests.
- Launcher: the new `bundle` mode verifies the manifest digest, the listing (no symlink, special file, extra or missing file, traversal, oversize file or bundle, or other mode) and each file's hash, reading each file once with `O_NOFOLLOW` per component. It writes the verified bytes to `scratch/SLOT/bundle/` with read-only directories. Landlock grants `EXECUTE | READ_FILE | READ_DIR` on that directory only, `EXECUTE` on the resolved ELF interpreter file, and a read of `/proc/cpuinfo`. The child closes every inherited descriptor before `x86_task` runs. A Python task runs in-process through `runpy`, so `/usr/bin/python3` needs no `EXECUTE`.
- Soak: a code change under a running pass already fails only the ticket ("reviewed build changed"), and soak_decision does not count that as a failed pass. New tests show the next idle consume starts pass 2 for an arm64 and an x86 entry.
- Pin effect: `general_job.py` and `spool.py` are in `general_job.CODE`, so every queued or running general request fails once with `reviewed build changed`. Soak entries continue. `x86.ROLE` adds `x86_task.py` and `x86_general.py` and `x86_slot.py` changed, so the x86 role fingerprint and `x86.code_hash()` change: hosts are `pending` until `./fleet x86 activate` and `./fleet x86 apply`. `x86.py` changed, so the synthetic pin changes. `manage.POLICY`, the Pi role and the issue 5 and 6 pins are unchanged.
- PR #19 as submitted is refused (512 MiB, 1800 s). Its Signal Lab render needs a writable `/tmp` through glibc `tmpfile()`, which the slot denies and cannot make private without a mount namespace. Both are for the submitter.
- Mutation testing of the launcher's verify and confinement-order code: 36 mutants. 34 were killed on the first run; the two survivors (a multi-component path over 160 characters, a file swapped for a link to identical bytes) got tests and are killed. The real-Landlock ordering test skips on this controller (ABI 4); it runs on a kernel with ABI 6 or later.
- Unmeasured until a pilot bundle runs on Munin: whether `scratch/` is on a `noexec` mount, and NumPy and OpenBLAS under `MemoryDenyWriteExecute`. Offline tests only; no host, Pi or service was touched.

## 2026-12-20 · General runner: reserve no longer charges a request its own RAM cache

- Defect: in `modem-110-peak` (floor 690 MiB, peak 480 MiB), three retries of the fifth task each landed on a board that had already run a task of the same request. Each failed at the first step, `general_worker.py reserve`, on `available >= min_available_mib`. The request's `gb-general-<token>` RAM cache persists on a board between its tasks and is charged against MemAvailable, so a board idling near 714 MiB read about 660 and failed a floor its own cache caused. The floor already budgets the bundle.
- Worker: `reserve` adds back what the existing slot folder holds on tmpfs before comparing with the floor (`general_worker.held`). It counts regular files owned by the worker user on the folder's own filesystem, once per inode, by allocated blocks, and only when the folder is tmpfs. The ownership, mode and directory checks in `slot()` still run first and raise before any credit. The credit applies to the floor comparison only: swap, temperature, carrier, power and the 128 MiB minimum read the raw figure. The measured gap (about 54 MiB) is larger than the bundle zip alone (about 12 MiB); the credit is whatever the folder actually holds, not the gap, so it can fall short of it.
- Controller: a first-step failure (reachable host, `ok=0`, `failed=1`, no receipt) is board-side and says nothing about the task. `reconcile_wave` now records it as `refused`; `submit` does not count it as an attempt but keeps that board out of the task's next wave, and stops the request for review after nine refusals of one task (`REFUSALS`). Without the exclusion the lowest-sorted board would be retried every wave. Without the cap a request nothing could run would wait for boards forever. A host that fails after the first step, is unreachable, or returned a receipt is still a failed attempt. Older `checked` files have no `refused` key and read as none.
- Left alone: the controller's `ready` filter still drops boards whose last reported MemAvailable is under the floor, so later waves prefer boards without the cache. The worker credit is the backstop when that reading is stale. Making the controller credit a cache it cannot measure would guess a size.
- Pin effect: `general_worker.py`, `general.yml` and `general_job.py` are in `general_job.CODE`, so they change the general-runner fingerprint and every queued or running general request fails with `reviewed build changed` on the next controller pass. They are not in `manage.POLICY`, so `manage.policy()` is unchanged and `./fleet activate` is not needed. The manager service must be restarted to load the new controller code. Merge when the ledger holds no queued or running general request, or resubmit the one that is.
- Offline tests only. No fleet, host or service state was touched.

## 2026-12-20 · Mixed Pi and x86 synthetic campaign, hw_class on Pi records

- Issues 15 and 16, released together as one Pi policy change after issue 6 completed. The ledger has no queued or running request, so no pin change strands a ticket.
- `./fleet submit`, `./fleet recovery` and the synthetic `./fleet enqueue` add enabled, ready x86 hosts that pass a live pinned preflight. They take a slot-weighted share of the slices alongside the Pis, and the Pis always keep at least one slice. Two ready Pis are still required. A disabled, stale, unadmitted or busy x86 host is never selected. `./fleet pilot`, issues 5 and 6, the general runner and soaks stay Pi-only. The coordinator confirmed the `./fleet pilot` scope. See [which commands use x86 slots](MANAGEMENT.md#which-commands-use-x86-slots).
- An x86 fault never fails the Pi workload, by the coordinator's ruling after adversarial review. Exhausted x86 retries, a controller replay mismatch, a dispatch fault or a host that reboots during the run sends the affected slices back to the Pis, which record them as `pi4`. The run records why. A post-run probe that cannot read the boot ID is `probe failed`, not a reboot.
- The x86 share lives in `provision/x86_synthetic.py`, which `campaign.py` loads only for a campaign. Pi admission (`manage.smoke_receipt`) and the issue 5 and 6 adapters import `campaign.py` without loading any x86 code. `x86_hosts.pin_file` now replaces the pin atomically, and only when it changes.
- Pi task records from `batch_worker.py` and `pilot_worker.py` now carry `hw_class: pi4` and `arch: aarch64`, and the Pi checks require them. The synthetic summary and the 64-task pilot summary group results by class under `classes`. Top-level worker counts keep their Pi-only meaning. The public feed reads only `accepted` and `missing`. The viewer's description of every request in the current ledger hashes identically on `origin/main` and on this branch.
- Pin effects: `batch_worker.py` and `pilot_worker.py` change `manage.policy()`, so `./fleet activate` re-reconciles every board, and the issue 5, issue 6, general and synthetic pins change with it. `spool.py` also changes the general pin. The synthetic pin also reads `campaign.py` and now `x86_synthetic.py`, `x86.py`, `x86_hosts.py` and `x86_worker.py`. `x86_hosts.py` is in `x86.ROLE`, so the x86 role fingerprint changes too, and `./fleet x86 activate` and `./fleet x86 apply` are needed before an x86 host is ready again.
- Offline tests only: a `./fleet submit` run through `manage.main` verifies with tasks on both classes. Recording stand-ins replace the Ansible verify play, GNU Parallel and the pinned x86 route. Mutation evidence:
  - Against the pre-change code, 18 of the 33 new or changed tests fail. The other 15 include the exclusion tests, which hold vacuously on Pi-only code.
  - 31 targeted mutants of the new code were applied one at a time, each against the tests named for it. All 31 were caught, one only after an assertion was added to the `./fleet submit` test.
  - After re-review, 8 more mutants covered the four fixes, and all were caught. The fixes: every x86 row of a slice shared with a rebooted host moves (with a two-host test), validate's x86 row check catches a row that slipped past dispatch, a held host beside a ready one is never selected, and faults in x86 setup, the slice split, the x86 record write, the post-run check and the summary drop x86 instead of failing the run. The first 31 mutants were not re-run after these fixes.
  - The mutants cover the controller replay, reboot and probe-failure checks, the probe retry count, the `verify_batch` class demand and grouping, the x86 Python-version guard, the Pi slice floor, the fallback paths, row dropping, lock timing, the missing-python and unreadable-release exclusions, lazy loading, the `x86_manifest` pops, the pin-file writes, Pi row class fields, host selection, the two-Pi floor, the `./fleet pilot` exclusion and the pin input sets.
- No fleet, host, service or controller state was touched.
- Open: the x86 share is a static split by slot count, not by measured throughput. No mixed run has executed on the production controller.

## 2026-12-20 · General runner, soak scheduler and power tolerance

- Operator ruling relayed by the cluster coordinator: build a general runner and a soak scheduler, and let two named low-voltage boards run after issue 6. Independent review shaped the design.
- Added `provision/general_job.py`, one reviewed adapter for schema_version 2 job files, with a hash-pinned registry, bundle and binary pins, a fingerprint rechecked before each wave, a smoke qualification phase, ramped waves, three attempts per task on distinct boards and first-receipt hard links. The project verifier runs through a root-owned systemd-run wrapper as a DynamicUser with no network. Its one-time install needs sudo (`provision/setup-verify-sandbox`). A fixture in #1's shape passes the contract. #1 itself is not converted and nothing is registered.
- Added soaks to the existing manager from an operator-edited private file, with priority order, pass, deadline or until-removed stops, a link to a completed primary, and logged skips for unregistered entries. Primaries preempt at a wave boundary. Each pass is a new request.
- Added an operator marker for power tolerance on named boards. Active firmware conditions, swap and temperature still stop work. No marker was created.
- Fixed independent review findings the same day. The verifier wrapper's interpreter line passed `-I -B` as one argument and exited 2 every time; it now reads `-IB`, the installer executes the installed copy as a self-check, `argv.json` is opened without following links and capped, and the unit adds RestrictNamespaces, SystemCallFilter=@system-service and ProtectProc=invisible. The smoke task must exit with `smoke.expect_exit`. The public feed producer no longer stops on a general or soak job (contract gap for a later version). clear-swap understands general-runner waves and paused soaks, and `release` hands clear-swap's own drain to power recovery when a later power warning holds the board. Worker RAM caches are released on every terminal path and on pause. Tolerance covers only the `0x10000` and `0x50000` under-voltage history with a restored journal. Pinned binaries run by absolute path. Restart-lost waves cost no attempt. Tolerance checks in `state()` and `valid()` are read-only, and the distributed pilot excludes tolerated boards. `verify_sandbox.py` changed, so rerun `sudo provision/setup-verify-sandbox` after review; the controller refuses to verify until the installed copy matches.
- Offline tests only. No fleet, service or controller state was touched. Changed `power_window.py`, `apply.yml`, `batch_worker.py`, `pilot_worker.py` and `campaign.py` alter the released policy and the synthetic manifest, so the role needs review and `./fleet activate` before the manager uses them.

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

## 2026-12-19 · Operator stop and first tray

Stopped the isolated endurance service on request. Verified the private trace against the pilot and preserved the partial result separately from the stop record. The queue remained healthy. The [partial run](READINESS.md) did not satisfy the 24-hour or zero-drop gates.

Recovered one missing microSD slot by reattaching the idle reader's driver. All 16 Buster cards had distinct reported fixed addresses, a common public SSH host identity and the same GPIO 21 shutdown declaration. Do not enroll that shared identity. The destination cards are to be reimaged without backups. One write from a preboot candidate was interrupted on operator instruction. The affected card requires a complete rewrite. The authorized source is the physical development pilot. Use the [Kennesaw State sequence](CLONING.md) for the whole tray.

## 2026-12-20 UTC · Physical pilot capture

Followed the [Kennesaw State sequence](CLONING.md) with the operator's development card. Verified its public identity and complete installed package inventory. Captured the full source, corrected the FAT shutdown flag on the copy and checked both filesystems. Prepared the common first boot, wired DHCP, shutdown input and four local ARM64 packages. Shrunk the capture with automatic expansion enabled.

Found six old SSH key payloads in free blocks after shrinking. Cleared unallocated ext4 blocks and verified the remaining signature against the byte-identical cloud-init example from the original OS image. Added a release check for this failure mode. Safely ejected the source reader. Started one 16-output dcfldd process, including the previously interrupted card. No destination backups were retained.

## 2026-12-20 UTC · First 16-card tray verified

Wrote one physical-pilot master to the full tray from 00:34:22 through sync at 00:54:47 UTC. Read back 54,853,771,264 bytes between 00:55:04 and 01:20:10 UTC. All 16 complete lengths, SHA-256 digests and partition layouts matched. Safely ejected all 16. Preserved the private master and receipts outside Git. [Measured throughput and remaining boot checks](READINESS.md) are recorded separately.

## 2026-12-20 UTC · Ansible fleet and distributed execution

Stopped the initial second-tray write on operator instruction and retained the interruption record. Confirmed 14 first-tray workers using the supplied leases and first-use host pins. Verified independent identities, ARM64, expanded filesystems, clock, Ethernet and all four local updates. Traced the common cloud-init warning to a missing package module. Kept the working network configuration.

Installed Ansible Core 2.20.12 on the controller. Tested user-level check-in on one Pi, then all 14. A repeat application made zero changes. Tested first admission in an empty isolated registry with a live worker. Prepared the automatic-enrollment seed on a private physical-master derivative, verified the Linux filesystem remained byte-identical and began a fresh 16-output second-tray write.

Ran the four- and fourteen-board synthetic pilots. Both passed native checks. GNU Parallel 20231122 then completed 1,024 unique tasks with an interrupted process, cross-board retry, one preserved duplicate and an explicitly rejected conflict. Rechecked the ledger independently. See [readiness](READINESS.md) for timings, network counters and remaining qualification work.

## 2026-12-20 UTC · Controller acceptance on first workers

Reapplied the controller installer. Both user services remained enabled, and all 14 workers passed verification. A direct four-board pilot and normal 1,024-task submission passed. Confirmed separate campaign records. The controller now refreshes newly booted workers while clocks or cloud-init are settling. Pending groups rotate so one incomplete group cannot hold up the rest. Verified 65 offline tests and three Ansible syntax checks.

## 2026-12-20 UTC · Automated admission and detached requests

Added four synthetic conditions to the per-boot Ansible role. All 14 current workers matched the controller replay, with a maximum observed 36.998 °C during admission. Added a private, refreshable worker CSV. The unattended queue completed one ordinary request and recovered another after its process was deliberately restarted during isolated test work. Both returned the expected 1,024 results with clean endpoint counters. Checked both terminal reports through the operator command. No worker or controller host was rebooted.

Verified the versioned release checker on the existing sealed image. The single-tray program matched every live second-tray reader identity and partition boundary in read-only checks. The first two tray intake ledgers account for 32 distinct destination cards. The remaining three tray operations require the physical card exchanges.

## 2026-12-20 UTC · Second tray verified

Rewrote all 16 original second-tray cards from the managed physical-pilot image. The single dcfldd operation began at 02:03:04 UTC and sync completed at 02:23:25. Full readback ran from 02:23:39 to 02:45:44 UTC. All 16 lengths, hashes and partition maps matched. The operating system released all 16 cards. The total is 32 distinct verified delivery cards, with 48 original destinations remaining. This result covers media only.

## 2026-12-20 UTC · Automatic enrollment of a complete tray

All 16 managed cards joined over Ethernet without manual lease entries. The controller verified 30 distinct physical workers in total. One new worker had historical undervoltage and throttle flags. Confirmed the flags again directly over pinned SSH and kept that boot out of the workload pool. Automated admission now holds unhealthy boots ahead of Ansible retry. The other 15 new Pis joined the 14 original workers for a 1,024-task run. Independent ledger verification confirmed participation of all 29 with no missing results or endpoint counter growth. See [readiness](READINESS.md).

One third-tray USB reader failed to enumerate. The first isolated reset failed. A longer, isolated 75-second power cycle restored the reader without disturbing neighboring cards. Confirmed all 16 original factory signatures and unused delivery records. Began a new guarded 16-output run.

## 2026-12-20 UTC · Controller health history

Stored the verified per-board health observations in private controller history. All 30 workers returned snapshots and 29 remained eligible. The original flagged boot still showed historical undervoltage and throttling. Verified the private log permissions and reran 83 offline tests and all Ansible syntax checks. Test fixtures cover retention of negative preflights after a subsequent clean boot.

## 2026-12-20 UTC · Live controller race and pilot confirmation

Verified 30 successful SSH logins with the Ansible ping module, including the held board. An initial 29-worker preflight stopped safely because a fresh background health check overtook one Ansible observation by 3.1 seconds. Kept each newer receipt, required both observations to pass and compared boot, hardware, kernel and runtime identities. Replayed the overlapping observations successfully. The negative cases still refused changed boots and power flags. All 84 offline tests passed. Repeated the live pilot on 29 Pis. The original ARM64 checker confirmed 64 tasks, 128 streams and the same four error totals.

## 2026-12-20 UTC · Tray 3 verified

The guarded single-pass write ran from 03:40:04 to 04:00:33 UTC including sync. Full independent readback ran from 04:00:44 to 04:25:51. All 16 lengths, hashes and partition bounds matched and all ejections succeeded. The private ledger reconciled 48 distinct delivery cards. Live worker admission remains a separate check.

## 2026-12-20 UTC · Deployment stopped and reviewed

Confirmed 45 ordinary SSH logins and 42 active synthetic workers from saved evidence. Three boards had historical power flags. The [42-worker runs](READINESS.md) passed both controls. One live administrative check failed before the stop. Both sealed files matched their hashes and explicitly disabled root SSH.

An independent agent rejected the first proposal. The [revised plan](RECOVERY_PLAN.md) and [failure checks](ADVERSARIAL_REVIEW.md) retain the stop. No new card writes, SSH probes, workload runs or service changes were made during planning.

## 2026-12-20 UTC · Fresh commissioning release

The operator pulled the cards and authorized a complete fresh burn of 80, with ejection immediately after write and sync and no readback. The old root policy failure reproduced against the earlier images. Both new key authorizations are distinct from the worker account. Verified the effective candidate policy with native OpenSSH, both filesystems and the sealed source digest. The original pilot and previous enrollment and job evidence are preserved. The three supply holds follow board identity.

The protected Ansible account now controls the red PWR indication before worker configuration. Normal power requests red off. A current or retained power warning requests flashing. The controller records the resulting trigger and boot identity separately from synthetic results. Verified account isolation, temporary credentials, installed file consistency, play syntax and 95 offline tests. Physical login and visual confirmation require the new boots. See [commissioning](COMMISSIONING.md).

## 2026-12-20 UTC · New tray 1 released

The fresh burn reached 16 of 80 cards. Tray 1 completed writing and sync at 10:06:22 UTC. All 16 ejected successfully. No destination reads were used to verify the write. Boot evidence is counted independently.

## 2026-12-20 UTC · Headless maintenance reboot fixed

The administrative SSH key forbids terminals. Ansible requested one for the reboot action, so the first attempt stopped before rebooting. Disabled forced terminal allocation for administrative plays on the controller. Worker credentials and media remain unchanged. The regression test reproduced the failure and passed after the fix. All 96 offline tests and all five play syntax checks passed.

A single drained Pi rebooted and checked in 46.9 seconds after the retry started. The controller verified a different boot with the original hardware, card, machine ID and pinned host key. Ansible confirmed LED off on the new boot. After clock synchronization the operator logged in as root, the ordinary account still lacked root access, and four fresh matching admission results returned this worker to the pool of 16.

## 2026-12-20 UTC · First 16 administered workers

All 16 fresh registrations passed direct operator root SSH, ordinary Ansible ping, PWR readback and the four per-boot admission controls. The drained test Pi completed authenticated APT refresh, a temporary package installation, a no-change upgrade and removal. The [readiness report](READINESS.md) records the successful 64-task pilot and both 1,024-task campaigns. The controlled interruption migrated a slice, preserved its first result and rejected a conflicting replay. The initial group is available for synthetic work. One separate restart during installation remains unexplained.

## 2026-12-20 UTC · First application handoff reviewed

The [review of workload 1](workloads/reviews/1-modem-110-short.md) found terminal formatting in every row ID, false acceptances in the record checker and mismatched memory limits. Reviewed the pinned table keys and tested only small offline checker fixtures. The application remains off the live queue.

## 2026-12-20 UTC · New tray 2 released

The fresh burn reached 32 of 80 cards. Tray 2 completed writing and sync at 10:42:12 UTC. All 16 ejected successfully. No destination reads were used to verify the write. Boot evidence is counted independently.

## 2026-12-20 UTC · 32 administered workers

At 10:52:22 UTC the queue had returned all 1,024 accepted results and 2,048 reproducible streams in 17.626 seconds of dispatch time. All 30 eligible boards contributed. Each contributed 32 to 40 tasks. There were 0 unsuccessful slices, 0 replays and no missing tasks. The reference totals matched and no endpoint error, drop or collision counter grew. The 64-task native check passed on 30 boards. Verified operator and ordinary access on all 32. Red PWR was off on 30 boards. Verified a 400/600 ms flashing timer and both brightness levels on 2 held boards. Both job rosters excluded every power hold.

## 2026-12-20 UTC · Return after a supply inspection

The controller could recreate a cleared supply hold solely because an earlier warning kept the LED flashing on a clean boot. Reproduced this on a fixture. The power job now distinguishes the retained indication from a new firmware warning. The [post-inspection command](COMMISSIONING.md#return-a-flashing-board-to-service) checks the selected board with ordinary Ansible tests under the hold. A successful retest archives the original hold. Admission still waits for the protected PWR-off receipt.

All 103 offline tests passed, including seven new tests for power recovery and adjacent maintenance. Reloaded the idle manager and compared every hold, drain and managed receipt. All matched. Neither flashing board has been released or claimed as physically inspected.

## 2026-12-20 UTC · New tray 3 released

The fresh burn reached 48 of 80 cards. Tray 3 completed writing and sync at 11:05:50 UTC. All 16 ejected successfully. No destination reads were used to verify the write. Boot evidence is counted independently.

## 2026-12-20 UTC · Second review of workload 1

The revised row and verifier tests all passed on the controller. Strict validation rejected all 182 historical records, as intended. The [second review](workloads/reviews/1-modem-110-short.md) records five remaining inconsistent cases. None of the first 30 eligible workers met the proposed 768 MiB admission threshold during the survey. The packet remains outside the queue.

## 2026-12-20 UTC · 48 administered workers

At 11:16:21 UTC the queue had returned all 1,024 accepted results and 2,048 reproducible streams in 12.425 seconds of dispatch time. All 44 eligible boards contributed. Each contributed 16 to 24 tasks. There were 0 unsuccessful slices, 0 replays and no missing tasks. The reference totals matched and no endpoint error, drop or collision counter grew. The 64-task native check passed on 44 boards. Verified operator and ordinary access on all 48. Red PWR was off on 44 boards. Verified a 400/600 ms flashing timer and both brightness levels on 4 held boards. Both job rosters excluded every power hold.

## 2026-12-20 UTC · New tray 4 released

The fresh burn reached 64 of 80 cards. Tray 4 completed writing and sync at 11:28:50 UTC. All 16 ejected successfully. No destination reads were used to verify the write. Boot evidence is counted independently.

## 2026-12-20 UTC · 64 administered workers

At 11:37:52 UTC the queue had returned all 1,024 accepted results and 2,048 reproducible streams in 11.791 seconds of dispatch time. All 57 eligible boards contributed. Each contributed 16 to 24 tasks. There were 0 unsuccessful slices, 0 replays and no missing tasks. The reference totals matched and no endpoint error, drop or collision counter grew. The 64-task native check passed on 57 boards. Verified operator and ordinary access on all 64. Red PWR was off on 57 boards. Verified a 400/600 ms flashing timer and both brightness levels on 7 held boards. Both job rosters excluded every power hold.

## 2026-12-20 UTC · Final bank and original source

Destination checks stopped the first attempt before any write. The smaller card matched the original pilot's public SSH identity. Ejected it without writing. The operator reported that these were all available cards, leaving 15 authorized outputs after four full trays. The final intake accounts for 32 original delivery cards and 47 previous copies in total. One earlier clone remains unaccounted for. Its former board has already registered with a different card.

Added an explicit final-tray option that requires one excluded, empty socket in the same 16-reader bank and all four prior successful write and ejection histories. The ordinary mode continues to require a complete bank. The final write uses one dcfldd invocation, sync and immediate ejection. All 104 offline tests passed. Count this tray only after its final receipts.

## 2026-12-20 UTC · New tray 5 released

The fresh burn reached 79 of 80 cards. Tray 5 completed writing and sync at 11:56:59 UTC. All 15 ejected successfully. The original development card was identified by its stored public host identity and safely ejected before this batch. It received no writes. No destination reads were used to verify the write. Boot evidence is counted independently.

The installed package comparison used pinned, unprivileged Ansible sessions on all 64 registered boards, including all seven power holds. All 635 installed packages and versions matched the maintenance canary on every board. All four pinned updates were present. No failed system units, package audit findings or pending reboot requests were observed. The published revision passed 104 offline tests and the syntax checks for all five plays. The live worker policy matched the release.

## 2026-12-20 UTC · 79 administered workers

At 12:04:46 UTC the queue had returned all 1,024 accepted results and 2,048 reproducible streams in 10.190 seconds of dispatch time. All 71 eligible boards contributed. Each contributed 8 to 16 tasks. There were 0 unsuccessful slices, 0 replays and no missing tasks. The reference totals matched and no endpoint error, drop or collision counter grew. The 64-task native check passed on 64 boards. Verified operator and ordinary access on all 79. Red PWR was off on 71 boards. Verified a 400/600 ms flashing timer and both brightness levels on 8 held boards. Both job rosters excluded every power hold.

At 79 boards, all 316 ARM64 cores were visible on Pi 4 Model B Rev 1.1 hardware. Each worker had four cores, a distinct physical card, machine, boot, board, Ethernet and pinned host identity, synchronized time, matching Python 3.13.5 and a full-duplex 100 Mb/s link. The final 15 boots brought the initial number of flashing boards to eight. Of 45 cards with older registrations, 44 returned by physical card ID. The one missing card was absent from all 79 new boots.

The first 71-worker recovery exercise interrupted one disposable process after publishing its first result. Another Pi replayed that result and finished the remaining seven tasks in the slice. The conflicting duplicate was rejected. All 1,024 results reconciled in 14.271 seconds with no counter increases and a peak of 56.965 °C.

The operator specified automatic return following five minutes of good power. Use the current boot’s monotonic voltage history, preserve raw firmware readings and verify recovery under load.

## 2026-12-20 UTC · Automatic recovery and the 80th card

The controller now logs boot-relative voltage transitions. The first seven return checks passed after 300 seconds of good power, with the same board, boot, card and SSH pin. Four had clean boots and three had historical firmware flags. The latter retained their original flags. All seven passed four synthetic controls, the second live health check and the protected red-off confirmation. An eighth board had another dip before admission and its timer restarted. No Pi reboot, LED override, manual acknowledgment or change to the shared UPS was needed. The isolated suite passed 114 tests and all five Ansible syntax checks.

The operator provided a separate replacement for the missing delivery card. The original physical pilot remained excluded. The replacement matched the sole new media insertion and differed from the factory image. After validating the original release digest, enrollment settings, privileged authorizations and remaining slot, the controller wrote one output in 139.8 s. The write and sync finished at 12:22:11 UTC and ejection succeeded. All 80 receipts reconciled. No destination backup or verification read was made.

## 2026-12-20 UTC · Maintenance after a logged power event

The old maintenance play would deny a recovered worker whenever the raw flags still recorded an earlier event. The new regression failed on that condition. The protected maintenance play now uses the same live power and boot-relative recovery check as admission. All 115 offline tests and five playbook syntax checks passed. An already recovered Pi with historical flags completed an authenticated package audit and simulated upgrade, passed all four ordinary controls and returned to duty on the same boot. Its raw flags stayed intact. No software package was changed.

## 2026-12-20 UTC · All 80 workers and the first issue-driven Ansible replay

Both login paths and four current-boot controls passed on 80 worker cards. All 80 red indicators were confirmed off. Ansible returned matching sets of 635 installed packages on all 80, with clean package audits. Five historical flags remained visible after automatic recovery. The earlier pilot and its stopped endurance run were left alone.

[Issue 5](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/5) requested the [fixed-file 110A replay](REPLAY.md) submitted in PR 4. The first build identified an x86-only profiling counter. An ARM64 compiler guard now traps a call to that unused counter. The pinned source trees and receiver arguments stayed unchanged. A clean offline rebuild reproduced the six-tool manifest.

The controller gained a reviewed issue adapter in `676fa2c` without a worker policy change. The FIFO ran both qualifications and distributed all 80 fleet pairs through the pinned Ansible inventory. At 12:54:33 UTC the first attempt completed with eight accepted pairs, 16 of 16 historical matches and full repeat agreement. Independent verification reopened all 82 receipts. Expected misses were retained. The only raw-text differences were timing values. No active voltage or thermal warning occurred, and all 80 remained eligible.

Keep native execution on one CPU per pair. No RF, live channel, formal modem acceptance or multi-slot result follows from this fixed replay. The 274-task handoff in PR 1 remains a separate review request.

## 2026-12-20 UTC · Revised PR 1 verifier

The [third intake review](workloads/reviews/1-modem-110-short.md) reproduced both 91-row files and passed all 78 offline checks. All 80 ready boards cleared the revised idle memory threshold in the saved observations. The author still requests review only, pending the updated modem pin and real reference records. No Pi was changed and no PR 1 task was dispatched.

## 2026-12-20 UTC · Local cluster viewer

[Cluster watch](viewer/README.md) reads the existing queue, wave checks and worker observations through a loopback-only user service. The read-only interface separates returned files, verified bases, failed attempts and completed requests. It groups holds by cause and shows the oldest available online sample. The service does not dispatch workloads or address boards. The controller and running ticket retained the same executable fingerprint.

Checked read-only access, response privacy, failure recovery, chart selection and phone layouts. Keep a future public site separate from the controller and export only reviewed aggregates.

## 2026-12-20 UTC · Public snapshot handoff

Added the [version 1 producer](viewer/PUBLIC-FEED.md) for a future public Cluster watch page. The command reads the loopback viewer, validates aggregate counts and replaces one owner-readable file atomically. It refuses stale local readings and keeps provisional returns separate from verified results. The site contract uses a sequence derived from the source clock. Feed transport, credentials and public hosting remain separate.

The synthetic example matched the receiving project's documented fixture. Eighteen local tests passed. Eight concurrent writers submitted 181 out-of-order versions while a reader validated successive files. The latest version won and all reads returned complete documents. A local sample from the active matrix also passed. No live export was transmitted or scheduled.

## 2026-12-20 UTC · Cluster watch publisher

Added the [publisher](viewer/PUBLIC-FEED.md) that sends the validated snapshot to the receiving site, with unit templates for a one-minute timer. It has no default address, reads a private token file, keeps the last accepted sequence and follows the site's retry rules. A token fault writes a stop marker that blocks every later run until the owner clears it. Nothing is installed or enabled, and no test leaves loopback.

Tests use a loopback stub for each answer class and run the producer's output through the site's own validator when that repository is present locally.

## 2026-12-20 UTC · Controller handoff

Stopped dispatch at the [wave 9 checkpoint](READINESS.md#controller-handoff--2026-12-20-utc) with 380 of 792 bases verified. Disabled the source controller services and the viewer. Verified the private transfer before relocating paths on the destination. Rechecked Ansible, all 80 enrollment records, the release and matrix fingerprints and every winning receipt link offline. The production owner accepted the ticket. The workers still had the previous enrollment endpoints at handoff. See [continuation checks](MATRIX.md#resume-the-existing-primary) and [open operational issues](MANAGEMENT.md#unattended-handoff).

The isolated checkout passed 79 provisioning and 37 viewer and publisher tests. Three optional receiver tests skipped because the website uses a separate worktree. A separate offline check passed the fixture and four producer states through the actual receiver, including duplicate handling. The application rejected invalid or unauthorized inputs and showed delayed and stale data correctly. The live publisher and idle repeats remain off.

## 2026-12-20 UTC · Controller move tooling

Added `./fleet move-controller` and the [move procedure](MANAGEMENT.md#moving-the-controller) for issue 8. The controller changes host on the same Pi LAN. The old host cannot hand over its address, because the listener needs exactly one address in that network. So the workers need new check-in endpoints. Those endpoints are part of the policy hash that pins the active #6 ticket.

The tool rewrites only the `known.json` endpoints. It re-pins unfinished requests only when every other policy input keeps its digest and each request first matches its pin under the old policy, recomputed from the current code on a resume. Any other drift still fails the request at dispatch. The ticket keeps its identifier, attempt, wave ledger and accepted hard links. A journal written before any change makes the step resumable. It also allows a rollback while no wave has run since. A rollback marks the journal before it changes anything, so a later `--endpoints` cannot resume the move from it. Every writing step refuses while `greybeard-manage` is enabled or active, and `--endpoints` refuses after any check-in within 450 s. `setup-controller` refuses while the journal is unfinished.

The endpoint push reaches every enrolled worker that is offline by check-in with a verified boot, power-held and health-held ones included, because those holds clear only after a check-in. It excludes drained workers and lists awaiting-admin workers that have no admin receipt for the current boot. It copies `join.json` and restarts the check-in client, and leaves every hold and drain marker to normal recovery. One canary goes first, and the rest follow only after this controller records its check-in. The original per-job RAM cache token comes from the recorded wave plans and is cleaned with the reviewed matrix cleanup. The cleanup records each board it cleaned, reports unreachable and skipped boards separately and reaches only the missing boards on a rerun. Waves on the new path use a new token, because changing the token code would change the ticket's pinned build. `--plan` counts accepted receipts still hard-linked to their wave files. No fingerprinted file changed.

Offline tests cover refusal with a wave in flight, a held lock, an enabled or running manager or a recent check-in, and drift in each other policy file. A resume test uses the real matrix fingerprint inputs and refuses after `matrix_worker.py` changes. Other tests cover the 380-receipt ledger carried unchanged with the resumed attempt, push targeting with holds untouched, the canary stop, rollback and its interruptions, the push back, a rerunnable cache cleanup, the receipt-link count and the `setup-controller` guard. The isolated checkout passed 104 provisioning and 41 viewer and publisher tests. Nothing ran against the fleet. The cutover remains open.

## 2026-12-20 UTC · Cluster watch schema version 2

Added a version 2 export to the [Cluster watch producer](viewer/PUBLIC-FEED.md#version-2) on the operator's ruling that the public page shows everything the local viewer shows. `public_feed.py --version 2` writes job titles and issue numbers, UTC times, the exact-deliveries panel, memory and swap, historical warnings, up to 18 waves, failed attempts and up to 5 recent jobs, plus a `dispatch` field of active, paused or idle. It goes to its own outbox file and the publisher keeps separate state for it. A validator enforces every rule of the site's contract before anything is written or sent. Version 1 stays the default and its output is unchanged.

Dispatch comes from the controller: idle with no open request, otherwise active when the manager user service runs and paused when it does not. The unit templates still publish version 1, and nothing is installed or sent. The contract tests import the site's whole receiver package and pass against its version 1 and version 2 validator.

## 2026-12-20 UTC · Swap-only hold route

Nine boards were held only because their snapshots showed swap in use. The amounts were small and flat or falling, left from issue 6 waves 2 to 5, with ample available memory. The admission rule requires zero swap. Only a reboot clears it, and `./fleet maintain BOARD reboot` refuses a held board. Nothing else drains it. On the operator's ruling, added `./fleet maintain BOARD clear-swap` to the [maintenance commands](COMMISSIONING.md#administration).

It accepts one board whose only failing hold test is swap. It refuses a power hold, an existing drain, any other health or admission failure, a missing receipt or proof for this boot, and a board in an unfinished wave of a running matrix request. It also refuses while any other request is running. It writes its own drain marker and runs the existing protected reboot. The existing `release` returns the board after the ordinary health recheck and four admission controls. It removes only a drain the maintenance commands created. Release is a separate step because it needs the new boot's check-in and administrative receipt, which arrive asynchronously. Waiting for them inside the command would hold the workload lock and stall the running matrix between waves.

Only `maintenance_cli.py` and its documentation changed. No fingerprinted or policy file changed. A held lock now gives a clear refusal for every maintenance operation. Offline tests cover the accepted path through release, the failed-reboot retry, refusal of power-held, otherwise health-held, unadmitted, ready, offline, drained and in-wave boards, and the busy lock. Power-hold markers stay byte-identical. The isolated checkout passed 116 provisioning and 75 viewer tests. Nothing ran against the fleet.

## 2026-12-20 UTC · Cluster watch schema version 3

Added a version 3 export to the [Cluster watch producer](viewer/PUBLIC-FEED.md#version-3) on the operator's ruling that the public page reports soaks. `public_feed.py --version 3` shows general-runner jobs and soaks as kind `general`, with a unit and a nullable `soak` block (pass, stop rule, the primary's issue, yielded) on the job and on each recent row. A yielded soak shown as the job makes `dispatch` `paused`. The viewer now also reports each general job's wave history, soak fields and a count of yielded soaks. A validator enforces every rule of the site's contract at d92d263 before anything is written or sent, and the publisher sends version 3 from its own file with its own state. Versions 1 and 2 are unchanged, the unit templates still publish version 1, and nothing is installed or sent.

Gaps the producer reports rather than fills: the job file schema declares no unit, so general jobs show `tasks`. The general runner records no wave duration, so wave `seconds` is null. A general primary request records no issue, so `soak.repeats` is null until it does. The contract tests pass the producer's states, and the refusals above, through the site's version 3 receiver.

## 2026-12-20 UTC · x86 worker class

Added a separate [x86 class](MANAGEMENT.md#x86-worker-class) for issue 12, on the operator's ruling to plan for Saga and Munin and bring only Munin online. The class has private pinned records under `local/controller/x86/`, read-only pinned probes, its own admission, a separate role playbook with its own fingerprint and `./fleet x86 activate`, and a synthetic control that runs in capped `systemd-run --user --scope` slots. `./fleet status` keeps every Pi field and adds a separate `x86` key through a wrapper.

The issue 6 ticket is pinned to `matrix_job.fingerprint`, which hashes `manage.py`, `spool.py`, `worker_health.py`, `verify.yml` and `power_window.py`. Editing any of them fails the ticket at the next dispatch. So no input of the Pi role fingerprint, the issue 5 or 6 pins or the synthetic build pin changed. ~~`test_x86.py` recomputes all four from the base commit's files and from the branch, and asserts they match. Mutating `manage.py`, `worker_health.py`, `campaign.py` or `apply.yml` makes those tests fail.~~ Superseded: those commit-anchored tests were replaced and mutating `manage.py` no longer fails them. See the entry "x86 class merged with the general runner and soaks" below for the tests that apply now. x86 hosts never enter `enrolled/`, so `manage.state()` and every Pi selector cannot see them. Tests cover issues 5 and 6 with a ready x86 host present, the disabled Saga record, each admission requirement, `n/a` Pi checks, slot cap, retry and conflict handling, and receipt-gated apply.

A read-only pinned probe of Munin from the isolated checkout passed every check that does not depend on the role. Role, receipt, code hash and smoke test wait for deployment. The probe caught one defect, now fixed: a degraded user manager was read as unknown. Nothing was installed on Munin and no workload ran. No record exists on the production controller and nothing ran against the fleet.

Follow-ups, after issue 6 completes and its pin no longer constrains `manage.py`, `spool.py` and `campaign.py`:
- Let `./fleet submit`, `./fleet enqueue` and `./fleet pilot` place synthetic work on admitted x86 slots. Today only `./fleet x86 pilot` uses them.
- Add `hw_class` and `arch` to Pi task records. `batch_worker.py` is in the Pi role fingerprint, so this needs an activation and a fleet reconcile.
- Refresh x86 probes on a schedule. Today `./fleet x86 probe` and `./fleet x86 pilot` refresh them, and status marks a probe older than 1,000 s as `stale`.

## 2026-12-20 UTC · x86 class merged with the general runner and soaks

Merged main's general runner, soak scheduler, power tolerance and Cluster watch v3 into the x86 branch. The net change against main is still only x86-class files, `fleet`, `provision/fleet_status.py` and documentation. No pin input changed.

The pin tests no longer compare against the branch's base commit, which main had moved past. `test_x86.py` now records the files each Pi pin reads on the current tree: the role policy, the synthetic build, issue 5, issue 6 and the general runner. It asserts that none is an x86-class file and that no Pi module names one. It fails when a module defines a pin the test does not cover. Patching an x86 file into `manage.POLICY` or `general_job.CODE` makes it fail.

The general runner, soaks and power tolerance select from `manage.state()`, which never contains an x86 host. New tests cover each route with a ready Munin record present. A general request and a soak pass wait when Munin and one Pi are ready, and run only on Pis when two are. A tolerance marker named for an x86 label is ignored, and `manage.play` refuses an x86 label. Injecting an x86 row into `spool.consume` or `general_job.submit` makes these tests fail. `./fleet status` returns `manage.status()` unchanged plus the `x86` key. Offline tests only. Nothing ran against the fleet or Munin.

## 2026-12-20 UTC · x86 review fixes

Fixed the issue 12 review findings on the x86 branch. `./fleet status` imports and calls the x86 report inside one guard that catches any exception, so a corrupt snapshot, release or receipt file (JSON `[1]`, `"str"`, deep nesting) cannot stop the Pi report. Ansible receives the pinned options in `ansible_ssh_args`, and `play` forces `ANSIBLE_HOST_KEY_CHECKING=True` over the caller's environment. The role installs each host's slot cap in a file there, and the runner takes the lower of that file and its argument and refuses without it. The receipt records the cap, so `set --slots` returns the host to pending until the next apply. Admission needs no running slots. A role run past 600 s is killed by process group and fails with a clear error. `add` checks for a repeated host or key before writing. The smoke unit name carries the boot ID and a random suffix, so a leftover unit cannot block apply. Offline tests only. Nothing was deployed, and nothing ran against the fleet or Munin.

## 2026-12-20 UTC · x86 scheduled probe refresh

Added `./fleet x86 refresh` and a user timer template for issue 17. The command probes enabled x86 hosts only, skips with exit 0 while another x86 job holds the lock, starts no probe after 200 s and prints names and counts without addresses or error text. A failed probe is appended to the history and leaves the last good snapshot in place, and the command exits 1 so the unit shows failed. The code is in `x86.py`, which is not a Pi pin input or part of the x86 role fingerprint, so no `./fleet x86 activate`, `manage.py` policy file or `matrix_job.fingerprint` file changes. `x86_probe.py` is untouched. Tests use a recording stand-in for SSH and prove the disabled Saga record is never contacted. The timer (5 min, 45 s jitter) and service templates are in `provision/` and are not installed.

## 2026-12-20 UTC · x86 workers in Cluster watch

Added the x86 worker class to the local Cluster watch viewer for issue 14. `/api/status` gains a separate `x86` key, built by `server.x86_group()` from `x86.state()` and `x86.status()` over stored evidence only, with no network call. The page shows a separate "x86 workers" panel under the Pi grid: host name, state, slots ready out of the cap, arch, last probe age and the n/a checks (power, GPIO, LED, SD card). A disabled host shows disabled, never offline. A host with no stored probe yet shows offline.

`x86` is imported inside the guarded function, so a bad import, a corrupt snapshot, receipt, release or host record gives `{available: false, reason}` and the panel reads "x86 status unavailable" while the Pi grid, counts and queue are unchanged. Existing `/api/status` keys are unchanged. The public feed v1, v2 and v3 output is byte-identical with or without the key, which the new `viewer/test_server_x86.py` asserts, and the feed example files are untouched. `server.py` imports no pin input beyond what it imported before; `manage.py`, `matrix_job.py` and the other pin files are unedited.

Left for the feed owner: whether x86 belongs in the public feed. Scheduled probe refresh (issue 17) keeps the probe age fresh.

## 2026-12-20 UTC · Cluster watch schema v4 (x86 totals)

Added schema version 4 to the producer for the feed owner's ruling on issue 14: version 3 plus an `x86` object or `null`, totals only. `public_feed.py` gains `validate_v4`, `decode_v4`, `project_v4`, `x86_totals` and `--version 4` (file `cluster-watch-v4.json`); `publish_feed.py` validates by the claimed version and keeps `publish-state-v4.json`. The source is the viewer's `/api/status` `x86` key. A missing, unavailable, empty or malformed group, or one that breaks the contract's agreement rules, gives `x86: null` and never fails the Pi export. Host counts are by state, `slots_cap` counts enabled hosts only, and `oldest_probe_s` comes from enabled hosts that are not offline and is capped at one week. No host name, address or architecture is in the body. The contract is greybeard-marscomap `docs/cluster-feed.md` at 2016b6a. Versions 1, 2 and 3 output is byte-identical, the unit templates still publish version 1, and no unit, timer, URL or token is touched. `test_feed_contract.py` has a version 4 receiver class that skips until the site's branch carries version 4.

## 2026-12-20 UTC · x86 slots under a dedicated account (issue 18)

- Created the unprivileged `gbx86` account on Munin, with its home at mode 0700, linger enabled, no sudo and no supplementary groups. The user manager delegates `cpu`, `memory` and `pids` by the systemd 255 default, so it needed no drop-in. Generated a dedicated controller key in the private x86 area. Its `authorized_keys` entry carries `restrict` and a `from=` list of the controller's addresses. Measured: pty, agent and TCP forwarding refused, sftp and Ansible pipelining working. The operator account's access is unchanged.
- Measured on Munin as `gbx86` with a harmless check program: `PrivateUsers`, `NoNewPrivileges`, `RestrictNamespaces`, the syscall filter, the socket denial, `MemoryDenyWriteExecute`, `RestrictSUIDSGID`, `CPUQuota`, `MemoryMax`, `MemorySwapMax` and `TasksMax` are in force. `PrivateNetwork`, `ProtectSystem`, `ProtectHome` and `IPAddressDeny` are not: with `kernel.apparmor_restrict_unprivileged_userns=1` the user manager proceeds without them. bubblewrap fails the same way. Network isolation is therefore by syscall: every socket family is denied, not a private namespace holding only `lo`.
- Slots, the role smoke and a new probe check run as transient user services under `x86.CONFINEMENT`. Admission gains `confined` and requires `pids` delegation. The properties are in the role fingerprint. `./fleet x86 set` takes `--user` and `--identity`. Pi pin inputs are unchanged.
- Limitation, closed by the review fixes below: without a mount namespace a slot could write where `gbx86` can, including its runner directory and user unit directory.

## 2026-12-20 UTC · x86 slot account review fixes (issue 18)

Munin runs kernel 7.0 (Landlock ABI 8, `io_uring_disabled=0`), not 6.8 as the entry above first said. Measured on Munin as `gbx86` with harmless calls only (create-and-delete, a zero-byte append open, signal 0, a connect sending nothing):

- Before, under the first `x86.CONFINEMENT`: `io_uring_setup` returned a ring, `keyctl` succeeded, and a slot could create files in `~/.config/systemd/user`, `~/.pam_environment`, the runner directory, `/tmp` and `/run/user/UID/systemd`, and signal a sibling process. A TCP connect already failed (no `socket()`).
- `io_uring_setup`, `io_uring_enter`, `io_uring_register` and `@keyring` are now denied by the filter, and `KeyringMode=private` is set. The Landlock syscalls are allowed by name: `@system-service` lacks them, and without them the launcher read ABI 0 and refused, as designed.
- A new launcher, `x86_slot.py`, streamed in each slot's argv, verifies the staged runner against the controller's code hash, rebuilds a per-slot scratch directory and applies Landlock (ABI 6 or later required): writes only in scratch, reads only under `/usr`, scratch and a few `/proc` and `/sys` files, no `execve`, no TCP bind or connect, signals and abstract unix sockets scoped. After: every escape above is denied (EPERM from seccomp, EACCES from Landlock or the home layout, EPERM for the signal). With Landlock alone, TCP connect fails with EACCES and the sibling signal with EPERM; with the home layout alone, `~/.config` and `~/.pam_environment` fail with EACCES.
- The home is now root-owned (`root:gbx86` 0750), with `.ssh`, `authorized_keys`, `.config`, `.pam_environment` (empty), `.local`, `.local/share`, `.local/lib`, `.local/state` and `.cache` root-owned. `scratch/`, the staging directory and `.ansible/` are the account's. sshd still accepts the key under `StrictModes yes`, linger stays on and the user manager reports `running`. Done once with sudo by the operator account; neither the controller nor `gbx86` holds sudo.
- An SSH drop leaves a `--wait` unit running with its lock held (measured). `RuntimeMaxSec=240` ends it (measured with a short cap), and dispatch now stops the unit with `systemctl --user stop` on a timeout or an ssh failure, which released the lock in the test.
- The probe runs with an emptied environment and absolute paths, runs the launcher's check under the same Landlock ruleset and asserts specific denials, and reports the home layout. Admission adds `home`, and the role receipt records `user`. `set --identity` refuses a missing key file. The unit and launcher are in the role fingerprint.
- Next decision: the cutover. Switch the Munin record to the account, activate, apply and pilot.

## 2026-12-20 UTC · Verifier sandbox unreachable was charged as rejected evidence

The first general-runner request failed all three attempts on one smoke task although the task ran cleanly on the board and the sandboxed verifier accepts the same receipt when called from a shell. The manager user service set `NoNewPrivileges=true`, so its `sudo -n` call to the root-owned verifier wrapper could not elevate and exited 1. `sandbox()` discarded output and treated every non-accepted status as "Verifier rejected the attempt", so an infrastructure fault consumed attempts as invalid evidence.

Changed: the unit template no longer sets `NoNewPrivileges` (the single sudoers rule for the wrapper is the only privilege path, and the template says so). `general_job.preflight()` runs the wrapper through sudo with no arguments and requires usage status 64; `submit()` runs it before any wave is reconciled or planned, and `sandbox()` reruns it whenever the verifier status is not accepted and treats the wrapper's own status 64 as a controller fault. Both raise `VerifierUnreachable`, which is not a `ValueError`, so no failed attempt is recorded, the wave stays unchecked and the request stops with that name. The verifier's own exit status still alone decides acceptance once the wrapper is reachable. Tests cover the preflight on statuses 64 and 0, 1, 2, 126, 127, timeout and missing sudo, no attempt or invalid mark on a fault, and the absence of the directive in the template; seven mutants were each killed.

Not done here: the installed user unit is not changed. It takes effect when the controller owner reinstalls the unit and restarts the manager. The failed request is retained.

## 2026-12-20 UTC · x86 slot account second review fixes (issue 18)

The second adversarial review planted a `greybeard-x86-slot-.service.d` drop-in in `gbx86`'s runtime unit directory with `SystemCallFilter=`, `RestrictAddressFamilies=` and `Environment=LD_PRELOAD=`. Reproduced on Munin as `gbx86` with a copy of a stock system library as the preload: in a slot-named unit `socket()` succeeded and the library was mapped before Landlock, while the probe, whose unit used another prefix, reported every property in force. `systemctl --user set-environment LD_PRELOAD=` alone did the same, and the account could install a crontab. SysV `shmget`, `msgget`, `semget` and `mq_open` were allowed, `personality(PER_LINUX32)` succeeded, `/proc/self/net/tcp` was readable under Landlock, the runner's own directory was writable and on `sys.path`, and `/dev/null` could not be opened for writing.

- Every slot now checks its own confinement inside itself before it reads the runner, and exits 71 on any mismatch (`x86_slot.selfcheck`, MANAGEMENT.md *Self-check*). After Landlock it checks that a staging-directory write and a read of `/etc/passwd` fail. The controller records a 71 as a host fault, sends that host no more slices and holds it until `./fleet x86 clear NAME`.
- The probe's check unit carries the slot prefix. A `hooks` field reports slot-applicable drop-ins, runtime, control and transient units, generator entries, non-mask user config, the manager environment against `x86.MANAGER_ENV`, cron, active user units other than dbus and lingering processes of the account. Admission adds `hooks` and `fault`. A second probe unit with `socket()` allowed measures Landlock's TCP denial on its own (`landlock_tcp`); the slot unit's TCP denial is seccomp's.
- `x86.CONFINEMENT` adds `shmget`, `msgget`, `semget` and `mq_open` denials, `LockPersonality` and `UnsetEnvironment=` for the four loader variables. UDP, pathname unix and netlink sockets are blocked by seccomp alone, not Landlock; the comment and MANAGEMENT.md now say so.
- Landlock: `/proc/self` dropped (a trace of the runner opens nothing there after its imports), `/dev/null` read-write, handled rights derived from the ABI. On Munin ABI 8 adds no access right, only `landlock_restrict_self` flag bit 3. The runner sits in a read-only `code/` directory first on `sys.path`, and `work/` is the only writable directory. The worker runs in a forked child that holds no lock descriptor, and scratch is rebuilt only under its lock.
- Host setup, with sudo from the operator account: `gbx86` added to a new `/etc/cron.deny` (no `cron.allow`; the only spool crontab is the operator's), and 27 desktop user units masked with root-owned links in `/var/lib/gbx86/.config/systemd/user`. Only `dbus.service` and `dbus.socket` stay active, and `systemd-run --user` works.
- After, on Munin: the planted drop-in holds the host (`confined`, `hooks`) and a slot exits 71. With a drop-in that also resets `UnsetEnvironment=`, the slot refuses on `environment, maps`. `set-environment` holds the host on `hooks`. `crontab -` is refused, a lingering login process holds the host, and the SysV and mq calls and the personality change return EPERM. On the clean host `confinement`, `hooks` and `home` match; only the receipt checks wait for the cutover. Every planted item was removed.
- Not done: Landlock does not stop a slot from mapping a file it wrote with `PROT_EXEC`, so native code without `execve` remains possible. The PR #19 bundle execute rule is designed and documented, not built.

## 2026-12-20 UTC · x86 slot account third review fixes (issue 18)

The threat model is now written down (MANAGEMENT.md, *Threat model*). The boundary is that no unconfined code runs as `gbx86` except the controller's SSH sessions and its role. A slot cannot write a drop-in, timer or unit, because Landlock and seccomp deny it. Everything else is a tripwire that holds the host.

The third review planted drop-ins and units as an unconfined `gbx86` process. Reproduced on Munin as `gbx86` with a fake code hash, so no workload ran, against the previous controller and then this one:

- B1, an `ExecStart=` reset to a shell printing `FORGED`. Before: status 0 with the forged row. After: the gate refuses (`ExecStart` and `exe` for a forge that waits for the token; for one that prints and exits at once, the unit is gone with output before release), and the host is held with status 72.
- B2, an `ExecStartPre=+` leaving a process in the slot's cgroup. Before: the self-check passed and the slot went on to the hash check (status 70). After: the gate refuses on `DropInPaths`, `ExecStartPre` and `cgroup.procs`, and the self-check alone, in the probe's check unit, reports `cgroup.procs`.
- B3, a slot-named transient timer and a `.d` drop-in directory in the transient directory. Before: the probe's hooks passed both. After: `transient` and `units` report the timer, and `transient` and `dropins` report the directory. A gated slot that loads that drop-in is refused. Measured: systemd deletes a transient drop-in directory when the first slot-named transient unit that loaded it is collected. The previous probe's own check unit consumed it before the hooks were listed, so the probe now lists hooks before it starts any unit.
- S1, a deny-list filter of exactly the sampled calls, with `RestrictNamespaces=no`, `MemoryDenyWriteExecute=no` and `RestrictSUIDSGID=no`. Before: the self-check passed. After: the gate refuses on the filter and the three properties. The self-check alone reports `unshare` (user, mount, net), `ptrace`, `mount`, `bpf`, `userfaultfd`, `add_key`, `request_key`, W+X and setuid.
- Changes: `x86_gate.py`, streamed per slot, holds the launcher on a stdin token until the controller has compared the user manager's view of the exact unit with what it started (`x86.gate_faults`). The admission smoke moved out of the role into `apply`, so it is gated too. The self-check gains discriminating calls (each would fail with another errno if unfiltered, measured both ways), the exact unit name, `cgroup.procs`, and a re-read of the limits immediately before the worker import and after the run. `x86.CONFINEMENT` adds `~userfaultfd`. The probe drops every slot-prefix exemption.
- The x32 probe child now makes itself non-dumpable. Its SIGSYS core had gone to apport, costing 1.1 s per self-check, and an earlier probe left a crash report under `/var/crash` that is still there. With that fixed, a gated slot took 1.7 s against 1.6 s direct.
- Every planted file and unit was removed. The new probe then passed `confined` and `hooks`, with no slot unit, runtime unit directory or transient entry left. The residual risks are listed in MANAGEMENT.md.

## 2026-12-20 UTC · General workloads link to their issue in Cluster watch

General-runner rows on the public Cluster watch page had no GitHub link: primary general requests record no issue, so `job.issue` and `recent[].issue` were null. `viewer/server.py` gains `GENERAL_ISSUES`, a reviewed map from registered workload name to the greybeard-pi-cluster issue or pull request it was submitted on (modem-110-short and modem-110-peak 1, hf-primer 21, mercury-rung-sweep and mercury-rung-peak 7), and `general_issue()`: the request's recorded issue if valid, else the map, else null. `describe()` and `request_issue()` use it, so past ledger rows resolve at read time and `soak.repeats` follows the primary through the map. The feed validators already accept an integer 1 to 100000 or null for a general row, so versions 1 to 4 are unchanged in shape; versions 1 and 2 still leave general jobs out and their output and the example files are byte-identical. Pin impact: none. Only `viewer/server.py` carries the map; `general_job.py`, `manage.py`, the spool and every registry pin are untouched, so no fingerprint and no Pi pin changes. Registering a workload now also adds its map entry (MANAGEMENT.md, General runner).

## 2026-12-20 UTC · Cluster watch carries 20 recent jobs and a 16384 byte cap

The site raised `recent[]` to 20 rows and the body cap to 16384 bytes for every schema version (greybeard-marscomap `docs/cluster-feed.md` at 70b4682); the rule that recent rows are no more than the jobs in `queue` is unchanged. The producer now matches. `viewer/public_feed.py` has `MAX_BYTES`, `MAX_BYTES_V2`, `MAX_BYTES_V3` and `MAX_BYTES_V4` at 16384 and `MAX_RECENT` at 20; `viewer/server.py` takes `RECENT_ROWS = 20` jobs for `recent` where it hard-coded 5. Version 1 still has no `recent` list (a new test pins it). With five or fewer rows the version 1, 2, 3 and 4 projections are byte-identical to the previous producer on the test samples, checked against origin/main's `public_feed.py`.

Tests updated to the new contract, none weakened: the version 1 cap tests now bound at 16384 and 16385 bytes (the old `test_v1_cap_stays_4096_and_v1_still_checked` is `test_v1_cap_is_16384_and_v1_still_checked` and also pins all four constants); the validator accepts 20 recent rows and refuses 21; the publisher still refuses an over-cap snapshot (padded past 16384); the server test expects the current row plus the other five when six jobs exist, and a new test shows 25 jobs give 20 rows. Worst cases with 20 recent rows, 18 waves and every figure at its bound: version 2 is 6014 bytes compact, 6662 default, 8954 indented; version 3 is 9846, 10767 and 14689; version 4 is 9994, 10935 and 14921. The site's figures for 20 rows are 7755 compact for version 2, 10613 for version 3 and 10761 for version 4. The producer's worst cases are smaller than the site's for versions 3 and 4; the site builds its own worst bodies, so the figures differ by construction. All sit under 16384, indented included.

Contract: `viewer/test_feed_contract.py` gains a 20-accepted, 21-refused test for versions 2, 3 and 4, which skips on a receiver whose `RECENT_MAX` is below 20. Run against the site receiver at origin/main 70b4682 (a copy of `viewer/` in the ignored `local/contract/run` with every `REFS` set to `origin/main`, not committed) all 15 contract tests pass for versions 1 to 4. The configured refs are the old feat/cluster-watch branches, so the default run skips those four tests until `REFS` moves to the site's main. No unit, timer, URL, token or host is touched; the installed viewer picks the change up when the controller owner restarts it.

## 2026-12-20 UTC · A yielded soak reads queued on the viewer and the public feed

A soak pass that stepped aside for a primary stays "running" in the spool (`paused` true) but holds no board, so the viewer showed `queue.running` 2 and a running soak row while one job was on the boards. `viewer/server.py` now presents it as `queued` in `queue`, `general` and its `recent` row, with `soak_info.yielded` still true, `yielded` still counted, and `assigned` and `received` 0. The spool is untouched. `viewer/public_feed.py` coherence for version 3 now needs `yielded` at most `queue.queued`, `queue.running` at most 1, and lets a yielded soak shown as the job keep its verified count while queued. Versions 1 and 2 never show general rows and pass unchanged. `viewer/app.js` already renders a queued soak row as a Queued badge with the "(soak)" title suffix, so it is unchanged. Tests: a paused running soak counts as queued, an unpaused soak counts as running, a primary is unaffected, and the feed accepts the state. The contract tests ran against greybeard-marscomap origin/main 70b4682 from an ignored scratch copy with the refs set there only, 15 run, 0 skipped. No `provision/` file changed, so no pin changed.

## 2026-12-20 UTC · The public feed heals around rows the contract cannot carry

The v3/v4 feed froze for 15 minutes when a general request that failed before dispatch read total 0 in the viewer (a stale registry in the viewer process), and `validate_v3` refused the whole snapshot. `viewer/public_feed.py` now checks each recent row with the validator's own row rules (`check_row_v3`) and leaves out any row that fails, never inventing a value; only a finished time is clamped into [started, snapshot time]. A current job it cannot carry gives way to the newest carriable row, `recent[0]` keeps mirroring the job, and a running or queued request left out stops counting in `queue` so the doc stays coherent. Rows left out go to the journal as rule, index, status and kind, at most once an hour per group; a refused export logs the failing check's name. `viewer/server.py` shows a failed request with no finished stamp at its record file's modification time. Tests: `viewer/test_public_feed_heal.py`, `test_server.py`, and the contract tests run against the site receiver at origin/main 70b4682 from an ignored copy with every `REFS` set to `origin/main` (17 pass). No provision/ change, no pin moved, no unit restarted.

## 2026-12-20 UTC · The public feed carries a failed row that never started

The site widened its receiver (greybeard-marscomap 321d07f, `docs/cluster-feed.md`): `finished` needs `started` except on a `failed` job. The producer's identity rule (`check_identity` in `viewer/public_feed.py`, used by `validate_v2`, `validate_v3`, `validate_v4` and the self-heal `check_row_v3`) still required a start, so three failed general rows with a finish and no start were left out (`rule=identity status=failed kind=general`). The rule now matches the site's for versions 2, 3 and 4: a failed row may finish with a null `started`; a completed, running or queued row still may not, and every other bound holds (finish not after the snapshot, not before the start when one exists). Tests cover the heal projection in v3 and v4, the v2 validator and the contract against the site; the contract tests for it skip on a site ref older than 321d07f and pass against `origin/main`.

## 2026-12-20 UTC · The public feed carries cluster throughput (schema version 5)

Alex ruled on greybeard-marscomap#4 that the public Wave history panel give way to cluster throughput. The contract is greybeard-marscomap `docs/cluster-feed.md` at 95684af and the receiver is `feat/cluster-watch-v5` at 447c9ca. Version 5 is version 4 plus `throughput`, an object or null: `hour` (the newest UTC hour, on the hour) and `checked` and `failed`, 24 counts each, oldest first, the current partial hour last. `checked` is the receipts the controller verified per task (not per waveform), across all jobs and both hardware classes; `failed` is failed plus lost receipts; refusals are not counted; a wave counts in the hour it finishes. `viewer/server.py` (`hourly_throughput`) reads the controller's job ledger read-only for every layout that records a finish (general and matrix waves, the issue 5 replay phases, the Pi synthetic attempts, the x86 decisions) and keeps each wave until its files change. `viewer/public_feed.py` adds `validate_v5`, `decode_v5`, `project_v5` and `--version 5`; a throughput block that fails the contract is sent as null with the check named in the journal, and never refuses the snapshot. `viewer/publish_feed.py` accepts v5 files with their own state file. Versions 1 to 4 output is byte-identical. Tests: `test_public_feed_v5.py`, `test_server_throughput.py`, the v5 contract tests in `test_feed_contract.py` (run against 447c9ca from an ignored copy with the v5 ref pinned, all pass), and v5 in the heal tests. The installed publisher still sends version 4; switching it follows the site's deploy. No `provision/` file changed, so no pin moved, and no unit was edited or restarted.

- 2026-12-20: the Cluster watch publisher sends schema v5 (throughput) since seq 1797809478. The first switch changed only the export version and briefly re-sent the v4 file; the template test now requires the export version and the sent file to agree.

## 2026-12-20 UTC · x86 bundle merge conditions (issue 18)

Recorded after the fact: the change that met the merge conditions for x86 bundle slots had no log entry.

- Receipt gate: `general_job.metrics()` refuses an x86 receipt whose `landlock_abi` is not an integer of 6 or more (`X86_MIN_LANDLOCK`, the ABI that carries the signal scope) or whose `scope` is not `signal` (`X86_SCOPE`).
- Peak memory: after the sweep, the runner takes the larger of the leader's `wait4` `ru_maxrss` and its own `RUSAGE_CHILDREN` `ru_maxrss`. A child that exited before the leader without being waited for, reaped by the runner as subreaper, now counts toward `rss_kib` and the `peak_ram_mib` check (finding 7). The peak-RSS test runs in a fresh interpreter, so the suite's own address space cannot mask it.
- pidfd kill: `x86_slot.kill_unit` signals only through pidfds (`kill_members`: `pidfd_open`, then `pidfd_send_signal`), and only for pids that `cgroup.procs` still lists after every pidfd is open. A pid that exited and was reused outside the unit is never signalled (R3).
- Watch before kill: on the over-limit path, the launcher re-reads the unit's limits and `cgroup.procs` (`watch_faults`) before it kills. A raised limit, or a process that is not the launcher or one of its descendants, refuses with status 71, so a process put in the unit from outside is reported, not removed by the kill (R2). The check only reads, and the kill follows in the same poll.
- R1, R4 and R5 are recorded as residual risks in MANAGEMENT.md, *Residual risks*: a host hold is still reachable from a bundle run when the sweep fails or the runner is OOM-killed; `work/` can overshoot `scratch_mib + output_mib` by up to one poll of write throughput; and disabling the only enabled x86 host fails a running x86 request instead of waiting.

## 2026-12-20 UTC · x86 temperature limit per hardware class; per-host manager environment

Saga (record `x86-saga`, Intel i5-8600, 6 cores) became a `gbx86` x86 host on the operator's ruling of 2026-12-20. Its probe failed two checks that fit Munin and not Saga.

- Temperature: the x86 class applied the Pi's 75 °C limit. Saga's `x86_pkg_temp` reads 84 to 86 °C under its existing load, and Intel desktop parts throttle near 100 °C. The x86 class limit is now 90 °C, from one source, `x86_task.TEMP_LIMIT`. It is used by the runner's `healthy()`, by `x86.TEMP_LIMIT` (admission, probe and synthetic rows, imported) and by `general_job.sample_ok()` for receipt samples. `general_job` mirrors the value as `X86_TEMP_LIMIT` because a Pi module may not import an x86 module (`PinsExcludeX86`), and a test keeps the three equal. The Pi class keeps 75 °C (`general_job.PI_TEMP_LIMIT`; the other Pi checks are unchanged). A sample at or over the limit is still refused.
- Manager environment: `x86.MANAGER_ENV` is Munin's exact `systemctl --user show-environment`. Saga's fresh manager adds `QTWEBENGINE_DICTIONARIES_PATH=/usr/share/hunspell-bdic/` (`libqt6webengine6-data`, root-owned `/etc/environment.d`) and lacks `GTK_MODULES`, `GSM_SKIP_SSH_AGENT_WORKAROUND` and `SSH_AUTH_SOCK`. Its `PATH` equals Munin's. `x86.MANAGER_ENV_DIFFERENCES` is a reviewed map keyed by record name. Each entry lists the exact additions with their values, the omissions and a reason. `expected_hooks(name)` and `gate_faults(found, argv, name)` compare against `manager_env(name)`. `differences()` refuses the whole map, and with it admission, the gate and `activate`, if an entry names a confinement or execution variable (MANAGEMENT.md, *Account hooks*). `role_fingerprint()` hashes `MANAGER_ENV` and the map.
- Fingerprints: the released x86 role fingerprint changes (`x86_task.py`, `x86_probe.py`, `MANAGER_ENV` and the map), and so does the staged code hash (`x86_task.py`). Every x86 host needs `./fleet x86 activate` and `./fleet x86 apply` before it is admitted again. `general_job.py` changed, so a queued or running general request fails once as "reviewed build changed".
- Tests: Saga's observed environment passes with its entry and fails without it, in admission and in the gate. Munin's expectation is pinned unchanged. Each forbidden variable, as an addition or an omission, is refused. 86 °C passes on x86, and 76 °C fails on a Pi sample. Samples of 90 °C and over are refused on x86.
- Mutation: `.tmp/mut/mutate2.py` gains 39 mutants for the two changes, all killed. Its runner now runs the tests from `provision/` by bare module name. Run from the worktree root, `provision.test_x86` failed to import (`fleet_status` is not on the path), so earlier mutants whose test set named it were killed by the ImportError, not by a test. Re-run with the fix: 143 of 143 killed. Two survivors on the first pass were test gaps, now closed: adding a module list that `MANAGER_ENV` lacks, and a repeated omission.

## 2026-12-21 UTC · x86 runner merged; Saga blocked on Landlock ABI

The x86 general runner merged with the per-class temperature limit and the per-host environment map. Measured Landlock ABI: Munin 8 (kernel 7.0), Gangleri 6, Saga 4 (kernel 6.8). The receipt gate needs 6, so Saga's slots stay out until it runs a 6.12 or later kernel.

## 2026-12-20 UTC · Registry moves out of the runner code
`REGISTRY` lived in `provision/general_job.py`, which is in `CODE`, the general-runner fingerprint, so registering any workload changed the fingerprint of every queued or running general request and failed them with "reviewed build changed". One registration killed a running soak pass. The registry is now `provision/registry.json`, a tracked canonical object `{"PROJECT/JOB": "manifest sha256"}` that is not in `CODE`. `general_job.REGISTRY` is a read-only mapping that loads and strictly validates the file on every use (`load_registry`: exact shape, NAME and 64-hex patterns, no duplicate keys, canonical sorted layout, size cap); all existing readers (`approved`, `spool.soak_decision`, `x86_general.staged`, tests) use it unchanged. Each request's fingerprint still covers its name, manifest pin and bundle, and `approved()` rechecks the pin, so changing or removing that request's own entry fails it while adding or changing another entry does not. A missing or malformed file raises `RegistryError` (a `ValueError`), approving nothing: enqueue and staging refuse, soak nominations report "registry file is invalid", and `spool.consume` re-raises instead of failing the request, so the watch loop logs a deferral and the request resumes when the file is fixed. `GENERAL_ISSUES` in `viewer/server.py` stays where it is: it is already outside `CODE`, and moving it would change the registry shape and every reader for no fingerprint benefit.

Tests: a registration leaves a queued and a running request's fingerprint and status unchanged; changing, removing or emptying its own entry fails it; a bad or missing file refuses every entry point and defers the request; 28 malformed-file loader cases and the size cap; `RegistryFiles` reads the tracked file against the job files. Pin impact: `general_job.py`, `spool.py` change the general fingerprint once (together with the x86-general change that also changes it); every queued or running general request on the old fingerprint fails once with "reviewed build changed" at that deploy and is resubmitted. No later registration does. Registering a workload now means editing `registry.json` (`.gitignore` un-ignores that one JSON file, plus the workload's `GENERAL_ISSUES` entry), a reviewed change, and still staging the bundle.

## 2026-12-21 UTC · Integration: registry file, stow and resume, and the PR 19 workload (`integrate/registry-stow`)

One branch carries `feat/registry-file`, `feat/stow-resume` and `workloads/kg7hf-110a-x86` (PR 19) onto the merged x86 runner, so one general-pin change deploys all three.

- Registry: `provision/registry.json` holds the five entries of main plus `mars-suite/kg7hf-110a-x86` (`f9664300...e2f4`), canonical (`json.dumps(d, indent=2, sort_keys=True)+"\n"`). `viewer/server.py` `GENERAL_ISSUES` maps it to issue 19. The `RegistryFiles` test now reads the tracked file; the older in-module copy of the class is dropped. `sha256(job.yaml)` of the merged PR 19 workload equals the pin, the job file reviewed by Tyr.
- PR 19 against the x86 caps: `general_job.py check` accepts it (448 MiB, 200 s, 4752 tasks). No cap changed.
- Stow on the x86 route: `wave()` takes `carried` on both paths, so the ramp skips credited tasks for x86 too. `stow.MACHINE` is `general_job.MACHINE`, and `stow.machine` goes through `general_job.arch`. `recheck()` needs no new fact: `assignment()` reads only `boot` from the plan row, and everything else x86-specific comes from the manifest. `stow.py` stays in `CODE`.
- x86 credit is allowed. `general_job.worker_digest(target)` is per target; for x86 it covers `x86_general.WORKER_FILES` (`x86_slot.py`, `x86_gate.py`, `x86_task.py`, `x86.py`). The list lives in `x86_general.py` because no Pi module may name an x86 file (`test_x86.PinsExcludeX86`). The arm64 digest is unchanged by this.
- Tests: `test_stow_x86.py` (5): an x86 resume credits receipts that re-verify and completes; a receipt with Landlock ABI 4 is refused and its task runs fresh; each of the four files changes the digest; a different digest credits nothing; the digest differs per target.
- Pin effect: `general_job.CODE` changes (`general_job.py`, `spool.py`, `manage.py`, new `stow.py`), so every general fingerprint changes, arm64 and x86. `registry.json` is outside `CODE`, so later registrations do not. `x86_general.py` changes, so the x86 general pin and the x86 role fingerprint change (it is in `x86.ROLE`); `x86.code_hash()` (`CODE` on the host) does not. Any queued or running general request fails once as `reviewed build changed` at the deploy.

## 2026-12-21 UTC · Interrupted, not failed (`integrate/registry-stow`)

Alex ruled: "when we interrupt a workflow, label it interrupted instead of failed".

- Status: `spool.stop_status()` is the one rule. A general request that ends for any reason `stow.py` credits is `interrupted`; `InvalidEvidence` stays `failed`. Synthetic, issue 5 and issue 6 requests are interrupted only by `reviewed build changed` and `controller restart limit`, because those two sites are shared in `consume()` and only they are a stop the work can start again from. A workload the controller does not know stays `failed`. The error path of the non-general runners stays `failed`. `DONE` gains `interrupted`, so it is terminal and never the next job. `failure` and `failure_reason` are kept.
- Stow: `stow.eligible()` and `stow.stow()` read `interrupted` and, unchanged, `failed` (older records keep `failed`; each receipt is still verified again).
- Soak: an interrupted pass is not a failed pass and does not halt its entry. One exception, decided here and not in the brief: an `operator stop` of a soak pass still halts its entry, as MANAGEMENT.md already documented for any operator stop. An interrupted primary is not `completed`, so it does not satisfy the soak link. An interrupted pass is counted in `soak_pass`.
- Viewer and reports: `./fleet jobs` shows the status as recorded. `viewer/server.py` counts `queue.interrupted` and `general.interrupted` as their own keys, falls back to the record's change time for an interrupted row with no `finished`, and shows the detail counts for it. The page lists it, filters it and draws it amber.
- Public feed: version 6 (`validate_v6`, `project_v6`, `decode_v6`, `public_feed.py --version 6`, `publish_feed.py` reads it from the file) follows greybeard-marscomap `docs/cluster-feed.md` at 3f9de20 and is tested against the receiver at 0096151. The installed publisher stays on version 5. In version 5 the queue keeps four keys, an interrupted row is left out (noted under the drop rule `status`) and counted nowhere, and throughput still counts its verified tasks. The v6 rules apply only inside `v6_rules()`, so the version 1 to 5 validators are unchanged. `viewer/feed-v6-delta.md` is the hand-off for the site.
- Tests: `provision/test_interrupted.py` (14), `viewer/test_public_feed_v6.py` (28), `ContractV6Test` (7, against the site's receiver), and three tests in `viewer/test_server_resume.py`. Thirteen earlier tests asserted `failed` for a build change, restart limit, operator stop or a general fault; they now assert `interrupted`, and `test_no_arbitrary_requests` still asserts `failed`.
- Pin effect: `spool.py` and `stow.py` are in `general_job.CODE`, so the one general-pin change already planned also carries this. The viewer and publisher are not pinned; restart `greybeard-viewer` to show it. Leave the publisher on version 5.


## 2026-12-21 UTC · x86 large tasks: per-task resources, memory budget, detached long tasks

Alex ruled that the x86 nodes were added for their memory, so an x86 slot no longer caps a task at 448 MiB and 200 s. `MANAGEMENT.md` (*Memory budget and task cap*, *Large tasks on x86*) holds the design; this entry records what changed and its pin effect.

- Per-task resources: an x86 manifest task may carry `resources: {peak_ram_mib, timeout_seconds, scratch_mib}` within the top-level envelope. An arm64 manifest refuses the key and keeps the Pi limits. x86 ceilings: 24,576 MiB, 43,200 s, 8,192 MiB scratch (six tasks at 8 GiB are under half of Munin's 115 GiB free). `general_job.metrics()` and `verify()` judge a receipt against the task's own limits.
- Budget and admission: records take optional `mem_budget_mib` and `max_tasks` (`./fleet x86 set NAME --mem-budget MIB --max-tasks N`, `auto` clears), derived from the probe when unset. A task starts only if the declared peaks on the host plus its own fit the host's free budget. The host with the most free budget goes first. A task over every enabled host's budget fails the request at submit. A `capacity` host check and a `cap` in the role receipt were added. Proposed values (Munin 24 GiB and 6, Gangleri 20 GiB and 5, Saga 6 GiB and 2) are **not applied**: the operator sets them.
- Slot: the unit's `MemoryMax` is `peak_ram_mib + 64` MiB and `RuntimeMaxSec` is `timeout_seconds + 40`; `confinement(448, 200)` is the old constant. The launcher, the gate and `gate_faults` use the task's values, and the gate refuses a unit above the host's budget.
- Long tasks: a task over 200 s runs detached (the gate forks, relays the receipt into a file on the host, and the controller polls with short sessions). A task over 3,600 s that times out is not retried. **The survival of the detached relay after its SSH session closes was not measured on Munin** (read-only access in this change); the first long receipt must show it.
- Pin effect, measured at this commit against `defc610`:
  - Role fingerprint: `e1e5e346ce3d9b89` becomes `a9f370e1755f077c` (`x86_role.yml`, `x86_slot.py`, `x86_gate.py`, `x86_hosts.py`, `x86_general.py` changed; `x86.py` is not in the role list). Every x86 host needs `./fleet x86 activate`, then `./fleet x86 apply`, to install the new role and the cap file.
  - Staged code hash: unchanged at `6eaaf33c0cfdb935` (`x86_task.py` and the other files in `x86.CODE` are untouched; the launcher is streamed, not staged).
  - General fingerprint: every general workload's fingerprint changes, Pi workloads included, because `general_job.py` is in the pinned code list (`6580d6fa8b83` becomes `a61ec8f8f8d2`). An x86 workload's also covers `x86_general.py`, `x86.py`, `x86_hosts.py`, `x86_slot.py` and `x86_gate.py`, whose digests all change; `x86_task.py` does not. A queued or running general request fails once with "reviewed build changed" and is resubmitted. The Pi synthetic pins and soaks are unaffected.
- Checked: PR #22's `modem-110-full-x86/job.yaml` (91 tasks) and PR #19's 512 MiB and 1800 s manifests (`28a6754`, `e7aee0d`, 792 tasks; the 4,752-task `e0bc325` with its limits raised to 512, 512 and 1800) pass `general_job.py check`; defc610 refuses them.
- Tests: `provision/test_x86_large.py` (95 tests) covers per-task resource rejection, packing and order, budget overflow, per-task enforcement, the detached path with a scripted host and a real fork of the gate, the no-retry rule and the capacity check. A mutation run of 171 admission and limit mutants over `general_job.py`, `x86.py`, `x86_hosts.py`, `x86_slot.py` and `x86_general.py` left one equivalent survivor (`0 <= max_tasks` in the capacity check, where a task cap below 1 cannot occur).

## 2026-12-21 UTC · One merge: registry file, stow and resume, interrupted, requeue and x86 large tasks (`integrate/registry-stow`)

The branch carries `feat/registry-file`, `feat/stow-resume`, the PR 19 workload files, the interrupted status with feed version 6, automatic requeue and `feat/x86-large` (9d51baf).

- Merge: `plan_wave(..., pack=None, carried=frozenset())` and `wave(..., pack=None, carried=...)` take both; the x86 route passes `pack=route, carried=carried`. A carried receipt still does not skip the ramp.
- Per-task limits on resume: `stow.recheck` builds the assignment with `assignment()`, which now takes `task_limits(spec, task)`, and `verify()` requires those limits to equal the task's own. A carried x86 receipt is therefore judged against its own task's resources (a receipt over its task's limit is refused, one over only the manifest default is credited).
- x86 worker digest: `x86_general.WORKER_FILES` is `x86_slot.py`, `x86_gate.py` (the detached relay lives there), `x86_task.py`, `x86_hosts.py`, `x86.py`.
- Timeouts: a task over `NO_RETRY_SECONDS` that times out ends its request `interrupted` (`ValueError`), not `failed`: a resource outcome, not invalid evidence. Its receipt stays in the wave folder, the task is not accepted, so it is never stowed or credited. A task no host can hold also ends `interrupted`. A timeout at 3600 s or less keeps three attempts and ends `failed` (`InvalidEvidence`). Four `test_x86_large` assertions changed from `failed` to `interrupted`; the 3600 s case still asserts `failed`.
- Requeue: `spool.requeue` (see MANAGEMENT.md, Stop, stow and resume). General primaries only; the two causes are a changed build and the restart limit. A detached x86 slot lost on a restart does not end its request, so it has no requeue of its own. Not requeued: operator stop, failures, timeouts, soak passes (the scheduler starts the next pass) and the other runners. The other runners are left out because an issue 5 or issue 6 ticket must never be resubmitted from a fresh checkout. `enqueue` takes `after=` (the new ID is the original's stamp plus one nanosecond) and records the manifest pin it queued under. Loop guard: three consecutive restart stops with no new accepted receipt stop the chain. Tests: `test_requeue.py` (11, 9 mutants killed).
- The one older test that queued the resume by hand (`test_code_pin_change_then_requeue_reverifies_and_carries`) now reads the request the controller queued.
- Suites: provision 724 tests and viewer 327 tests, both OK.

**Pin effect against origin/main defc610**

| Fingerprint | Changed | By |
| --- | --- | --- |
| General (arm64) | yes | `general_job.py`, `manage.py`, `spool.py`, `stow.py` (new, in `CODE`). `registry.json` is outside it. |
| General (x86) | yes | the above plus `x86_general.py`, `x86.py`, `x86_hosts.py`, `x86_slot.py`, `x86_gate.py` |
| x86 role (`x86.ROLE`) | yes | `x86_role.yml`, `x86_slot.py`, `x86_gate.py`, `x86_hosts.py`, `x86_general.py` |
| x86 code hash (`x86.CODE`, on each host) | no | `x86_task.py`, `x86_worker.py` and the three shared files are unchanged |
| Synthetic request pin | yes | `x86.py`, `x86_hosts.py` |
| Issue 5 and issue 6 pins | yes | `manage.py`, `spool.py` |
| Pi worker digest (stow) | no | an arm64 receipt stowed before the deploy still credits after it |
| x86 worker digest | yes | no x86 receipt is stowed before the deploy |

**Deploy, in order**

1. Check what is queued: `./fleet status` and `./fleet jobs`. A general request may be queued or running: the deploy interrupts it once as `reviewed build changed` and the controller requeues it in place. A queued or running synthetic, issue 5 or issue 6 request is interrupted and not requeued, and the issue 5 and 6 tickets must not be resubmitted. Let those finish first, or accept their stop.
2. Merge `integrate/registry-stow` and update the authoritative controller checkout to it. Keep the desktop services disabled.
3. Run `python3 -B -m unittest discover -s provision` and `-s viewer` in that checkout. Both must pass.
4. `./fleet x86 activate` (the role fingerprint changed), then `./fleet x86 apply` for each enabled x86 host. Leave `--mem-budget` and `--max-tasks` as they are unless the host table in MANAGEMENT.md says otherwise.
5. `systemctl --user restart greybeard-manage.service`. The manager loads the new code, the running general request is interrupted and requeued in place, and the new request resumes.
6. `systemctl --user restart greybeard-viewer.service`. Leave the public feed publisher on version 5.
7. Verify: `./fleet jobs` shows the interrupted request with `requeued_to` and its new request with `requeued_from`, then progress that reports carried tasks. `requeue-log.jsonl` in the controller pool has one `requeued` line each. `python3 -B provision/general_job.py check workloads/mars-suite/kg7hf-110a-x86/job.yaml` accepts PR 19 (registry pin f9664300…).
8. Stage the PR 19 bundle with `python3 -B provision/general_job.py stage mars-suite/kg7hf-110a-x86 BUNDLE.zip` and run `./fleet x86 apply` again so the hosts receive it. This step waits for the bundle.

## 2026-12-21 UTC · Per-class lanes; a task no host can hold is refused (`integrate/registry-stow`)

- Refusal: a task whose `peak_ram_mib` is above every enabled host's memory budget raises `general_job.Unplaceable`, ends the request `failed` and is never a stow source (`stow.REFUSED`). `spool.enqueue` refuses it at submit once some host has the bundle staged; before that the manager's check before the first wave catches it. This reverses the earlier choice to end it `interrupted`.
- Lanes: `spool.lane_of()` puts a general request in the lane of its manifest (`arm64` or `x86_64`, recorded as `lane` at enqueue) and everything else in `arm64`. `unfinished`, `next_job`, `apply_stops`, `consume`, `soak_due`, `start_soak` and `pause_soaks` take a lane; with none they see every request as before, so single-lane callers and older tests are unchanged. The soak status file is written the same from either lane (each entry is ranked among its own lane's).
- Implementation, and why: one thread per lane (`manage.watch`, `manage.lane_pass`), not one loop that advances each request a wave at a time. A detached x86 wave waits for hours inside `route.play`, and a loop cannot interleave without that wave returning, so it would block the Pi lane. Threads are safe here because the controller's shared state is files written atomically by one writer per request, the module caches are `lru_cache`s, and every lane takes its own `flock`. A process per lane would also isolate service restarts, at the price of a second unit and a split of `reconcile`; `watch --lane NAME` already runs one lane alone if that is wanted later. A service restart still stops both lanes, which stow and requeue cover; an ordinary fault in one lane does not.
- Locks: arm64 keeps `workload`; x86 takes `workload-x86` (and `x86.exclusive()` inside the route). `move_controller.writer` takes both. Only the arm64 lane calls `reconcile()`, `state()` and `audit`.
- Shared resources: `general_job.reserve_ok` is the one storage check, under a lock, before each wave of either lane. Matrix and issue 5/6 keep their own check (arm64 lane only). Spool writes are unchanged (atomic, one writer per request). Ansible runs only from the arm64 lane.
- Viewer and feed: `queue.running` can be 2. The viewer shows the arm64 request as the job, else the x86 one, and adds `lane` to rows. The feed's own `running <= 1` check is relaxed to one per lane for versions 3 to 6; the site's receiver (0096151 and the earlier refs) sets no such limit and accepts `running` 2, tested in `ContractV6Test`. Nothing in the contract changes. Version 1 keeps its single-job rule (it hides general requests).
- Tests: `provision/test_lanes.py` (23): lane assignment, per-lane FIFO, both lanes running, per-lane stop markers, soak waiting and preemption per lane, priority within a lane, status file, a fault or restart stop in one lane, a policy hold, separate locks, a blocked Pi wave not blocking the x86 lane (real threads), `watch`, the shared storage check. 15 mutants of `spool.py`, `manage.py` and `general_job.py` were all killed after one added test. `viewer/test_server_lanes.py` (4) and a contract test for two running.
- Pin effect: `spool.py`, `manage.py` and `general_job.py` are in the general `CODE`, so the pin already changing for this branch changes once. `x86_general.py` changes (the refusal). Nothing else is pinned. Deploy as in the entry above, restart `greybeard-manage.service`: it now runs both lanes. If the unit's `ExecStart` has no `--lane`, it needs no edit.


## 2026-12-21 UTC · Review of the lanes fixed; `feat/x86-large` review fixes merged (`integrate/registry-stow`)

- `manage.main()` ends with `raise SystemExit(watch(...))`: a returning `watch` no longer falls through into a Pi submit. `watch` stops on Ctrl-C, sets `stop` and joins every lane thread; if a lane thread dies before `stop` is set it returns 1 (non-zero exit, systemd restarts).
- The shared `hold` dict is gone. Each lane calls `manage.policy_released()` (the `reconcile` test: `read(POOL / "release").get("policy") == policy()`) on every pass before it consumes, so the x86 lane never runs under an unapproved policy, at startup or alone.
- `spool.lane_of` no longer falls back to arm64: `LaneUnknown` is raised for an unreadable manifest. A legacy record is pinned (saved with its `lane`) once, by its own lane thread, under a lock and a re-read; the other lane never writes it. The viewer shows an unplaced request as arm64 (display only).
- `lane_pass` prints the full traceback; the same error repeats are counted and reprinted after an hour.
- Storage: `general_job.reserved(root, nbytes)` holds a wave's write budget (`write_budget`) against free space less the 20 GiB reserve and less every other hold, under one lock, released on every exit. `reserve_ok` at submit subtracts live holds.
- `TasksMax=256` becomes 1024 in `provision/greybeard-manage.service.in`.
- Merged `feat/x86-large` at c7f8fcf (0dcbee7, 18611c2 and the boundary tests). Conflicts: `plan_wave` and `wave` take both `skip` and `carried` (`skip` before `carried`); the repeated-evidence stops stay `InvalidEvidence` (not a stow source). A task timeout over 3600 s now ends the request after its other tasks, `interrupted` with failure `TaskTimeout` (not `failed`), and `requeue` does not requeue it. Detached units are recorded in the wave folder and `route.recover` re-polls them after a restart (x86-large's own tests).
- Tests: the six review proofs are in `test_lanes.py` (`Review`, `Gate`), plus storage tests for two lanes near the threshold and a `TaskTimeout` case in `test_requeue.py`. Mutants of each fix are killed. Suites: see the report.

**Pin effect of this round.** `manage.py`, `spool.py`, `general_job.py` and the x86 files change again: the general fingerprints, the x86 role fingerprint, the synthetic pin and the issue 5 and 6 pins change once more beyond the table above (deploy once, from the final tip). `x86_gate.py`, `x86_hosts.py` and `x86.py` changed upstream, so the x86 `code_hash` may change too: `./fleet x86 apply` reinstalls it.

**Deploy, in order** (replaces the list above): as steps 1 to 8 above, with these changes. Step 4: after `./fleet x86 activate` and `./fleet x86 apply`, check each host's code hash is the one `./fleet x86 status` expects. Step 5: the unit file changed (`TasksMax=1024`), so reinstall it and run `systemctl --user daemon-reload` before `systemctl --user restart greybeard-manage.service`. Verify with `systemctl --user show greybeard-manage.service -p TasksMax`.
