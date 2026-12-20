# Commissioning the new 80-card release

The operator authorized a fresh burn of all 80 destination cards on 20 December 2026. The previous 48 copies are superseded. Only 79 worker cards were present. The 80th card supplied to the reader was identified as the original development pilot and stays separate. Every new card gets the same private, sealed image. Each board boots on wired DHCP and generates its own SSH host keys and machine ID.

## Lights and status

| Red PWR indication | Meaning |
|---|---|
| Off | The first Ansible job confirmed administrative access and a clean power reading. Check workload readiness separately. |
| Flashing, 400 ms on and 600 ms off | A current or recorded power event needs inspection. The board remains out of the workload pool. |
| Steady or unknown | Booting, no managed indication yet, or another firmware alert. Check power and the roster. |

A dark board can also be unpowered. Never use an LED alone as permission to remove a card. The green activity LED and the GPIO 21 UPS input are untouched.

Use `./fleet status` for aggregate counts and `./fleet inventory` to refresh the private `local/controller/workers.csv`. This includes the label, lease, readiness, last check-in, power, root confirmation and last LED readback. The indicator job runs before the unprivileged configuration play on each new boot. New warnings are processed on later health refreshes. The separate indicator service is `greybeard-indicators.service` on the controller. Enrollment and workload management remain user services.

## Administration

From this controller run the following with a label or current address from the private inventory.

    ./fleet root BOARD
    ./fleet root BOARD id -u

The dedicated operator key and Ansible maintenance key are distinct. Only public authorizations for the management LAN go into the cloud-init seed. The first boot installs a dedicated root key file, checks the effective SSH policy, enables key-only access, sets a stable wired name and reloads SSH. Password login and forwarding are disabled for root. A changed key is never accepted against a prior pin in this release.

The maintenance commands drain exactly one healthy board. Specify the intended package or version. Check the recorded results before releasing it.

    ./fleet maintain BOARD probe
    ./fleet maintain BOARD refresh
    ./fleet maintain BOARD install PACKAGE
    ./fleet maintain BOARD upgrade PACKAGE
    ./fleet maintain BOARD reboot
    ./fleet maintain BOARD release

A reboot is a separate operation. Wait for the new boot and administrative receipt before release. Release rechecks health and runs the four ordinary admission controls on the named, still-drained board. Failed checks leave the drain in place. Power holds are independent and persist across reboots. The controller keeps the prior supply warnings by board label. Check the supply, physical identity and a clean loaded boot before clearing any power hold. Do not use a shared UPS action to test one board.

The previous ordinary Ansible role and synthetic queue still use the unprivileged worker account. Review the hard-coded package and Python versions before upgrading those components. A pending software change may need a revised acceptance baseline. See [recovery tests](ADVERSARIAL_REVIEW.md) for preconditions and independent checks.

## Return a flashing board to service

Keep a flashing board out of the queue until its power connection and supply have been physically checked. Match its label to the private inventory. An earlier power event can leave the current firmware flags clear, while an event on the present boot can leave historical flags set. Check the board with `./fleet root BOARD vcgencmd get_throttled`. If this boot recorded a fault, correct its cause first and obtain a clean new boot on that board alone. Avoid shared UPS controls.

Once the supply has been inspected and the board reports clean power, use its exact inventory label.

    ./fleet maintain BOARD power-inspected
    ./fleet status
    ./fleet inventory

This command records the operator's inspection by archiving the power hold in the private test evidence after a successful retest. It targets only that board. A current boot receipt, matching board identity, clean firmware, health checks before and after load and four verified synthetic results are required. An unrelated drain stays in force. Ansible must confirm red off on the same boot before the worker becomes eligible. Check the private roster for the resulting state. A failed test retains the hold.

## Release and media

Use the physical PiShrink master and its existing private receipts. The [seed builder](provision/seed_master.py) reads `admin.json` next to the private controller `join.json`. It requires distinct operator and maintenance public identities and the management LAN. [Sealing](provision/seal_master.py) compares the exact seed and the signed-index package set. The pre-existing controller registry is preserved separately in `local/controller/previous-commission/`. The fresh campaign has its own enrollment invitation and pinned worker registry.

For an authorized new tray use `python3 -B provision/commission_cards.py N` with the new run's sequential tray number, 1 through 5. The first run is already recorded. The private `commission-release.json` references the sealed release path, SHA-256 and verified dcfldd. The program checks original delivery cards and earlier Greybeard copies, excludes the spare reader and rejects repeated destinations. It verifies the source, issues one multi-output write, syncs and ejects immediately. The operator specifically waived destination readback and sampling for this campaign. Count only outputs with successful write, sync and ejection receipts. Boot and workload evidence are separate.

The first four trays use all 16 outputs. For this final tray only, the operator reported no other cards after the original pilot was found in one hub socket. The pilot matched the protected host key and source capacity. It was ejected before opening any destination. The writer accepts `5 --reserve-pilot-port PORT` only after four completed trays and only when that specific reader has no media. It still requires 15 separate recognized delivery cards, with the full provenance, unmount, identity and ejection checks. Use the private receipt for the recorded socket. Never count the preserved pilot as a provisioned worker.

Administrative configuration is stored outside Git. Preserve the controller's protected credentials, prior membership, evidence and trusted pins. `provision/setup-indicators` restores only the management runtime from those existing records. It does not create keys or reset worker trust. Never install a changed privileged playbook from an unreviewed checkout.
