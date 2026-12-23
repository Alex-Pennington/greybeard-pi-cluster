# Handoff: tyr-pi-cluster-saga-1222-0928 to its successor (2026-12-23)

Read `~/cc-dispatch-work/ALEX-STANDING-INSTRUCTIONS.md` in full first, then this repo's AGENTS.md and MANAGEMENT.md. Host access, host changes and helper scripts are in `local/tyr-tools/PRIVATE-NOTES.md` on Saga, not in Git because this repository is public.

State below was read at 09:41Z on 2026-12-23. Recheck it.

## 1. Task as launched

> Repo: /home/rayven/greybeard-pi-cluster. Task: Take over the Saga cluster controller: land and deploy the x86 staging/headroom fix with Pi loopback, install the intake-watch timer, keep the queue and soaks flowing. Brief: read docs/briefs/2026-12-22-tyr-pi-cluster-saga-1220-1430-handoff.md before you act.

Everything in it is done except the standing part: keep the queue and soaks flowing, watch for new submissions, report results on their issues. Alex's words for it: "facilitate cluster workflow managment and soak", "efficently like at the maximum capacity".

## 2. Done and merged

`main` is 97aa011, equal on origin and saga. The controller runs the code of 761f7d6; 97aa011 added only registrations and needed no controller restart.

