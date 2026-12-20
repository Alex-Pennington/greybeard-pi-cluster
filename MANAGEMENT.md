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
| `./fleet status` | Aggregate counts for the 80-board delivery. `workload_verified` counts ready boards with current per-boot synthetic evidence. No network operations. |
| `./fleet inventory` | Refresh the owner-only operator roster in `local/controller/workers.csv` with labels, leases, health and admission counts. |
| `./fleet enqueue` | Queue a detached 1,024-task synthetic campaign and return its request ID. |
| `./fleet enqueue --issue 5` | Queue the [KG7HF 110A fixed-file replay](REPLAY.md) through Ansible. Two successive qualification pairs precede one assignment per enrolled board. |
| `./fleet enqueue --issue 6` | Run one [submitted full historical matrix](MATRIX.md) with the existing Ansible inventory. Progress reports accepted base cases out of 792. |
| `./fleet jobs` | Show up to ten recent requests and aggregate outcomes. |
| `./fleet result --job REQUEST_ID` | Check a specific request. Completed requests include the verified result. |
| `./fleet verify` | Use Ansible to collect live evidence and compare identities and health. |
| `./fleet apply` | Reapply the operator role to enrolled workers, excluding drains. Show changes and failures. |
| `./fleet activate` | Approve the current role fingerprint on this trusted controller. The management service then reconciles new boots under this version. |
| `./fleet reconcile` | Process a pending group immediately. The running service already does this. |
| `./fleet pilot` | Run and check the original 64 synthetic experiments on four ready Pi boards. |
| `./fleet pilot --workers 14` | Run the same 64 tasks across 14 ready workers. Valid counts are 1 through 64. |
| `./fleet submit` | Submit 1,024 distinct BPSK/AWGN tasks to all ready workers. Return an aggregate result after verification. |
| `./fleet recovery` | Run the same large campaign with a deliberate interruption of one test process, migration, identical replay and conflict injection. |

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

## Controller installation and recovery

The current controller already has these services. Keep the checkout at a stable path. Use Ubuntu 24.04 with Python 3.12, venv, OpenSSH, systemd user services, linger enabled for the operator, Perl, OpenSSL, iproute2, PyYAML and the [image tools](CLONING.md). Keep both the operator identity and `local/station` private. The existing station record provides the account and identity paths. Membership comes solely from the separate enrolled records.

On a trusted, previously provisioned controller with at least one verified boot record, run `provision/setup-controller`. It uses the route of the first known worker, reuses existing certificates and configuration, installs the locked Ansible environment and verifies the Ubuntu GNU Parallel package. It sets up the two controller user services and activates the checked-out role. Running this command again preserves the invitation expiry and private keys. The service templates reference the checkout. Review changes before activation. Restart a service after changing its program.

    systemctl --user is-active greybeard-enroll.service greybeard-manage.service
    ./fleet status
    ./fleet verify

For restoration, recover the same private controller identity, station paths, certificate, release files, inventory, receipts and result storage from a protected operator backup. Preserve file ownership and private modes. An empty registry cannot establish prior ownership. A controller with a different certificate cannot authenticate to the deployed clients. Keep the legacy first-tray pins, including their enrollment provenance. Avoid automatic acceptance of replacement host keys or subnet searches. A new or expired enrollment campaign requires a newly prepared private seed and reviewed capacity. Worker renewal does not depend on that window.

## Moving the controller

Use this procedure once, to give the cluster a new controller on the same Pi LAN while the old one stays stopped and intact for rollback. Workers check in only to the endpoints in their `join.json`, and `manage.policy()` hashes `known.json`, so a plain copy strands every worker and fails the active ticket. `./fleet move-controller` handles both. Each step refuses while `greybeard-manage` is active, a controller lock is held or a job wave is in flight or unreconciled. No step dispatches work. Run every step from the trusted checkout on the new controller.

Before step 1, the old controller's enroll, manage and indicator services must be stopped and disabled, after a checked wave. Its full private state must be on the new controller with owner-only modes. The checkout must be at a commit that contains this tool, and no service may be running on the new controller.

