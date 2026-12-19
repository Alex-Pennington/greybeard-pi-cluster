# Later phase • one test card

For the 16-port duplicator follow [the shared master procedure](CLONING.md). The builder here puts a private host key and a fixed hostname on one image. Reserve that image for its designated board.

Use the current task and prior operator instructions to establish scope. Start a requested image build or card write directly. Reuse supplied settings and verified inventory without asking again. A file-only build ends with the verified image.

1. Confirm workstation OS, reader access, intended Pi model, wired networking, a unique hostname, non-root user and the operator's SSH public key. Retain the existing card unchanged. Never request private key material.
2. For a stock first boot, use [Raspberry Pi Imager](https://www.raspberrypi.com/software/) with Raspberry Pi OS Lite 64-bit suitable for that board. Record the version and source. For a reproducible custom image, use the official [rpi-image-gen](https://github.com/raspberrypi/rpi-image-gen) instructions on a supported build host. Pin the builder and inputs. Keep artifacts outside the repository. Verify vendor image checksums when downloading directly and record the SHA-256 of any locally built image. A local hash alone does not authenticate a download.
3. Separate preparing an image file from writing media. If using Imager, its Write step is destructive. Compare disk inventories before and after inserting the spare card. Match the physical reader, capacity, model, serial if available, partitions and mount points. Exclude system, boot, swap and data disks. If the device is ambiguous, stop. A request to flash the designated spare authorizes erasing it, writing the image, verifying and ejecting it without a second prompt. Recheck immediately before writing. Never select the first removable disk automatically.
4. Configure unique host identity and key-only SSH for this one board. Verify the write, eject safely and boot on wired Ethernet. Compare the SSH host key fingerprint with a trusted offline reading from the verified card or a trusted console reading before enrolling it. Do not silence a changed-key warning. Return to the one-Pi audit. Never clone host keys, machine IDs or credentials across the fleet.

## Build a private Pi 4 image file

Use [Raspberry Pi OS Lite 64-bit Trixie, 2026-12-16](https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-12-16/2026-12-16-raspios-trixie-arm64-lite.img.xz).
Check the adjacent .sha256 file against the compressed download and expand with xz -dk outside Git.
The script pins the expanded SHA-256 from the Raspberry Pi Imager v4 catalog and the corresponding FAT offset. It requires Linux, Bash, Git, coreutils, OpenSSH, mtools, Python 3, e2fsprogs, diffutils and cloud-init.

    ./prepare.sh /private/stock.img HOSTNAME USERNAME /private/operator.pub /private/new-directory

Replace placeholders with unique lowercase names and an Ed25519 public key path.
The new directory must be outside version control. It contains node.img, its SHA-256 file and private provisioning inputs.
The script writes cloud-init files into a copy, checks the user-data schema and reads each file back. The locked-password account has no explicit sudo grant. First boot requires wired DHCP on eth0.
Verify SSH access, identity and password authentication settings on hardware before relying on them.

Use Raspberry Pi Imager (2.1.0 staged for this pilot) with the custom node.img and skip additional customization. Follow the card checks and scope above. Keep verification enabled. A file checksum does not establish boot success.

For newly prepared boards, use the generated known_hosts file with the exact HOSTNAME.local destination. Each build generates a unique Ed25519 host key inside a private staging directory, installs it as root with mode 0600 on the Linux partition, and preserves it through first boot. The builder checks the filesystem, compares the partition bytes and records the public pin. The image contains a private key. Protect it and never reuse it on another board. Discard incomplete builds. Test a single new board before wider deployment. A mismatch must stop the audit.

For older boards without a prepared pin, use the public Ed25519 host key from the verified root filesystem after first boot. Store the exact destination hostname and public key in a private OpenSSH known_hosts file outside Git. Never copy the host private key. Use a clean shutdown before removing media. For a direct connection with this dedicated trust file, run

    python3 -B one_pi.py --identity /private/login-key --known-hosts /private/known_hosts user@hostname.local
