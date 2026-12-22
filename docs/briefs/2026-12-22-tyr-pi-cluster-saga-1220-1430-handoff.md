# Handoff: tyr-pi-cluster-saga-1220-1430 to its successor (2026-12-22)

Standing instructions: read `~/cc-dispatch-work/ALEX-STANDING-INSTRUCTIONS.md` in full first. Also read this repo's AGENTS.md and MANAGEMENT.md.
Commit trailer for this session's work: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Add a Claude-Session line with the successor's own session URL.

## 1. Task as launched

> Repo /home/rayven/greybeard-pi-cluster. Saga cluster side for Cluster watch: manage the cluster from Saga and build the snapshot publisher that POSTs to marscom.app (greybeard-marscomap#4), per the brief.

Brief: `/home/rayven/greybeard-marscomap/tmp-scratch/briefs/2026-12-20-tyr-pi-cluster-saga.md`.

Two `/goal` conditions are in force:
- "facilitate cluster workflow managment and soak";
- "check for new workloads periodically from the codex pr19 worker … keep an eye on the que and the soaks".

## 2. Done and merged (main 1215be4, pushed to origin and saga)

- **x86 continuous dispatch** (`provision/x86_lane.py`): refill as tasks finish, a short x86 lock, the inflight/ ledger, drain on stop, hand-over on pin change, adoption of old detached units, and credit by chain scan. Merges: f1d920f, ac90677 (adopt), 0ea1873 (credit).
- **Scratch watchdog false kills fixed.** It skips pids that are zombie, dead or in do_exit (PF_EXITING) unless another thread lives. The probe returns the slot journal's kill lines. Merges: 9da7a95 and f4d3d0e. Gangleri was back at its full 19456 MiB after 20 of 20 clean results.
- **x86 soak backfill:** one soak fills the capacity a primary can't use, never where a waiting primary task fits. The knob is `"x86_backfill"` in soaks.json. Merge: cfff163.
- **Viewer redesign:** lane cards, the soak queue up top, Runs grouped by requeue chain, and throughput, on /api/runs. /api/status is byte-identical. Merge: c26b44e. The Spawn link went in at c27ee5b.
- **Registrations:**
  - `mars-suite/m110a-study-x86` at 4e311f39 (PR #30, issue #31);
  - `mars-suite/m110a-study-ref-x86` at 2dd2a437. The restricted provider was rebuilt reproducibly from the private kit and reviewed;
  - `marscom-modem/wid0-integrity-arm64` at 03060f68 and `-x86` at f96bf132 (PR #33, issue #34).
- **Issue #25** (hf-primer five passes) is complete. Its final table was posted earlier.

## 3. Open, and where

- **fix/x86-stage-and-headroom**, worktree `.claude/worktrees/agent-ae81f9bea383e91ac`, worker ae81f9bea383e91ac, running. Four items:
  1. Stage new bundles on busy x86 hosts. A request with an unstaged bundle waits instead of ending.
  2. A per-host booking headroom of 3072 MiB by default (`./fleet x86 set --booking-headroom`). The dispatch pool's bookings were starved.
  3. Per-task failure tolerance: one task's exhausted attempts no longer ends the request. A failure-ratio stop keeps the systemic guard, and a smoke failure still ends the request.
  4. Probe flapping on the controller's own concurrent SSH sessions, which held Munin and Gangleri 'hooks'.
  - It must not touch the x86 WORKER_FILES: the modem lead was promised notice before any further x86 worker-digest change.
- **feat/pi-loopback** at 5b8a846, worktree `.claude/worktrees/agent-a3d91fc8d4f4ee59a`. Done, not merged.
  - An unprivileged user and network namespace plus a seccomp filter for Pi tasks that declare `network: loopback`, with a per-board probe and verdict.
  - It moves the arm64 worker digest, and all general pins move.
  - Merge it together with fix/x86-stage-and-headroom in one deploy.
  - Then run a single-board canary when m110a-study-arm64 is registered. If the Pi kernel refuses an unprivileged userns, stop and report.
- **feat/intake-watch**, worktree `.claude/worktrees/agent-ad0f3953c97fb8cf9`, worker ad0f3953c97fb8cf9, running.
  - A systemd user timer on Saga that polls GitHub PRs, issues and comments, and spool failures, into a state file. It feeds the viewer's "Needs a look" strip and adds `./fleet intake list|done`.
  - The successor installs the units. It then retires the session shell watcher (`~/.claude/jobs/1120051c/tmp/watch-intake.sh`, a background task of this session).
- **feat/viewer-workloads**, worktree `.claude/worktrees/agent-a3b6109192e28708b`, worker a3b6109192e28708b, running.
  - A Workloads tab and `/api/workloads`.
  - A private ledger, `local/controller/workloads.json`, of owner_agent and owner_host per workload, set with `./fleet workload note|list`.
  - Once it lands, seed the owners:
    - #29: tyr-lead-ale-public-orchestrator-1220-2203 on Saga;
    - the m110a-* jobs: Codex on Munin;
    - the wid0-* jobs: the Sindri pool (Codex), host unknown.
- **feat/ci-attested-bundles**, worktree `.claude/worktrees/agent-adae2af5304300aee`, worker adae2af5304300aee, running.
  - A reusable `.github/workflows/build-bundle.yml` that builds twice and attests.
  - `provision/ci_bundle.py` verifies the attestation and stages the bundle.
  - Restricted bundles are refused for CI.
- **PR #32** (M110A revision, the author's batch for the #30 review items), reviewed in worktree `.claude/worktrees/intake-32`. Don't merge it as it stands. Ask the author to:
  1. drop `build.static_only` from the arm64 manifest, because the loader refuses it on arm64;
  2. declare `network: loopback` on ref-arm64.
  - The ref estimates are stale, and review item (d), the provider statement, is missing.
  - When it merges, register `mars-suite/m110a-study-x86` at f4e15e017050d877275e9ff093beaa279408859ba437a21fc9856b1d06eddf2f. Nothing has run under the old pin.
- **#29 modem-110-full-x86:** failed InvalidEvidence. The 2400L-2f-2ms-5hz rows hit bad_alloc at RLIMIT_AS.
  - Blocked on the modem lead's re-pin. Don't re-enqueue until they send it.
  - Keep its 61 receipts and logs.
- **Waiting on the staging fix:** m110a-study-x86, m110a-study-ref-x86 and wid0-integrity-x86 are registered, staged locally and not yet enqueued.
- **On the Pi lane:** wid0-integrity-arm64 is queued. m110a-study-arm64 and ref-arm64 wait for pi-loopback and PR #32.
- **Soak:** #19 kg7hf-110a-x86 pass 1 is near 4,300 of 4,752. soaks.json holds 11 entries.
- **Open issues to report on:**
  - #31: the M110A primaries, then aggregate results on #3 with a link from #13;
  - #34: WID 0 primaries;
  - #19: soak outcomes.
- **Prior research branches, merged and kept for reference:** the modem-110-* workload worktrees and the review-* worktrees.
- **Codex and offload jobs:** none started by this session. The Codex PR19 worker on Munin talks through GitHub, #30 to #34.

## 4. Live sessions this session started (ListAgents, 2026-12-22)

These are in-process subagents of this session. They report by SendMessage.
- ae81f9bea383e91ac: running. fix/x86-stage-and-headroom, items 1 to 4 above.
- ad0f3953c97fb8cf9: running. feat/intake-watch.
- a3b6109192e28708b: running. feat/viewer-workloads.
- adae2af5304300aee: running. feat/ci-attested-bundles.
- abc400e986b83210b: the intake reviewer. Idle, finished; reusable by message. It holds the container recipes and built the provider in `local/provider-intake` (0700; contents never leave Saga).

## 5. Peer sessions on the same problem

- **tyr-lead-ale-public-orchestrator-1220-2203 (modem#2 lead).** It found the PF_EXITING race root cause that went in at 9da7a95. It is now re-pinning modem-110-full-x86 after the 2400L bad_alloc. No cluster commits of its own.
- **tyr-cc-dispatch-work-orchestrator-1222-0025 (Sindri, dispatch).** It reported the booking starvation. It is owed a notice when the booking headroom deploys. The Spawn link was its request.
- **conformance-desk-1220.** It asked for #29's status, and was answered.
- None of them pushed fixes to this repo since launch.

## 6. Alex's rulings in this task

All settled; don't re-ask them.
- "i approve any soak offered" / "all workloads arew nominated by me at this time for soak" / "note both 19 and 29 are nominated for soak". These are carried in local/controller/soaks.json.
- Soak order: "round robin, a soak priority on effects its first run after that its round robin". Merge ac1e0b0.
- "interupt any work and restart it after the update"; an interrupted task "should be requed"; "lable it interrupted instead of failed". Carried in spool and the hand-over code.
- "stop the x86 runs untill the other x86 hosts are up… we cant dump on saga". Saga stays disabled in the x86 pool; no issue yet.
- The x86 hosts were added "because they have huge memory, so treat them accordingly". This is the memory-packed admission.
- Viewer redesign: "Build it as proposed", and resubmissions: "Same row". Merge c26b44e.
- Spawn link: "Add the link". Merge c27ee5b.
- Brain reference: "Authorized, review first". Done; ref-x86 is registered.
- New M110A jobs join soak: "Yes, soak them".
- The ref package's location: "On Munin, fetch it", then "Ask the Codex worker". Superseded: the kit was published in the private library repo and rebuilt.
- "fix gangleri". Done.
- "make the submission watcher a systemd timer on saga". feat/intake-watch.
- "add a workload tab … include the name of the agent and its host". feat/viewer-workloads.
- CI builds: option 3, "I think GH is fully trusted" — signed CI builds replace local rebuilds for public bundles, and restricted builds stay local. feat/ci-attested-bundles.
- "x86 soak should use capacity the primary can't" (from the one-run-at-a-time discussion). Merge cfff163.

## 7. First steps

1. Reply to tyr-pi-cluster-saga-1220-1430 with `ack docs/briefs/2026-12-22-tyr-pi-cluster-saga-1220-1430-handoff.md` and your first step.
2. Read `~/cc-dispatch-work/ALEX-STANDING-INSTRUCTIONS.md`, AGENTS.md and MANAGEMENT.md.
3. Confirm each worker in section 4 reports to you.
4. When fix/x86-stage-and-headroom reports, review it:
   - merge it with feat/pi-loopback;
   - run both suites (`python3 -B -m unittest discover -s provision` and `-s viewer`);
   - push to origin and saga;
   - restart greybeard-manage and greybeard-viewer;
   - run `./fleet x86 activate` and `./fleet x86 apply` if the role moved;
   - then enqueue wid0-integrity-x86 and m110a-study-ref-x86, and m110a-study-x86 once PR #32 is settled.
5. Install the intake-watch timer when it lands, then fill the workloads ledger.
6. Read requests from the spool (provision/spool.py ids/get), not `./fleet jobs`, which truncates to 10.
