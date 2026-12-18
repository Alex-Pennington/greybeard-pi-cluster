# Later phase • one test card

The operator has a card reader on the lab workstation. Its OS, reader device, spare card capacity and Pi model are unconfirmed. This phase is separate from the audit. If the Pi has no working boot media, explain why an SSH audit cannot run yet and obtain the operator's direction to bootstrap first.

1. Confirm workstation OS, reader access, intended Pi model, wired networking, a unique hostname, non-root user and the operator's SSH public key. Retain the existing card unchanged. Never request private key material.
2. For a stock first boot, use [Raspberry Pi Imager](https://www.raspberrypi.com/software/) with Raspberry Pi OS Lite 64-bit suitable for that board. Record the version and source. For a reproducible custom image, use the official [rpi-image-gen](https://github.com/raspberrypi/rpi-image-gen) instructions on a supported build host. Pin the builder and inputs. Keep artifacts outside the repository. Verify vendor image checksums when downloading directly and record the SHA-256 of any locally built image. A local hash alone does not authenticate a download.
3. Separate preparing an image file from writing media. If using Imager, its Write step is destructive. Compare disk inventories before and after inserting the spare card. Match the physical reader, capacity, model, serial if available, partitions and mount points. Exclude system, boot, swap and data disks. If the device is ambiguous, stop. Ask the operator to confirm erasing that exact card with the current device identifier and size. Recheck immediately before writing. Never select the first removable disk automatically.
4. Configure unique host identity and key-only SSH for this one board. Verify the write, eject safely and boot on wired Ethernet. Compare the SSH host key fingerprint with a trusted console reading before enrolling it. Do not silence a changed-key warning. Return to the one-Pi audit. Never clone host keys, machine IDs or credentials across the fleet.

## Build a private Pi 4 image file

Use [Raspberry Pi OS Lite 64-bit Trixie, 2026-12-16](https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-12-16/2026-12-16-raspios-trixie-arm64-lite.img.xz).
Check the adjacent .sha256 file against the compressed download and expand with xz -dk outside Git.
The script pins the expanded SHA-256 from the Raspberry Pi Imager v4 catalog and the corresponding FAT offset. It requires Linux, Bash, Git, coreutils, OpenSSH, mtools and cloud-init.

    ./prepare.sh /private/stock.img HOSTNAME USERNAME /private/operator.pub /private/new-directory

Replace placeholders with unique lowercase names and an Ed25519 public key path.
The new directory must be outside version control. It contains node.img, its SHA-256 file and private provisioning inputs.
The script writes cloud-init files into a copy, checks the user-data schema and reads each file back. The locked-password account has no explicit sudo grant. First boot requires wired DHCP on eth0.
Verify SSH access, identity and password authentication settings on hardware before relying on them.

Use Raspberry Pi Imager (2.1.0 staged for this pilot) with the custom node.img and skip additional customization. Follow the card checks and explicit erase confirmation above. Keep verification enabled. A file checksum does not establish boot success.
