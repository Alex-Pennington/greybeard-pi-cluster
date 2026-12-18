# One Raspberry Pi first

Start Codex CLI at the root of this repository.

    codex

Paste this prompt, replacing TARGET with a known SSH alias or user@host.

> Read AGENTS.md and README.md here. Run the read-only audit of TARGET only. Summarize the findings and gaps, then stop. Leave my card reader and all other nodes untouched.

If there is no bootable Pi yet, tell Codex that. See [image preparation](IMAGE.md) for the separate bootstrap path. No recursive clone, station install, Ansible or Slurm is required.

## What runs

The command python3 -B one_pi.py TARGET uses one noninteractive OpenSSH invocation with strict host-key checking. Use a trusted direct SSH profile without custom hooks. IPv6 users can supply a configured alias. Both ends need Python 3.9+ on a Linux, macOS or WSL workstation and Linux Pi. The standard-library probe runs from stdin with bytecode writing disabled. It queries system files and available diagnostic utilities as the SSH user. Normal SSH login accounting and system logs can still occur. It does not install anything or intentionally change Pi configuration.

The workstation saves a fresh local/audit-*.json with mode 0600 in an ignored 0700 directory. Use a Linux filesystem inside WSL. Do not force-add private results. A successful exit means collection succeeded. Missing commands, restricted dmesg, absent default routes and nonstandard watchdog or swap setups need review. Empty review flags cannot establish sustained stability. Compare the returned identity with the intended node. Review kernel alerts locally and avoid sharing raw output.

## Where the project stands

The proposed fleet has 30 mixed Pi 4/5 nodes. Actual RAM, installed images, network health, cooling and usable concurrency remain unknown. The eventual workload is offline Phoenix Nest modem BER measurement. The earlier x86-64 smoke test processed 6.4 million synthetic bits in 64 tasks. It established no hardware, fading-channel or modem conformance result. No physical Pi has been audited by this handoff's author.

Read the [revised report](reference/Report.md), [risk review](reference/Review.md), [rollout gates](reference/Plan.md) and [local results](reference/Verification.md). The [pilot manual](reference/README.md) is for later use. This copy queries the bootloader version with vcgencmd only. After one audit, decide whether to keep the existing OS or build a fresh test card. Preserve the original card for rollback. Defer multi-node scheduling until the single-node measurements justify it.

## Single-station follow-up

After a successful audit, use an idle Pi 4 with cooling, stable power, wired networking, synchronized time and trusted SSH pins. From this repository run the functional pass first. Inspect its private JSONL before starting the sustained pass.

    ./check_station.sh functional user@board.local /private/login-key /private/known_hosts
    ./check_station.sh soak user@board.local /private/login-key /private/known_hosts

The functional pass writes and verifies one temporary 8 MiB file on the root filesystem. It checks synthetic BER and task retries in RAM at one through four workers. The five-minute pass keeps four Python workers active and compares repeated synthetic results. Compare its error totals with the functional pass. Both stop on observed throttling, temperature at or above 75 °C, available memory at or below 128 MiB, or swap use. Check the final record, kernel alerts, clock, watchdog and network counter deltas before accepting a run. Missing final records indicate incomplete work. Keep logs private.

These short trials cannot establish sustained thermal equilibrium, power-loss recovery, full-card integrity, watchdog reset behavior, real modem performance or distributed scheduler capacity.

Run `python3 -B compare_station.py FUNCTIONAL.jsonl SOAK.jsonl` on the two private output paths to compare synthetic totals and check endpoint health and counter changes.