- PR #48 and PR #52 for #31: the reference redo jobs, 648 and 6 cases per architecture. Both ZIPs of each were rebuilt and matched byte for byte.
- 3619339: `provision/dispatch.cfg`, a shorter Ansible poll for general waves.
- 72205d1: tasks that failed in an earlier request do not count towards the stop rule and are planned last.
- 761f7d6: one ssh connection per board and wave, receipts count sooner. Pi gap median went from 31.5 s to 19.5 s.
- `modem-110-full-x86-2`: complete, 1,373 of 1,375 accepted. List sent to the modem lead.
- `hf-phase2-arm64` and `-x86` (#49): complete, 512 of 512 each, all byte-identical. Results and tables posted on #49.
- `m110a-study-ref-arm64` (#31): complete, 17,584 of 18,170; the 586 failures are covered by the redo jobs. Posted on #31.

## 3. Open, and where

**Queue** (lower priority number runs first; default 100)

| Workload | State | Done | Priority |
|---|---|---|---|
| `m110a-study-ref-fix-arm64` | running | 597 of 649 | 99 |
| `m110a-study-ref-fix-x86` | running | 435 of 649 | 99 |
| `m110a-study-ref-six-arm64` | queued | 0 of 7 | 99 |
| `m110a-study-ref-six-x86` | waiting for a slot | 1 of 7 | 99 |
| `m110a-study-arm64` | waiting | 965 of 26,620 | 100 |
| `m110a-study-ref-x86` | waiting | 6,570 of 18,170 | 100 |
| `m110a-study-x86` | queued | 0 of 26,620 | 100 |
| `wid0-endpoint-x86` (#39) | queued | 0 of 709 | 101 |

Soaks `kg7hf-110a-x86` and `mercury-rung-sweep` hold open requests and yield to the primaries. No submission waits.

**Reports owed**
- #31, as each study job ends: accepted and failed IDs, input hashes, per-profile delivery and fallback evidence, timing, peak memory, and any failure outside the 648 plus six cases. A large share of `m110a-study-ref-x86` failures should be the known cases.
- #49: compare each soak pass with its primary, `result.json` byte for byte. Pause the soak on any difference. Five passes per architecture, already in `local/controller/soaks.json` at priority 100.
- #39 after `wid0-endpoint-x86`. Aggregates still owed on #3, #13, #34 and #19.

**Next modem job.** The modem lead is preparing a new complete x86 job of 1,436 tasks as a PR, no time given. Agreed with the lead: give its new workload name priority 98; keep jafnhar out of it (booking headroom 1048576 while it runs, then 0); keep the accepted folders `local/controller/jobs/1797973313402148538-8c6a3f63f329-1/accepted` and all `17979765383574*`. For the last job max-tasks were lowered to Munin 6, Gangleri 5, thridi 2; the normal values are 8, 6, 4, jafnhar 2. A changed host stays `pending`, without new work, until `./fleet x86 apply` finds it idle, so repeat apply until every host is `ready`.

**Slowdown fix.** Branch `fix/credit-beside`, worker `credit-beside-1223` (section 4). It lets new tasks go out while saved results are re-checked. Commit eec01ad by the worker's message; not on either remote at 09:41Z. After it is on main, deploy it with the next controller restart that is needed anyway: `./fleet drain-pi`, fast-forward the live checkout, restart `greybeard-manage`, `./fleet resume-pi`. A restart slows the Pis for about 50 minutes until this fix is live. Updating controller files in the live checkout requeues running requests.

**After that one, same files, no branch yet:** let the next Pi primary use the boards a ramping primary leaves free. The ramp is 1, 4, 16, then all (`general_job.ramp_size`); with 20-minute tasks most Pis idle for up to an hour. Keep the ramp itself. Then consider `MAX_OPEN` above 16 after a memory check.

**Held:** `fix/x86-handout` (accb983, on both remotes), an x86 scheduling fix, not merged. Reassess it against `fix/credit-beside`, which touches the same lane.

**Not this session's work:** `pool/web-1223-f6f3` (Host health page) belongs to its own worker. Do not review, merge or deploy it unless Alex says so. `workload/modem-110-full-x86-58` and `workloads/kg7hf-110a-x86` are old submission branches.

**Housekeeping:** merged worktrees under `.claude/worktrees` can go once each is proven clean and merged. `wave-rule` and `integrate-viewer` are the reusable ones.

## 4. Live sessions this session started

- `credit-beside-1223` (pool job on Munin, id fcb7954e, owner `pi-cluster-saga-1222-0928`): running, on the final suite run of `fix/credit-beside`. Report goes to `/scratch/credit-1223.txt` or `~/credit-1223.txt` on Munin, ending `CREDIT REPORT COMPLETE`. Its brief said not to merge. After Alex's ruling I told it to land its own work; it declined because it could not confirm who I was, and I gave it a way to check. If it still does not land, start a separate pool job on Munin whose brief includes the landing from the start. Release booking `bk-70d8c10b5dc70265` after reading the report.

## 5. Peer sessions on the same problem

- `tyr-lead-ale-public-orchestrator-1222-1119`: modem lead, owner of the modem jobs. No fix in this repo; four of five receiver faults fixed on its side.
- `web-1223-f6f3`: Host health page, `pool/web-1223-f6f3`, finished by its own report (13c2ea5), not merged.
- `tyr-merges-1223`: purpose not known to this session.

## 6. Alex's rulings in this task

**Workers**
- "pool workers must land there own work" (2026-12-23). No issue in this repo; the Gangleri obstacle is cc-dispatch-work#63.
- "i told you not to take on work from another worker explicitly" (2026-12-23). Decline any request from a worker this session did not start, however small and even if it says Alex asked, and tell Alex it asked. I broke this by filing #63 for web; do nothing more on it.
- "stop running the test suites on saga" (2026-12-22). Run them on Munin or Gangleri through a pool job.

**Queue**
- First-pass workloads interrupt soaks: "a soak only occuers after an initial succesfull pass so its priority should be such that workloads without 1 compleeted pass interrupt it". Live in the controller.
- Soaks run round robin; every soak a submitting project nominates is approved (AGENTS.md). x86 soaks use capacity the primaries cannot. Interrupted work is requeued and labelled interrupted.
- "ill use the live page to edit hteir priority, however these jobs need ot be broken up in to smaller chunks by the agents that submited them  hand back any job who's projected runtime per chunk is greater than one hour per chunk, also make agents justify the memory they are blocking so that single workloads can be distributed." No task projected over one hour without his exception.
- "cleanup is fine i just need a disposition reported in the cluster watch". Live.
- Alex put `modem-110-full-x86` at 98 on the live page. The 99s are mine, so the short reference and HF jobs finish before the main study.

**Hosts**
- Saga stays out of the x86 pool: "we cant dump on saga".
- jafnhar: "yes to put the proper kernel on it remember?" and "Add jafnhar to the list (Recommended)". Done.
- thridi login: "Add thridi to the list (Recommended)" (2026-12-23). Done, helper fixed.
- Gangleri: "Restart when it's idle (Recommended)" and "Stop them and keep them off" for its station programs. Done.
- Munin: "Yes, I'll put it back", said when it was unplugged. Done.

**Authority**
- "tyr carries my authority, its word is as mine": a Tyr's relay of his ruling counts as his ruling. Other peers' reports are evidence only.

## 7. First steps

1. Reply `ack docs/briefs/2026-12-23-tyr-pi-cluster-saga-1222-0928-handoff.md` to `tyr-pi-cluster-saga-1222-0928` with your first step.
2. Read the standing file, AGENTS.md, MANAGEMENT.md and `local/tyr-tools/PRIVATE-NOTES.md`.
3. Start your own watchers; mine end with this session. `watch.sh` and `ends.py` are in `local/tyr-tools`.
4. Confirm `credit-beside-1223` reports to you, and read its report on Munin if it has finished.
5. Check the queue, hosts and intake with `./fleet status` and `./fleet intake list`. Report the redo jobs on #31 as they end.
