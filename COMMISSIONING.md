# Commissioning the new 80-card release

The operator authorized a fresh burn of all 80 destination cards on 20 December 2026. The previous 48 copies are superseded. The first five trays contained 79 worker cards and the original development pilot. The pilot was ejected separately and preserved. The operator then supplied one replacement worker card. Every new card gets the same private, sealed image. Each board boots on wired DHCP and generates its own SSH host keys and machine ID.

## Lights and status

| Red PWR indication | Meaning |
|---|---|
| Off | Ansible confirmed administrative access and acceptable power on this boot. Check workload readiness separately. |
| Flashing, 400 ms on and 600 ms off | A power warning is logged. The board is excluded until five minutes of good power and a successful retest. |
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
    ./fleet maintain BOARD cgroup-memory-on
    ./fleet maintain BOARD cgroup-memory-off
    ./fleet maintain BOARD reboot
    ./fleet maintain BOARD release

A reboot is a separate operation. Wait for the new boot and administrative receipt before release. Release rechecks health and runs the four ordinary admission controls on the named, still-drained board. Failed checks leave the drain in place. Power holds are independent of maintenance drains. The controller keeps prior warnings by board label and rechecks held boards automatically. Do not use a shared UPS action to test one board.

Workers [never swap](MANAGEMENT.md#no-swap). A board held only because its last snapshot shows swap in use returns without a reboot after `./fleet maintain BOARD swap-off`. The reboot route below stays for a board whose swap has not been turned off.

    ./fleet maintain BOARD clear-swap
    ./fleet maintain BOARD release

`clear-swap` accepts one held board with no power hold and no drain. Every other hold and admission test must pass with swap counted as zero. That covers power, temperature, available memory, the full admission field list, an admission receipt for this boot under the current policy and the administrative proof for this boot. It refuses any board recorded in an unchecked or current wave of a running matrix or general-runner request, including a soak. A paused soak blocks only a board in a wave left unchecked by a controller restart. Any other running request refuses every board. It then writes its own drain marker, records that it created that drain in the private maintenance folder and runs the same protected `reboot` operation. A failed reboot leaves the drain in place. Retry with `./fleet maintain BOARD reboot`. Wait for the new boot, a fresh check-in and the administrative receipt before `release`. Release applies the ordinary checks and removes only a drain the maintenance commands created. Power-hold markers are never changed. If a power warning held the board after clear-swap's reboot, `release` removes only clear-swap's own drain, archives it with a `swap-drain-handover` record in the private maintenance folder and leaves the power hold to the automatic recovery, which readmits the board after five minutes of good power and verified controls. Without that step neither release nor recovery would move the board. A busy controller is refused. Retry between waves.

The previous ordinary Ansible role and synthetic queue still use the unprivileged worker account. Review the hard-coded package and Python versions before upgrading those components. A pending software change may need a revised acceptance baseline. See [recovery tests](ADVERSARIAL_REVIEW.md) for preconditions and independent checks.

## Return a flashing board to service

The controller logs power events and returns a worker automatically after **300 consecutive seconds of good power** and a successful load check. No acknowledgment or card edit is needed. A new voltage drop restarts the interval. A reboot is needed only when the firmware still shows an earlier low voltage and this boot's kernel log holds no time for the drop. The controller then [restarts the board itself](MANAGEMENT.md#automatic-power-restart), at most twice in 24 hours. If the same Pi keeps flashing, check its power lead and supply. Leave the shared UPS and GPIO 21 alone.

- The worker reads live firmware flags and monotonic kernel event times for this boot. An active warning blocks work immediately when observed. Historical undervoltage and associated throttling remain in raw evidence. If those flags are set, the latest voltage restoration must follow the last drop by event order, with 300 seconds elapsed since restoration. Missing, unordered or incomplete evidence cannot qualify the board. A clean reboot under a prior hold must reach 300 seconds of uptime.
- The controller rechecks identity and health, runs the four synthetic admission controls and checks health again. It archives the matching power hold and any identified legacy power drain with a private recovery record. A separate maintenance drain remains in place. The protected Ansible job independently checks power again before switching the red LED off. Work can resume only after the LED receipt confirms the same boot and card.
- Use `./fleet status` for current counts. Historical firmware alerts can remain visible on an admitted board. Use `./fleet inventory` for the private roster. The manager polls for due retests between jobs, so a busy queue, retest and LED confirmation can add time beyond the five-minute interval. The operator's earlier manual inspection procedure has been superseded.

## Tolerate historical under-voltage on a named board

The operator can let one board work although its power warning keeps recurring. Create an empty, owner-only file named with the board label from the private inventory:

    mkdir -p -m 0700 local/controller/power-tolerate
    install -m 0600 /dev/null local/controller/power-tolerate/BOARD_LABEL

The controller then does not hold that board for power and the indicator pass does not create a new power hold for it. An existing hold file stays in place and is ignored while the marker exists. The red LED keeps flashing, because the warning is real. Admission accepts its confirmed flashing indication. The admission smoke and the general runner's worker record the condition in each sample instead of stopping, and the controller accepts those samples for that board only. Every tolerated event is appended to `local/controller/power-tolerate-events/BOARD_LABEL.jsonl`. History sampling is unchanged.

The marker covers historical and recurring under-voltage only: `get_throttled` must read exactly `0x10000` or `0x50000`, and if this boot's kernel journal recorded a voltage event, the last one must be "voltage normalised". Any active firmware condition (bits 0 to 3), soft temperature limit occurred (`0x80000`) and frequency capped (`0x20000`) still stop work, because a board browning out during a task can corrupt its card and its results. Swap, temperature, memory and identity checks are never relaxed. Only the general runner carries the tolerance to a worker. The synthetic control, the issue 5 replay and the issue 6 matrix never receive a board admitted only by tolerance. Maintenance commands still treat a power-hold file as a hold. Tolerated power events are logged to `local/controller/power-tolerate-events/` by admission, the indicator pass and dispatch. Status and the viewer never write them. The distributed pilot never receives a board admitted only by tolerance.

To remove tolerance, delete the marker. The board then follows the ordinary rules: a retained or new power hold applies, and the automatic recovery returns it after five good minutes.

## Release and media

Use the physical PiShrink master and its existing private receipts. The [seed builder](provision/seed_master.py) reads `admin.json` next to the private controller `join.json`. It requires distinct operator and maintenance public identities and the management LAN. [Sealing](provision/seal_master.py) compares the exact seed and the signed-index package set. The pre-existing controller registry is preserved separately in `local/controller/previous-commission/`. The fresh campaign has its own enrollment invitation and pinned worker registry.

For an authorized new tray use `python3 -B provision/commission_cards.py N` with the new run's sequential tray number, 1 through 5. The first run is already recorded. The private `commission-release.json` references the sealed release path, SHA-256 and verified dcfldd. The program checks original delivery cards and earlier Greybeard copies, excludes the spare reader and rejects repeated destinations. It verifies the source, issues one multi-output write, syncs and ejects immediately. The operator specifically waived destination readback and sampling for this campaign. Count only outputs with successful write, sync and ejection receipts. Boot and workload evidence are separate.

The first four trays use all 16 outputs. For this final tray only, the operator reported no other cards after the original pilot was found in one hub socket. The pilot matched the protected host key and source capacity. It was ejected before opening any destination. The writer accepts `5 --reserve-pilot-port PORT` only after four completed trays and only when that specific reader has no media. It still requires 15 separate recognized delivery cards, with the full provenance, unmount, identity and ejection checks. Use the private receipt for the recorded socket. Never count the preserved pilot as a provisioned worker.

The operator then supplied a single replacement for worker 80. The replacement was identified by its new insertion, physical reader, media sequence and capacity. The controller verified that it was the only inserted removable card, unmounted, writable and separate from the protected pilot. The same sealed image was checked against its original bootstrap sources at [the pre-update revision](https://github.com/Alex-Pennington/greybeard-pi-cluster/tree/dbd1d6ca6606a7bb5c806a0689a240611e735585/provision). The live Ansible role updates the heartbeat and runner after enrollment. The single output has its own private write, sync and safe ejection receipts. The five original tray records remain intact.

Administrative configuration is stored outside Git. Preserve the controller's protected credentials, prior membership, evidence and trusted pins. `provision/setup-indicators` restores only the management runtime from those existing records. It does not create keys or reset worker trust. Never install a changed privileged playbook from an unreviewed checkout.
