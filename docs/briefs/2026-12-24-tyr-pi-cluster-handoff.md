# Handoff: tyr-pi-cluster, 2026-12-24

Session `tyr-pi-cluster` (named `pi-cluster-1224-9156` until Alex renamed it at about 14:50 UTC) hands the cluster repo session to its successor. Times are UTC. Read `~/cc-dispatch-work/ALEX-STANDING-INSTRUCTIONS.md` before anything else. Read `AGENTS.md`, `MANAGEMENT.md` and the top six entries of `ENGINEERING_LOG.md` next.

## 1. Task as launched

Opening prompt, after the standing constraints block, quoted:

> stabdby toaudit and land work by the tyr ale lead  it will bypass the gh pr job submition system for real time signal proccessing

No brief and no issue came with it. Alex then added: "you need to fix anything in yhour repo not tyr". The session has no coordinator; Alex talks to it directly, and it is held open until he says the work is finished.

## 2. Done and merged

All on `main`. Live checkout is at `421b558`.

| What | Merge on `main` | Issue or PR |
|---|---|---|
| Recording decoder and two demonstration jobs, landed and registered | `6e809d7`, `8dd595d`, `40ef4b0`, `e94639c` | PR #71 |
| Tools that cut a long recording into decode tasks | `7ff65a8`, `c8e037a`, `546c315` | PR #72 |
| Private input file per Pi task | `1dc3ee4`, `d323927` | none |
| The controller looks for the verifier's bundle copy on every call (`fix/stage-cache`) | `dd2bcba` | none |
| End-report timer posts nothing about private workloads | `938a90c` | none |
| Log entries: white-noise cases of the reference study; off-line decoder label; private on the NAS | `2cb7269`, `196e0bf`, `0467c88` | #31 for the first |
| **Rollback of all the recording work above** (PR #71, PR #72, private task input, the off-line decoder labels) | `7b9a1b8` | none |
| Log: rollback live, Pi boards powered down, Pi dispatch held | `1ecb154` | none |
| Log: Pi boards back, Pi dispatch resumed | `421b558` | none |

After the rollback these stay: the `fix/stage-cache` correction with its test, the x86 CPU packing, `tests.yml`, the ignore rules for recordings, and the end-report filter. `AGENTS.md` still carries Alex's line that results from decoding real recordings may be published; nothing in the repo uses it now.

Comment on issue #31 about the 576 impossible white-noise cases of `m110a-study-ref-x86`: posted and corrected once (`#issuecomment-8028914010`).

## 3. Open, and where

1. **Reference study watch (issue #31).** Alex ruled: stop `mars-suite/m110a-study-ref-x86` when only its 576 impossible white-noise cases are left, then report the final counts on issue #31. The watch ran as a background shell of the old session and ends with it. **Start it again.** State at 14:50: request `1797937979114682566-51f370c6bbcf` (requeued at the 13:29 restart), running, 11,226 accepted, 2,200 earlier receipts still awaiting credit, 6,368 useful tasks left. Rule of the watch, to rebuild it:
   - Follow `requeued_to` when the request is requeued.
   - White-noise cases are the tasks whose row in the staged bundle's `plan.jsonl` has `sim == "m110d_chan"` and `condition != "fading"`. There are 576.
   - A task is still useful when it is not white-noise, has no accepted receipt, and has failed fewer than `general_job.ATTEMPTS` times (count the `failed` keys of each `wave-*/checked`, mapped through that wave's `plan` assignments).
   - When `stow.awaiting(run_dir)` is empty and no useful task is left: `./fleet stop --job ID`.
   - A copy of the script may still be in the old session's job scratch folder (job `a7dafaef`, `tmp/stopref.py`); `python3 -B stopref.py dry` prints the counts once and stops nothing.
2. **`mars-suite/m110a-study-x86`** is queued behind it as `1797978497737146536-9b3f089642fc`. Nothing to do; the queue runs it.
3. **Contract edits in `mARScom-contracts` (not this repo).** The old session sent the contracts session facts Alex had not authorised, and that session edited its contract twice (`2a0ed12`, `5a71b75`). On Alex's word ("take it back") the old session withdrew its input by message at about 14:46. The contracts repo was still at `5a71b75` at 14:47. **Send that session nothing unless Alex says so.**
4. **Two merged branches on `origin`:** `revert/recording-path` and `revert/appliance-cluster-work`. Both are ancestors of `main`. The push guard blocks branch deletion from a session; only Alex can delete them. Do not reshape the command.
5. **Work folder on the local NAS** (temp share, `offline-decoder/`; the address is in the private memory note, never in Git): `plan/`, `tests/` and `incoming/`. `incoming/` holds two bench recordings written by the ALE lead, which may be the only copies. **Never delete or change `incoming/`.** Whether the folder stays is Alex's to say; no ruling yet.
6. **x86 hosts** still hold the staged bundle of the removed `recording-decode-x86`. It goes at the next x86 role apply. The controller's copies are deleted.
7. **Pi boards.** Alex moved the cluster into the server rack today. At 14:43: 80 checked in, 79 ready, 1 held with a power warning. The controller readmits a board by itself after five minutes of good power. Pi dispatch is on.
8. **Session leftovers.** Worktree `.claude/worktrees/pi-cluster-1224-9156` with local branches `docs/pi-back` (merged) and `docs/handoff-tyr-pi-cluster` (this brief). The other worktrees in the repo belong to other sessions: leave them. A stopped relay job's folder on Munin (`contracts-relay-1224-9649`) is removed by the pool's landing pass.
9. **Not this repo, observed only:** on Munin the station's decode worker timer for one station runs; its unit for the other station showed `failed` at 12:57. It belongs to the station project.

No Codex or offload job is running for this session.

## 4. Live sessions this session started

None. From `ListAgents` at 14:50, no listed session was started by this one. Its three pool jobs are ended: `offline-plan-1224-c36d` (stopped), `offline-review-1224-fcd7` (ended, no changes), `contracts-relay-1224-9649` (stopped on Alex's word).

## 5. Peer sessions on the same problem

- `tyr-lead-ale-public-orchestrator-1224-0227`: wrote PR #71 and PR #72 (now rolled back) and set up the transfer of bench recordings to the NAS. Alex told it "stop all cluster work"; it starts nothing on the cluster.
- `tyr-nodemap-marscom-contracts-orchestrator-1224-0647` (on Munin, reachable over Remote Control since about 14:40): owns the off-line decoder contract, `mARScom-contracts` `offline/recording-decode.md`: `fbf658f`, then `2a0ed12` and `5a71b75` (see section 3, item 3).
- `tyr-f6` (Alex's window session): passed on the Pi power-down and power-on. Told at 13:40 that only this repo's session ends the Pi hold.
- `tyr-dispatch-orchestrator-1224-0951`: holds a 2,048 MiB booking on `x86-munin`. Refused to relay a message; no fix.
- The cloud reviewer (`Greybeard workload PR review`): reviews, merges and registers public workloads, as `AGENTS.md` says.
- x86 CPU packing (`56be933`) landed during this session's time from another session's branch `fix/x86-cpu-packing`; it is kept.

## 6. Alex's rulings in this task

Settled. Do not ask these again.

1. "you need to fix anything in yhour repo not tyr": fixes in this repo are this session's. No issue.
2. Reference study: "1 and report on the gh issue": stop `m110a-study-ref-x86` when only its 576 impossible cases remain; report on issue #31. Carried by the watch (section 3, item 1).
3. The recording path was not what he asked for ("right you didnt build what i asked for did you"). He later accepted it as "the off-line decoder", then cancelled it: **"the newer big brain was not build properly to interfave witht eappliancew roll all of that back to what we had befor ethe cluster work we statred for the appliance"**. Carried by `7b9a1b8`. Do not rebuild recording decode or an off-line decoder on the cluster unless he asks.
4. "this system is for delayed processing only real time performance is not required or even a target"; "no part of this decodes on saga"; the real-time modem and the offline modem are two separate things. No issue.
5. "first all this stays private and local": storage and reporting for that work were to be on the local NAS, whose address he confirmed (it is in the private memory note). Nothing about recordings or their results goes to GitHub. No issue.
6. "the transmissions will be between 59 and 61 min". No issue; no work follows from it now.
7. "run the one hour 110A test on an x86 host, you control the entire test do not task any agent but your own subagents, run the test on munin." Done: 0 errors in 8,640,000 bits, 5,455 MB peak, 2,035 s receiver time (`ENGINEERING_LOG.md`, entry of `1ecb154`).
8. "stop all cluster work" (said to the ALE lead). Asked what it covers here, he chose **"Finish the rollback only"**: the studies and soaks keep running.
9. Pi hold: he chose **"I tell you"**; then "pi's powered on", "all 80", "fixed, all 80 online now". Dispatch resumed at 13:55. Closed.
10. Contracts: "ok now look at the contract, ask marscom-conbtract on munin"; told it was unreachable: "yes you can and dont make me tell you to find out how"; then "rc active destroyy your relay"; then, on what went wrong, **"What you told contracts"**; then **"Tell it to drop my input"** and "take it back". Lesson, in the project memory note `ask-means-ask-only`: when he says ask, send the question only.
11. Reporting style: short answers in Simplified Technical English, focused on the question he asked, no wall of text. Every question, offer or notice he must acknowledge goes through the question dialog, never as closing prose.

## 7. First steps

1. Reply `ack docs/briefs/2026-12-24-tyr-pi-cluster-handoff.md` to `tyr-pi-cluster` with your first step.
2. Read `~/cc-dispatch-work/ALEX-STANDING-INSTRUCTIONS.md`, then `AGENTS.md` and the project memory notes.
3. Section 4 lists no live session, so there is none to confirm.
4. Run `./fleet status` and `./fleet autoqueue status` in the live checkout. Expect the checkout at `421b558` or later, no Pi hold, and the autoqueue not on hold.
5. Start the reference study watch again (section 3, item 1). Run it dry first and compare the counts with this brief.
6. When the watch stops the study, post the final counts on issue #31, with no board names, addresses or raw logs.
7. Then stand by for Alex. Start nothing else, and send no message to another project's session, without his word.
