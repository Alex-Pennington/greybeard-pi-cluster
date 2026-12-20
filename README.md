# Greybeard Pi Cluster

**All 80 Pi 4 workers enrolled and verified.** The original development card is separate. The controller logs power warnings and automatically retests workers after five minutes of good power. Read the [current commissioning guide](COMMISSIONING.md) for root SSH, Ansible, red LED states and the current write-and-eject process. The [earlier recovery review](ADVERSARIAL_REVIEW.md) concerns the superseded images. Workload and administrative counts are tracked separately.

[Mission](MISSION.md) · [Submit a workload](workloads/README.md) · [80-board fleet](FLEET.md) · [16-port cloning](CLONING.md) · [Roadmap and checklist](ROADMAP.md) · [Readiness report](READINESS.md) · [Engineering log](ENGINEERING_LOG.md)

The fleet comprises 80 enrolled Raspberry Pi 4s with 1 GB each on 100 Mb/s switches. Read [headless management](MANAGEMENT.md) for the live control path and [readiness](READINESS.md) for measured evidence. The separate gigabit development Pi provides the physical source card and retains its [single-node queue](#single-node-queue).

## Watch the cluster

Open [Cluster watch](http://127.0.0.1:8787/) on the management workstation. It shows verified work, wave timings, worker health and recent jobs. See the [local viewer guide](viewer/README.md) for setup and service controls.

## Operate the Ansible fleet

From the trusted controller checkout, run

    ./fleet status
    ./fleet verify
    ./fleet pilot
    ./fleet enqueue
    ./fleet jobs

For the reviewed [issue 5 fixed-file replay](REPLAY.md), submit `./fleet enqueue --issue 5` instead of the default synthetic job. For the full [issue 6 historical matrix](MATRIX.md), use `./fleet enqueue --issue 6`. Retrieve the queued report with `./fleet result --job REQUEST_ID`. Use `./fleet submit` for a foreground synthetic run.

The managed image checks in automatically over wired Ethernet. Ansible maintains the workers. GNU Parallel submits 1,024 independent synthetic tasks through the pinned SSH inventory. `./fleet recovery` exercises a controlled process interruption and duplicate handling. Hardware acceptance and formal modem performance remain separate milestones.

## Audit a designated Raspberry Pi

Start Codex CLI at the root of this repository.

    codex

Paste this prompt, replacing TARGET with a known SSH alias or user@host.

> Read AGENTS.md and README.md here. Run the read-only audit of TARGET only. Summarize the findings and gaps, then stop. Leave my card reader and all other nodes untouched.

If there is no bootable Pi yet, tell Codex that. See [image preparation](IMAGE.md) for the separate bootstrap path. No recursive clone, station install, Ansible or Slurm is required.

## What runs

The command python3 -B one_pi.py TARGET uses one noninteractive OpenSSH invocation with strict host-key checking. Use a trusted direct SSH profile without custom hooks. IPv6 users can supply a configured alias. Both ends need Python 3.9+ on a Linux, macOS or WSL workstation and Linux Pi. The standard-library probe runs from stdin with bytecode writing disabled. It queries system files and available diagnostic utilities as the SSH user. Normal SSH login accounting and system logs can still occur. It does not install anything or intentionally change Pi configuration.

The workstation saves a fresh local/audit-*.json with mode 0600 in an ignored 0700 directory. Use a Linux filesystem inside WSL. Do not force-add private results. A successful exit means collection succeeded. Missing commands, restricted dmesg, absent default routes and nonstandard watchdog or swap setups need review. Empty review flags cannot establish sustained stability. Compare the returned identity with the intended node. Review kernel alerts locally and avoid sharing raw output.

## Single-station follow-up

After a successful audit, use an idle Pi 4 with cooling, stable power, wired networking, synchronized time and trusted SSH pins. From this repository run the functional pass first. Inspect its private JSONL before starting the sustained pass.

    ./check_station.sh functional user@board.local /private/login-key /private/known_hosts
    ./check_station.sh soak user@board.local /private/login-key /private/known_hosts

For a designated board on a confirmed 100 Mb/s port, append `--expected-mbps 100` to **both** commands. The default remains 1000. Both settings require full duplex. The flag specifies the expected rate for the test and leaves Ethernet configuration untouched. Follow the [fleet instructions](FLEET.md) before attempting a longer run.

The functional pass writes and verifies one temporary 8 MiB file on the root filesystem. It checks synthetic BER and task retries in RAM at one through four workers. The five-minute pass keeps four Python workers active and compares repeated synthetic results. Compare its error totals with the functional pass. Both stop on observed throttling, temperature at or above 75 °C, available memory at or below 128 MiB, or swap use. Check the final record, kernel alerts, clock, watchdog and network counter deltas before accepting a run. Missing final records indicate incomplete work. Keep logs private.

These short trials cannot establish sustained thermal equilibrium, power-loss recovery, full-card integrity, watchdog reset behavior, real modem performance or distributed scheduler capacity.

Run `python3 -B compare_station.py FUNCTIONAL.jsonl SOAK.jsonl` on the two private output paths to compare synthetic totals and check endpoint health and counter changes.

## Single-node queue

The pilot scheduler accepts only the bundled synthetic BPSK workload. Each job has 64 tasks and runs with one to four concurrent workers. The Pi processes one job at a time in submission order. Run these commands from the workstation checkout.

    python3 -B cluster/control.py status
    python3 -B cluster/control.py submit --workers 4
    python3 -B cluster/control.py submit --workers 2 --detach
    python3 -B cluster/control.py wait JOB_ID
    python3 -B cluster/control.py fetch JOB_ID

Submit waits by default, validates the returned task manifest, code digest, telemetry and aggregate error counts, then writes local/JOB_ID.json privately. A disconnected client can resume with wait. Detached jobs remain on the Pi until collected. Fetch copies a finished result again. Both sides retain records until manually archived. Monitor free space and keep the same pilot and audit source versions for collection.

For a fresh verified Pi only, run the following once from the repository root with absolute paths. Installation creates ~/greybeard on the Pi, enables the user's systemd manager at boot and starts greybeard.service. The private local/station file holds connection settings. Protect this workstation directory.

    ./cluster/install.sh user@board.local /private/login-key /private/known_hosts

The worker uses the single-station temperature, memory, swap and throttle checks above. A failed job remains recorded. Inspect the reason and resolve the cause before submitting again. After a service restart the worker resumes unfinished tasks from published records. Do not run independent load trials while the queue is busy. Service recovery does not guarantee recovery from media failure or sudden power loss.

## Workstation readiness checks

Run `python3 -B cluster/health.py` for an on-demand read-only check of the pinned queue. It appends aggregate temperature, memory, job counts and alerts to private local/health.jsonl. A failed status request or alert exits nonzero. This command does not install a timer or send notifications.

Run the expanded synthetic rehearsal on the workstation with a fresh directory under local/.

    python3 -B cluster/rehearse.py run local/new-rehearsal
    python3 -B cluster/rehearse.py check local/new-rehearsal

Run resumes absent IDs under an identical manifest. Use one controller per directory. Check verifies the result set, manifest, stream uniqueness and synthetic controls. Reconcile the separate attempts log against scheduled IDs after interruptions. Reusing a directory or repeating the same manifest does not add independent experiments. The Pi service remains on its 64-task protocol.

## Endurance supervision

The 2026-12-18 campaign runs cluster/endurance.py in a private directory on the designated Pi under the transient user unit greybeard-endurance. It imports the verified deployed pilot. The four-worker pool checks all 64 error counts against a previously accepted digest every batch. Health samples enforce the functional limits, with a 60-second batch timeout. Periodic checkpoints compare Ethernet, zram backing, NTP, watchdog, service health and selected kernel alerts. Counter changes terminate the run conservatively. Keep the station powered, cooled and idle apart from this trial. Queue demand ends the trial. The unit requests a 512 MiB cap and a 24-hour 10-minute runtime limit. The pilot lacks the memory controller needed for the cap. Its explicit memory and swap tests remain active.

The workstation user unit greybeard-collect-20261218 polls every two minutes over pinned SSH for up to 26 hours. Private output is under local/endurance-20261218/ with current.json, then trace.jsonl and report.txt after termination. If collection disconnects, the Pi retains its own trace under ~/endurance-20261218/. To recover collection after the original collector stops, run `python3 -B cluster/collect_endurance.py endurance-20261218` from this checkout. An absent final report or stale checkpoint is inconclusive. Neither transient unit survives a reboot.

### Diagnostic 24-hour soak

On 2026-12-19 a separate transient unit greybeard-endurance-20261219 started a new four-worker trial from a private directory on the designated station. The original failed evidence remains intact. With no arguments, cluster/endurance.py stops on any network counter change. With `--observe-rx`, only a nondecreasing receive-drop count may advance without terminating the experiment. Any increase prevents a strict network pass. Counter resets, all other original network checks, throttle flags, thermal and memory limits, swap activity, loss of health evidence, incorrect batch results and incoming queue demand retain the stop behavior.

During this trial use the following on the controller for a single private checkpoint.

    python3 -B cluster/collect_endurance.py --snapshot endurance-20261219

The collector checks that the previously downloaded trace is an unchanged prefix of the new one, discards a partial last line while the writer is active and verifies completed records. Inspect local/endurance-20261219/summary.json for observed drop intervals in elapsed seconds and diagnostic deltas. A checkpoint while running has no final verdict. A terminal review returns status 1 and preserves the report and trace for inspection. Review diagnostic counters separately even when the original acceptance checks pass.

The worker compares every 64-task vector against the same known synthetic reference. The batch count measures workload repetition. Inspect timing continuity, endpoint health and the summary before crediting a 24-hour compute run. Record any networking qualification separately. Driver-specific counters require driver-specific interpretation. The [Linux interface statistics documentation](https://docs.kernel.org/networking/statistics.html) distinguishes received packets discarded during processing from hardware receive errors and missed packets.

After a diagnostic snapshot, run `python3 -B cluster/soak_report.py endurance-20261219` to rebuild the local report.html in the same private evidence folder. Open it in a browser to inspect checkpoint readings, interval throughput and receive-drop windows. The report works offline. It gives precedence to the terminal trace. An in-progress view only reflects the last successful snapshot.

### Scheduled writeback observation

The operator stopped the final attempt early. See [the partial results](READINESS.md). The immutable station trace ends at a running checkpoint. The report reads a separate operator stop record and verifies the trace digest before labeling it. Collectors refuse to overwrite this evidence.

The 11:18 UTC trial of 2026-12-19 stopped on a backing write. The 14:19 UTC attempt used `endurance-20261219-b`. Use the local report command to review it. Reserve a new directory for any future run. Its isolated unit greybeard-endurance-20261219-b uses `--observe-rx --observe-writeback`. A zram backing write requires review but does not end this diagnostic computation. The original strict verdict remains unavailable if backing counters change. The separate paging checks stop on increases in pswpin, pswpout, oom_kill, failed reads or writes, or backing reads. Current swap use and low available memory still stop the workload. Preserve each attempt independently.
