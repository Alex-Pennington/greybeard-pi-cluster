# Headless cluster management

The workstation runs Ansible Core in a project-local Python environment. Each Pi runs the native Python interpreter already installed on the image. Ansible connects over the operator's existing key-only SSH account. The only steady worker process added here is an unprivileged address check-in client. A Pi can boot, obtain a DHCP lease, register, receive its Ansible configuration and qualify for synthetic work without a monitor, keyboard or per-card edit.

## Operator commands

Run these from the trusted cluster checkout on the controller. The private `local/` directory belongs to the controller operator. The [readiness report](READINESS.md) separates enrolled workers from qualified slots.

| Command | Effect |
|---|---|
| `./fleet status` | Aggregate counts for the 80-board delivery. No network operations. |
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
2. **Enrollment**. The client initiates a TLS 1.3 connection to the controller's local name or its provisioning-time address. The image trusts the controller certificate. The listener binds TCP 45953 on the Pi LAN address only. It takes the source IP from the socket, checks the wired neighbor MAC, recomputes the board label and validates the proposed Ed25519 public key. New records require a private, time-limited invitation and available capacity. The rollout window permits 64 new records for 96 hours. Every image in this run carries the same invitation. Anyone with a copy of the seed during that period can read it. It grants no shell access. Keep the image and cards physically controlled.
3. **Trust**. A first registration must also complete an SSH round trip pinned to the announced host key. It must match the expected operator account, board identity, GPIO setting, image marker and pilot sources. Registration rejects a second board presenting the same machine ID, boot ID, hardware serial, card identity or host key. A known node can renew after the invitation expires, including after a DHCP address change. Changing its key, machine, card or board requires physical verification. An address collision is held for review. Enrollment is trust on first use constrained by the private image, the local link and SSH verification. Hardware attestation remains outside this design.
4. **Management**. The [dynamic inventory](provision/inventory.py) supplies Ansible with a per-board host-key alias and strict pin. It reads private records only. The controller applies [the role](provision/apply.yml) in groups of up to 16 after a checked-in boot or a released policy change. It installs the reviewed runner, confirms check-in, stores a receipt tied to this boot and replaces the live invitation file with the certificate-only profile. The original seed may remain in the firmware partition and cloud-init cache. The service will not deploy a changed role until activated. No fleet password, standing sudo rule or SSH-agent forwarding is required.
5. **Health**. Clients announce about every three minutes. An absence of 450 seconds marks a node offline. The listener refreshes verified facts over SSH roughly every ten to thirteen minutes. Dispatch also repeats the live preflight. Eligibility requires the current boot, verified role, exact package set and pilot code, clock sync, active check-in, no standalone queue, 100 Mb/s full duplex, expanded storage, no swap use, clean throttle flags, temperature below 75 °C and over 128 MiB available. The one known [image warning](READINESS.md) remains visible. Other boot warnings or incomplete evidence hold the worker. Create an empty private file `local/controller/drain/BOARD_LABEL` before maintenance. This excludes the node from subsequent scheduling and automatic configuration. Finish running work first. Remove the drain file after the hardware issue is resolved.
6. **Execution**. GNU Parallel dispatches one bounded slice at a time per board over the same pinned SSH route. Each slice runs up to eight experiments from [the expanded manifest](cluster/rehearse.py). A lock prevents overlapping slices. Each process has affinity to one core, a 192 MiB virtual address limit and a CPU time limit. Local data and noise generation avoid moving raw waveforms across the switches. There is no shared writable filesystem on the Pis. Each task returns a compact record with its manifest digest, seeds, worker, boot, time, resource use and before/after health.
7. **Acceptance**. The controller reconciles the job log with the task assignment and return stream, including incomplete slices. It retries unsuccessful batches up to twice on an alternate worker, checks the inputs and boot, and publishes via an atomic hard link. Equal retries preserve the first receipt. A conflict fails the campaign. The report separately checks the 1,024 IDs, 2,048 streams, six-sigma synthetic bounds, workload participation and network deltas. A nonzero network delta requires review regardless of the synthetic result.

The workload and configuration paths have separate controller locks. One campaign runs at a time. Use a persistent operator shell for a foreground campaign. A controller process failure preserves its evidence. Full process restart and durable queued submissions are separate from the demonstrated slice retry. The [workload handoff](workloads/README.md) is a review interface. Only the bundled synthetic experiments have an execution path.

## Controller installation and recovery

The current controller already has these services. Keep the checkout at a stable path. Use Ubuntu 24.04 with Python 3.12, venv, OpenSSH, systemd user services, linger enabled for the operator, Perl, OpenSSL, iproute2, PyYAML and the [image tools](CLONING.md). Keep both the operator identity and `local/station` private. The existing station record provides the account and identity paths. Membership comes solely from the separate enrolled records.

On a trusted, previously provisioned controller with at least one verified boot record, run `provision/setup-controller`. It uses the route of the first known worker, reuses existing certificates and configuration, installs the locked Ansible environment and verifies the Ubuntu GNU Parallel package. It sets up the two controller user services and activates the checked-out role. Running this command again preserves the invitation expiry and private keys. The service templates reference the checkout. Review changes before activation. Restart a service after changing its program.

    systemctl --user is-active greybeard-enroll.service greybeard-manage.service
    ./fleet status
    ./fleet verify

For restoration, recover the same private controller identity, station paths, certificate, release files, inventory, receipts and result storage from a protected operator backup. Preserve file ownership and private modes. An empty registry cannot establish prior ownership. A controller with a different certificate cannot authenticate to the deployed clients. Keep the legacy first-tray pins, including their enrollment provenance. Avoid automatic acceptance of replacement host keys or subnet searches. A new or expired enrollment campaign requires a newly prepared private seed and reviewed capacity. Worker renewal does not depend on that window.

## Evidence and engineering limits

All raw evidence is under ignored `local/controller/`. `enrolled`, `seen`, `snapshots` and `managed` track identity, contact, health and Ansible receipts. `latest-health`, `latest-apply`, `latest-pilot-N` and `latest-campaign` point to private run directories. Preserve the original attempt folders, controller manifest, accepted records, context and separate summary. Rejected or interrupted attempts remain available. Do not commit any of them. Run the offline tests with `python3 -B -m unittest discover -s provision`.

Ansible provides fleet configuration. [GNU Parallel](https://manpages.ubuntu.com/manpages/noble/man1/parallel.1.html) provides immediate batch placement over the available unprivileged SSH accounts. The delivered image lacks the memory cgroup controller. CPU affinity and per-process address limits cannot guarantee aggregate memory isolation. The planned [Slurm partition](reference/Plan.md) still needs a reviewed administrative image, protected authentication, cgroup v2 enforcement, partition accounting and recovery tests. Keep one provisional synthetic slot per healthy board until workload-specific capacity is measured. Never convert this synthetic trial into a modem rating.

References include the [Ansible controller and managed node requirements](https://docs.ansible.com/projects/ansible/latest/installation_guide/intro_installation.html), [inventory scripts](https://docs.ansible.com/projects/ansible/latest/inventory_guide/intro_dynamic_inventory.html) and [cloud-init file installation](https://docs.cloud-init.io/en/latest/reference/modules.html#write-files).
