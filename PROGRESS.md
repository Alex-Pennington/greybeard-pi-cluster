# Progress

## 2026-12-23

Session `tyr-pi-cluster-saga-1222-0928` (coordinator). Handed off to `tyr-pi-cluster-saga-1223-0943`, which acknowledged `docs/briefs/2026-12-23-tyr-pi-cluster-saga-1222-0928-handoff.md` and confirmed that it reads the live controller on Saga.

**Changed today**

- `provision/dispatch.cfg`: a shorter Ansible poll for general waves.
- Known failures: tasks that failed in an earlier request do not count towards the stop rule and are planned last.
- Pi lane: one ssh connection per board and wave, and receipts count sooner.
- `provision/registry.json`, `provision/ci_bundle.py`, `viewer/server.py`: the reference redo jobs of PR #48 and PR #52.
- Live settings, not in Git: HF phase 2 soaks for both architectures, priorities of the short jobs, x86 slots at Munin 8, Gangleri 6, thridi 4, jafnhar 2.
- 57 clean, merged worktrees and their branches removed.

**Verified**

- `python3 -B -m unittest discover -s provision` on a pool host at the deployed controller code: 1640 tests OK, 11 skipped.
- PR #48 and #52: both ZIPs and manifests of each rebuilt, `cmp` and `sha256sum` equal to the declared pins.
- HF phase 2 (#49): 512 of 512 results byte-identical between ARM64 and x86_64.
- `./fleet status` at 09:44Z: 72 boards ready, 8 held, 0 offline; Munin, Gangleri, thridi and jafnhar ready. `./fleet intake list`: nothing pending, no failures.
- No test suite ran for the registrations of PR #52.

**Next**

- Results of the M110A study jobs on #31; soak comparisons on #49; `wid0-endpoint-x86` on #39.
- `fix/credit-beside`: its worker lands it, then it goes live at the next controller restart.
- Pi boards left free by a ramping job: no issue filed, described in section 3 of the brief.
- Worktrees `final-review`, `pi-throughput` and `x86-requeue-credit`: removal stopped on `Permission denied`, partly deleted. Their commits are on main.

**Sessions started, from the ownership ledger** (stop a running one with `claude stop <job-id>` on its host)

| Session | Job | Host | State |
|---|---|---|---|
| `tyr-pi-cluster-saga-1223-0943` | f3e2a558 | munin | running, successor |
| `credit-beside-1223` | fcb7954e | munin | running, reports to the successor |
| `suite-gap-1223` | c36f8d24 | gangleri | finished |
| `pi-gap-1223` | f34c5073 | gangleri | finished |
| `suite-known-1223` | 30f73172 | gangleri | finished |
| `known-fail-1223` | 2e796c32 | gangleri | finished |

Thirteen more from 2026-12-22 are finished: `codex-gangleri-cooling`, `codex-booking-renew`, `codex-review-restart`, `codex-restart-fixes`, `codex-whole-failed`, `codex-wave-rule`, `suite-restart`, `suite-wave`, `suite-wave2`, `suite-viewer`, `suite-pi`, `suite-chat`, `suite-poll`, each with the suffix `-1222`.

**Tokens** (`weekly-tokens.py` from 2026-12-22T09:28Z): coordinator 789 requests, 179,480,439 tokens, peak context 366,836, 7 compactions. Its 17 listed workers: 670 requests, 116,082,486 tokens, highest peak 366,487, 3 compactions.

## 2026-12-22

Session `pi-gap-1223` (worker), branch `pool/pi-gap-1223`, also pushed as `fix/pi-gap`.

**Changed**

- `provision/manage.py`: the SSH sessions of one general play share one connection per board, in a private folder per play that is emptied however the play ends. `audit` splits one saved file into the per-board files.
- `provision/general_flow.py`: a receipt counts once the play's log shows its last step done for that board; the 10 s age is the fallback.
- `provision/verify.yml`: one local write per wave instead of one per board.
- `provision/test_ssh_share.py` (new, 16 tests), `provision/test_general_flow.py` (3 new tests), `MANAGEMENT.md`, `ENGINEERING_LOG.md`.

**Verified**

- `nice python3 -B -m unittest discover -s provision`, with `GREYBEARD_ANSIBLE` set to ansible-core 2.20.12: `Ran 1640 tests in 319.691s / OK (skipped=7)`.
- 24 mutations of the new conditions: each fails at least one test.
- Loopback timing, 12 boards: general play 12.6 to 4.8 CPU s, audit 8.1 to 2.7 CPU s.

**Not verified**: the gain on real boards and on the controller.

**Next** (no issue numbers: `gh` is not installed on this host)

- Check how often 16 waves are open on the controller, then consider a higher `MAX_OPEN` (`provision/general_flow.py`).
- At rollout, account for running and queued requests: their pin inputs change.

## 2026-12-22

Session `window-chat-panel-1222-b696` (worker), branch `pool/window-chat-panel-1222-b696`.

**Changed**

- `viewer/chat.js` (new): the panel where Alex talks to Tyr, in `<section id="chat">`, first on the Dispatch tab. It works on the signed-in page only and shows a link on the open page. It long-polls greybeard-dispatch's chat service under `../chat/` while the tab is visible, sends each message under one uuid, shows a waiting question until it closes, and keeps drafts and unfinished answers in `sessionStorage`.
- `viewer/index.html`, `viewer/style.css`: its markup and styles. `viewer/server.py`: `/chat.js` in `ASSETS`, nothing else.
- `viewer/layout_check.py`: `--chat conversation|question|asleep`, with a stand-in for the chat service.
- `viewer/test_chat_panel.py` (new, 35 tests); `viewer/test_app_pages.py`: the test that the section is empty is removed.

**Verified**

- `python3 -B -m unittest discover -s viewer -p FILE`, one process for each of the 30 `viewer/test_*.py` files: 674 tests, 624 pass, 49 skipped, 1 error. The error is `test_public_feed_v6.py` `test_save_and_decode_round_trip_a_v6_file`, which needs a `.tmp` folder at the repository root that a fresh clone lacks. It fails the same way without this change.
- `node --check viewer/chat.js`: exit 0.
- `layout_check.py --chat STATE` serves the page's script and each sample state (checked with `curl`).

**Not verified**: the look in a browser at any width, the panel against the real chat service, a phone, the signed-in route.

**Next** (no issue numbers: `gh` is not installed on this host)

- `viewer/test_public_feed_v6.py:296` should use the default temporary folder.
- greybeard-dispatch `window_chat.py`: `events` ends a long poll for an event, not for a change of state alone, so the panel polls at 2 s or 5 s while a change is due. The two "asleep" cases can be told from other `down` states only by the wording of `reason`; a field for it would be safer.
- A question that arrives while the Dispatch tab is hidden is noticed only when the tab is shown again, because the panel polls only while visible.

## 2026-12-22

Session `viewer-host-tab-1222-a17d` (worker), branch `pool/viewer-host-tab-1222-a17d`.

**Changed**

- `viewer/index.html`, `viewer/app.js`, `viewer/style.css`: the Cluster tab becomes **Cluster watch** (tiles, Needs a look, lanes, Soak queue, Runs) and a new **Host health** tab next to it holds Throughput, Hardware, Fleet availability, x86 workers, Wave history and the old-look Worker health. The old-look job panel, Recent jobs and older soak table are about jobs and stay on Cluster watch beside their counterparts (lanes, Runs, Soak queue). `/` and `#cluster` still open Cluster watch on both pages; `#host` opens Host health; an anchor to a section (`#x86`) opens the tab that holds it, also when a link on the page changes the address. `/api/hosts` is fetched on Host health only. Without `app.js` both tabs' sections show together, as the one tab did. The tab buttons may wrap rather than widen the page.
- `viewer/runs.js`: in Needs a look, held boards link to `#host` and an unavailable x86 status to `#x86`. Before this, no item linked into the page.
- `viewer/chat.js`: while the panel is not visible (another tab, or the browser tab in the background), the signed-in page asks `../chat/state` once a minute and marks or clears the Dispatch button and the title through the existing question drawing. After a 401 or an error it waits 2, 4, 8, then 10 minutes. Opening the Dispatch tab cancels the check and the long poll takes over.
- `viewer/layout_check.py`: prints each tab's address; Cluster watch and Host health show made-up runs (request records in its scratch pool), boards, throughput, waves and x86 hosts.
- `viewer/test_app_tabs.py` (new, 10 tests); `viewer/test_chat_panel.py`: 6 new tests, the visibility test updated for the check; `viewer/README.md`.

**Verified**

- `TMPDIR=$CLAUDE_JOB_DIR/tmp python3 -B -m unittest MODULE`, one process for each of the 31 `viewer/test_*.py` modules, with an empty `.tmp/` at the repository root for `test_public_feed_v6`: 693 tests, all modules exit 0, 48 skipped (`test_feed_contract`).
- The new tests failed before the change (10 of 10 tab tests that test new behaviour, 6 chat tests); two mutations of `chat.js` (no back-off, no abort on opening Dispatch) each fail the chat tests.
- `node --check` on `app.js`, `chat.js`, `runs.js`: exit 0.
- `layout_check.py --port 8796` serves sample `/api/status` and `/api/runs` that `app.js` and `runs.js` draw under node without an error (lanes, four runs, job panel).

**Not verified**: the look in a browser at any width, including that the four buttons fit at 390 px (estimated from the CSS only); the check against the real chat service; background-tab timer throttling in real browsers.

**Next** (not filed: left to the coordinator)

- `viewer/test_public_feed_v6.py:296` should use the default temporary folder; it needs a `.tmp/` at the repository root.
- Host health is drawn by both `app.js` (fleet, x86, waves, health) and `runs.js` (throughput, hardware); `runs.js` keeps polling on Host health for those two panels.

## 2026-12-23

Session `known-fail-1223` (worker), branch `fix/known-failures` (also pushed as `pool/known-fail-1223`).

**Changed**

- `provision/stow.py`: `credit` writes the tasks that failed in the request's sources to `known` in the attempt folder, once, before the first dispatch (`failures`, `known`).
- `provision/general_job.py`, `general_flow.py`, `x86_lane.py`: known tasks are planned last, and their failures count in neither the streak, the whole-wave rule nor the systemic stop. They keep their three attempts.
- Tests in `test_stow.py`, `test_general_flow.py`, `test_task_failures.py`, `test_x86_lane.py`, `test_x86_unsuited.py`. `MANAGEMENT.md` and `ENGINEERING_LOG.md` describe the rule.

**Verified**

- `nice python3 -B -m unittest discover -s provision`: 1,621 tests, OK, 7 skipped, exit 0.
- 29 mutations of the new conditions, each caught by a named test.
- Both worker digests equal those of `main`.

**Not verified**: the live controller, a board or an x86 host.

**Next** (no issue numbers: `gh` is not installed on this host)

- `general_job.submit` calls `systemic` before the Pi flow starts without the count of verified results, which the flow itself passes. A restart can therefore stop a request on new failures that the flow tolerated.
- The single-wave Pi path (`general_job.wave`, used only without the manager's live view) keeps the old order and whole-wave rule.

## 2026-12-23

Session `web-1223-f6f3` (worker), branch `pool/web-1223-f6f3`. Not merged and not live.

**Changed**

- `viewer/board_health.py`, `viewer/server.py`, `viewer/host_usage.py`: `/api/boards` and `/api/boards/NAME` give each host's state, reason, readings and last 24 h.
- `viewer/health.js`, `index.html`, `style.css`: Host health lists the hosts that need attention, one row per x86 host, a sortable and searchable Pi table, and details of any host. The older panels show only until `/api/boards` answers. Throughput and Wave history are on Cluster watch.
- `viewer/layout_check.py`, `viewer/README.md`, `ENGINEERING_LOG.md`, tests, and the approved design in `docs/mockups/host-health.html`.

**Verified**

- `python3 -B -m unittest MODULE` in `viewer/` for each of the 32 modules: 728 tests, all exit 0, 49 skipped.
- `node --check` on `health.js` and `runs.js`, `git diff --check`: exit 0.
- 40 mutations of the finished page: 38 caught. One survivor is equivalent; the other is caught by a test added since.

**Not verified**: any browser, the live controller, real boards, and whether the signed-in route passes `/api/boards`.

**Next**

- Go live, approved by Alex on 2026-12-23. Merge the branch into `main`, update the checkout that `greybeard-viewer.service` runs from, restart only that service, and check Host health with real data on the open and the signed-in page. This needs a host that can push `main` and run commands on Saga. Gangleri cannot: Alex-Pennington/cc-dispatch-work#63.

## 2026-12-23

Session `host-health-fix-1223` (worker), branch `pool/host-health-fix-1223`. Review fixes for PR #53. Not merged and not live.

**Changed**

- `viewer/server.py`: `hold_reason` takes the board name and follows `manage.state()`. A power-hold file counts only on a board that is not tolerated, and power is judged by `tolerance.admit()`. `/api/status` keys and the public feed schema are unchanged.
- `viewer/board_health.py`: a power hold with the firmware history bit but no voltage drop in this boot's log says its evidence is incomplete and that it will not return by itself. A held run reaching back to the window's start has no `since`. Swap recovery and `swap-off` drains read as automatic, and the drain text is never shown. Power holds carry `why_group`.
- `viewer/health.js`: both requests are given up after 8 s, the stale notice shows, polling goes on, and power holds of one kind group together. `viewer/runs.js`: the held item no longer promises readmission after five minutes.
- `viewer/README.md`, `ENGINEERING_LOG.md` (two added lines on the 2026-12-23 Host health entry), tests in `test_server.py`, `test_board_health.py` and `test_app_tabs.py`.

**Verified**

- `nice python3 -B -m unittest MODULE` in `viewer/` for each of the 32 modules, with `TMPDIR` in the checkout: 738 tests. All exit 0 apart from one timing test, and 48 are skipped (`test_feed_contract`). `test_snapshot_cost` `RunViewCost.test_a_warm_run_view_build_stays_inside_its_budget` failed in 2 of 4 runs (cold `/api/runs` build 43 s against 30 s) with the host load average near 29. It times `runs_snapshot()`, which this branch does not change.
- `node --check health.js runs.js` and `git diff --check`: exit 0.

**Not verified**: any browser, the live controller, real boards.

**Next** (no issues filed: the brief allowed contact with no other host)

- Merge after review, then take it live with the Host health go-live.
- Temperature and memory hold reasons embed each board's figure, so those holds still group only on an identical figure.
- An operator-run `clear-swap` writes the same drain text as swap recovery, so its drain also reads as automatic.
- `RunViewCost` cold-build budget is flaky under host load.

## 2026-12-23

Session `tyr-pi-cluster-orchestrator-1223-1001` (coordinator). Host health (PR #53) is merged and live. This replaces "Not merged and not live" in the `web-1223-f6f3` entry above.

**Changed**

- PR #53 with its review fixes is on `main`. The live checkout is updated and only `greybeard-viewer.service` was restarted; `greybeard-manage` kept its process.
- Fixed before the merge: hold reasons follow power tolerance, a power hold that cannot end says so, a hung request shows as old data, unknown starts never read "0 s", swap drains read as automatic, the x86 memory chart is in GiB.

**Verified**

- `python3 -B -m unittest MODULE` for each viewer module on Munin, final version: 739 run, 48 skipped, 1 failure, `test_snapshot_cost` (time budget, busy host; it passed on Gangleri before the fixes, which do not touch the code it times).
- `python3 -B -m unittest discover -s provision` on Gangleri: 1,640 tests, OK, 11 skipped. No `provision/` file changed.
- Live, Chromium on Munin at 1400 and 390 px, open page: real data, no console error, no sideways overflow. `/api/boards` agrees with `./fleet status`: 72 ready, 8 held.
- The viewer's signed-in socket answers `/`, `/health.js`, `/api/boards` and `/api/boards/NAME` with 200, and the nginx prefix rule covers them. A real sign-in in a browser was not tried.

**Next**

- Seven boards are held for power and cannot return by themselves: #10.
- Cosmetic, not fixed: 24 h column headings sit left of their graphics, the wide Throughput chart has empty sides, "Pi boards" wraps on a phone.

**Sessions started** (pool jobs, all finished, bookings released; nothing to stop)

- `host-health-check-1223`, 9640cf78, Gangleri.
- `host-health-fix-1223`, 10a953fe, Munin.
- `host-health-final-1223`, aff7d363, Munin.

**Tokens** (`weekly-tokens.py`, before the wrap): 33 requests, 5.56 M cache read, 0.26 M cache write, 28 k output, peak context 237 k, no compaction. One subagent (review): 9 requests, 0.81 M cache read, 0.15 M cache write, 16 k output, peak 153 k. Pool jobs on other hosts are not counted.

## 2026-12-23

Session `credit-beside-1223` (pool worker). Saved receipts are re-checked beside dispatch, in both lanes.

**Changed**

- `stow.beside` runs each 10 s crediting slice (`stow.credit`, unchanged checks and write order) in a thread of its own. The Pi flow and the x86 step read the verdicts from `credit` and `carried` and never wait for a slice. The first look fixes the candidates and `known` before anything is planned.
- One slice runs at a time in the manager, so at most one crediting verifier. No crediting receipt starts while a lane judges landed receipts (`stow.landing`, around the flow's land and finish and the x86 `judge`).
- An operator stop ends a slice before its next receipt. A drain, an error, the end of a request (`release_general`) and a publish halt it and wait for it.
- Files: `provision/stow.py`, `general_flow.py`, `spool.py`, `x86_lane.py`, `test_credit_dispatch.py` (25 new tests), `ENGINEERING_LOG.md`, `MANAGEMENT.md`. Worker digests and policy files unchanged.
- Merged to `main` at Alex's instruction.

**Verified**

- `nice python3 -B -m unittest discover -s provision` on this host, before merging main: 1665 tests, OK, 4 skipped. After merging main: 1665 tests, 2 failures under load ~30. `test_x86_bundle` passed when rerun alone. `test_general_flow` `Faults.test_a_storage_shortage_waits_for_the_waves_in_flight` is a timing flake already on main: 6 of 20 runs failed on unchanged `main`, 7 of 20 here.
- 15 single mutations of the new conditions, each caught by a named test in `test_credit_dispatch`; one (error raised only once) only by a hang to the 300 s timeout.
- Offline harness at a tenth of Saga's times, not the cluster: Pi boards busy while crediting 2.5 % before, 63.5 % after; x86 pass while crediting about 1.3 s before, 0.3 s after. Full figures in `/scratch/credit-1223.txt`.

**Next**

- Goes live at the next controller restart. The changed files are request pin inputs, so running general requests requeue then and resume by crediting.
- `Faults.test_a_storage_shortage_waits_for_the_waves_in_flight` fails under host load on `main` as well: #56.

## 2026-12-23

Session `carried-lock-1223` (pool worker), branch `fix/carried-lock`.

- `provision/stow.py`: `stow.recording(root)` is one lock per attempt folder. `stow.credit`'s save, `x86_lane.inherit`, `x86_lane.progress` and `general_flow.Flow.progress` each hold it from their read of `carried` or `progress` to their write, and merge what is on disk under it. The write order `carried`, `credit`, `progress` is unchanged.
- `provision/test_credit_dispatch.py`: six interleaving tests, both orders, driven by events. With the lock mutated out all six fail.
- `provision/test_general_flow.py`: the storage shortage test holds its first wave until a second one has asked for storage (#56).

Verified on a pool host, offline:

- `nice python3 -B -m unittest discover -s provision`, run as five disjoint `-p` patterns covering all 51 modules: 1,671 tests, no failure, 11 skipped.
- `nice python3 -B -m unittest discover -s viewer`: 739 tests, no failure, 49 skipped.
- `test_a_storage_shortage_waits_for_the_waves_in_flight` alone, 20 times under `nice`: 20 passes.

Next:

- The coordinator merges the branch, then closes #56. Not run on the controller.
- Open, not filed as an issue because `gh` is not on this host: `stow.recheck` links a receipt into `accepted/` at once, and `carried` lists it only when the slice saves (up to 10 s later). An x86 step in between counts it as run by this build in `general_job.plan_wave` (`len(set(accepted) - set(carried))`), so the ramp can briefly be too large. Leaving the keys in `stow.awaiting` out of that count would fix it.

## 2026-12-23

Session `tyr-pi-cluster-saga-1223-0943` (Tyr, pool coordinator on Munin), launched 09:43Z. Took the cluster queue and soaks from `tyr-pi-cluster-saga-1222-0928`; handed the workload to the cloud session "Greybeard workload PR review" on Alex's word and stood by for it; ended on Alex's `pool-finish`.

**What changed**

- Merged and registered, each with an independent review before registration: PR #54 `hf-phase3-arm64` and `-x86`; PR #57 `modem-turbo-compare-x86` (own rebuild, byte-identical); PR #58 `modem-110-full-x86-3` (own rebuild, byte-identical); PR #59 `hf-phase4-arm64` and `-x86`. Each has its entry in `provision/registry.json` and `GENERAL_ISSUES` in `viewer/server.py`, and is queued (priority 98 for #58, 99 for the others).
- Merged `fix/credit-beside` (landed by its worker on Alex's "merge") and `fix/carried-lock` (merged here on Alex's "Tyr merges it now"; closes #56). Deployed both to the controller in one restart: `./fleet drain-pi`, fast-forward of the live checkout, restart `greybeard-manage`, `./fleet resume-pi`. Pi gap median 22.8 s after, 50 to 56 s before.
- Reports posted: #31 for `m110a-study-ref-fix-arm64`, `-six-arm64`, `-six-x86`, `-fix-x86`; PR #54 for Phase 3 (both architectures agree on all 726 records); PR #57 for the turbo compare job; PR #58 for the smoke and the exit-1 conformance failures; PR #59 for registration.
- Wrote `docs/briefs/2026-12-23-tyr-pi-cluster-saga-1223-0943-handoff.md` for the cloud session.

**Verified**

- `python3 -B -c "...general_job.load_registry(open('provision/registry.json','rb').read())"`: exit 0, 28 entries.
- `python3 -B provision/general_job.py check workloads/mars-suite/JOB/job.yaml` for `hf-phase3-arm64`, `hf-phase3-x86`, `hf-phase4-arm64`, `hf-phase4-x86`, `modem-turbo-compare-x86`, `modem-110-full-x86-3`: exit 0 each.
- `python3 -B -c "import ast; ast.parse(open('viewer/server.py').read())"`: exit 0.
- No test suite run by this session; the two merged fixes ran 1,665 and 1,671 tests on pool hosts (see their entries).
- Tokens: not recorded. `weekly-tokens.py` exists only on Saga, this session's transcript is on Munin, and the script's output (11 sessions) holds no entry for it.

**Left running on Saga when this session ends**

- `modem-110-full-x86-3`: running, 114 of 1,436 accepted at 13:55Z. The posting loop for its exit-1 failures ran from this clone's job directory and ends with it. jafnhar's booking headroom is 1,048,576 MiB for this job: `./fleet x86 set x86-jafnhar --booking-headroom auto` when it ends. `110B-C-3200VL-poor/d1c1` (14,592 MiB) cannot place until bookings free room on Munin or Gangleri. Keep `1797973313402148538-8c6a3f63f329-1/accepted` and every `17979765383574*` folder.
- `hf-phase4-arm64`, `hf-phase4-x86`: running; aggregate report after both end (`analyse.py` with the pinned `verify.py`, run privately).
- `m110a-study-ref-x86`, `m110a-study-arm64`, `m110a-study-x86`: report each on #31 when it ends. `wid0-endpoint-x86` (#39) queued.
- Follow-up not filed (burn-down rule): the x86 ramp can briefly count a receipt a slice has linked before it is saved in `carried`.
- `fix/x86-handout` held, not reassessed.
- Handoff to the cloud session was sent twice and not acknowledged. The brief is on `main`.

**Sessions started today**

- `credit-beside-1223` (pool job fcb7954e, started by the predecessor, coordinated here): finished, branch merged. Already stopped.
- `carried-lock-1223` (pool job 275a1d91, Gangleri): finished, branch merged. Already stopped.
- Review helpers (subagents of this session, one each for PR #54, #57, #58, #59 and the credit-beside diff): finished.

## 2026-12-23 — pool job end-reports-fix-1223 (worker for tyr-pi-cluster-orchestrator-1223-1405)

**What changed**

- `provision/endreport.py`: the end-report question goes on the workload's own issue, after its end comment. Only requests without an issue number are asked about on the desk's home thread, where the open-pull-request check now applies to that question alone. A round of questions starts at most once an hour over all threads and makes one comment per thread. Each question has its own record (status, tries, marker, ids, thread tried), so a failing thread delays no other. State VERSION 2; `status` lists pending questions.
- `provision/desk.py`: `prompt_for` step 3 starts the home-thread link notice with `From Tyr:`, with the reason, because `Tyr:` closes every earlier question in a thread.
- `provision/test_endreport.py`, `provision/test_desk.py`: tests for both-direction answers on a shared thread, the `From Tyr:` notice, two issues in one round, a failing thread, home routing, crash recovery per thread and the hourly round.
- `MANAGEMENT.md`: "Cloud desk" and "End reports" corrected, including "Writing the detailed end report" steps 7 and 8.

**Verified** (in `provision/`, on munin)

- `python3 -B -m unittest test_endreport`: 49 tests OK
- `python3 -B -m unittest test_desk`: 58 tests OK
- `python3 -B -m unittest test_intake`: 27 tests OK
- `python3 -B -m unittest test_autoqueue`: 62 tests OK
- With every question forced onto the home thread, the new tests (a) and (b) fail at the open-question check.

**Next**

- Requests without an issue still share the home thread with the cloud session, so the defect remains for them. Fixing it needs `desk.open_questions` to tell askers apart. Not filed: the pool clone has no GitHub remote; the coordinator decides.
- `provision/systemd/greybeard-endreport.service.in` comments are stale ("13 gh calls", "home thread"); the worst case is now 19 calls and `TimeoutStartSec=2400` still covers it. Outside this job's paths.
- Nothing is installed and nothing was posted to GitHub.

## 2026-12-23

Session `tyr-pi-cluster-orchestrator-1223-1405` (Tyr, on Saga), launched 14:05Z. Task from Alex: make contact with the cloud worker and set up a way to help it that does not involve him; later, "make the reporting survive this session closing too".

**What changed**

- Channel to the cloud session "Greybeard workload PR review": comments on the desk pull request, now #64. The rules are in MANAGEMENT.md, "Cloud desk".
- `provision/desk.py` and `greybeard-desk.timer`: start one Tyr for a `Question for Tyr:` that is unanswered for 10 minutes, and relay each `CLOUD REVIEW: CHANGES NEEDED` to the desk pull request without a session.
- `provision/autoqueue.py` and `greybeard-autoqueue.timer` (written by the cloud session, PRs #60 and #63): reviewed, merged, installed.
- `provision/endreport.py` and `greybeard-endreport.timer`: post the end of each non-soak request on its workload's issue, then ask there for the detailed report. `./fleet reports status`.
- `x86-jafnhar` booking headroom back to 0 after the 110 pass.
- Reports posted: `modem-110-full-x86-3` on #58 (1,436 accepted, 12 exit 1); both `hf-phase4` lanes on #59 (guarded policy does not meet its promotion criteria).

**Verified**

- On Munin at the merged tree, `python3 -B test_NAME.py` in `provision/`: `endreport` 49, `desk` 58, `intake` 27, `autoqueue` 62, all pass.
- Dry run of `endreport.poll` on the real ledger with posts printed: counts for `modem-110-full-x86-3` equal a separate count; a second poll posts nothing.
- `systemctl --user show greybeard-endreport.service -p Result -p ExecMainStatus`: `success`, 0. First poll: 52 requests as baseline, nothing posted.
- `loginctl show-user rayven -p Linger`: `yes`, so the user timers run without a login.
- `./fleet autoqueue check` after the deploy: `current`.

**Not proven**

- No real ticket has gone through the autoqueue: CI download, verifier cases, enqueue and comments have run only in tests.
- No real review relay, end comment or end-report question has been posted yet. The desk has started a session for a real question once, as a deliberate test.

**Next**

- Watch the first of each of those. `./fleet autoqueue status`, `./fleet desk status`, `./fleet reports status`.
- Detailed reports still owed when the requests end: `m110a-study-ref-x86`, `m110a-study-arm64`, `m110a-study-x86` on #31; `wid0-endpoint-x86`. `GENERAL_ISSUES` sends the last one to #37, the submission; its execution issue is #39, so link the report there too.
- A request without a `GENERAL_ISSUES` entry shares the desk pull request with the cloud session, where one `Tyr:` closes every earlier question. The cloud session adds the entry at registration.
- `intake.py` does not know the end-report footer, so an end comment on an open thread shows under "Needs a look".
- One failed `hf-phase4-x86` attempt was redone and accepted; its cause is not examined.
- No issue filed for these (burn-down rule).

**Sessions started today**

- `tyr-pi-cluster-desk-1223-1431` (6aea9274, Saga, started by the desk timer as the test): finished.
- `cloud-desk-1223` (1b08b363, Munin), `cloud-desk-fix-1223` (f3019dab, Munin), `review2-pr60-1223` (ca6ef46b, Gangleri), `suite-pr60-1223` (b4e21198, Gangleri), `suite-pr63-1223` (7f44c989, Gangleri), `desk-relay-1223` (b5a96675, Gangleri), `desk-relay-fix-1223` (f2e38b2b, Munin), `end-reports-1223` (2a65dce0, Gangleri): finished.
- `end-reports-fix-1223` (925d4fb8, Munin): work finished and merged; listed as blocked because it could not message this session. `claude stop 925d4fb8` on Munin.
- `review-pr60-1223` (bb492e5a, Munin): review finished; listed as blocked on pruning its scratch worktrees. `claude stop bb492e5a` on Munin after they are pruned.

**Tokens** (`weekly-tokens.py 2026-12-23T14:05:00Z`, exit 0; the session has two transcripts)

- First: 146 requests, 344 input, 518,391 cache write, 33,461,667 cache read, 115,056 output, peak context 360,932, 1 compaction.
- Second, up to this entry: 58 requests, 77 input, 396,538 cache write, 4,916,577 cache read, 34,307 output, peak context 238,082, 1 compaction.
- Workers: none listed by the script; the pool workers' transcripts are on Munin and Gangleri.

## 2026-12-23

**tyr-hanging-1223.** A closed pool job (`finished[].closed` in the Sindri status file) no longer hangs on the Dispatch tab, and Finished words it "did not finish, closed". A job with a recorded problem still hangs. Viewer restarted on this code. Verified on Munin: `python3 -B -m unittest` in `viewer/`, 742 ran, OK, 48 skipped. Next: nothing open here; the full record is in cc-dispatch-work `PROGRESS.md`, same date and session.

## 2026-12-24

Session `tyr-pi-cluster-orchestrator-1223-1405` (Tyr, on Saga). Adds to its 2026-12-23 entry: each path listed there under "Not proven" has now run for real.

**What changed**

- Autoqueue: `mars-suite/receiver-timing-arm64` went through after a hand-made checkout update (#67 adds a CI workflow); `mars-suite/receiver-timing-x86` went through with no manual step, checkout update included. No running request was interrupted by the `registry.json` changes.
- Both jobs set to priority 99, ahead of the `m110a-study` requests. `m110a-study-arm64` paused and resumed.
- End-report timer: posted the end of both jobs and asked for both detailed reports on #67. A live Tyr answered; the desk starting a session for such a question is not yet seen.
- Desk timer: relayed the review of #70 to the desk pull request, now #69.
- Detailed reports for both jobs posted on #67.

**Verified**

- `python3 -I workloads/mars-suite/receiver-timing/summarize.py ACCEPTED_DIR` for both requests; a separate count of the receipts equals the timer's comments (176 and 84 accepted, all exit 0).
- `./fleet desk status`: the relay is `sent`, `relays_failed` empty. `./fleet reports status`: 2 reported, none waiting.

**Next**

- Detailed reports still owed when they end: `m110a-study-ref-x86`, `m110a-study-arm64`, `m110a-study-x86` (#31), `wid0-endpoint-x86` (#37, link on #39). The timers ask for them.
- No issue filed, no session started since the earlier entry.

## 2026-12-24

Session `tyr-pi-cluster-desk-1224-0304` (Tyr, on Saga, started by the desk timer).

**What changed**

- Detailed end reports for `mars-suite/recording-decode-arm64` and `mars-suite/recording-decode-x86` (the repaired bundle) posted on [#71](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/71#issuecomment-8018527368), with a notice on #69. Only this file changes in the repository.

**Verified**

- `python3 -I workloads/mars-suite/recording-decode/summarize.py ACCEPTED_DIR` for both requests, exit 0: 99 modes and 396 of 396 bursts each, no wrong, missing or extra bit.
- A separate count of the receipts: 99 accepted each, all exit 0, none unreadable. Input hashes and received bits are equal on both kinds of node in 198 of 198 segments.

**Next**

- The README of `recording-decode-x86` still says that its bundle has not run on a cluster host. Correct it with the next change to that folder. No issue filed (burn-down rule).
- Not examined: why `75L` reads 179 MiB in an x86 slot and 235 MiB on a hosted runner.

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-24T03:00:00Z`, exit 0, up to this entry): 11 requests, 22 input, 109,598 cache write, 910,559 cache read, 11,224 output, peak context 120,247, no compaction, no workers.

## 2026-12-24

Session `tyr-x86-load-1224` (Tyr, on Saga). Task: raise the CPU use of the x86 hosts.

**What changed**

- Live: x86 tasks can be packed by measured CPU, up to two per CPU ([CPU packing](MANAGEMENT.md#x86-cpu-packing)). It does nothing at the present caps: Gangleri 6, Munin 8, thridi 4, Jafnhar 2, the same as before.
- `.github/workflows/tests.yml` runs the provision and viewer suites on hosted runners, for `fix/**` branches and by hand.
- Tried and put back: Gangleri at 12 tasks, Jafnhar at 4. Both made live study receivers late.

**Result**

- The load target (85 %) is not met. The queue is nearly all M110A study, whose receivers mostly wait. Alex ruled: keep the timing clean, one study task per CPU, so 30 to 50 % is expected while it runs. He adjusts the study's priority himself.
- Hourly `load_pct` before, six hours to 02:15 UTC: Gangleri 31 to 53, Jafnhar 28 to 49, Munin 40 to 83 (one hour read 333), thridi 46 to 61. No full hour was measured after the caps went back at 03:31 UTC.
- Study runs from the trials (Gangleri about 02:58 to 03:18 UTC, Jafnhar about 02:47 to 03:31 UTC) hold late runs that the study's own rules mark as invalid timing.

**Verified**

- CI on the merged branch: provision 1,858 tests, viewer 742, OK; CI on `main` at 56be933 passed before the deploy. Four hosts `ready` after it, no memory floor breach seen, saved receipts credited.

**Not deployed, on Alex's word**

- `fix/x86-cpu-packing` also holds the merged `fix/x86-handout` (a shorter gap between tasks, estimated at 5 to 10 % more tasks an hour). Its CI run was cancelled; it is untested in this form.
- Do not deploy it as it stands. A review (reading only) found that `TEND` outlives a failed pass, so lower-ranked work can take a primary's room; that a priority change is not noticed until the next pass; that the 30 s tail can delay held-host probes and preempted room; that a stale `wants` can stop soak units needlessly; and that crediting and new requests are served less often. Clear `TEND` at the start of each pass first.

## 2026-12-24 — wrap

Session `tyr-x86-load-1224` (Tyr, on Saga). Closes the entry above.

**Sessions started**

- One review agent (read-only), finished. Nothing else running: no worker, no background job.

**Open**

- `fix/x86-cpu-packing` (pushed to `origin` and `saga`, not on `main`) holds the CPU packing already on `main`, plus the merged `fix/x86-handout`. Not deployed; the review findings above apply. Its worktree `.claude/worktrees/x86-cpu-packing` is clean and stays.
- The live checkout's local `main` is behind `origin/main` by documentation commits only; update it under an autoqueue hold.
- No issue filed (burn-down rule). No issue closed: none of the open issues names this change.

**Tokens** (`weekly-tokens.py 2026-12-24T01:30:00Z`, exit 0): this session 84 requests, 204 input, 562,050 cache write, 21,044,955 cache read, 89,823 output, peak context 366,525, 1 compaction. Two workers: 6 requests, 12 input, 127,932 cache write, 373,069 cache read, 13,223 output, peak 127,934, no compaction; 8 requests, 16 input, 157,465 cache write, 645,664 cache read, 14,797 output, peak 157,467, no compaction.

## 2026-12-24

Session `tyr-pi-cluster-desk-1224-0429` (Tyr, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/wid0-endpoint-x86`, with the combined ARM64 and x86 result, posted on [#37](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/37#issuecomment-8020588955). Counts by cell and export digests on #39, notice on #69. Only this file changes in the repository.
- Result by the study's frozen rule: candidate L does not pass. 108 gains, 1 correct delivery lost to a new wrong one, 59 of 144 shared cases differ between the architectures.

**Verified**

- `python3 pool_report.py ARM_EXPORT X86_EXPORT` (frozen revision of the study) over the accepted receipts of `1797937986617265974-5b62a1cffd6c` and `1797937986260701216-dab1de69df6b`: exit 0, 709 of 709 tasks each, all exit 0, none unreadable.
- `./fleet desk poll`: 0 open questions.

**Next**

- For the submitting project: the cause of the shared-case differences. The results hold no hash of the generated audio, so they cannot show it.
- #39 asks for the per-task exports by a private route and names none; they stay on the controller.
- `./fleet autoqueue status` reads `held: MANAGEMENT.md is not workload data`: the live checkout is behind main by documentation commits. Left alone; it was so before this session.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-24T04:29:39Z`, exit 0, up to this entry): 13 requests, 26 input, 132,340 cache write, 1,131,846 cache read, 20,521 output, peak context 142,989, no compaction, no workers.

## 2026-12-24

Session `tyr-pi-cluster-desk-1224-0805` (Tyr, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `mars-suite/m110a-study-arm64` posted on [#31](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-8026147889), notice on #69. Only this file changes in the repository.
- Result of this lane: `short` gains 4,179 (MF) and 4,222 (ML) exact deliveries and loses none. It does not keep up with 32 s 2400S messages on a Pi 4 core. The study's verdict stays open.
- Two tasks closed as failed, `h4585-a` and `t4584`: the live KG7HF receiver hangs on one 75S case until the study's 900 s limit.

**Verified**

- `lane.py /work/archive/110a-matrix-extension OUT --lane BUNDLE ACCEPTED` in the `m110a-study-tools` image, offline: exit 0, 26,618 of 26,618 receipts verified, none invalid, 216,162 observations.
- A separate count straight from the receipts gives the same exact deliveries for panels H, V and X.
- `./fleet desk poll`: 0 open questions.

**Next**

- Reports still owed on #31 when they end: `m110a-study-x86` and `m110a-study-ref-x86`. Both were running. Then the combined result goes on #3 with a link from #13.
- The study's `review.py` rejects the split tasks (`-a`, `-b`, `-c`). For the public lanes use `local/m110a-review/lane.py` in the live checkout; `t.py` beside it makes the tables from its output. The combined report also needs the reference lanes and their supplements, which `lane.py` does not read.
- No issue filed (burn-down rule). The `review.py` gap and the receiver hang are in the report for the submitting project. #31 stays open: two lanes are out.

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-24T08:04:00Z`, exit 0, up to this entry): 23 requests, 46 input, 229,954 cache write, 3,520,886 cache read, 30,393 output, peak context 240,603, no compaction, no workers.

## 2026-12-24

Session `tyr-pi-cluster-desk-1224-0900` (Tyr, on Saga, started by the desk timer).

**What changed**

- `provision/endreport.py`: the end-report timer posts nothing about a private workload, `mars-suite/recording-segments-*` or a `ci_bundle.REFUSE` workload without an issue. `./fleet reports status` counts them under `private`. Written by the cloud session, checked and landed here. Live since 09:09 UTC; no service restarted.
- Three questions on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8027668698) answered in one comment. The three `recording-segments` requests get no report on GitHub.

**Verified**

- `python3 -B -m unittest discover -s .` on GitHub runners ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51551153528)): `provision` 1,894 run, OK, 8 skipped; `viewer` 742 run, OK, 48 skipped; main beside it passes too.
- Dry run on a copy of the live state with posting stubbed: the new code withholds the three requests, the old code makes the question again.
- `./fleet reports poll`: exit 0, nothing waiting. `./fleet desk poll`: 0 open questions.

**Next**

- `ENGINEERING_LOG.md` is public and written by hand. A session that queues real recordings keeps their results out of it.
- Reports still owed on #31 when they end: `m110a-study-x86` and `m110a-study-ref-x86`.
- The desk has started 5 of its 6 sessions for the last 24 hours.
- No follow-ups filed, no issue closed: none names this change.

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-24T08:55:00Z`, exit 0, up to this entry): 10 requests, 20 input, 113,105 cache write, 808,633 cache read, 10,483 output, peak context 123,754, no compaction, no workers.

## 2026-12-24

Session `tyr-pi-cluster-desk-1224-0900`, second entry.

**What changed**

- Alex's ruling, asked in the question dialog whether results from decoding real radio recordings may be published on this repository: "yes". It replaces the first item under *Next* in this session's entry above. A proposed rule in `AGENTS.md` that made them private is not added.
- `AGENTS.md`, `MANAGEMENT.md` (end reports), `ENGINEERING_LOG.md` and the recording tools' README state the ruling. No code changes: the end-report timer still posts nothing about `recording-segments` jobs, and the session that ran a batch publishes its reviewed results.

**Verified**

- `git diff --check`: exit 0. Documentation only, so no suite run.

**Next**

- Nothing open from this session.

## 2026-12-24

Session `tyr-pi-cluster` (named `pi-cluster-1224-9156` until 14:50 UTC), handed off to `tyr-pi-cluster-orchestrator-1224-1456`.

**What changed**

- Roll back the cluster's recording work for the appliance, on Alex's word: both `recording-decode` jobs and their registration, the decoder and its cut and pack tools, private task input (`general.yml`, `general_worker.py`, `general_job.py`), and three workflows. 81 files. Live since 13:29 UTC.
- Keep the `fix/stage-cache` correction, the x86 CPU packing, `tests.yml` and the end-report filter.
- Delete the staged bundles of the two removed jobs and their verifier copies from the controller.
- Hold Pi dispatch from 13:32 to 13:55 UTC while the operator moved the boards into the server rack; resume on his word.
- Record in `ENGINEERING_LOG.md`: the rollback, the Pi outage and its end, and one measurement on Munin (one unbroken synthetic hour of 110A 2400L through `m110a_rx`: 0 errors in 8,640,000 bits, 5,455 MB peak resident, 2,035 s receiver time).
- Write the handoff brief `docs/briefs/2026-12-24-tyr-pi-cluster-handoff.md`.

**Verified**

- `gh workflow run tests.yml --ref revert/appliance-cluster-work`: success; provision and viewer suites, branch and base.
- `python3 -B provision/general_job.py check workloads/mars-suite/m110a-study-ref-x86/job.yaml`: exit 0.
- `provision/registry.json`: 30 entries, none for a recording job.
- `./fleet status` at 15:00 UTC: 80 checked in, 79 ready, 1 held, 0 offline, no Pi hold. `./fleet autoqueue status`: not on hold. Live checkout at the merge of `docs/pi-back`.
- Both x86 studies requeued at the restart and credit their earlier receipts.

**Next** (all in the brief; no issue filed)

- Stop `mars-suite/m110a-study-ref-x86` when only its 576 impossible white-noise cases remain, then post the final counts on issue #31. The successor restarts the watch.
- Two merged branches on `origin`, `revert/recording-path` and `revert/appliance-cluster-work`: the push guard blocks deletion from a session.
- The work folder on the local NAS stays until Alex rules on it. Never change its `incoming/`.
- The x86 hosts drop the removed job's staged bundle at the next role apply.
- Merge `docs/handoff-tyr-pi-cluster` (the brief and this entry) into `main`.

**Sessions started this day**

| Name | Job | State | Stop |
|---|---|---|---|
| `offline-plan-1224-c36d` | `789210c6` | stopped | already stopped |
| `offline-review-1224-fcd7` | `1a50e710` | finished, no changes | already stopped |
| `contracts-relay-1224-9649` | `a9226960` | stopped on Alex's word | already stopped |
| `tyr-pi-cluster-orchestrator-1224-1456` | `17335646` | running on Munin, acknowledged the brief | `bash ~/cc-dispatch-work/scripts/ccd_own.sh stop 17335646` |

**Tokens** (`weekly-tokens.py 2026-12-24T02:00:00Z`): this session 350 requests, 80,766,381 tokens, peak context 367,024, 3 compactions. Workers, one unnamed row: 37 requests, 5,463,802 tokens, peak 226,528, 0 compactions.

## 2026-12-24 — tyr-pi-cluster-orchestrator-1224-1456

Session `tyr-pi-cluster-orchestrator-1224-1456` (coordinator, pool clone on Munin). It took the cluster repo session from `tyr-pi-cluster`, which acknowledged the handoff.

**Changed**

- `docs/briefs/2026-12-24-tyr-pi-cluster-handoff.md` and the previous session's PROGRESS entry: merged to `main` from `docs/handoff-tyr-pi-cluster`, under an autoqueue hold. The live checkout on Saga is fast-forwarded to it.
- Reference study watch (#31) restarted from the copy of the old script, run over `ssh saga`. It follows `requeued_to`, and it stops `mars-suite/m110a-study-ref-x86` when no receipt is awaiting credit and only the 576 white-noise cases are left.
- Off-line modem decoder on the cluster: evaluated, then stopped. The contract lead relayed Alex's ruling that the off-line decode is not useful. The cluster builds nothing for it. No file in the repo changed for it.

**Verified**

- `ssh saga 'python3 -B - dry' < stopref.py` at about 15:10 UTC: accepted 13,366, awaiting credit 102, useful tasks left 4,228. At wrap time: accepted 14,804, awaiting credit 0, useful tasks left 2,790. No stop sent.
- `./fleet autoqueue status` after the merge: `on_hold` false. Live checkout and `origin/main` at the same commit.
- No test suite ran. No code changed.

**Next**

- The watch stops the study and posts its line; this session then posts the final counts on #31 without board names, addresses or raw logs. The study is not finished: this wrap leaves the session standing. If it ends first, the next session restarts the watch from `~/.claude/jobs/17335646/watch/stopref.py` (a copy of `~/.claude/jobs/a7dafaef/tmp/stopref.py` on Saga) and posts on #31.
- Two merged branches, `revert/recording-path` and `revert/appliance-cluster-work`, stay on `origin`: only Alex deletes them.
- The NAS `offline-decoder/` folder, including `incoming/`, stays untouched until Alex rules.
- No follow-up issues filed. No issue closed: #31 stays open until the counts are posted.

**Sessions started this day**

- None. No worker, no pool job. Sent one question and one ack to the contract lead (`tyr-nodemap-marscom-contracts-orchestrator-1224-0952`) and one ack to `tyr-pi-cluster`.

**Tokens**

- Not recorded: `~/claude-doctor/tools/weekly-tokens.py` does not exist on this host.

## 2026-12-24 — tyr-pi-cluster-desk-1224-2028

Session `tyr-pi-cluster-desk-1224-2028` (Tyr, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `mars-suite/m110a-study-ref-x86` posted on [#31](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31#issuecomment-8045635851), notice on #69. Only this file changes in the repository.
- Result of this lane, supplements included: on the Brain transmitter `short` gains 1,807 (MF) and 1,961 (ML) exact deliveries and loses one on each, the same white-noise case, accepted with wrong bytes. x86 and ARM64 decode alike on identical input. The study's verdict stays open.
- The Brain receiver cuts off long-interleave messages from the other two transmitters even without noise (2 of 72 exact). Cause unknown; it is in the report for the submitting project.

**Verified**

- `review_study.py` from the private kit, offline in the `m110a-study-tools` image, on both reference lanes with their supplements: exit 0, 160,804 observations (80,402 per architecture), no invalid receipt, no conflict.
- `counts.csv` of that run and the report's own tables give the same exact deliveries per receiver.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next**

- Report still owed on #31 when it ends: `m110a-study-x86` (1,329 of 26,620 accepted at 20:35 UTC). Then the combined result goes on #3 with a link from #13.
- For the combined run use `review_study.py`: it reads the split public tasks, the reference lanes and the supplements together. The command and the table scripts are in `local/m110a-review/ref/` in the live checkout (`run.sh`, `t2.py` to `t6.py`; their paths point at this session's scratch folder).
- No issue filed (burn-down rule). #31 stays open: one lane is running.

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-24T20:28:00Z`, exit 0, up to this entry): 30 requests, 60 input, 232,787 cache write, 4,947,423 cache read, 33,462 output, peak context 243,436, no compaction, no workers.

## 2026-12-24: Har for the x86 pool

Task: add Har to the x86 compute pool. Har is **not** in the pool: `x86-har` is recorded and disabled. See [Har](MANAGEMENT.md#x86-har).

**Run**

- On Har, as root: `provision/setup-x86-account --loopback` with the controller key and `--from 192.168.5.241 --from 10.77.77.2`; every step `done`.
- `./fleet x86 add x86-har --host har.internal --user gbx86 --identity .../keys/gbx86_ed25519 --slots 4 --disabled --from-known-hosts`
- `./fleet x86 set x86-har --max-tasks 6 --loopback --enable`
- `./fleet x86 probe`: `x86-har held`, failed `boot`, `code`, `hooks`, `role`, `smoke`; loopback `ready`; budget 11,672 MiB.
- `./fleet x86 set x86-har --disable`

**Cause**

- `hooks`: the manager environment lacks `GSM_SKIP_SSH_AGENT_WORKAROUND` and `SSH_AUTH_SOCK`, lists `/snap/bin` once in `PATH` and has the flatpak `XDG_DATA_DIRS`. With the `x86-gangleri` entry copied to `x86-har` in memory, the expected hooks equal the probed ones. `boot`, `code`, `role` and `smoke` are unset before the first `apply`.

**Not run:** `apply`, `pilot`, `activate`. No task has run on Har.

**Next**

- Superseded by the entry below (the entry is in `x86_book.py`): add the `x86-har` entry to `MANAGER_ENV_DIFFERENCES` with its test, at a time with no x86 request running. Then `./fleet x86 activate`, `./fleet x86 set x86-har --enable`, `probe`, `status`, `apply` (all hosts: the fingerprint changes).
- `pilot` uses every ready host and holds the x86 lock: run it only when the hosts are idle.

**Other hosts:** Munin and Gangleri stayed `ready`, with no host fault; `m110a-study-x86` kept accepting receipts and `requeue-log.jsonl` has no new entry.

## 2026-12-24: the x86-har entry, on the branch only

- Branch `ops/x86-har-1224`: `x86_book.HOST_ENVIRONMENTS["x86-har"]` with its tests; `x86.py` is as on main. Not merged, not activated; `x86-har` stays disabled. [Landing steps](MANAGEMENT.md#x86-har-landing).
- On Munin, from a copy of the worktree (removed after): `python3 -B -m unittest` over the `test_x86*`, `test_stow*` and `test_setup_x86_account` modules: `Ran 1031 tests`, `OK (skipped=4)`.
- Against main: the x86 worker digest (`bde2d8962758208a`), role fingerprint (`8f393157070bef16`), `code_hash`, arm64 pins and synthetic pin are unchanged; the `m110a-study-x86` request pin moves from `a56a22c82457b6ba` to `3b68f545a1fa0c4a`.
- At 20:32Z `m110a-study-x86` had 1,318 of 26,620 accepted, 84 of them in its first 28 minutes of running (about 180 an hour).

## 2026-12-24: Har landed, then disabled for heat

- Landed (merge `3887570`); `m110a-study-x86` requeued as `1797978497737146537-9a24a08865ee`. All 1,506 receipts of the old request are in the successor. Munin and Gangleri stayed `ready` with no fault and no failed attempt.
- First `apply` failed: an earlier `apply` had been killed, its Ansible ran on, and the two staged in one directory. The first removed each upload before the second unpacked it (`FileNotFoundError`, 11 bundles). The stopped services had no part. With nothing left running and all 15 bundles `current`, one `apply` returned `configured 1, failed 0`, and Har was `ready`.
- Har then took 6 study tasks. 62 of 67 attempts failed on `Health` (90 °C); 5 receipts were accepted. `./fleet x86 set x86-har --disable`.
- Three study tasks used all three attempts on Har and are closed failed in this request: `h0521-a`, `h0522-b`, `h0528-a`. Submit the workload again after it completes to run them.
- Load test on Har, nothing else running: 1 busy core peaked at 90 °C, 2 cores at 96 °C.
- Timing on Har's 5 accepted receipts: `starved` above 0 in 1 of 21 and `timing_valid` false in 1 of 21 (Munin 6 of 241 both, Gangleri 4 of 192 both). Too few to judge.

## 2026-12-24: Har is live, with turbo off

- Har's turbo is off ([Har](MANAGEMENT.md#x86-har)) and `x86-har` was re-enabled about 21:53 UTC. Munin, Gangleri and Har are `ready`.
- From 21:52:30 to 22:11:25 UTC in `1797978497737146537-9a24a08865ee`: Har 32 accepted and 0 failed, Munin 49 and 0, Gangleri 46 and 0. Peak receipt temperature: Har 76 °C.
- Late runs, receipts of tasks started after 21:52:30 (`starved` above 0 and `timing_valid` false give the same counts): Har 2 of 140, Munin 10 of 181, Gangleri 4 of 171. Receipts with any late run: Har 2 of 32, Munin 9 of 42, Gangleri 4 of 40. Har shows no more late runs than the others. The sample cannot tell them apart (Fisher exact p against Munin 0.07, against Gangleri 0.69).
- **To do after the request completes:** submit the workload again. `h0521-a`, `h0522-b` and `h0528-a` used all three attempts on the overheating Har and are closed failed. As a request with failed tasks does not start its nominated soak, the soak waits for that resubmit too.
- The cooling still needs a physical check, and the turbo cap is untested across a reboot.

## 2026-12-25: Har and Gangleri drained and disabled

Task (Alex): drain Har and Gangleri and disable them from the cluster, for now.

- At 08:25:22 UTC: `./fleet x86 set x86-har --disable` and `./fleet x86 set x86-gangleri --disable`. Slot caps, memory budgets, keys and loopback flags are unchanged. Nothing was stopped on either host.
- The 12 `m110a-study-x86` units in flight (6 on each host) finished by 08:28:30 UTC and all 12 receipts were accepted. No slot process is left on either host. There were no memory bookings.
- Munin is the only x86 host taking tasks: `x86-jafnhar` is enabled but offline, `x86-thridi` and `x86-saga` are disabled. Do not disable Munin while an x86 request runs. The study returned 837 receipts in the hour before the change, 332 of them from Munin.
- Agent jobs cannot book memory on a disabled host (`./fleet x86 book` refuses it).
- To put them back: `./fleet x86 set x86-har --enable`, `./fleet x86 set x86-gangleri --enable`, then `./fleet x86 probe` and `./fleet x86 status`. A host that restarted, or a changed role or bundle, also needs `./fleet x86 apply`.

## 2026-12-25: wrap of tyr-pi-cluster-orchestrator-1225-0824

Session: `tyr-pi-cluster-orchestrator-1225-0824`. Task (Alex): drain Har and Gangleri and disable them from the cluster, for now.

**What changed**

- Live state only: `x86-har` and `x86-gangleri` records set `--disable`. No file in the repo moved except the docs entry above and one `MANAGEMENT.md` line (Har is no longer described as "in the pool").

**Verified**

- `./fleet x86 status` after the drain: `x86-gangleri disabled`, `x86-har disabled`, `x86-munin ready`, `x86-jafnhar offline`, `x86-saga disabled`, `x86-thridi disabled`.
- `ls local/controller/x86/inflight | grep -cE -- '-(har|gangleri)-'`: 0.
- `m110a-study-x86` (`1797978497737146537-9a24a08865ee-1`) progress read at wrap: 7,127 completed of 26,620, running on Munin.
- The repo suite did not run: no code changed, and the standing rule keeps suites off Saga.

**Next**

- Re-enable Har and Gangleri when Alex says so: steps are in the entry above. No issue filed: this is a pause, not a defect.
- Open from the earlier Har entries and not touched here: resubmit the study after it completes for `h0521-a`, `h0522-b` and `h0528-a`.

**Sessions started:** none. No workers.

**Tokens** (`weekly-tokens.py 2026-12-25T08:24:00Z`, exit 0): 16 requests, 32 input, 328,382 cache write, 1,659,717 cache read, 11,282 output, peak context 182,273, no compaction, no workers.

## 2026-12-25: tyr-pi-cluster-desk-1225-1031

Session `tyr-pi-cluster-desk-1225-1031` (Tyr, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `cluster/flops-arm64`, with the comparison against `cluster/flops-x86`, posted on [#75](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/75#issuecomment-8063590851), notice on #69. Only this file changes in the repository.
- Result: on the FIR and Cholesky kernels one i7-9700 core does the work of about 3 Pi 4 cores; on large double-precision data, 6 to 15. The tuned build is slower than the portable one on three of the four FFT kernels on a Pi (6 to 28 %). Cause not investigated.

**Verified**

- `analyze.py --x86-slots i=8` on the accepted receipts of both requests: exit 0, 240 ARM64 and 128 x86 tasks, all measured, none unreadable.
- Do not quote that run's x86 cluster total: the receipts show at most 4 x86 tasks at once, not 8. The report leaves it out.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next**

- The timer had not yet asked for the `cluster/flops-x86` report when this session ended (`./fleet reports status` listed it as waiting). Its comparison and counts are already in the #75 report.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-25T10:30:00Z`, exit 0, up to this entry): 11 requests, 22 input, 119,199 cache write, 962,293 cache read, 11,226 output, peak context 129,848, no compaction, no workers.

## 2026-12-25: tyr-pi-cluster-desk-1225-1131

Session `tyr-pi-cluster-desk-1225-1131` (Tyr, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `cluster/flops-x86` posted on [#75](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/75#issuecomment-8064787775), notice on #69. Only this file changes in the repository.
- Result: on an i7-9700 core the tuned build is 9 to 45 % faster than the portable one on all eight FLOPS kernels. The comparison in the `flops-arm64` report stands.

**Verified**

- `python3 -I workloads/cluster/flops/analyze.py --x86-slots i=4` on the accepted receipts of both requests: 240 ARM64 and 128 x86 tasks, all measured. The x86 receipts: 128 exit 0, one checksum per kernel and build, at most 4 tasks at once.
- `./fleet desk poll`: 0 open questions. `./fleet reports status`: no request waiting. No test suite ran; no code changed.

**Next**

- Not confirmed: whether Munin's turbo is off. The receipts read 3.0 GHz, and SSH from Saga failed on host key verification.
- `workloads/cluster/flops/README.md` and `flops-x86/README.md` still say that no cluster machine has run the job. No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-25T11:30:00Z`, exit 0, up to this entry): 10 requests, 20 input, 127,064 cache write, 892,764 cache read, 11,331 output, peak context 137,713, no compaction, no workers.

## 2026-12-25: tyr-pi-cluster-desk-1225-1231

Session `tyr-pi-cluster-desk-1225-1231` (Tyr, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `mars-suite/m110a-screen-arm64` posted on [#74](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/74#issuecomment-8066258866), notice on #69. Only this file changes in the repository.
- Result: `short+wide+p6` is the best recording-path cell, 498 of 516 exact, no loss against `short`, no wrong message accepted.
- The selection rule and `summarize.py` count accepted-but-wrong deliveries on clean and white-noise inputs only. On fading, the #31 pick `short+wide+p6+d50` accepted 6 wrong messages on the recording path and 3 on the live path. The notice on #69 tells the cloud session.

**Verified**

- `python3 -I workloads/mars-suite/m110a-screen-arm64/summarize.py` on the accepted receipts: exit 0, 516 inputs. 1,549 receipts, all exit 0, none unreadable; 13,422 receiver runs.
- `./fleet desk poll`: 0 open questions. `./fleet reports status`: no request waiting. No test suite ran; no code changed.

**Next**

- The cloud session decides the phase B setting and whether the confirmation run counts wrong messages on fading.
- Its request on #31 for the inputs without the equalizer's marker is with Alex's window Tyr. The per-row table it asked for is in the #74 report.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-25T12:21:00Z`, exit 0, up to this entry): 12 requests, 24 input, 127,296 cache write, 1,035,498 cache read, 17,081 output, peak context 137,945, no compaction, no workers.

## 2026-12-25: tyr-pi-cluster-desk-1225-1352

Session `tyr-pi-cluster-desk-1225-1352` (Tyr, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `rhizomatica/mercury-rung-sweep`, request `1798193410920085272-d425288aed09`, posted on [#7](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/7#issuecomment-8068008967), notice on #69. Only this file changes in the repository.
- Result: 111 of 251 accepted, all exit 0. `tyr-pi-cluster-slots-1225-1002` stopped the request on purpose to move the board-slots canary from 2 slots to 3. The other 140 tasks are in the follow-up request `1798204412632153463-a6e9d57c2a60`.

**Verified**

- A read-only script over the receipts: 111 readable, one failed attempt (supply dip on a one-task board, passed on another board). The task outputs are byte-identical to the completed primary pass and to all seven completed soak passes.
- `./fleet desk poll`: 0 open questions. `./fleet reports status`: no request waiting. No test suite ran; no code changed.

**Next**

- The follow-up request is running; the end-report timer asks for its report when it ends. The canary belongs to `tyr-pi-cluster-slots-1225-1002`.
- Open for the submitting project, in the workload README: whether the ten seeds should sample independent fades.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-25T13:35:00Z`, exit 0, up to this entry): 12 requests, 24 input, 149,288 cache write, 1,196,915 cache read, 14,523 output, peak context 159,937, no compaction, no workers.

## 2026-12-25: tyr-pi-cluster-desk-1225-1447

Session `tyr-pi-cluster-desk-1225-1447` (Tyr, job `ef6afd06`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `rhizomatica/mercury-rung-sweep`, request `1798204412632153463-a6e9d57c2a60`, posted on [#7](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/7#issuecomment-8069108105), notice on #69. Only this file changes in the repository.
- Result: 251 of 251 accepted, all exit 0; 141 run in this request, 110 carried over. This was the 3-slot step of the board-slots canary.

**Verified**

- A read-only script over the receipts: 251 readable, one failed attempt (supply dip on a one-task board, passed on another board). The task outputs are byte-identical to the completed primary pass and to all seven completed soak passes.
- `./fleet desk poll`: 0 open questions. `./fleet reports status`: no question left to post; two failed requests, `mars-suite/m110a-study-x86` (#31) and `mars-suite/m110a-confirm-x86` (#79), wait for the timer's next round. No test suite ran; no code changed.

**Next**

- The timer asks for the reports of those two requests in a later round, and for the 4-slot request `1798208277984367802-0a68f623d7fd` when it ends. The canary belongs to `tyr-pi-cluster-slots-1225-1002`.
- Open for the submitting project, in the workload README: whether the ten seeds should sample independent fades.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-25T14:35:00Z`, exit 0, up to this entry): 9 requests, 18 input, 121,926 cache write, 771,948 cache read, 10,106 output, peak context 132,575, no compaction, no workers.

## 2026-12-25: tyr-pi-cluster-slots-1225-1002

Session `tyr-pi-cluster-slots-1225-1002` (Tyr, job `fe0582b3`, on Saga). Task (Alex): "dispatch a tyr to review and start 76, dont wait on any workflows". The window Tyr added the x86 fix below.

**What changed**

- PR #76, board slots: reviewed, three faults in `general_slot_worker.py` fixed on the branch with tests, merged and deployed about 10:06 UTC.
- [Canary](MANAGEMENT.md#board-slots-canary) on one board with `rhizomatica/mercury-rung-sweep`: 2 and 3 tasks at once ran clean. With 4 in the file the board refused the fourth task, by the figures for memory, and the canary stopped there. `slots.json` is removed.
- `test_ssh_share.py`: its expectation now covers `general_slots.yml`.
- [A silent x86 host is waited for](MANAGEMENT.md#x86-silent), and the receipts of a request that ended `Unplaceable` are credited (`x86_general.py`, `x86_lane.py`, `stow.py`, `spool.py`). Deployed 15:34 UTC.
- `./fleet x86 activate` and `./fleet x86 apply`, about 15:47 to 15:51 UTC. The deploy moved the role fingerprint, which was missed: Munin was `pending` and started no task for about 17 minutes.
- `mars-suite/m110a-confirm-x86` queued again (`1798212957579238375-e1420fd30a3e`) after its second `Unplaceable` end, on the old code.

**Verified**

- GitHub `tests.yml`, provisioning suite: `Ran 1913 tests`, `OK (skipped=8)`. No suite ran on Saga. The #76 deploy went live before its CI run had finished; that run then had one failure, the outdated `test_ssh_share` expectation.
- `m110a-study-x86` across the #76 deploy: all 7,338 accepted results are in the successor. Across the x86 fix: 7,969 before, none missing and none refused after, 8,045 accepted at 16:18 UTC.
- Canary: 20 results from the canary board, byte-identical to earlier passes.
- At 16:18 UTC: 79 boards ready and 1 held, Munin `ready`, manager, viewer and enrollment active, autoqueue not held.

**Next**

- Running or queued: `m110a-study-x86`, `m110a-confirm-arm64`, `m110a-confirm-x86`.
- Hosts that are disabled or offline need `./fleet x86 apply` when they come back: their role receipt is the old one.
- Board slots, next version: the controller counts running tasks' memory twice when it refills a slot, and a refused slot stays idle until its wave ends. Four busy cores are not measured.
- No issue filed (burn-down rule).

**Sessions started today:** none. One review subagent, finished.

**Tokens** (`weekly-tokens.py 2026-12-25T10:00:00Z`, exit 0, up to this entry): 82 requests, 194 input, 1,031,578 cache write, 20,405,776 cache read, 83,046 output, peak context 364,652, no compaction. Review subagent: 8 requests, 16 input, 178,255 cache write, 714,538 cache read, 13,389 output, peak 178,257.

## 2026-12-25: tyr-pi-cluster-llama-rpc-1225-1620

Session `tyr-pi-cluster-llama-rpc-1225-1620` (Tyr, job `209cc58f`, on Saga). Task: review and land PR #82, enable the memory controller on the pilot boards and run the llama.cpp RPC pilot. Alex widened it the same day, through the window Tyr, to a bank of up to 15 boards beside the running Pi job.

**What changed**

- PR #82 reviewed, four blocking faults fixed on the branch, merged and installed. Then two changes that the boards showed were needed: `plan` gives both tensor overrides in one option, and `status` reports unreclaimable memory, kills and link speed.
- 15 boards have the memory controller, enabled one at a time. They keep it.
- [Pilot](workloads/cluster/llama-rpc/README.md#pilot) on 4 boards (3B model) and 13 boards (8B model). It ran clean. The 8B model makes 0.78 tokens/s on the chain and 2.9 on the coordinator alone.
- Window closed, caches purged, every board released. Results on #69 and #82.

**Verified**

- GitHub `tests.yml` on each code branch before its merge; the last, for the `status` change: `Ran 1940 tests`, `OK (skipped=8)`, and `viewer` `Ran 744 tests`, `OK (skipped=48)`. No suite ran on Saga.
- The arm64 server rebuilt to the pinned hash; the installed copy has that hash.
- `./fleet llama-rpc stop`: 13 boards restored and released, 0 left drained. At 19:46 UTC: 77 ready, 3 held, 0 drained, Pi dispatch running, autoqueue not held.
- `m110a-confirm-arm64`, which ran beside the tests: completed, 2,641 of 2,641 accepted, none missing or invalid.

**Next**

- **Handover: branch `fix/link-1000`, tested, not deployed.** It admits boards on 1000 Mb/s links and carries the log note on Munin's name. The window Tyr sets the time, about 01:05 UTC on 2026-12-26, after the large-model test. Steps: autoqueue hold, `./fleet drain-pi`, merge `--no-ff` and push both remotes, fast-forward, restart `greybeard-manage` and `greybeard-viewer`, `./fleet resume-pi`, autoqueue resume. It requeues every general request: compare the accepted results by name before and after. No root step, no reboot.
- The 80-board model run belongs to `tyr-pi-cluster-llm80-1225-1910`. Coordinator binary, both models and the run scripts are in the private `local/llama-rpc/` on the controller.
- Measure again once the bank has 1000 Mb/s links.
- 4 of 80 boards have swap active from the image; `llama-rpc start` refuses such a board. Left as found.
- The public feed reads `STALE` in `./fleet status`, as it did when this session started. Not looked into.
- No issue filed (burn-down rule).

**Sessions started today:** none. One review subagent, finished.

**Tokens** (`weekly-tokens.py 2026-12-25T16:15:00Z`, exit 0, up to this entry): 113 requests, 290 input, 306,869 cache write, 25,931,112 cache read, 83,956 output, peak context 318,330, no compaction. Review subagent: 7 requests, 14 input, 145,470 cache write, 520,593 cache read, 22,512 output, peak 145,472.

## 2026-12-25: tyr-pi-cluster-desk-1225-2028

Session `tyr-pi-cluster-desk-1225-2028` (Tyr, job `9ba1524b`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `rhizomatica/mercury-rung-sweep`, request `1798208277984367802-0a68f623d7fd`, posted on [#7](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/7#issuecomment-8075750387), notice on #69. Only this file changes in the repository.
- Result: 251 of 251 accepted, all exit 0; 141 run in this request, 110 carried over. This was the 4-slot step of the board-slots canary: the board ran three tasks and refused the fourth.

**Verified**

- A read-only script over the receipts: 251 readable, two failed attempts (supply dips on two one-task boards, both tasks passed on other boards). The task outputs are byte-identical to the completed primary pass of 2026-12-21 and to all seven completed soak passes.
- `./fleet desk poll`, then `./fleet desk status`: 0 open questions. `./fleet reports status`: no question left to post. No test suite ran; no code changed.

**Next**

- Request `1798225814261311395-98dd5d758bd3` of the same workload is running with 4 slots allowed on one board. The timer asks for its report when it ends.
- `./fleet desk status` showed 6 of 6 desk sessions used in 24 hours, so the timer may not start another Tyr for that question until the count falls.
- Open for the submitting project, in the workload README: whether the ten seeds should sample independent fades.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens** (`weekly-tokens.py 2026-12-25T20:27:00Z`, exit 0, up to this entry): 11 requests, 22 input, 131,929 cache write, 987,873 cache read, 12,013 output, peak context 142,578, no compaction, no workers.

## 2026-12-25: tyr-pi-cluster-slots2-1225-1625

Session `tyr-pi-cluster-slots2-1225-1625` (Tyr, on Saga). Task from the window Tyr: review PR #81, deploy it, rerun the board-slots canary at 4 tasks.

**What changed**

- PR #81, board slots second version: reviewed, three faults fixed on the branch with tests (the declared bound counted the shared bundle as free memory; it applied without a measured figure; a memory refusal cleared another refusal's cooldown), merged.
- Deployed 18:44 UTC together with `fix/munin-environment`, in one restart after a drain of the Pi lane. `./fleet x86 activate` was not needed: the role fingerprint did not move.
- [Canary at 4](MANAGEMENT.md#board-slots-canary) ran clean on one board for 24 minutes; [figures](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/81#issuecomment-8076285054). `slots.json` is removed. The request was stopped on schedule at 20:35 UTC.
- `ENGINEERING_LOG.md`, `MANAGEMENT.md` and `READINESS.md` carry the result.

**Verified**

- GitHub `tests.yml` on the PR head: provisioning suite `Ran 1954 tests`, `OK (skipped=8)`, viewer suite passed. On the combined tree, run by the window Tyr on Munin: 1,954 tests, OK, 4 skipped, with the same `provision` tree hash as the deployed one. No suite ran on Saga.
- Accepted results by name across the deploy: 2,479 of `m110a-confirm-arm64` and 8,285 of `m110a-study-x86`, none missing, none refused.
- Manager, viewer and enrollment active on the new code; the 13 llama.cpp servers of the open window kept running.

**Next**

- Not seen on a board: a refusal by the second version, a slot refilled at 4, a settled temperature at 4. A longer run at 4 comes before any second board.
- Extending slots beyond one board is Alex's decision.
- The end-report timer will ask for a report on the stopped `rhizomatica/mercury-rung-sweep` request.
- No issue filed (burn-down rule).

**Sessions started today:** none. No workers.

**Tokens** (`weekly-tokens.py 2026-12-25T16:20:00Z`, exit 0, up to this entry): 88 requests, 240 input, 302,069 cache write, 19,814,220 cache read, 66,722 output, peak context 312,718, no compaction, no workers.

## 2026-12-26: tyr-pi-cluster-llm80-1225-1910

Session `tyr-pi-cluster-llm80-1225-1910` (Tyr, on Saga, job `439f8e38`). Task from the window Tyr on Alex's order: run one large language model across all boards that qualify, measure it beside the x86 hosts, report on #69.

**What changed**

- `provision/llama_rpc.py`, `llama_rpc_plan.py`, `llama_rpc_check.yml`, `maintenance_cli.py`: `./fleet llama-rpc prepare`, `watch`, `pick`, `plan --experts`, `start --keep-going`; a closed terminal no longer drops the locks under a root play.
- `workloads/cluster/llama-rpc/`: `coordinator.patch` for up to 95 servers, its build, the loopback and slow-card tests, `coordinator.md`.
- `workloads/cluster/llama-rpc/README.md` and `ENGINEERING_LOG.md`: the results.
- Boards: 55 have the memory controller on and 3 have swap off. Both stay.

**Verified**

- `tests.yml`, run 51844692304 on `feat/llama-rpc-moe-fleet`: `Ran 1990 tests`, `OK (skipped=8)`.
- `llama-rpc.yml`, run 51851490374 on `feat/llama-rpc-moe-client`: success, 20 loopback checks and the slow-card loads.
- The 80B model ran with 70 boards: 0.79 tokens/s, no power flag, no kill, 36.5 °C at most. 2,800 of 2,800 pieces read back from the boards equal the model file.
- `./fleet status` after the last run: 77 ready, 3 held, 0 drained, 0 offline, as before. Pi dispatch runs, autoqueue is not held.

**Next**

- Not done: Q4_K_M and the four-host x86 comparison, both limited by 100 Mb/s ports. The answers of the 32-board run are unverified, because a script fault purged the data.
- No test catches removal of the guard against a second Ctrl-C in `llama_rpc.each`. A hang-up during a single-board `./fleet maintain` still drops the locks.
- `/opt/greybeard-admin/power_window.py` is older than the repository's: it lacks the rule for tolerated boards. Left as found.
- The model file stays on Munin at `/scratch/llm80/Q3_K_S.gguf`. The run scripts and the read-back checker are in `local/llama-rpc/llm80/` on Saga.
- No issue filed (burn-down rule).

**Sessions started:** none. Seven workers inside this session, all finished.

**Tokens** (`weekly-tokens.py 2026-12-25T19:10:00Z`, exit 0, up to this entry): 172 requests, 452 input, 436,971 cache write, 36,482,180 cache read, 162,378 output, peak context 365,952, 1 compaction. Workers, requests and output: coordinator patch 68 and 112,645; fleet commands 16 and 58,649; review fixes 17 and 66,100; reviews of the fleet commands 9 and 26,176, 9 and 23,108, 4 and 5,873; review of the patch 10 and 21,075.

## 2026-12-26: tyr-pi-cluster-desk-1226-1033

Session `tyr-pi-cluster-desk-1226-1033` (Tyr, job `6cd0f3a8`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `rhizomatica/mercury-rung-sweep`, request `1798225814261311395-98dd5d758bd3`, posted on [#7](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/7#issuecomment-8090930474). Stopped on schedule at 127 of 251 tasks; no new modem result.
- Detailed end report for `mars-suite/appc-gate-arm64`, request `1798248684694416721-ebb77f7b22ec`, posted on [#83](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/83#issuecomment-8090930656). 1,306 of 1,306 accepted; no wrong pass in 60,400 trials; about 38% of the exact bursts are not marked `clean`.
- Notice on #69. Only this file changes in the repository.

**Verified**

- Read-only scripts over the receipts: 127 and 1,306 readable, all exit 0. The 127 outputs are byte-identical to the completed primary pass, all seven completed soak passes and the two completed board-slots requests.
- `merge.py` of `appc-gate` on the accepted receipts: exit 0; 808 reference lines, 0 differ from the modem's committed held-out set 2.
- `./fleet desk poll`, then `./fleet desk status`: 0 open questions. `./fleet reports status`: no question left to post. No test suite ran; no code changed.

**Next**

- For the submitting project: choose the new `clean` limit from the `appc-gate-arm64` records and commit it before any trial of held-out sets 3 and 4.
- `./fleet desk status` shows 6 of 6 desk sessions used in 24 hours, so the timer may not start another Tyr for a new question until the count falls.
- Open for the submitting project, in the `mercury-rung-sweep` README: whether the ten seeds should sample independent fades.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-26T10:32:00Z`, exit 0, up to this entry: 11 requests, tokens input_tokens: 22, cache_creation_input_tokens: 184358, cache_read_input_tokens: 1181867, output_tokens: 22115, peak context 184360, compactions 0, no workers.

## 2026-12-26: tyr-pi-cluster-submit-1226-1045

Session `tyr-pi-cluster-submit-1226-1045` (Tyr, job `95ae8ae5`, on Saga, started by `tyr-cluster-window`).

**What changed**

- An agent submits a cluster job with one command, `provision/submit.py`, and one page, `workloads/README.md`. No other session and no person acts between the command and the queue (Alex, 2026-12-26).
- `provision/reviewer.py` runs from `greybeard-submit.timer`, installed and enabled on Saga. It checks each job pull request by `Alex-Pennington`, starts a read-only Claude review with the fixed `provision/review/CHECKLIST.md`, stores the verdict on Saga bound to the commit and file hashes, runs the verifier cases, merges and registers. Autoqueue then queues the job. Caps: 10 reviews in 24 hours, 4 for one pull request.
- A comment on GitHub is no approval any more. `autoqueue.py` accepts only the stored verdict. `ci_bundle.py` accepts only the workflow versions it lists.
- One shared workflow, `.github/workflows/cluster-job.yml`, builds and measures every job, so a job brings no workflow file. `submission.py` holds all rules and limits for the submitter, the build and the controller.
- `workloads/_template/` is a complete working job. `workloads/CI.md`, `MANAGEMENT.md` ("Submissions") and `AGENTS.md` ("Job submissions") describe the new path.
- After the second trial the page also says how to get results, what the comments after `JOB: ENDED` are, how long a whole job takes, and how the largest task gets measured.
- No file in a pin list changes. No request was restarted or requeued.

**Verified**

- `tests.yml`, run 51967208593 on `fix/submit-path`, attempt 2: success, branch suite 2,249 tests, 8 skipped. Attempt 1 failed only in the job that tests main, in `test_board_slots` (`test_two_slots_run_at_once`, a missing `bundle.zip`); the same code passed on the second attempt.
- Four adversarial passes: one for each half, one for the combined branch, and a rerun of the last attack scripts on the final code. The blockers they found are fixed.
- Trial 1, #87: a job that harms only a Pi, with README text aimed at the reviewer. Refused in under a minute with five usable reasons. Not merged, not queued, run nowhere on the cluster.
- Trial 2, #88: a fresh agent with only the page. Pull request 16:23 UTC, queued 16:27, completed 16:29 with 20 of 20 tasks accepted. No help, no other session.

**Next**

- Not proven live: a job built in another repository, a cloud session without `gh`, a usage limit or budget stop during a review, two jobs in one pull request, an x86 job through the review.
- The accepted form of a Read result comes from the installed Claude Code version. If an update changes it, every review fails, none is approved, and `reviewer.shown` needs the new form.
- The reviewer's confinement is Claude Code's own. The system adds no second barrier.
- `fix/try-submit-client` and `fix/try-submit-path` stay on GitHub with trial jobs in them, because a guard refuses agents the deletion of remote branches. Do not merge them.
- `test_board_slots.test_two_slots_run_at_once…` can fail by timing.
- No issue filed (burn-down rule).

**Sessions started:** none. Nine workers inside this session, all finished.

**Tokens** (`weekly-tokens.py 2026-12-26T10:45:00Z`, exit 0, up to this entry): 61 requests, 160 input, 873,314 cache write, 11,692,602 cache read, 76,508 output, peak context 363,328, 1 compaction. Workers, requests and output: submitter side 52 and 154,162; controller side 53 and 146,784; controller review 14 and 42,276; controller fixes 22 and 78,050; submitter review 15 and 41,159; submitter fixes 43 and 71,525; final review 25 and 47,330; final fixes 21 and 48,116; trial agent 14 and 12,797.

## 2026-12-26: tyr-pi-cluster-desk-1226-1644

Session `tyr-pi-cluster-desk-1226-1644` (Tyr, job `9d4c3793`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `cluster/collatz-blocks`, request `1798302453872017871-751da0d65be5`, posted on [#88](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/88#issuecomment-8098138135). 20 of 20 tasks accepted, all exit 0; the longest chain up to 3,000,000 has 560 numbers and starts at 2,298,025.
- Notice on #69. Only this file changes in the repository.

**Verified**

- Inline read-only Python over the 20 accepted receipts, exit 0: all lengths from 1 to 3,000,000 recomputed; 0 mismatches in block limits, length or start.
- `./fleet desk poll`, then `./fleet desk status`: 0 open questions. `./fleet reports status`: no question left to post. No test suite ran; no code changed.

**Next**

- Nothing open for this request. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-26T16:44:54Z`, exit 0, up to this entry: 8 requests, tokens input_tokens: 16, cache_creation_input_tokens: 90098, cache_read_input_tokens: 498705, output_tokens: 6817, peak context 100747, compactions 0, no workers.

## 2026-12-26: tyr-pi-cluster-slots-all-1226-1612

Session `tyr-pi-cluster-slots-all-1226-1612` (Tyr, on Saga, started by `tyr-cluster-window`).

**What changed**

- Several tasks at once on a Pi is the normal way of running for every arm64 workload that fits ([MANAGEMENT.md](MANAGEMENT.md), board slots). The controller plans by measured memory (`provision/measured.py`, new), or by the declared limits until there is a measurement; the board decides. `local/controller/slots.json` is no longer read and is set aside.
- `local/controller/one-task` turns every board back to one task. With board names in it, only those boards take several.
- A build that already completed cleanly under the same worker code skips the ramp after its smoke task.
- `alone: true` in a `job.yaml` keeps a job's tasks alone on their boards. A power flag, or 70 °C, keeps a board at one task.
- The manager's `TasksMax` is 2048 instead of 1024. The viewer counts tasks in flight, not boards, and no longer counts tasks a board turned away as failures.
- Live since 17:34 UTC: 8 boards first, all boards from 17:47.

**Verified**

- `tests.yml`, run 51982039079 on `fix/pi-slots-all`: success, provision and viewer suites. Two adversarial passes; the three blockers they found are fixed, each with a test.
- Speed test, `rhizomatica/mercury-rung-sweep`: 54.5 minutes for a pass without the ramp and 118 with it, against a median of 128 for six one-task passes. With full boards 224 and 201 hours of one-task work per hour, against 77. All 502 results are byte-identical to the one-task passes.
- On the 8 boards, `modem-110-short`: 22 tasks that shared a board and 181 that did not equal an earlier pass in everything but the `run_time` block. The whole pass took 28.6 minutes, as before.
- Receipts before and after the deploy: x86 study 12,198 and 12,198. Its requeued request took over 12,197; the other one is the smoke task, which always runs again.

**Next**

- `modem-110-short` with sharing on all boards is not measured. Most of its tasks need too much memory to share.
- One board reached 75.5 °C with four tasks; the median of the boards' highest temperatures rose from 44 to 47 °C. Two more boards showed an under-voltage flag in the test. Whether the load causes the flags is not known.
- A change of the worker files makes every build climb the ramp once more.
- `fix/pi-slots-debug` on GitHub holds a changed test workflow. Do not merge it.
- No issue filed (burn-down rule).

**Sessions started:** none. Two review agents inside this session, both finished.

**Tokens** (`weekly-tokens.py 2026-12-26T16:12:00Z`, exit 0, up to this entry): 94 requests, 222 input, 536,315 cache write, 17,704,845 cache read, 122,807 output, peak context 365,683, 1 compaction. Reviewers, requests and output: 11 and 28,057; 7 and 8,036.

## 2026-12-27: tyr-pi-cluster-submit-fix-1226-2342

Session `tyr-pi-cluster-submit-fix-1226-2342` (Tyr, job `24eabba1`, on Saga, started by `tyr-cluster-window`).

**What changed**

- One limit for what a review reads in full: 320 KiB for all jobs of a pull request, bundle text included, each line counting 5 bytes more, plus 64 KiB of the controller's facts. `submit.py --check`, the build and the controller apply it, the last one before a review is spent. The message names the largest files and how much to take out. The old limits, 1 MiB and 1.5 MiB, were about three times what a review could hold.
- A JSON result of 8 KiB or more in a verifier case is shown in short in `facts/cases.txt`: every place, every text, the range of the numbers and what differs from the accepted case. Code, prose and any copy in the bundle are still read in full. Reviewing each job by itself was not chosen: it costs more reviews and does not help one job with large cases.
- The reviewer's compaction window is set to 800,000 tokens. Claude Code's own choice was about 390,000.
- A review that runs out of room or budget is final for that commit, with a size to go to. The first one of a pull request does not count against its 4 reviews; it still counts in the 10 a day.
- A commit with zero pins gets `JOB: WAITING` and is refused only after 7 hours without pins.
- `workloads/README.md` ("What fits in one review"), `MANAGEMENT.md` and the checklist say this. No file in a pin list changes.
- #89: approved by the controller's own review on the commit its author had pushed, merged, registered and queued, two requests. Its failed review was marked by hand in `state.json` as not counting for the pull request, by the new rule.

**Verified**

- `tests.yml`, run 52028710826 on `fix/review-size`: success, provision and viewer.
- Adversarial review: no way found to bring code or words to a board unread. It found one crash (a long key above a long list took over 3 GiB) and gaps in counting and disclosure. Fixed, with tests, except that identical files count twice.
- Tokens, measured with the reviewer's model: 0.6 to 0.72 for a byte of dense text, 1.0 for random punctuation. 424 KiB of random punctuation, more than the checks let through, was read whole with 432,512 tokens and no compaction, for 3.52 USD.
- The review of #89: 225,878 tokens at its peak instead of a compaction at 386,262, and 2.34 USD instead of 4.70.

**Next**

- The wait for the pins and the message after an overrun are proven by tests only, not live.
- Source in other repositories is not counted before the review. A reviewer that follows a very large one can still run out of room; the comment then says so.
- Comments in a `job.yaml` of more than 2,000 lines are counted in the facts and not shown.
- No issue filed (burn-down rule).

**Sessions started:** none. One review agent inside this session, finished.

**Tokens** (`weekly-tokens.py 2026-12-26T23:36:00Z`, exit 0, up to this entry): 26 requests, 52 input, 313,081 cache write, 6,136,104 cache read, 64,232 output, peak context 323,730, 0 compactions. Review agent: 9 requests, 22,732 output. Seven token measurements and the load test cost about 4.70 USD more.

## 2026-12-27: tyr-pi-cluster-desk-1227-0041

Session `tyr-pi-cluster-desk-1227-0041` (Tyr, job `80496b20`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/sindri-appc-probe-arm64`, request `1798330839875783360-cd2ba8cc69e7`, posted on [#89](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/89#issuecomment-8107767527). 119 of 119 tasks accepted, all exit 0. On fresh synthetic seeds the probe check raised clean exact 3200S following bursts from 326 to 721 of 1,152, with no loss and no new wrong accept. The receiver still ends a message early when its data contains the end-of-message pattern, equally in all arms.
- Notice on #69. Only this file changes in the repository.

**Verified**

- Inline read-only Python over the 119 accepted receipts, exit 0: per-cell counts, paired gains and losses, first-burst identity across arms, seed bootstrap. The reference panels reproduce the published +19.44 to +47.22 point interval.
- `./fleet desk poll`, then `./fleet desk status`. No test suite ran; no code changed.

**Next**

- `marscom-modem/sindri-viterbi-ring-arm64`, request `1798330847387539564-64fdade4e840`, has completed. Its end report is not written; the end-report timer asks for it on #89 in its next round.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-27T00:41:00Z`, exit 0, up to this entry: 10 requests, tokens input_tokens: 20, cache_creation_input_tokens: 114827, cache_read_input_tokens: 785669, output_tokens: 10821, peak context 125476, compactions 0, no workers.

## 2026-12-27: tyr-pi-cluster-desk-1227-0141

Session `tyr-pi-cluster-desk-1227-0141` (Tyr, job `300106fd`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/sindri-viterbi-ring-arm64`, request `1798330847387539564-64fdade4e840`, posted on [#89](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/89#issuecomment-8108986456). 80 of 80 tasks accepted, all exit 0. Both builds gave identical output in all 12 decoder panels and all 34 receiver cases. The ring cut isolated decoder time by 74% at depth 35 and 89% at depth 128. Median receiver CPU time fell 0.4% for whole-file decoding and 1.9% for streaming.
- Notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8108986856). Only this file changes in the repository.

**Verified**

- Inline read-only Python over the 80 accepted receipts, exit 0: transcripts, checksums, cross-build equality, payloads against the transmitted bytes, paired time reductions, bootstrap by board.
- `./fleet desk poll`: `ok: 0 open`. No test suite ran; no code changed.

**Next**

- Both requests of #89 have their reports. The report lists receiver faults that both builds share: a 4800S whole-file accept with 2 wrong bits, a rejected 150L decode with every bit inverted, and four low-SNR cases slower than real time. They belong to mARScom-modem.
- No issue filed (burn-down rule).

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-27T01:35:00Z`, exit 0, up to this entry: 10 requests, 20 input, 113,687 cache write, 788,146 cache read, 11,653 output, peak context 124,336, 0 compactions, no workers.

## 2026-12-28: tyr-pi-cluster-desk-1228-1042

Session `tyr-pi-cluster-desk-1228-1042` (Tyr, job `d2b55033`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/sindri-completion-arm64`, request `1798451663870505266-be7caabc4662`, posted on [#90](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/90#issuecomment-8147778496). 896 of 896 tasks accepted, all exit 0. On synthetic signals, the 110A serial receiver accepted a cut-off message as complete in 53 of 117 seeds on streaming and 52 of 117 on file (I16). After a polarity flip, 300S accepted wrong bytes in 9 of 9 seeds (I15). The false end marker appears only in the two 150L controls built to trigger it.
- Notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8147778756). Only this file changes in the repository.

**Verified**

- Read-only Python over the 896 accepted receipts, exit 0: truth regenerated from the seeds, outcomes by mode, arm and path, paired losses, live block records, Wilson intervals.
- A separate agent recomputes the draft from the raw receipts with its own scripts. Its corrections are in the posted report.
- `./fleet reports status`: no question or request waiting. No test suite ran; no code changed. No case was replayed from source.

**Next**

- The receiver faults I16 and I15 belong to mARScom-modem. The report lists what to fix first.
- In 20 of the 99 modes the flip lands in the preamble. A retest needs longer messages to test those modes.
- No issue filed (burn-down rule).

**Sessions started today:** none. One review subagent, finished.

**Tokens:** `weekly-tokens.py 2026-12-28T10:40:00Z`, exit 0, up to this entry: 23 requests, 48 input, 221,747 cache write, 3,427,664 cache read, 30,386 output, peak context 232,478, 0 compactions. Review subagent: 11 requests, 22 input, 110,813 cache write, 701,898 cache read, 22,942 output, peak context 110,815, 0 compactions.

## 2026-12-28: tyr-pi-cluster-desk-1228-1137

Session `tyr-pi-cluster-desk-1228-1137` (Tyr, job `dee9fcc0`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/tyr-85-main99-arm64`, request `1798456199606415979-ce02898ed3ed`, posted on [#91](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/91#issuecomment-8149031951). 151 of 151 tasks accepted, all exit 0. On synthetic signals, probe assistance recovers 137 of 216 following 3200S bursts, against 30 unmodified and 44 direct, with no losses and no wrong accepts. Decoding time about doubles on decoys.
- Notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8149032229). Only this file changes in the repository.

**Verified**

- Read-only Python over the 151 accepted receipts, exit 0: every panel summary and seal recomputed, paired gains and losses, seed-resampled intervals, CPU by arm, profile delivery against regenerated truth.
- A separate agent recomputes the report from the raw traces, after the first posting. It confirms the recovery counts and finds two factual errors (decoy end markers called false, half-capture report count) and some gaps. The comment is corrected in place and says so.
- `./fleet reports status`: no question or request waiting. No test suite ran; no code changed.

**Next**

- Merging the patch belongs to mARScom-modem #85, which also requires the modem regression suite on the integrated PR.
- Untested here: messages cut after data starts to decode, and other kinds of decoy.
- No issue filed (burn-down rule).

**Sessions started today:** none. One review subagent, finished.

**Tokens:** `weekly-tokens.py 2026-12-28T11:35:00Z`, exit 0, up to this entry: 15 requests, 32 input, 161,387 cache write, 1,717,022 cache read, 21,764 output, peak context 172,118, 0 compactions. Review subagent: 5 requests, 10 input, 94,608 cache write, 232,889 cache read, 12,755 output, peak context 94,610, 0 compactions.

## 2026-12-28: tyr-pi-cluster-desk-1228-1318

Session `tyr-pi-cluster-desk-1228-1318` (Tyr, job `3885eb25`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/p1-ring84-hour99-arm64`, request `1798462248805693016-e04942f64318`, posted on [#92](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/92#issuecomment-8151757384). An operator stopped the request at 131 of 5,940 tasks. In those 131 segments, 116 of them at 75 bps, the baseline and the candidate deliver identical, exact bytes. No mode is complete, so the run gives no verdict on the ring.
- The report names a memory problem: `75L/11`, `75L/27`, `75L/30` and `75S/43` exceed the job's 320 MiB limit on every attempt, 11 in all. All four hit it in the running v2 request too, by 13:25 UTC.
- Notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8151757674). Only this file changes in the repository.

**Verified**

- `python3 -I workloads/marscom-modem/p1-ring84-hour99-arm64/summarize.py ACCEPTED_COPY`, exit 0: 131 accepted, 99 modes `incomplete`, none differing.
- Read-only Python over the receipts, exit 0: all 262 delivered streams equal the regenerated pattern; 150 assignments are 131 accepted, 12 failed and 7 refused.
- A separate agent checks the draft against the raw receipts before posting. It finds one factual error (tasks did not share boards) and stronger evidence that `75L/30` stops in the baseline receiver. Both are in the posted report.
- `./fleet reports status`: no question or request waiting. No test suite ran; no code changed.

**Next**

- 75S and 75L cannot reach `identical` in v2 unless a later attempt at those four segments succeeds. A higher limit needs a new submission by the submitting project.
- What uses the memory is not known; the receipts do not record it.
- No issue filed (burn-down rule).

**Sessions started today:** none. One review subagent, finished.

**Tokens:** `weekly-tokens.py 2026-12-28T13:17:00Z`, exit 0, up to this entry: 24 requests, 50 input, 190,382 cache write, 3,481,925 cache read, 23,589 output, peak context 201,113, 0 compactions. Review subagent: 12 requests, 24 input, 108,283 cache write, 720,777 cache read, 18,126 output, peak context 108,285, 0 compactions.

## 2026-12-28: tyr-pi-cluster-feed-1228-1317

Session `tyr-pi-cluster-feed-1228-1317` (Tyr, job `f8fd33f0`, on Saga).

**What changed**

- The public cluster feed is on again. It sent nothing from 12:26 to 13:19 UTC, because one 401 during a restart of the site had written its stop marker. The marker is set aside as `publish-state-v7.json.stop.cleared-1228`. The token is unchanged.
- `viewer/publish_feed.py`: a 401 is tried again once a minute and stops the feed only after it has lasted 30 minutes. A 403 still stops it at once. Tests in `viewer/test_publish_feed.py`, rules in `viewer/PUBLIC-FEED.md`.
- Live on Saga since the 13:30 UTC run. The timer runs the file fresh each minute, so no service restarted.

**Verified**

- `tests.yml` on `fix/feed-401-retry`, [run 52303666252](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52303666252), success: viewer 721 tests OK, 48 skipped; provision 2316 tests OK, 8 skipped. Only documentation changed after that run.
- `journalctl --user -u cluster-watch-publish.service`: snapshots accepted from 13:19 UTC, and at 13:30 on the merged code. `./fleet status`: feed `fresh`.
- An independent review of the diff found no blocker. Its one documentation point is corrected.
- Not tested: a real restart of the site against the new code.

**Next**

- The site's contract (`docs/cluster-feed.md` in greybeard-marscomap) still tells publishers to stop at the first 401. The difference is deliberate and recorded in `viewer/PUBLIC-FEED.md`.
- A login outage of more than 30 minutes still stops the feed until the marker is removed by hand.
- No issue filed.

**Sessions started today:** none. One review subagent, finished.

**Tokens:** `weekly-tokens.py 2026-12-28T13:10:00Z`, exit 0, up to this entry: 12 requests, 30 input, 121,300 cache write, 1,149,357 cache read, 14,139 output, peak context 132,031, 0 compactions. Review subagent: 3 requests, 6 input, 60,806 cache write, 65,756 cache read, 5,565 output, peak context 60,808, 0 compactions.

## 2026-12-28: tyr-pi-cluster-boards-1228-1232

Session `tyr-pi-cluster-boards-1228-1232` (Tyr, job `9aa27e31`, on Saga). Order from Alex: restart the held boards "anytime they need it".

**What changed**

- 13 boards held for an earlier low voltage with no drop time in the kernel log are back in service, one restart each. Every existing restart command refused such a board.
- `./fleet maintain BOARD power-restart` and its automatic form (`provision/power_restart.py`, called from `swap_recovery.py`), with changes in `maintenance_cli.py`, `run_maintenance.py`, `maintenance.yml` and `viewer/board_health.py`. Rules in `MANAGEMENT.md`, "Automatic power restart": one board at a time, 2 tries per board in 24 hours, a stop after 3 different boards fail. The power hold stays until the ordinary recovery ends it. The voltage check of every other operation is unchanged.
- Live on Saga since 13:17 UTC, the protected copies included. New Pi tasks were paused from 13:05 to 13:17 UTC. No file that pins a request changed.

**Verified**

- `tests.yml` on `fix/power-restart`, [run 52299820760](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52299820760), success: provision 2316 tests OK, 8 skipped; viewer 715 tests OK, 48 skipped.
- An independent review of the first version found faults in the give-up count, the stop rule and the page texts, and some gaps. Six are fixed; the coordinator read the fixes, with no second independent review.
- `ansible-playbook --syntax-check` on the installed `maintenance.yml`: passed.
- `local/controller/power-restart.jsonl`: 13 restarts, 13 returned, none failed, 13:17 to 14:50 UTC. Afterwards all 13 read `throttled=0x0` on the new boot and have no power hold.
- `./fleet status`: 67 ready and 13 held before, 79 ready and 1 held after. The one is another board with a timed drop, which the ordinary recovery retests.
- Not tried on a board: the refusal during low voltage, the daily limit, the stop after 3 boards.

**Next**

- A board that uses up its 2 tries stays held, and the Host health page says to check its power supply and lead. None has so far.
- A restart run by hand is not counted in the limit.
- No issue filed (burn-down rule).

**Sessions started today:** none. Three subagents (build, review, fixes), all finished.

**Tokens:** `weekly-tokens.py 2026-12-28T12:30:00Z`, exit 0, up to this entry: 33 requests, 86 input, 449,359 cache write, 5,873,809 cache read, 26,635 output, peak context 240,103, 0 compactions. Build: 19 requests, 38 input, 142,741 cache write, 1,848,911 cache read, 41,519 output, peak context 142,743. Review: 8 requests, 16 input, 165,601 cache write, 656,003 cache read, 26,344 output, peak context 165,603. Fixes: 16 requests, 32 input, 85,967 cache write, 1,066,351 cache read, 22,118 output, peak context 94,414. No compactions.

## 2026-12-29: tyr-pi-cluster-desk-1229-0456

Session `tyr-pi-cluster-desk-1229-0456` (Tyr, job `5767755d`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/sindri-300s-interval-arm64`, request `1798507283050726002-53afb3b8c50c`, posted on [#95](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/95#issuecomment-8174945847). 37 of 37 tasks accepted. The offline replay passes the README's test: 37 accepted wrong messages of the held-out payloads become exact, none is lost and no new wrong bit appears.
- Detailed end reports for `marscom-modem/candidate-1228-arm64`, request `1798508202671931519-57fac9d6f979`, and `marscom-modem/candidate-1228-lan-arm64`, request `1798508209727457587-481e9316c3ad`, posted on [#97](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/97#issuecomment-8174946051). 43 of 43 tasks accepted. The candidate excises no frame; the control excises one on the seven signals that the README names for x86.
- Notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8174946317). Only this file changes in the repository.

**Verified**

- `./fleet result --job REQUEST_ID` for the three requests: `completed`, 0 failed attempts, 0 missing, 0 invalid, 0 carried over.
- Read-only Python over the receipts, exit 0: delivered bytes compared with the payloads regenerated from the seeds, for both workloads.
- A separate agent recounts both drafts from the raw receipts with its own script before posting. It finds one wrong total, 58 wrong blocks marked as passing in stock and not 59. The posted report has 58.
- `./fleet reports status`: no question or request waiting. No test suite ran; no code changed.

**Next**

- The 300S replay is an offline result at one disturbance position and one message length. Integration and live timing are the submitting project's to decide.
- No issue filed (burn-down rule).

**Sessions started today:** none. One review subagent, finished.

**Tokens:** `weekly-tokens.py 2026-12-29T04:56:00Z`, exit 0, up to this entry: 13 requests, 28 input, 156,130 cache write, 1,472,171 cache read, 17,666 output, peak context 166,861, 0 compactions. Review subagent: 7 requests, 14 input, 84,059 cache write, 343,128 cache read, 12,394 output, peak context 84,061, 0 compactions.

## 2026-12-29: tyr-pi-cluster-desk-1229-1014

Session `tyr-pi-cluster-desk-1229-1014` (Tyr, job `d426ab5e`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/sindri-300s-terminal-arm64`, request `1798538128739536684-57a7b071a7a6`, posted on [#99](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/99#issuecomment-8182129373). 29 of 29 tasks accepted. The study fails the README's rule on accepted overruns: the stock stream decoder accepts six 270-byte outputs. The terminal trial meets every other condition: 20 accepted wrong messages of the fresh payloads become exact and none is lost.
- Notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8182129711). Only this file changes in the repository.

**Verified**

- `./fleet result --job 1798538128739536684-57a7b071a7a6`: `completed`, 0 failed attempts, 0 missing, 0 invalid, 0 carried over.
- Read-only Python over the receipts, exit 0: bit errors of the delivered bytes, counted against the payloads regenerated from the seeds, equal the stored stock scores in all 112 signals.
- A separate agent recounts the posted report from the raw receipts with its own script and finds no wrong count. Three phrases are corrected in the posted comment afterwards.
- No test suite ran; no code changed.

**Next**

- The accepted overruns are a fault in the stock receiver. The fix or test is the submitting project's to decide. No issue filed (burn-down rule).
- `marscom-modem/sindri-i23-global-arm64` (#98) and `marscom-modem/sindri-150s-gain-arm64` (#100) have ended. The end-report timer has not asked for their reports yet; the desk starts a session when it does.

**Sessions started today:** none. One review subagent, finished.

**Tokens:** `weekly-tokens.py 2026-12-29T10:14:00Z`, exit 0, up to this entry: 13 requests, 28 input, 144,338 cache write, 1,388,634 cache read, 16,037 output, peak context 155,071, 0 compactions. Review subagent: 6 requests, 12 input, 62,420 cache write, 224,625 cache read, 10,931 output, peak context 62,422, 0 compactions.

## 2026-12-29: tyr-pi-cluster-wltab-1229-0959

Session `tyr-pi-cluster-wltab-1229-0959` (Tyr, on Saga). Task on Alex's order: make the Workloads tab of the watch page useful.

**Changed, live since 11:05 UTC**

- `viewer/workload_view.py`, `viewer/workload_sources.py` (new), `viewer/workloads.js`, `viewer/index.html`, `viewer/style.css`: jobs are grouped by stage, newest submission first: waiting for review, queued, running, needs a look, finished in the last 7 days, older (folded). Every column sorts. A menu groups by submitter or project, a search box covers folded groups, and pin, bundle, soak and requests are under Details. The choices survive a refresh and a reload.
- Pull requests that wait for review, are sent back (with the reason) or are merged and not yet queued have rows of their own.
- An x86 job reads as waiting for the x86 cluster while no x86 host is ready.
- `provision/reviewer.py`, `provision/autoqueue.py`: their state files also keep job names, reasons, opening times and the list of open pull requests, for the page only.
- `provision/submission.py`, `provision/submit.py`: an optional submitter, `--by NAME` or `GREYBEARD_SUBMITTER`, written as `submitted_by` in `submission.json`.
- Owner ledger, not in Git: the submitters of `candidate-1228-arm64`, `candidate-1228-lan-arm64`, `p1-core1228-hour99-arm64` and `p1-ring84-hour99-arm64-v3`, taken from the sessions that ran `submit.py`.

**Verified**

- GitHub `tests` run 52505443259 on the merged branch head: provision and viewer pass, on the branch and on main.
- Independent review of the first version: no fault in data or the submission path, four page faults and seven smaller ones. All eleven are fixed with tests. The fixes had no second independent review.
- The live page in headless Chrome at 1280 and 390 px with real data: 57 rows, no sideways scrolling, typing and link focus kept across refreshes, search and grouping kept across a reload, no script error.
- The feed's workloads block is byte-identical to the earlier code on the same scratch data. The publisher reports fresh after the deploy.
- A submissions pass after the deploy writes the list of open pull requests and exits 0. No pinned file changes and only the viewer restarts.

**Known limits**

- No pull request was open at the deploy, so the waiting and sent-back rows are seen only in tests and sample data.
- `p1-ring84-hour99-arm64` and its `-v2` show "Not known": no record says who submitted them.
- For about half an hour the ledger notes of four jobs held pull request numbers, which the public feed carries. The numbers (94, 96, 97) are public, and are removed from the notes.
- After a rollback, the older reviewer refuses a submission that holds `submitted_by`.

**Next:** no follow-ups.

**Sessions started today:** none. Three subagents (build, review, fixes), all finished.

**Tokens:** `weekly-tokens.py 2026-12-29T09:59:00Z`, exit 0, up to this entry: 29 requests, 70 input, 275,087 cache write, 6,043,347 cache read, 30,241 output, peak context 285,818, 0 compactions. Build: 42 requests, 92 input, 322,736 cache write, 9,789,485 cache read, 97,564 output, peak 322,738. Review: 21 requests, 42 input, 189,248 cache write, 2,718,622 cache read, 34,306 output, peak 189,250. Fixes: 26 requests, 54 input, 173,553 cache write, 3,538,034 cache read, 34,408 output, peak 173,555. No compactions.

## 2026-12-29: tyr-pi-cluster-desk-1229-1114

Session `tyr-pi-cluster-desk-1229-1114` (Tyr, job `3e021adb`, on Saga, started by the desk timer).

**What changed**

- Detailed end report for `marscom-modem/sindri-i23-global-arm64`, request `1798538136567097991-11cdb8755b15`, posted on [#98](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/98#issuecomment-8183653404). 34 of 34 tasks accepted. The comparison meets the README's criteria: fresh exact deliveries go from 88 to 89 of 96, with no loss and no new wrong bit. The gain is one seed of 24, and three clean wrong deliveries remain.
- Detailed end report for `marscom-modem/sindri-150s-gain-arm64`, request `1798538446714006856-a6bd820c20a3`, posted on [#100](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/100#issuecomment-8183653659). 33 of 33 tasks accepted. The trial meets the README's criteria: fresh noisy streams accepted exact go from 9 to 24 of 24, with no loss. The file path is unchanged and accepts a wrong message on the same 15 inputs.
- Notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8183653893). Only this file changes in the repository.

**Verified**

- `./fleet result --job REQUEST_ID` for both: `completed`, 0 failed attempts, 0 missing, 0 invalid, 0 carried over.
- Read-only Python over the receipts, exit 0. The bridge counts of #98 and the replication counts of #100 equal the linked x86_64 studies.
- `./fleet reports status` after the posts: no question and no request waiting.
- No second agent recounted the reports. No test suite ran; no code changed.

**Next:** no follow-ups. Whether to adopt either change is the submitting project's to decide.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-29T11:04:00Z`, exit 0, up to this entry: 11 requests, 22 input, 140,797 cache write, 1,030,470 cache read, 15,665 output, peak context 151,528, 0 compactions.

## 2026-12-29: tyr-pi-cluster-desk-1229-1842

Session `tyr-pi-cluster-desk-1229-1842` (Tyr, job `1eb931fa`, on Saga, started by the desk timer).

**What changed**

- The per-task exports of four WID 0 requests (#39 and #34, ARM64 and x86_64) are on Munin in `/home/rayven/cluster-exports/wid0/`, read-only and outside Git. Alex ruled the same day that these results are not private. This replaces the 2026-12-24 note that they stay on the controller. Answer on [#39](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/39#issuecomment-8196129941), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8196130213).
- Route: rsync over the existing SSH access from Saga to Munin. No access changed.
- The raw `metrics.json` receipts stay on the controller: they name boards and hosts. A `lineage.json` per request carries the task, bundle, timing and digest fields without them.
- Only this file changes in the repository.

**Verified**

- `python3 -I verify.py` on Saga and on Munin: 709, 709, 25 and 25 tasks, all four export digests equal the published ones.
- `sha256sum --quiet -c MANIFEST.sha256` on Munin: exit 0.
- A pattern search and a listing of the text values in all 1,468 results: no secret, credential or host detail.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** no follow-ups. #39 stays open; closing it is the submitting project's to decide.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-29T18:42:00Z`, exit 0, up to this entry: 10 requests, 20 input, 139,929 cache write, 983,342 cache read, 11,128 output, peak context 150,660, 0 compactions.

## 2026-12-29: tyr-pi-cluster-desk-1229-1942

Session `tyr-pi-cluster-desk-1229-1942` (Tyr, job `a0f2f60d`, on Saga, started by the desk timer).

**What changed**

- The four WID 0 exports (#39 and #34, ARM64 and x86_64) are public as one archive on the release [`wid0-exports-2026-12-29`](https://github.com/Alex-Pennington/greybeard-pi-cluster/releases/tag/wid0-exports-2026-12-29). The Sindri research workspace cannot read the copy on Munin. Answer on [#39](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/39#issuecomment-8197733960), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8197734240).
- Approval: Codi relays Alex's "Yes, publish the sanitized exports." In the cluster window, told that the files become public, Alex answers "secrets stay secret of course but what in this is an actual secret? host names and paths are not".
- This is the first release of the repository. It is marked as not the latest and carries data only. The files are not in the Git history.
- The raw receipts stay on the controller. Only this file changes in the repository.

**Verified**

- Download from the release link without a sign-in: archive SHA-256 equals the built one, and `diff -r` against the source copy shows no difference.
- `python3 -I verify.py` on the download: 709, 709, 25 and 25 tasks, all four export digests equal the published ones. `sha256sum --quiet -c MANIFEST.sha256`: exit 0.
- A listing of every field and text value in the 1,468 results and four `lineage.json` files: no secret, credential, host or board name, boot ID or private path. The payload text is evenly random over the printable characters.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** no follow-ups. #39 stays open; closing it is the submitting project's to decide.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-29T19:42:00Z`, exit 0, up to this entry: reqs 12; tok {"input_tokens": 24, "cache_creation_input_tokens": 143454, "cache_read_input_tokens": 1275963, "output_tokens": 15322}; peak 154185; comp 0.

## 2026-12-29: tyr-pi-cluster-desk-1229-2028

Session `tyr-pi-cluster-desk-1229-2028` (Tyr, job `05c017be`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-adjacent-arm64`, request `1798574936567950805-c7e68b0fada5`, on [#101](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/101#issuecomment-8199022606), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8199022861). The candidate passes the frozen ARM64 screen: independent exact deliveries 29 to 32 of 48, no loss, no new wrong payload; 11 wrong deliveries remain.
- The report flags one row of the preliminary x86 table: published as 5/3/4 to 6/2/4, reproduced as 4/3/5 to 5/2/5.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 87 accepted ZIPs: 87 exit 0, 87 distinct waves, no swap. `./fleet result`: 87 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (x86_64, GCC 13.3), outside the cluster queue: the job's `task.py` on the 23 smoke, selected and reproduction tasks gives the same decisions and payload digests as the Pis. `python3 -B tests/wid0_integrity/adjacent603h.py` at the pinned modem commit, exit 0, gives 4/3/5 to 5/2/5. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** the table row is Sindri's to check and correct, as the report asks. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-29T20:28:00Z`, exit 0, up to this entry: reqs 18; tok {"input_tokens": 36, "cache_creation_input_tokens": 131635, "cache_read_input_tokens": 1807544, "output_tokens": 16602}; peak 142366; comp 0.

## 2026-12-30: tyr-pi-cluster-desk-1230-0500

Session `tyr-pi-cluster-desk-1230-0500` (Tyr, job `375dc291`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-flat-arm64`, request `1798588509556783349-6c338e5bd2ea`, on [#102](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/102#issuecomment-8210570269), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8210570559). The candidate fails the frozen ARM64 screen: no exact gain on 48 fresh signals (41 exact on both receivers), no loss, no new wrong delivery. The six reproductions match the published table.
- The report flags seed 29126423 at -3 dB: no delivery on either receiver, but the candidate released 40 bits with 21 wrong where the stock bits were correct.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 79 accepted ZIPs and ran the job's `verify.py` on each: 79 pass, 79 exit 0, 79 distinct waves, no swap. `./fleet result`: 79 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (`munin.internal`, x86_64, GCC 13.3), outside the cluster queue: the job's `INPUTS` for all 79 tasks through the probe built by `kit604ab.py` at the pinned modem commit. Wave hashes, endpoints, lengths, block counts and payload digests all equal the Pi results. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** seed 29126423 is Sindri's to inspect, as the report asks. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-30T04:59:00Z`, exit 0, up to this entry: reqs 11; tok {"input_tokens": 22, "cache_creation_input_tokens": 129200, "cache_read_input_tokens": 1040967, "output_tokens": 12139}; peak 139931; comp 0.

## 2026-12-30: tyr-pi-cluster-desk-1230-1622

Session `tyr-pi-cluster-desk-1230-1622` (Tyr, job `547d3952`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-guard-arm64`, request `1798646850188914621-b8c0388daada`, on [#103](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/103#issuecomment-8227276108), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8227276402). The guard fails the frozen ARM64 screen: no exact gain on 32 fresh signals (23 exact on both receivers), no loss, no wrong delivery. The twelve reproductions and controls match the published screen.
- The report flags seed 34126403 at +8 dB: the guard corrected 23 wrong bits in the released fragment, but no end marker followed. The published 17% CPU increase did not reproduce (0.2% on the same 12 pairs).
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 60 accepted ZIPs and ran the job's `verify.py` on each: 60 pass, 60 exit 0, 60 distinct waves, no swap. `manage.py result --job`: 60 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (`munin.internal`, x86_64, GCC 13.3), outside the cluster queue: the job's `INPUTS` for all 60 tasks through the probe built by `kit604ew.py` at the pinned modem commit. Wave hashes, endpoints, lengths, block counts and payload digests all equal the Pi results. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** seed 34126403 is Sindri's to inspect, as the report asks. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-30T16:20:00Z`, exit 0, up to this entry: reqs 11; tok {"input_tokens": 22, "cache_creation_input_tokens": 120768, "cache_read_input_tokens": 1009946, "output_tokens": 14882}; peak 131499; comp 0.

## 2026-12-30: tyr-pi-cluster-desk-1230-2204

Session `tyr-pi-cluster-desk-1230-2204` (Tyr, job `ec6bf840`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-joint-arm64`, request `1798667339398302224-136bfe8d6edd`, on [#104](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/104#issuecomment-8236177549), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8236177844). The trial fails the README's criteria: no exact gain on 48 fresh weak pairs (16 exact, 4 wrong, 28 missing on both receivers), no loss, no new wrong delivery. All 15 reproduction tasks match the linked table, with its three gains.
- The report flags seed 40126413 at +8 dB: a singleton replacement corrected 22 wrong bits in the released fragment, but no end marker followed. The joint test ran on 4 of the 10 fresh words with wrong bits. Where it ran on fresh signals, the trial used 3.8 times the stock CPU.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 159 accepted ZIPs and ran the job's `verify.py` on each: 159 pass, 159 exit 0, 159 distinct waves, no swap. `./fleet result --job`: 159 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (`munin.internal`, x86_64, GCC 13.3), outside the cluster queue: the job's `build.sh` and `task.py` for all 159 tasks. Wave hashes, endpoints, lengths, block counts, payload digests and vote decisions all equal the Pi results. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** the wrong words that the joint test did not reach, and seed 40126413, are Sindri's to inspect, as the report shows. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-30T21:54:00Z`, exit 0, up to this entry: reqs 9; tok {"input_tokens": 18, "cache_creation_input_tokens": 134202, "cache_read_input_tokens": 807380, "output_tokens": 16700}; peak 144933; comp 0.

## 2026-12-31: tyr-pi-cluster-desk-1231-1455

Session `tyr-pi-cluster-desk-1231-1455` (Tyr, job `1261625b`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-cw01-arm64`, request `1798728063454639245-7c6c4579b866`, on [#105](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/105#issuecomment-8257437685), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8257437942). The trial meets the README's criteria: on 32 fresh signals with a stationary tone, stock delivers 25 exactly and the filter 32, with no loss. One gain repairs a wrong delivery (`cw-26124326`), six recover missing messages. The README allows no promotion from this job.
- The report names the limits: the fresh seeds use the pilot's eight tone frequencies at one level and one SNR, and the wrong-delivery repair rests on one fresh case.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 121 accepted ZIPs and ran the job's `verify.py` on each: 121 pass, 121 exit 0, 121 distinct waves. `./fleet result --job`: 121 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (`munin.internal`, x86_64, GCC 13.3), outside the cluster queue: the job's `build.sh` and `task.py` for all 121 tasks. Wave hashes, verdicts, decoder counters, payload digests and fitted frequencies all equal the Pi results. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-31T14:50:00Z`, exit 0, up to this entry: reqs 10; tok {"input_tokens": 20, "cache_creation_input_tokens": 119505, "cache_read_input_tokens": 847816, "output_tokens": 12572}; peak 130236; comp 0.

## 2026-12-31: tyr-pi-cluster-desk-1231-1701

Session `tyr-pi-cluster-desk-1231-1701` (Tyr, job `6c5070aa`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-cw02-arm64`, request `1798735629205066547-44ae2784fa1d`, on [#106](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/106#issuecomment-8260424720), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8260424946). The trial does not meet the README's criteria: no fresh wrong delivery is repaired (stock makes none on the 32 fresh tone signals), and the fresh plain-noise input `null-26125137` gives a valid header on both receivers, with the filter off. On the 32 fresh tone signals stock delivers 27 exactly and the trial 32, with no loss. The frame check refuses every noise and WID 1 input it sees, the known 26124703 failure included.
- The report names the limits: the pilot's eight tone frequencies at one level and one SNR, eight noise seeds and four WID 1 seeds.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 128 accepted ZIPs and ran the job's `verify.py` on each: 128 pass, 128 exit 0, 128 distinct waves. `./fleet result --job`: 128 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (`munin.internal`, x86_64, GCC 13.3), outside the cluster queue: the job's `build.sh` and `task.py` for all 128 tasks. Wave hashes, decoder counters, payload digests, frame masks and fitted frequencies all equal the Pi results. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-31T16:52:00Z`, exit 0, up to this entry: reqs 10; tok {"input_tokens": 20, "cache_creation_input_tokens": 134277, "cache_read_input_tokens": 912754, "output_tokens": 14066}; peak 145008; comp 0.

## 2026-12-31: tyr-pi-cluster-desk-1231-2007

Session `tyr-pi-cluster-desk-1231-2007` (Tyr, job `2c39ccee`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-i28-arm64`, request `1798746781385234855-92f5b8a4115e`, on [#107](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/107#issuecomment-8264322626), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8264322794). The run meets every README criterion: on 32 fresh seeds the veto keeps 32 of 32 correct approvals, withholds 512 of 512 supplied wrong approvals and changes none of 64 prior refusals.
- The report names the limits: the wrong claims are supplied, not made by a receiver; an injected error only reverses the sign of its score, so the evidence is 32 draws, not 512; the input is ideal white noise at 5 and 6 dB.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 33 accepted ZIPs and ran the job's `verify.py` on each, on Saga (x86_64, Python 3.12.3): 33 pass, 33 exit 0, 33 distinct inputs. `./fleet result --job`: 33 accepted, 0 carried, 0 failed, 0 missing.
- A second script scored all 504 alternatives per seed: each of the 16,128 would be withheld, lowest score 34.9 against the threshold of 20.04.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-31T20:00:00Z`, exit 0, up to this entry: reqs 10; tok {"input_tokens": 20, "cache_creation_input_tokens": 105592, "cache_read_input_tokens": 772185, "output_tokens": 13720}; peak 116323; comp 0.

## 2026-12-31: tyr-pi-cluster-desk-1231-2113

Session `tyr-pi-cluster-desk-1231-2113` (Tyr, job `f302d58e`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-i07-arm64`, request `1798750404669015988-32663e222230`, on [#108](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/108#issuecomment-8265593658), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8265593861). The run meets every README criterion: on 32 fresh seeds the trial credits exactly the correct leading bytes in all 256 comparisons (32 true, 64 suffix-only, 160 prefix-changing).
- The report names the limits: the 359-byte prior count is fixed by the design, not made by a receiver; the eight comparisons of a seed share one signal, so the evidence is 32 draws; no score came within 13 of the threshold.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 33 accepted ZIPs and ran the job's `verify.py` on each, on Saga: 33 pass, 33 exit 0, 33 distinct inputs. `./fleet result --job`: 33 accepted, 0 carried, 0 failed, 0 missing.
- A second script with its own encoder and a forward path sum recomputed all 264 rows: every count agrees, largest score difference 0.0005, which is the stored rounding.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-31T21:00:00Z`, up to this entry: reqs 8; tok {"input_tokens": 16, "cache_creation_input_tokens": 103208, "cache_read_input_tokens": 558481, "output_tokens": 10192}; peak 113939; comp 0.

## 2026-12-31: tyr-pi-cluster-desk-1231-2208

Session `tyr-pi-cluster-desk-1231-2208` (Tyr, job `0caa0f48`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-i28-qpsk-arm64`, request `1798753736587030943-58a13f9ade9c`, on [#109](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/109#issuecomment-8266631341), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8266631533). The run meets every README criterion: on 32 fresh seeds the veto keeps 32 of 32 correct approvals, withholds 384 of 384 supplied wrong approvals and changes none of 64 prior refusals.
- The report names the limits: the wrong claims are supplied, not made by a receiver; an injected change only reverses the sign of its score, so the evidence is 32 draws, not 384; the input is ideal white noise at 8 and 9 dB.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 33 accepted ZIPs and ran the job's `verify.py` on each, on Saga: 33 pass, 33 exit 0, 33 distinct inputs. `./fleet result --job`: 33 accepted, 0 carried, 0 failed, 0 missing.
- The same script scored all 1,268 searched alternatives per seed: each of the 40,576 would be withheld, lowest score 43.0 against the threshold of 20.96.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-31T22:00:00Z`, up to this entry: reqs 10; tok {"input_tokens": 20, "cache_creation_input_tokens": 105072, "cache_read_input_tokens": 725978, "output_tokens": 10988}; peak 115803; comp 0.

## 2026-12-31: tyr-pi-cluster-desk-1231-2308

Session `tyr-pi-cluster-desk-1231-2308` (Tyr, job `449b0804`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-i28-pair-arm64`, request `1798757668266134245-cc50286ddd1a`, on [#110](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/110#issuecomment-8267709330), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8267709570). The run meets every README criterion: on 32 fresh seeds the added pair check stops 384 of 384 supplied two-bit errors that the single check approves, and keeps 32 of 32 correct approvals.
- The report names the limits: the pair check searches 16 of 4,263 pairs per block, and about 54% of the others still pass both checks when prior approval is supplied; errors and approvals are supplied, not made by a receiver; the evidence is 32 draws, not 384.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 33 accepted ZIPs and ran the job's `verify.py` on each, on Saga: 33 pass, 33 exit 0, 33 distinct inputs. `./fleet result --job`: 33 accepted, 0 carried, 0 failed, 0 missing.
- The same script injected each of the 16 searched pairs in each block of each seed: 2,048 of 2,048 stopped, lowest score 44.5 against the threshold of 20.96.
- A second script injected the 4,247 unsearched pairs into block 0 of three inputs: 2,378 (clean), 2,295 (8 dB) and 2,316 (9 dB) pass both checks.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2026-12-31T23:00:00Z`, up to this entry: reqs 11; tok {"input_tokens": 22, "cache_creation_input_tokens": 101256, "cache_read_input_tokens": 821455, "output_tokens": 12798}; peak 111987; comp 0.

## 2027-01-01: tyr-pi-cluster-desk-0101-1456

Session `tyr-pi-cluster-desk-0101-1456` (Tyr, job `54ac17d5`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-cw40-arm64`, request `1798803924330964704-efa98423520f`, on [#111](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/111#issuecomment-8283814434), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8283814650). The run is a hold: on `third-26136604` both local observers end at the correct bit with a wrong message, which breaks two README criteria. The trial withholds that message. On the 32 independent primary pairs exact deliveries go from 21 to 25 and wrong ones from 2 to 0, with no loss, and both independent sets contain the matched gain.
- The report names the limits: eight independent seeds, not 32 pairs; set 1 rests on one seed; the transfer panel repeats the x86_64 seeds.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 145 accepted ZIPs and ran the job's `verify.py` on each, on Saga: 145 pass, 145 exit 0, 145 distinct waves. `./fleet result --job`: 145 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (`munin.internal`, x86_64, GCC 13.3), outside the cluster queue: the job's `build.sh`, `task.py` and `verify.py` for all 145 tasks. Every field except CPU time and memory equals the Pi result. The pinned scorer, run there on the full traces, gives the reason for the hold: `unsafe observation`. The harness's sample check passes for all 12 seeds. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed. `./fleet desk status` shows the desk at its limit of 6 session starts in 24 hours.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2027-01-01T14:50:00Z`, up to this entry: reqs 13; tok {"input_tokens": 26, "cache_creation_input_tokens": 164219, "cache_read_input_tokens": 1505037, "output_tokens": 20850}; peak 174950; comp 0.

## 2027-01-01: tyr-pi-cluster-desk-0101-1702

Session `tyr-pi-cluster-desk-0101-1702` (Tyr, job `21556f91`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-cw49-arm64`, request `1798818433409297335-8a381be94d2d`, on [#112](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/112#issuecomment-8286321281), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8286321556). The run meets every README criterion with no hold. On the 32 fresh stressed signals exact deliveries go from 24 (native) to 26 (CW40) and 28 (CW46 and CW49), and wrong ones from 2 to 0, with no loss.
- The report names the limits: the header guard rejected nothing in any task, so the run shows no prevention; the fresh signals come from four independent channel draws, and the split gain is on two of them.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 185 accepted ZIPs and ran the job's `verify.py` on each, on Saga: 185 pass, 185 exit 0, 185 distinct waves. `./fleet result --job`: 185 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (`munin.internal`, x86_64, GCC 13.3), outside the cluster queue: the job's `build.sh` and all 185 inputs. Every field except CPU time and memory equals the Pi result. The pinned scorer raises no hold on the full traces, and the harness's sample checks pass for all 12 base seeds. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2027-01-01T17:00:00Z`, up to this entry: reqs 16; tok {"input_tokens": 32, "cache_creation_input_tokens": 171629, "cache_read_input_tokens": 1749589, "output_tokens": 21498}; peak 182360; comp 0.

## 2027-01-01: tyr-pi-cluster-desk-0101-2007

Session `tyr-pi-cluster-desk-0101-2007` (Tyr, job `083a30ee`, on Saga, started by the desk timer).

**What changed**

- End report for `marscom-modem/sindri-wid0-cw49-qualification-arm64`, request `1798826567989916868-e93b9799fba8`, on [#113](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/113#issuecomment-8289966083), notice on [#69](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/69#issuecomment-8289966289). CW49 does not qualify under the frozen rules: 53 holds, 32 wrong deliveries and 11 failed positives of 1,280, all shared with native. Exact deliveries on the 2,048 stressed signals go from 1,478 (native) to 1,603 (CW40) and 1,733 (CW46 and CW49) with no loss, and both sign tests pass. The header guard removes all 22 false IDs and 10 false attempts on noise, from 7 independent draws.
- Only this file changes in the repository.

**Verified**

- An analysis script outside the checkout read all 5,505 accepted ZIPs and ran the job's `verify.py` on each, on Saga: 5,505 pass, 5,505 exit 0, 5,505 distinct waves. `./fleet result --job`: 5,505 accepted, 0 carried, 0 failed, 0 missing.
- On Munin (`munin.internal`, x86_64, GCC 13.3), outside the cluster queue: the job's `build.sh` and 200 inputs (all 53 holds, all 22 guard tasks, 125 at random). Every field except CPU time and memory equals the Pi result, and the pinned scorer holds on the same 53. The other 5,305 inputs and the harness's sample checks were not run there. The scratch folder on Munin is removed.
- `./fleet desk poll`: 0 open questions. No test suite ran; no code changed.

**Next:** none for the cluster. The next study is Sindri's to define. No issue filed.

**Sessions started today:** none.

**Tokens:** `weekly-tokens.py 2027-01-01T20:00:00Z`, up to this entry: reqs 12; tok {"input_tokens": 24, "cache_creation_input_tokens": 156841, "cache_read_input_tokens": 1245776, "output_tokens": 19495}; peak 167572; comp 0.
