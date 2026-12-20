# Clone the physical pilot with the 16-port reader

**Current 80-board campaign.** Four full trays and one 15-card tray account for the 79 available worker cards. The reserved pilot socket is omitted only from the last tray. Use [commissioning](COMMISSIONING.md) and the protected administration release. Both earlier images deny direct root login. Sections below document the original process, including the historical readback procedure. The new operator instruction requires immediate ejection after write and sync, without destination readback or sampling.

Follow [Kennesaw State’s microSD duplicator procedure](https://campus.kennesaw.edu/colleges-departments/ccse/outreach/raspberry-pi/resources/duplicate-sd.php). The source is the **actual development Pi's card** in the separate reader. The workstation stores the image. Only positively identified delivery cards are disposable destinations. Do not back them up. Never use an emulator, alternative OS build or preboot file as the source for this rollout.

## 1. Capture the pilot

Drain the pilot, sync and shut it down. The original key-only account cannot authorize unattended poweroff. A sync alone leaves Linux running. Move the powered-off pilot's card to the separate reader. Confirm it against the pinned public host key, card and partition sizes, OS and physical USB location. Match every hub position to its saved device state. Reader serials repeat and two logical units can belong to one reader.

Use a private directory outside Git with enough room for the entire source. Unmount only the verified card's partitions. Never use wildcard disk names. The workstation has an unrelated system disk. With `source` set to the confirmed whole pilot device and `image` a new private pathname, run

    set -e
    umask 077
    sudo dd bs=4096 if="$source" of="$image" conv=excl status=progress
    sudo sync
    sudo chmod 600 "$image"
    test "$(sudo blockdev --getsize64 "$source")" = "$(sudo stat -c %s "$image")"

Confirm the byte count equals the source size. Keep the physical pilot card unchanged. Its private SSH keys, queue and test data belong on that card alone.

## 2. Prepare and shrink the captured image

Use the [capture preparation tool](cluster/build_master.py) on the trusted **regular file**. This edits the file in place. Use the station's operator public key, its private known-hosts file and the four ARM64 packages verified against the signed 2026-12-19 indexes. The release hashes are in the tool. Use Linux with Python 3.9+, PyYAML, cloud-init, OpenSSH, util-linux, dosfstools, mtools, dpkg, parted, e2fsprogs and zerofree. The expected Linux partition starts at byte 545,259,520 for this release.

    set -e
    sudo python3 -B cluster/build_master.py "$image" "$operator_pub" "$pilot_pins" "$packages"
    sudo pishrink.sh -n "$image"
    ( set -e
      test -f "$image"
      test ! -L "$image"
      start=$(sudo parted -ms "$image" unit B print | awk -F: '$1 == "2" && $5 == "ext4" { print int($2) }')
      test "$start" = 545259520
      root=$(sudo losetup --find --show --offset "$start" "$image")
      trap 'sudo losetup -d "$root"' EXIT
      sudo e2fsck -fn "$root"
      sudo zerofree "$root"
      sudo sync
      sudo e2fsck -fn "$root"
    )
    sudo python3 -B cluster/clone_check.py --release "$image"
    sudo sha256sum "$image"

Keep this sequence together. Stop on any error. On the first physical capture, six unallocated blocks still contained OpenSSH key data after PiShrink. Run zerofree on the unmounted image partition before computing the final digest. The release check also scans the raw file. It allows one byte-identical cloud-init example from the stock OS and flags extra OpenSSH key data. This check covers this pilot's key format.

Use [PiShrink v26.12.18](https://github.com/Drewsif/PiShrink/blob/a4b1081257ec211c3893f1980aaee01c2ec936e2/pishrink.sh). The `-n` option skips the network update check. Keep automatic first-boot expansion enabled. Verify the expansion service, boot references, both filesystems, final file size and checksum before writing.

The preparation tool checks the captured host against the station pin, clears the known FAT dirty flag if necessary, checks ext4, then removes the pilot's keys, fixed name, machine ID, saved network state, swap, logs, jobs and endurance runs from the copy. The pilot's standalone scheduler stays disabled on clones. All destinations receive the same image. There is no per-card editing.

The common image retains wired DHCP and the operator's public key. Raspberry Pi OS creates host keys on first boot. The [first-boot helper](cluster/clone_firstboot.py) accepts a DHCP name or derives one from the wired interface. It enables key-only SSH and installs the four bundled updates locally. Check cloud-init completion, the installed versions and the marker at `/usr/local/lib/greybeard/installed` on a booted Pi. A successful image check cannot prove first-boot operation.

All 16 original boot partitions specified `dtoverlay=gpio-shutdown,gpio_pin=21`. The image uses that exact setting for the UPS and button. Preserve the input wiring and avoid output drivers on that line. Verify both signals and restoration of power on an isolated board before testing a shared shutdown circuit.

## Managed release for remaining trays

Use the [controller setup](MANAGEMENT.md). Start from the sealed physical capture above, with its private capture and release receipts. Use a child directory of that master for the derivative. With `base` pointing to its private directory and `out` an unused directory, run

    python3 -B provision/seed_master.py "$base" "$out"
    python3 -B provision/seal_master.py "$out"

This attaches cloud-init files for controller check-in to a new derivative of the same pilot. The program checks capture provenance and SHA-256, validates the cloud-init schema, reads back the seed, compares the boot record and full Linux partition to the physical master and runs the release screen again. Verify both filesystems and seal the new image against its own SHA-256 before duplication. Keep the original master and the derivative private. The release has a shared time-limited enrollment invitation and controller certificate. No individual addresses or private SSH keys are injected. Preserve the original account, firmware, GPIO 21, package updates and automatic expansion.

Never release a partially written tray. After an interruption, preserve the failed run receipt, recheck every original device identity and the partial header, then perform a full new write and readback in a fresh receipt directory.

## 3. Write the tray once and verify every output

Recheck all 16 physical paths, logical units, insertion sequence numbers, capacities, partitions, mounts, swap and device holders. Exclude the source, workstation disks and every device in use. With a Bash array named `destinations` containing exactly those 16 distinct, verified whole-device paths, use a single [dcfldd](https://manpages.debian.org/trixie/dcfldd/dcfldd.1.en.html) invocation.

    ( set -e
      test "${#destinations[@]}" -eq 16
      sudo dcfldd bs=64k if="$image" "${destinations[@]/#/of=}"
      sudo sync
    )

Flush the block buffers and independently read exactly the image length from each unmounted card. Check every byte count and SHA-256 against the sealed image. Retain a private result per port. Keep interrupted or mismatched media out of service. Eject safely once verification completes.

### Remaining production trays

Use the [single-tray program](provision/duplicate.py) on this controller. It uses the private delivery ledger and the existing tray 1 and 2 intake records. The operator only needs to exchange the physical cards after a verified ejection and boot the copies over Ethernet. A previous ejection receipt, private sealed master, correct hub mapping and original factory signatures are required. The private `local/duplicate-review/managed-release.json` contains the absolute directory under `master`, the verified executable path under `dcfldd` and the independently sealed digest under `sha256`. It is owner-only. The program verifies these against both the capture chain and the signed-package duplicator digest before opening a destination.

For each full bank of original cards, select the corresponding tray number from 3 through 5. For example, run

    python3 -B provision/duplicate.py run 3

This single invocation checks the historical ejections, original card labels, factory image fingerprints, block devices, insertion sequence numbers, reader ports, partition layouts, mounts, swap and holders. It unmounts only operator media mounts on the designated hub. It excludes the separate reader. It makes one 16-output write, synchronizes, rechecks the release, reads four cards concurrently, and ejects only a complete verified tray. It never proceeds to a subsequent tray. An error leaves the review evidence in place.

The `review` action checks and unmounts a new original tray without writing it. `verify` accepts a completed write with an untouched verification directory. `eject` requires the complete hash and layout evidence. Never reuse a tray's write receipt on moved or interrupted media. The issued invitation is time-limited. Keep the listener and Ansible manager running.

## 4. Boot headlessly

All boards and recovery steps are headless. For the managed release, boot copies over wired Ethernet, then follow [enrollment and verification](MANAGEMENT.md). The original tray predates automatic registration. The operator public key is in both the installed account and the firmware seed. Record each new public host key separately before the first SSH connection. Historical Buster addresses describe the incoming cards and do not establish the current DHCP assignments. Verify root expansion, ARM64, package versions, clock, DHCP, SSH, cooling and power. Retain the trust provenance for each pin. For a physical recovery, verify the public host key in the separate reader before replacing any trusted record. Confirm a second copy gets a different lease, name, machine ID and SSH identity, and both retain their identities through reboot. Confirm no old jobs return. Follow [fleet admission](FLEET.md) and the [distributed pilot checklist](ROADMAP.md). Keep raw evidence, device mappings, identities and images private.
