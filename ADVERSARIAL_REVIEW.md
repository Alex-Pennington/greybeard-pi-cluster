# Adversarial review · 20 December 2026

> Historical review of the superseded release. The operator subsequently directed a fresh burn of all 80 cards. See [current commissioning](COMMISSIONING.md).

**Deployment verdict — HOLD.** A separate Codex agent reviewed the tracked code at `c47a5b3` and rejected [the initial draft](https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/16da8ca25d49d756f335aeec493c5c6a66ceb42b/RECOVERY_PLAN.md). Its central objection was that changes to a live Pi came before proof that recovery would work. The [short plan](RECOVERY_PLAN.md) puts rehearsal first. The agent reviewed documents and code only.

**Second review — accepted for decision-making.** The same independent agent rechecked the revised operator plan. Acceptance is conditional on the failure checks below. The missing authorized route, recovery rehearsal and successful root-managed canary still prevent deployment.

## Failure cases and required evidence

These are the review findings and proposed checks. They remain unproven on hardware. No new service is needed to conduct this review.

| Priority | What could go wrong | Evidence required before the relevant step |
|---|---|---|
| High | Live change before rehearsal | Rehearse exclusion, controller restore and rollback in isolation first. Missing existing authority ends the remote branch. |
| High | SSH change loses access | Save exact configuration, authorization files, owners and modes privately. Arm a local timed restore before reload. Drop the confirmation in rehearsal and prove automatic recovery. Keep independent rescue access. |
| High | Rollback restores a revoked key | Exclude revoked credentials from restores. Test rotation and refusal. Confirm the timer is disarmed before reboot. Check [sshd syntax and effective per-user policy](https://manpages.debian.org/trixie/openssh-server/sshd.8.en.html) and [cloud-init](https://docs.cloud-init.io/en/latest/reference/modules.html#ssh). Disable password and keyboard-interactive login. |
| High | Pilot silently skips the drained board | [Pilot selection](provision/manage.py) chooses sorted ready workers. Limit a separate Ansible smoke test to the exact drained board under the ordinary account. Verify its boot and four returned controls before releasing the drain. |
| High | Membership changes mid-run | Recheck pins, roster and independent power holds under the existing configuration and workload locks. Abort on contention or identity drift. Prove restart preserves exclusions. Explicit apply currently skips drains only. |
| High | One board masquerades as two | Require two distinct physical boards, serials, cards, host keys and machine IDs. Reboot and verify persistence. Test DHCP with and without a supplied name against the [enrollment rule](provision/enroll.py). |
| High | Test boots consume production slots | Use a disconnected test network and separate registry with the same verified release, endpoints and TLS trust. No production route. Changed seed means a different image digest and fresh qualification. |
| High | A normal job changes root inputs | Use ordinary Unix permissions and a separate admin account. Protect keys, runner, inventory, playbooks, variables and package versions. Reject target or package substitution. No private key in the image. |
| High | Enrollment expires mid-tray | [The writer](provision/duplicate.py) checks at start. Require time for write, readback, handling and boot plus margin. Recheck at release. Quarantine expired media. Preserve old pins and unresolved old-seed claims. 31 of 64 image slots used, one unconfirmed plus 32 new fills the rest. |
| Medium | Stale sample looks healthy | Proposed canary limits are 10 minutes to rejoin, 15 minutes clean load and samples every 60 seconds. Stop on missing evidence, throttle flags, temperature at least 75 °C, swap or available memory at most 128 MiB. |
| Medium | Normal traffic mistaken for errors | Compare RX/TX errors, drops and collisions. Reject growth, missing samples and resets. Verify actual contributors independently of [queue completion](provision/spool.py). |
| Medium | A silent LED leads to card removal | Check one mapped unit first. Require acknowledgment and local restoration of the original trigger and brightness after 30 seconds even on disconnect. Unconfirmed positions stay unknown. Preserve GPIO 21. |
| Medium | Old totals obscure gaps | [Readiness](READINESS.md) records the 09:28 UTC checkpoint, both workload sizes, timing and actual participation. No administrative pass follows from a pong. |

## Other release blockers found in code

* [Admission](provision/manage.py) pins four package versions and a Python runtime. Test approved before/after versions and reject unexpected drift. Verify signed APT sources, dependency changes and previous package availability. Defer boot-critical upgrades without a tested boot fallback.
* [The duplicator](provision/duplicate.py) expects the preceding ejection receipt in the same release directory. Verify the actual old receipt against its original seal before changing releases. Reject a missing or fabricated handoff.
* [Controller setup](provision/prepare_controller.py) reuses the listener. Reinstalling does not renew its invitation. Preserve certificate trust and test known-worker renewal after expiry.