1. **Check the copy.** Restore `/etc/greybeard-admin` and `/var/lib/greybeard-admin` from the protected copy with their normal ownership and modes. Without the verified receipts every worker counts as awaiting admin, and the push in step 5 skips it. Run `./fleet move-controller --plan`. Expect `journal` `none`, `released` true, `manage_active` false, and the ticket `pinned` true with `waves` equal to `checked`. Record `accepted` and `./fleet status`.
2. **Rewrite the endpoints.** Run `./fleet move-controller --endpoints NAME ADDRESS`. NAME is this host's short name plus `.local`. ADDRESS is its only address on the Pi LAN. The command refuses any other pair. It writes a journal, replaces the `known.json` endpoints atomically and keeps `ca` and `port`. It then re-pins each unfinished request. That requires every other policy input to keep its digest and each request to match its pin under the old policy. The ticket keeps its identifier, attempt, ledger and receipts. **Check:** `--plan` shows `journal` `done`, `released` false and the ticket `pinned` true, with `accepted` unchanged.
3. **Start the controller.** Run `provision/setup-controller`. It starts the enroll and manage services and approves the new policy with `./fleet activate`. Then run `systemctl --user stop greybeard-manage.service`. Every worker is offline at this point, so the manager cannot dispatch. **Check:** the enroll service is active, the manage service is inactive, and `--plan` shows `released` true.
4. **Restore the indicator writer.** Run `provision/setup-indicators`. **Check:** `greybeard-indicators.service` is active.
5. **Push the endpoints.** Run `./fleet move-controller --push`. It targets only workers that are offline because their last verified check-in is over 450 s old, through the pinned inventory. It skips drained, held, power-held and awaiting-admin workers, and workers whose boot is unverified. A worker counts only after this controller records its check-in. **Check:** `failed` is 0, and `checked_in` plus `skipped` covers all 80. In `./fleet status`, `checked_in` should rise. A skipped worker stays with the old endpoints until its gate clears. Then run `--push` again.
6. **Clean the original RAM cache.** The matrix worker caches the bundle in RAM under a token derived from the controller's absolute job path. Waves on the new path use a new token. Run `./fleet move-controller --clean-original-cache`. It runs the reviewed matrix cleanup with the token recorded in the ticket's wave plans. It skips drained workers and does nothing if the path is unchanged. **Check:** `failed` is 0.
7. **Reapply the role.** Run `./fleet apply`, then `./fleet reconcile` until `pending` is 0. Then run `./fleet verify`. **Check:** the `ready`, `held` and `drained` counts match step 1, and `./fleet inventory` accounts for every worker.
8. **Resume.** Run `./fleet move-controller --plan` and confirm the ticket is still `pinned` with `accepted` unchanged. Then run `systemctl --user start greybeard-manage.service`. **Check:** `./fleet jobs` shows the same request running, and its progress reports the next wave.

**Rollback.** It is possible only while no wave has run on the new controller. `--rollback` refuses after one, because the new controller then holds the newer ledger.

- *Before step 5:* stop the new controller's services. Run `./fleet move-controller --rollback`. It restores the old `known.json` bytes and request pins and checks that the old policy hash is back. Then restart the old controller's services.
- *After step 5:* stop the new controller's manage and enroll services, then run `--rollback`. Start only the old controller's enroll service. When `--plan` shows no `checked_in` workers, run `./fleet activate`, then `./fleet move-controller --push`. The push sends the restored endpoints, and each worker counts only after the old controller accepts its check-in. Then disable the new controller's services and start the old controller's manage and indicator services.

Never run both controllers' manage services at once. Keep the old controller's copy until the new controller has verified the fleet and completed a checked wave.

## Evidence and engineering limits

All raw evidence is under ignored `local/controller/`. `enrolled`, `seen`, `snapshots` and `managed` track identity, contact, health and Ansible receipts. `latest-health`, `latest-apply`, `latest-pilot-N` and `latest-campaign` point to private run directories. The private `history` directory retains append-only samples from authenticated SSH probes, including boot identity, firmware flags, temperature, memory, link state and counters. The controller preserves negative preflights immediately. `./fleet status` reports active and historical firmware events separately. The history is sampled at check-in verification and preflight, so gaps need separate investigation. The `requests` directory holds the persistent FIFO and the single reported result per completed request. The `jobs` directory keeps separate raw attempts. Preserve the original attempt folders, controller manifest, accepted records, context and separate summary. Rejected or interrupted attempts remain available. Do not commit any of them. Run the offline tests with `python3 -B -m unittest discover -s provision`.

Ansible provides fleet configuration. [GNU Parallel](https://manpages.ubuntu.com/manpages/noble/man1/parallel.1.html) provides immediate batch placement over the available unprivileged SSH accounts. The delivered image lacks the memory cgroup controller. CPU affinity and per-process address limits cannot guarantee aggregate memory isolation. The planned [Slurm partition](reference/Plan.md) still needs a reviewed administrative image, protected authentication, cgroup v2 enforcement, partition accounting and recovery tests. Keep one provisional synthetic slot per healthy board until workload-specific capacity is measured. Never convert this synthetic trial into a modem rating.

References include the [Ansible controller and managed node requirements](https://docs.ansible.com/projects/ansible/latest/installation_guide/intro_installation.html), [inventory scripts](https://docs.ansible.com/projects/ansible/latest/inventory_guide/intro_dynamic_inventory.html) and [cloud-init file installation](https://docs.cloud-init.io/en/latest/reference/modules.html#write-files).
