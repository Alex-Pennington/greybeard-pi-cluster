# Pi cluster recovery and rollout

> Historical review of the superseded release. The operator subsequently directed a fresh burn of all 80 cards. See [current commissioning](COMMISSIONING.md).

**Hold. No further card handling or live changes are authorized.** The operator wants root SSH without redoing the 48 cards. We have no proven remote path yet. The existing controller services run independently. This document changes no service.

[20 December evidence](READINESS.md) · [Adversarial review and failure checks](ADVERSARIAL_REVIEW.md)

| Verified media | Ordinary SSH | Synthetic workload | Root SSH proven |
|---|---|---|---|
| 48 of 80 | 45 | 42 passed, 3 held for power | 0 |

Three written cards lack a confirmed worker. Those are separate from the three reachable power holds. The remaining 32 cards are unwritten. Both released images deny root SSH. One live Pi rejected root and unattended sudo. The four first-boot updates ran once.

## 1. Find out whether remote recovery is possible

After resumption, check existing administrative records for an authorized account, privileged management service or previously configured remote console. Verify one named Pi against trusted asset records and its pinned host key. Use that established access for an identity-only check.

**If no authorized administrator exists, stop here.** [Ansible uses existing privileges](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_privilege_escalation.html). Changing the controller or master cannot grant root on installed cards. No password guessing, scanning, reimaging or repeat physical work. Record the affected boards as unresolved. Prove access separately for each board.

## 2. Prove one Pi before expanding

Use existing **OpenSSH, Ansible and APT**. Keep ordinary jobs unprivileged. No new management platform.

1. **Rehearse first.** Test access rollback, failed reconnect and maintenance exclusion off production. Use a protected admin account on the controller for its keys, playbook and inventory. Keep workload users out. If recovery needs physical intervention, stop.
2. **Select one healthy, mapped board.** Drain it, wait for jobs to finish and verify its pin again. Keep an independent recovery session. Save the old configuration privately and arm a tested restore before changing SSH.
3. **Prove root.** Use dedicated admin keys, public-key authentication only and [OpenSSH root policy](https://manpages.debian.org/trixie/openssh-server/sshd_config.5.en.html). Check effective configuration. Fresh operator and Ansible root sessions must return UID 0. The ordinary key must still work only as the worker. Confirm rollback is disarmed before reboot.
4. **Prove maintenance.** With [Ansible APT](https://docs.ansible.com/projects/ansible/latest/collections/ansible/builtin/apt_module.html), install one absent package, upgrade another and verify actual versions. Test rollback, reapply and repeat with zero unexpected changes. Check the version rules before updating.
5. **Prove recovery.** Reboot that board alone. Require a new boot ID, unchanged board, card and SSH identity, automatic check-in, both logins, healthy power and a workload result from that exact board while drained. Confirm its physical location with a short self-restoring LED indication when authorized. Never remove a card based on a light alone.

## 3. Expand only after proof

Use [Ansible serial batches](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_strategies.html) with `serial: 1` and `any_errors_fatal: true`. Stop on the first failure, keep that board drained and verify rollback. Preserve power holds until the supply and clean loaded boot are verified. Never operate the shared UPS for an individual test.

Before any separately authorized new media, prove the corrected physical-pilot image on two isolated Pi 4s with distinct test cards. Verify unique identities, root, updates and reboot. Retain the [Kennesaw State method](CLONING.md) for the remaining two complete trays. No destination backups. No write on 15 readers.

Count **80** only after every physical board is matched, administrable and tested. Repeat the 64-task control and 1,024-task run, verifying actual contributors and network counters. Track [endurance and production qualification](ROADMAP.md) separately. The stopped soak stays stopped.
