# One master for the 16-port duplicator

Use the initial test Pi as the reference. Capture its card once after the station is idle, its evidence is archived and Linux has shut down cleanly. Keep the original and a verified private recovery image. Distribute a compact, sanitized master derived from the capture. Every card in a release receives the same bytes. No per-card editing or hand-assigned IDs are needed.

## What belongs where

| Shared master | Created on first boot | Managed centrally |
|---|---|---|
| Verified ARM64 OS, pinned software, worker binaries, key-only login policy, approved operator public key and verified shutdown input | Fresh Linux machine ID and SSH host keys, local state and a wired DHCP lease | Physical port and board mapping, DHCP reservations and names, trusted SSH pins, job dispatch, results and health history |

The private inventory can give a board a stable short name through DHCP and DNS. Bind reservations to the board's wired hardware address. Confirm the existing DHCP server can supply names and has enough leases before expansion. Omit a fixed hostname from the image and cloud metadata, set `preserve_hostname: true` in cloud-init and verify the actual runtime hostname. [Trixie hostname precedence](https://manpages.debian.org/trixie/systemd/hostname.5.en.html) makes a static hostname override a DHCP name. If leases lack names, resolve naming on the controller before admitting workers.

## Prepare the master once

1. Work on a private staging copy. Recheck signed package indexes for this release. Apply and test updates once on the isolated staging system, then shut it down cleanly. Avoid simultaneous package downloads by 80 boards. For major OS changes follow the [Raspberry Pi OS upgrade procedure](https://www.raspberrypi.com/documentation/computers/os.html). Retain the preceding release for rollback.
2. Exclude user histories, private keys, password hashes from the source account, cached credentials, old leases, network profiles, saved random seeds, logs, spool files, queue jobs, traces and controller settings. Leave the pilot's single-host queue on the pilot. Start workers with no jobs and keep them outside scheduling until admitted. Follow [systemd image guidance](https://systemd.io/BUILDING_IMAGES/).
3. Clear prior cloud-init instance state in the copy. Ensure `/etc/machine-id` is absent or contains `uninitialized` followed by a newline. An empty file skips systemd first-boot semantics. Remove independent D-Bus identity and old host keys. Restore the vendor's enabled first-boot key generator without the single-board override. See [machine-id(5)](https://manpages.debian.org/trixie/systemd/machine-id.5.en.html) and [cloud-init clean](https://docs.cloud-init.io/en/25.2/reference/cli.html#clean). Never clean the live pilot.
4. Treat the reported UPS and shutdown button line as BCM GPIO 21 pending confirmation. Check the shipped configuration, pin numbering, polarity, pull, debounce and any power-cut delay before setting the overlay. The [Raspberry Pi overlay reference](https://raw.githubusercontent.com/raspberrypi/firmware/master/boot/overlays/README) calls this `gpio-shutdown` with `gpio_pin=21`. It produces a power-key event. A separate power-restoration test is needed. Avoid output drivers on that line. Keep the controller powered independently and isolate the test from other boards on the shared shutdown circuit.
5. Rebuild onto clean filesystems from reviewed contents so discarded files, free blocks, filesystem journals and swap cannot carry pilot secrets. Preserve the verified boot layout and matching boot references. Check expansion on the smallest target card. Record the final image length, SHA-256, source revision, package manifest, update date and configuration. Keep images and per-machine records outside Git. Boot only disposable copies of the sealed master.

## Screen the offline file

On Linux use Python 3, PyYAML, mtools and e2fsprogs. Run from the repository root on a trusted regular file.

    python3 -B cluster/clone_check.py /private/master.img

The command reads an MBR image with a FAT boot partition followed by ext4. It rejects symlinks and device paths. It checks selected identity files, cloud-init settings, network state, SSH setup, first-boot services and a literal GPIO 21 overlay declaration. It emits fixed labels only. Exit 1 means review is required and 2 means the input could not be checked. Exit 0 means no listed findings. Secret removal, effective firmware conditions, pin polarity, service startup and actual DHCP behavior still require separate verification. The [one-board builder](IMAGE.md) intentionally creates a personalized image that is ineligible for duplication.

## Copy, verify and admit

1. Compare the reader inventory before and after insertion. Match USB port path, logical unit, current capacity, partitions and mount state. Exclude the source card, system disks, any mounted or in-use storage and ambiguous readers. The observed readers share a serial value and some expose two logical units. Never select targets by sequential disk letters. Recheck before writing.
2. [Kennesaw State's duplicator procedure](https://campus.kennesaw.edu/colleges-departments/ccse/outreach/raspberry-pi/resources/duplicate-sd.php) uses [dcfldd](https://manpages.debian.org/trixie/dcfldd/dcfldd.1.en.html) for multiple outputs. Use only the explicit verified target set. Flush and independently read back exactly the master length from each card, checking its digest before safe ejection. Record failures by port and exclude them from boot.
3. Boot one spare headlessly. Independently verify the public host key through a trusted provisioning record or offline reading of the booted card after clean shutdown. Pin it before SSH access. A DHCP lease alone cannot authenticate a board. Check filesystem growth, ARM64, package versions, time sync, key-only access, Ethernet and idle health. Verify the button and a controlled UPS signal each allow a complete clean shutdown before power removal. Test recovery when power returns.
4. Boot a second copy alongside the first. Verify separate leases, hostnames, machine IDs and SSH fingerprints. Check that each identity survives a reboot, that neither board replays pilot jobs and that each can be drained independently. Keep the identity comparisons private.
5. Expand to four verified boards across switches for the [distributed pilot](ROADMAP.md). Then expand in groups of up to 16, staggering power and package traffic. Keep one working recovery path per power and switch group. Stop expansion on duplicate identity, failed recovery, throttling, storage faults or unexplained network errors. Use the [fleet admission checks](FLEET.md) and measured worker counts.
6. For later maintenance, drain the affected group, finish or account for its jobs, update one board, verify a reboot and compare its results with the prior release before rolling forward. Keep failed nodes drained. [Slurm's node controls](https://slurm.schedmd.com/scontrol.html) apply after the scheduler is deployed.
