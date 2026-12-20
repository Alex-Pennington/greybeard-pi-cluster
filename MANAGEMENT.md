# Headless cluster management

**Current release.** Use [commissioning](COMMISSIONING.md) for dedicated administrative SSH and the protected first Ansible job. The worker role below remains unprivileged. The new campaign allows 80 image registrations and preserves the old records separately. Prior 64-slot settings describe the first enrollment campaign.

The workstation runs Ansible Core in a project-local Python environment. Each Pi runs the native Python interpreter already installed on the image. Ansible connects over the operator's existing key-only SSH account. The only steady worker process added here is an unprivileged address check-in client. A Pi can boot, obtain a DHCP lease, register, receive its Ansible configuration and qualify for synthetic work without a monitor, keyboard or per-card edit.

## Read-only dashboard

Open [Cluster watch](http://127.0.0.1:8787/) on the controller. Its [user service](viewer/README.md) reads the same local evidence as the management commands. Stopping the viewer leaves Ansible, worker enrollment and the job queue running. The page groups tiles by health, independent of physical rack position.

## Unattended handoff

With operator approval, the existing ledger moved to the designated production server after wave 9 was checked. The desktop manager, enrollment listener, indicators and viewer are stopped and disabled. Their files are a rollback copy. Never run two managers or two enrollment listeners. Before any rollback, stop and fence the new writer, reconcile all newer evidence and verify which endpoint the workers use.

On the production controller, check login lingering and enabled services so work survives logout and restart. Enrollment, management and the loopback viewer use the operator’s user service manager. A separate system service manages the protected indicators. Service state alone cannot establish worker health or progress.

Check from the trusted production checkout. Keep request IDs and output local.

```sh
loginctl show-user "$(id -un)" -p Linger
systemctl --user is-enabled greybeard-manage greybeard-enroll greybeard-viewer
systemctl --user is-active greybeard-manage greybeard-enroll greybeard-viewer
systemctl is-enabled greybeard-indicators
systemctl is-active greybeard-indicators
./fleet status
./fleet jobs
```

[Issue 6](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/6) already has a primary submission. Use the [matrix checkpoint](MATRIX.md#resume-the-existing-primary) to inspect it. The manager schedules eligible boards, reconciles receipts, retries missing work and writes the final result. An empty queue stays idle. A draft or open issue does not authorize a run. No soak was approved.

| Follow-up | Owner and boundary |
| --- | --- |
| [Controller migration #8](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/8) | The production owner has the ledger. Verify fresh check-ins, admission, indicators and a new checked wave on that host before declaring the move complete. |
| [Residual swap #9](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/9) | Keep affected workers excluded until they meet the existing admission requirements. |
| [Power and LED timing #10](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/10) | Five good minutes is the minimum. Reconciliation, fresh checks and LED confirmation can take longer during a wave. |
| [Cluster watch release #11](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/11) | The production controller supplies the validated file to its publisher. The website host renders its own stored copy. Wording, transport and activation require operator review. |

## Operator commands

Run these from the trusted cluster checkout on the controller. The private `local/` directory belongs to the controller operator. The [readiness report](READINESS.md) separates enrolled workers from qualified slots.

| Command | Effect |
|---|---|
| `./fleet status` | Aggregate counts for the 80-board delivery. `workload_verified` counts ready boards with current per-boot synthetic evidence. No network operations. A separate `x86` key reports the [x86 worker class](#x86-worker-class). Every other field keeps its meaning and counts Pi boards only. |
| `./fleet inventory` | Refresh the owner-only operator roster in `local/controller/workers.csv` with labels, leases, health and admission counts. |
| `./fleet enqueue` | Queue a detached 1,024-task synthetic campaign and return its request ID. It runs like `./fleet submit`, on Pi and [x86 slots](#which-commands-use-x86-slots). |
| `./fleet enqueue --issue 5` | Queue the [KG7HF 110A fixed-file replay](REPLAY.md) through Ansible. Two successive qualification pairs precede one assignment per enrolled board. |
| `./fleet enqueue --issue 6` | Run one [submitted full historical matrix](MATRIX.md) with the existing Ansible inventory. Progress reports accepted base cases out of 792. |
| `./fleet enqueue --workload PROJECT/JOB` | Queue one primary pass of a workload registered with the [general runner](#general-runner). |
| `./fleet jobs` | Show up to ten recent requests and aggregate outcomes. Soak passes carry `soak`, the nominating `issue`, the `primary` request they follow, `soak_pass`, the `stop` rule and `paused`. |
| `./fleet result --job REQUEST_ID` | Check a specific request. Completed requests include the verified result. |
| `./fleet verify` | Use Ansible to collect live evidence and compare identities and health. |
| `./fleet apply` | Reapply the operator role to enrolled workers, excluding drains. Show changes and failures. |
| `./fleet activate` | Approve the current role fingerprint on this trusted controller. The management service then reconciles new boots under this version. |
| `./fleet reconcile` | Process a pending group immediately. The running service already does this. |
| `./fleet pilot` | Run and check the original 64 synthetic experiments on four ready Pi boards. Pi-only. |
| `./fleet pilot --workers 14` | Run the same 64 tasks across 14 ready workers. Valid counts are 1 through 64. |
| `./fleet submit` | Submit 1,024 distinct BPSK/AWGN tasks to all ready Pi boards and all admitted [x86 slots](#which-commands-use-x86-slots). Return an aggregate result after verification, with per-class results under `classes`. |
| `./fleet recovery` | Run the same large campaign with a deliberate interruption of one test process on a Pi, migration, identical replay and conflict injection. x86 slots join the main pass. |
| `./fleet x86 add NAME --host HOST --slots N --enabled\|--disabled --from-known-hosts\|--key KEY` | Write one private x86 host record with a pinned ed25519 key. It never accepts a new key on first use. |
| `./fleet x86 set NAME [--slots N] [--enable\|--disable]` | Change a record's slot cap or enabled flag. The host and its pin stay as recorded. |
| `./fleet x86 probe` | Refresh the stored facts of enabled x86 hosts over pinned SSH. Read-only on the host. |
| `./fleet x86 status` | The same report as the `x86` key of `./fleet status`. No network operations. |
| `./fleet x86 activate` | Approve the current x86 role fingerprint. It is separate from the Pi role. |
| `./fleet x86 apply` | Install the approved x86 role on enabled hosts and store a per-boot receipt after a verified four-condition smoke test. |
| `./fleet x86 pilot` | Run and verify the 1,024-task synthetic control on admitted x86 slots only. Use it to qualify the x86 class before it joins `./fleet submit`. |

The original [development queue](README.md#single-node-queue) has a separate configuration and lifecycle. Do not send a fleet action to the standalone development station. The physical pilot card is preserved.

## Control flow

1. **Boot**. Use the [physical pilot release](CLONING.md). Stock host key generation and PiShrink expansion run on the worker. The image sets up wired DHCP, a machine identity, a board-derived hostname when DHCP supplies none, the operator public key and local ARM64 updates. The managed seed adds a user systemd service, enables lingering and refreshes Avahi after naming. An unavailable controller does not block local boot or SSH. The client retries with jitter.
2. **Enrollment**. The client initiates a TLS 1.3 connection to the controller's local name or its provisioning-time address. The image trusts the controller certificate. The listener binds TCP 45953 on the Pi LAN address only. It takes the source IP from the socket, checks the wired neighbor MAC, recomputes the board label and validates the proposed Ed25519 public key. New records require a private, time-limited invitation and available capacity. The current enrollment allows 80 records. The original 64-slot campaign is archived. Every image in this run carries the same invitation. Anyone with a copy of the seed during that period can read it. It grants no shell access. Keep the image and cards physically controlled.
3. **Trust**. A first registration must also complete an SSH round trip pinned to the announced host key. It must match the expected operator account, board identity, GPIO setting, image marker and pilot sources. Registration rejects a second board presenting the same machine ID, boot ID, hardware serial, card identity or host key. A known node can renew after the invitation expires, including after a DHCP address change. Changing its key, machine, card or board requires physical verification. An address collision is held for review. Enrollment is trust on first use constrained by the private image, the local link and SSH verification. Hardware attestation remains outside this design.
4. **Management**. The [dynamic inventory](provision/inventory.py) supplies Ansible with a per-board host-key alias and strict pin. It reads private records only. The controller applies [the role](provision/apply.yml) in groups of up to 16 after a checked-in boot or a released policy change. It installs the reviewed runner, confirms check-in, exercises four synthetic conditions, compares 400,000 bits worth of control results to an independent controller replay, stores a receipt tied to this boot and replaces the live invitation file with the certificate-only profile. The original seed may remain in the firmware partition and cloud-init cache. The service will not deploy a changed role until activated. No fleet password, standing sudo rule or SSH-agent forwarding is required.
5. **Health**. Updated clients announce every 90–100 seconds. An absence of 450 seconds marks a node offline. The listener rechecks facts over pinned SSH on a heartbeat once the last verified snapshot is at least 85 seconds old. Dispatch also repeats the live preflight. Eligibility requires the current boot, verified role, exact package set and pilot code, clock sync, active check-in, no standalone queue, 100 Mb/s full duplex, expanded storage, no swap use, [qualified power](COMMISSIONING.md#return-a-flashing-board-to-service), temperature below 75 °C and over 128 MiB available. The one known [image warning](READINESS.md) remains visible. Other boot warnings or incomplete evidence hold the worker. Create an empty private file `local/controller/drain/BOARD_LABEL` before maintenance. This excludes the node from subsequent scheduling and automatic configuration. Finish running work first. Only remove a drain you placed yourself. The controller handles power recovery automatically.
6. **Execution**. GNU Parallel dispatches one bounded slice at a time per board over the same pinned SSH route. Each slice runs up to eight experiments from [the expanded manifest](cluster/rehearse.py). A lock prevents overlapping slices. Each process has affinity to one core, a 192 MiB virtual address limit and a CPU time limit. Local data and noise generation avoid moving raw waveforms across the switches. There is no shared writable filesystem on the Pis. Each task returns a compact record with its manifest digest, seeds, worker, boot, time, resource use and before/after health.
7. **Acceptance**. The controller reconciles the job log with the task assignment and return stream, including incomplete slices. It retries unsuccessful batches up to twice on an alternate worker, checks the inputs and boot, and publishes via an atomic hard link. Equal retries preserve the first receipt. A conflict fails the campaign. The report separately checks the 1,024 IDs, 2,048 streams, six-sigma synthetic bounds, workload participation and network deltas. A nonzero network delta requires review regardless of the synthetic result.

The controller serializes provisioning and campaigns. For work that must outlive the terminal, use `./fleet enqueue`. The management service reads the local FIFO in submission order. It checks the workload and approved build. The synthetic control waits for at least two healthy boards and uses GNU Parallel. Issue 5 waits for the enrolled roster to be ready and executes the full experiment with Ansible. Both run without a connected client. An interrupted controller process leaves the request on disk. On service startup the controller finalizes an existing verified report or reruns an incomplete campaign in a separate attempt directory. It allows up to three controller attempts and links exactly one final report to the request. A changed workload build requires a fresh submission. An ordinary validation failure remains failed. This is distinct from retrying one slice during a running job. The foreground commands require the caller to stay connected. The [workload handoff](workloads/README.md) is a review interface. The named adapters cover [issue 5](REPLAY.md) and [issue 6](MATRIX.md). Issue 6 keeps a per-base receipt ledger across controller iterations. A new wave uses the current eligible roster and leaves verified cases alone. For soak policy see [submitter nominations](workloads/README.md#primary-runs-and-soak-nominations). A private staged bundle is required. Requests cannot pass commands, source URLs, credentials or target lists.

## General runner

`provision/general_job.py` is one reviewed named adapter for any workload whose `job.yaml` meets the schema_version 2 contract in [the template](workloads/_template/job.yaml). The job file declares; only reviewed runner code executes. A workload runs only when its `job.yaml` hashes to its entry in `REGISTRY` in `general_job.py`, so adding a workload is a reviewed code change. Check a file and get its pin with `python3 -B provision/general_job.py check workloads/PROJECT/JOB/job.yaml`. Stage the bundle once with `python3 -B provision/general_job.py stage PROJECT/JOB BUNDLE.zip`. Staging refuses a bundle or binary that differs from the job file's pins.

The request pins a fingerprint over the controller policy, the manifest pin, the bundle hash and the runner, worker, play and sandbox code. The manager rechecks it before every wave. The smoke task runs first, alone, on `smoke.boards` distinct boards in sequence. Waves then ramp through 1, 4, 16 and every eligible board, and yield between waves like the issue 6 matrix. Each wave audits the chosen boards' identity and health immediately before dispatch. A task gets at most three attempts, each on a board it has not used. The first verified receipt per task is hard-linked and never replaced. The worker stops on swap, temperature, memory, carrier, power, time, memory and output limits. It works in a private tmpfs cache that is removed at completion and when a soak is paused.

The project verifier runs on the controller through `/usr/local/libexec/greybeard-verify`, a root-owned copy of `provision/verify_sandbox.py`. It starts a transient systemd unit as a DynamicUser with no network, a read-only view of the bundle and one attempt, and the job file's time and memory limits. It never runs as the controller user. The controller refuses to verify when the installed copy differs from the checkout. Install or refresh it once with `sudo provision/setup-verify-sandbox CONTROLLER_USER`, which also creates `/var/lib/greybeard-verify/stage` and one sudoers rule for the wrapper.

The [public feed](viewer/PUBLIC-FEED.md) has no kind for a general workload. The producer leaves general and soak requests out of `job` and `recent`, shows the most recent request of a supported kind instead (or null), and still counts every request in `queue`. Adding a kind needs a new contract version; `public_feed.public_kind` is the one place that maps a request to its kind, and the ledger already records the soak fields a later version can carry.

## Soaks

A soak runs only from an operator-edited `local/controller/soaks.json`. No file, or an unreadable one, means no soak. Never invent an entry.

```json
{"soaks": [
  {"workload": "PROJECT/JOB", "manifest": "SHA-256 registry pin", "priority": 1,
   "stop": "until-removed", "issue": 1}
]}
```

`stop` is `"until-removed"`, `{"passes": N}` or `{"until": UNIX_SECONDS}`. An optional `primary` names the completed primary request the soak follows. Entries run in priority order, lowest number first. The manager skips an entry, with its reason in `local/controller/soak-status.json` and an appended line in `soak-log.jsonl`, when the workload is not registered, its manifest differs from the registry pin, its bundle is not staged, it has no completed primary request for the same manifest, its stop condition is reached, or one of its passes failed. A failed pass halts that entry until the operator edits or removes it. A policy release fails only the running soak ticket, as for any request, and does not halt the entry.

Primary requests always run first, in FIFO order. A soak pass starts only when no primary is unfinished, always as a new request ID. A completed ticket is never run again. A primary that arrives during a soak takes the next wave boundary. The paused soak keeps its ledger and attempt count, is marked `paused` in its request, and its workers' RAM cache is removed. The cache is also removed on every terminal path of a general request: a changed pin, the restart limit, an audit or play error, low controller disk and repeated invalid evidence. A wave left unchecked by a manager restart costs no attempt for a missing receipt; the wave plan records the controller run that dispatched it. The viewer shows the running primary, not the paused soak. Only general-runner workloads can soak. The issue 5 replay does not yield and the issue 6 matrix is a single primary pass.

## x86 worker class

x86 hosts are a second hardware class beside the 80 Pi 4 boards. They are not enrolled, have no image, invitation or check-in client and never appear in `enrolled/` or `manage.state()`. So the `./fleet status` Pi counts, `./fleet pilot`, the [issue 5](REPLAY.md) and [issue 6](MATRIX.md) adapters, the [general runner](#general-runner), [soaks](#soaks) and power tolerance cannot select them. Power tolerance applies only to `gb-` board labels. Issues 5 and 6 stay on the Pi4 class. Only the synthetic campaign reads the x86 records itself.

### Which commands use x86 slots

| Command | Pi boards | x86 slots |
|---|---|---|
| `./fleet submit`, `./fleet recovery` | yes, at least two ready | yes, each admitted host up to its slot cap |
| `./fleet enqueue` (synthetic, no flag) | yes, at least two ready | yes, as `./fleet submit` |
| `./fleet x86 pilot` | no | yes, x86 only |
| `./fleet pilot` (64-task fixed pilot) | yes | no |
| `./fleet enqueue --issue 5`, `--issue 6` | yes | no |
| `./fleet enqueue --workload`, soaks | yes | no |

**Mixed synthetic campaign.** [`campaign.py`](provision/campaign.py) first runs the Pi preflight as before. It then takes the x86 lock and picks each enabled host in state `ready`. It probes the host live over its pinned route and keeps it only if every admission check passes again. A disabled, stale, offline, pending or held host is never selected. When the x86 lock is busy, a record is unreadable, a preflight fails or the x86 Python versions differ, the host is dropped and `context` records why. The Pi campaign then runs on its own. x86 capacity never counts toward the two-Pi minimum, so a synthetic request still waits until two Pis are ready. The x86 hosts take the tail of the slice list, weighted by slot count against one slot per Pi, and run it through `x86.dispatch` while GNU Parallel runs the Pi share. A slice never moves between classes. Pi slices retry on other Pis as before. x86 slices retry twice on x86, and the campaign fails if they still fail. Each class keeps its own manifest (`accepted/manifest` and `x86-manifest`), roster (`roster` and `x86-roster`) and row checks. The controller replays the first and last x86 task exactly. Validation checks every accepted row against the manifest of the class it names, then applies the usual statistical bounds to all 1,024 tasks. An x86 host that reboots during the run fails the campaign.

**Reports.** Every task record carries `hw_class` and `arch`: `pi4`/`aarch64` from `batch_worker.py` and `pilot_worker.py`, and `x86`/`x86_64` from the x86 runner. The Pi checks refuse a Pi row without them. The synthetic summary adds `classes`, with one entry per class used, holding `arch`, `tasks`, `workers`, `scheduled_workers`, batches, replays, peak temperature and memory, and summed task seconds. The x86 entry adds `slots` and `controller_replays`. The top-level `workers`, `scheduled_workers`, shares, batches, peaks and task seconds keep their Pi-only meaning, and `accepted`, `streams`, `errors` and `bits` cover the whole campaign. The public feed reads only `accepted` and `missing`, so its output is unchanged.

**Designation.** The operator designates each host with `./fleet x86 add`. It writes one owner-only record under `local/controller/x86/hosts/`. A record holds a label (`x86-NAME`), the host name the controller resolves, the operator's existing account and key, the pinned ed25519 host key and its fingerprint, a slot cap and an `enabled` flag. The key comes from `--key` or from the one ed25519 entry already in a trusted `known_hosts` file. The command refuses an absent, ambiguous or revoked entry and refuses to replace an existing pin. Every connection uses `-F /dev/null`, `StrictHostKeyChecking=yes`, `UpdateHostKeys=no` and a per-host pin file. Ansible gets the same options in `ansible_ssh_args`, and `play` forces `ANSIBLE_HOST_KEY_CHECKING=True` over the caller's environment. A role run that exceeds 600 s is killed with its process group and reports an error. `add` refuses a repeated host name or key before it writes. [`provision/x86-hosts.example`](provision/x86-hosts.example) shows the shape. A disabled record is never probed, never in the x86 inventory and never scheduled.

**Admission.** `./fleet x86 probe` streams [`x86_probe.py`](provision/x86_probe.py) over the pinned route and stores the result under `local/controller/x86/snapshots/`, with append-only history. A host is `ready` when all of these hold:
- arch `x86_64` and a probe under 1,000 s old;
- an x86 role receipt for the current boot under the released x86 role fingerprint, and the installed code hash matching the controller;
- clock synchronized;
- the default-route link up with carrier at 100 Mb/s or faster;
- available memory above 4 GiB plus 512 MiB per slot;
- temperature below 75 °C when the host exposes a sensor;
- running slots at or below the record's cap, and the cap at or below half the host's cores;
- a working user service manager with the `cpu` and `memory` controllers delegated.

Power, GPIO, LED and SD card are reported as `n/a`, never as passing. Swap is recorded and not admitted on, and no Pi power policy applies. Other states are `pending` (role or receipt missing for this boot), `held`, `stale`, `offline` and `disabled`.

**Role.** [`x86_role.yml`](provision/x86_role.yml) installs the runner and its synthetic sources under `~/.local/lib/greybeard-x86/` as the operator, without privilege or a service. It then runs four conditions in one capped slot. The controller compares them exactly against its own replay before it writes a receipt. `x86.ROLE` lists the fingerprinted files. Approve a change with `./fleet x86 activate`. The Pi role, `manage.POLICY` and the issue 5, issue 6 and general-runner request pins do not include any x86 file. The synthetic request pin (`spool.build`) reads exactly `x86.py`, `x86_hosts.py` and `x86_worker.py`, because that campaign runs on x86 slots, so an x86 change fails a queued synthetic request and nothing else. [`test_x86.py`](provision/test_x86.py) records the files each pin reads on the current tree. It fails if any other pin reads an x86-class file, if the synthetic pin reads a different set, if a module other than `campaign.py` names the class, if `spool.py` names it outside `build`, or if a module defines a pin the test does not cover.

**Slots.** Each slot runs as the operator's account under `systemd-run --user --scope` with `CPUQuota=100%`, `MemoryMax=512M` and `MemorySwapMax=0`. It also has a 512 MiB address limit, a CPU time limit, single-core affinity and a host-side slot lock. The role installs the record's slot cap in a file on the host, and the runner takes the lower of that file and its argument and refuses to run when the file is missing, so no more slots run than the record allows. A host is admitted only with no slots running, and a changed cap needs `./fleet x86 apply` again. The controller never has more slices in flight per host than its cap. Every x86 task record carries `hw_class` and `arch`. The x86 synthetic control uses the same 1,024-task manifest with the x86 runner digest. It is verified by the same statistical bounds, an exact controller replay of eight tasks and a reboot check, and it keeps its evidence under `local/controller/x86/jobs/`. It uses its own lock, never the Pi workload lock.

**Scheduled refresh.** `./fleet x86 refresh` probes enabled hosts only over the same pinned route, one at a time, and prints a count per host name with no address, key or error text. A disabled record is never read for a connection. It takes the x86 lock without waiting and skips with exit 0 while a `pilot`, `apply` or another probe holds it. No new probe starts after 200 s and each probe is capped at 40 s. A host that cannot be probed is logged to the history file but the last good snapshot stays, so status ages it to `stale` rather than losing it, and the command exits 1 so the journal shows the failed unit. It is outside the Pi pins: it lives in `x86.py`, not in `manage.py`, and no `POLICY` or fingerprint file changes. Install the templates [`x86-refresh.service.in`](provision/x86-refresh.service.in) and [`x86-refresh.timer`](provision/x86-refresh.timer) as user units. The timer runs every 5 minutes with up to 45 s of jitter, so evidence stays under about 10 minutes old against the 1,000 s limit:

```
sed "s|@ROOT@|$PWD|" provision/x86-refresh.service.in > ~/.config/systemd/user/greybeard-x86-refresh.service
cp provision/x86-refresh.timer ~/.config/systemd/user/greybeard-x86-refresh.timer
systemctl --user daemon-reload
systemctl --user enable --now greybeard-x86-refresh.timer
```

Check with `systemctl --user list-timers greybeard-x86-refresh.timer`, `journalctl --user -u greybeard-x86-refresh -n 20` and `./fleet x86 status`. Disable with `systemctl --user disable --now greybeard-x86-refresh.timer`. Nothing installs these units automatically.

**Hosts.** Saga is the controller and runs the estate's services. Its record is written `--disabled` and stays disabled until those services are reviewed. Munin is written `--enabled --slots 4`, leaving half its cores for its own services.

## Controller installation and recovery

The current controller already has these services. Keep the checkout at a stable path. Use Ubuntu 24.04 with Python 3.12, venv, OpenSSH, systemd user services, linger enabled for the operator, Perl, OpenSSL, iproute2, PyYAML and the [image tools](CLONING.md). Keep both the operator identity and `local/station` private. The existing station record provides the account and identity paths. Membership comes solely from the separate enrolled records.

On a trusted, previously provisioned controller with at least one verified boot record, run `provision/setup-controller`. It uses the route of the first known worker, reuses existing certificates and configuration, installs the locked Ansible environment and verifies the Ubuntu GNU Parallel package. It sets up the two controller user services and activates the checked-out role. Running this command again preserves the invitation expiry and private keys. The service templates reference the checkout. Review changes before activation. Restart a service after changing its program.

    systemctl --user is-active greybeard-enroll.service greybeard-manage.service
    ./fleet status
    ./fleet verify

For restoration, recover the same private controller identity, station paths, certificate, release files, inventory, receipts and result storage from a protected operator backup. Preserve file ownership and private modes. An empty registry cannot establish prior ownership. A controller with a different certificate cannot authenticate to the deployed clients. Keep the legacy first-tray pins, including their enrollment provenance. Avoid automatic acceptance of replacement host keys or subnet searches. A new or expired enrollment campaign requires a newly prepared private seed and reviewed capacity. Worker renewal does not depend on that window.

## Moving the controller

Use this procedure once, to give the cluster a new controller on the same Pi LAN while the old one stays stopped and intact for rollback. Workers check in only to the endpoints in their `join.json`, and `manage.policy()` hashes `known.json`, so a plain copy strands every worker and fails the active ticket. `./fleet move-controller` handles both. Each step that writes refuses while `greybeard-manage` is enabled or active, a controller lock is held or a job wave is in flight or unreconciled. The unit restarts itself, so a plain `stop` is not enough: use `systemctl --user disable --now greybeard-manage.service`. No step dispatches work. Run every step from the trusted checkout on the new controller.

Before step 1, the old controller's enroll, manage and indicator services must be disabled and stopped (`systemctl --user disable --now`), after a checked wave. Its full private state must be on the new controller with owner-only modes. The checkout must be at a commit that contains this tool, and no service may be running on the new controller.

1. **Check the copy.** Restore `/etc/greybeard-admin` and `/var/lib/greybeard-admin` from the protected copy with their normal ownership and modes. Without the verified receipts a worker that awaits its admin receipt is listed under `awaiting_admin_unconfirmed` and is not pushed. Run `./fleet move-controller --plan`. Expect `journal` `none`, `released` true, `manage_active` and `manage_enabled` false, and `recent_checkins` 0. A recent check-in means the old controller ran within the last 450 s: stop it and wait. Expect the ticket `pinned` true with `waves` equal to `checked`, and `receipts` with `linked` equal to `accepted` and `unlinked` and `broken` 0. Record `accepted`, `push_targets` and `./fleet status`.
2. **Rewrite the endpoints.** Run `./fleet move-controller --endpoints NAME ADDRESS`. NAME is this host's short name plus `.local`. ADDRESS is its only address on the Pi LAN. The command refuses any other pair, and refuses while any worker checked in within 450 s. It writes a journal, replaces the `known.json` endpoints atomically and keeps `ca` and `port`. It then re-pins each unfinished request. That requires every other policy input to keep its digest and each request to match its pin under the old policy, recomputed from the current code. An interrupted step 2 resumes when rerun, and refuses if any fingerprinted file changed in between. The ticket keeps its identifier, attempt, ledger and receipts. **Check:** `--plan` shows `journal` `done`, `released` false and the ticket `pinned` true, with `accepted` unchanged.
3. **Start the controller.** Run `provision/setup-controller`. It refuses while the move journal is unfinished. It enables and starts the enroll and manage services and approves the new policy with `./fleet activate`. Then run `systemctl --user disable --now greybeard-manage.service` at once. Every worker is offline at this point, so the manager cannot dispatch. **Check:** the enroll service is active, and `--plan` shows `manage_active` and `manage_enabled` false and `released` true.
4. **Restore the indicator writer.** Run `provision/setup-indicators`. **Check:** `greybeard-indicators.service` is active.
5. **Push the endpoints.** Run `./fleet move-controller --push`. It targets every enrolled worker that is offline by check-in and whose last verified boot still matches, through the pinned inventory. That includes power-held and health-held workers, because those holds clear only after a check-in, and awaiting-admin workers whose admin receipt confirms the current boot. It excludes drained workers. A power hold outranks a drain, as in `./fleet status`, except where the drain is the operator's own. It copies `join.json` and restarts the check-in client. It touches no hold or drain marker and readmits nothing: power recovery readmits a held board later, after its check-in. It pushes one canary first and waits for this controller to record its check-in. If the canary fails it stops with nothing else pushed. **Check:** `canary_ok` true, `failed` 0, `checked_in` equal to `targets`, and `targets` plus the `skipped` counts covers all 80. A worker in `awaiting_admin_unconfirmed` needs its admin receipt restored. A drained worker keeps the old endpoints until its own drain is removed. Then run `--push` again. It skips workers that have checked in.
6. **Clean the original RAM cache.** The matrix worker caches the bundle in RAM under a token derived from the controller's absolute job path. Waves on the new path use a new token. Run `./fleet move-controller --clean-original-cache`. It runs the reviewed matrix cleanup with the token recorded in the ticket's wave plans, and records each board it cleaned. It skips drained workers and does nothing if the path is unchanged. **Check:** `failed` is 0. `cleaned`, `unreachable` and `skipped` are reported separately, and `remaining` lists the boards not yet clean. Run it again when those boards are reachable or undrained. A rerun reaches only the boards still missing.
7. **Reapply the role.** Run `./fleet apply`, then `./fleet reconcile` until `pending` is 0. Reconcile also runs the automatic power recovery for held boards that have checked in. Then run `./fleet verify`. **Check:** the `ready`, `held` and `drained` counts match step 1, and `./fleet inventory` accounts for every worker.
8. **Resume.** Run `./fleet move-controller --plan` and confirm the ticket is still `pinned` with `accepted` unchanged and every receipt linked. Then run `systemctl --user enable --now greybeard-manage.service`. **Check:** `./fleet jobs` shows the same request running, and its progress reports the next wave.

**Rollback.** It is possible only while no wave has run on the new controller and the ticket is still unfinished.

- *Before step 5:* on the new controller run `systemctl --user disable --now greybeard-manage.service greybeard-enroll.service greybeard-indicators.service`. Run `./fleet move-controller --rollback`. It marks the journal first, then restores the old `known.json` bytes and request pins and checks that the old policy hash is back. Then re-enable and start the old controller's services.
- *After step 5:* disable and stop the new controller's services the same way, then run `--rollback`. Enable and start only the old controller's enroll service. When `--plan` shows `recent_checkins` 0, run `./fleet activate`, then `./fleet move-controller --push`. The push reaches the same target set and uses the same canary. Going back, this host cannot see the old controller's records. A worker counts when its check-in through the restored endpoints succeeds. Then enable and start the old controller's manage and indicator services.
- *If a rollback is interrupted,* run `--rollback` again. Until it finishes, `--endpoints` and `--push` refuse, and `setup-controller` refuses until the old files and pins are restored.
- *If `--rollback` refuses,* the new controller holds state the old one lacks. Keep both managers disabled. Do not edit the journal, `known.json`, `release` or the request pins by hand, and do not copy the old controller's state over the new one. If a wave ran, the new controller's ledger is authoritative: fix forward on the new controller. If the ticket failed, it stays failed and nothing reruns it. Record the failure, keep its attempt directory, and report it on the issue. Only a new reviewed submission continues the run. In either case, a return to the old host is a new move that needs review.

Never run both controllers' manage services at once. Keep the old controller's copy until the new controller has verified the fleet and completed a checked wave.

## Evidence and engineering limits

All raw evidence is under ignored `local/controller/`. `enrolled`, `seen`, `snapshots` and `managed` track identity, contact, health and Ansible receipts. `latest-health`, `latest-apply`, `latest-pilot-N` and `latest-campaign` point to private run directories. The private `history` directory retains append-only samples from authenticated SSH probes, including boot identity, firmware flags, temperature, memory, link state and counters. The controller preserves negative preflights immediately. `./fleet status` reports active and historical firmware events separately. The history is sampled at check-in verification and preflight, so gaps need separate investigation. The `requests` directory holds the persistent FIFO and the single reported result per completed request. The `jobs` directory keeps separate raw attempts. Preserve the original attempt folders, controller manifest, accepted records, context and separate summary. Rejected or interrupted attempts remain available. Do not commit any of them. Run the offline tests with `python3 -B -m unittest discover -s provision`. x86 evidence lives separately under `local/controller/x86/`.

Ansible provides fleet configuration. [GNU Parallel](https://manpages.ubuntu.com/manpages/noble/man1/parallel.1.html) provides immediate batch placement over the available unprivileged SSH accounts. The delivered image lacks the memory cgroup controller. CPU affinity and per-process address limits cannot guarantee aggregate memory isolation. The planned [Slurm partition](reference/Plan.md) still needs a reviewed administrative image, protected authentication, cgroup v2 enforcement, partition accounting and recovery tests. Keep one provisional synthetic slot per healthy board until workload-specific capacity is measured. Never convert this synthetic trial into a modem rating.

References include the [Ansible controller and managed node requirements](https://docs.ansible.com/projects/ansible/latest/installation_guide/intro_installation.html), [inventory scripts](https://docs.ansible.com/projects/ansible/latest/inventory_guide/intro_dynamic_inventory.html) and [cloud-init file installation](https://docs.cloud-init.io/en/latest/reference/modules.html#write-files).
