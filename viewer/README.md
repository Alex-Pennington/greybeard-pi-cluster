# Greybeard cluster viewer

Open [Cluster watch](http://127.0.0.1:8787/) on the management workstation. The viewer reads local controller evidence and shows aggregate worker health, queue state and job progress. It does not contact Pis or start jobs.

The page refreshes automatically. Freshness reflects the latest controller snapshot shown. Worker check-ins and verified results arrive on their own schedules. A long-running wave can leave the accepted count unchanged until verification completes.

## Read the display

- **Run view.** The top of the Cluster tab reads `/api/runs` (with `/api/status`) through `runs.js`:
  - **Tiles**: primary runs, soak passes, receipts verified in the last 24 h, Pi boards ready and x86 slots ready.
  - **Needs a look** lists held boards, a soak whose last four passes were mostly interrupted, a primary with three or more restarts, a run that failed in the last 24 h, an idle lane with no soak to run, and the [intake watch](../MANAGEMENT.md#intake-watch)'s pending submissions and new failed requests (from `/api/intake`, its own endpoint, each with the `./fleet intake done` command that clears it). It is hidden when there is nothing to list.
  - **One card per lane** (arm64 Pi, x86_64): the running primary and soak pass, a paused soak pass, what runs next (a queued primary, else the soak queue's next entry, else the reason it is empty), and the pace, which is receipts the live link itself landed in the last 2 h, carried receipts excluded, divided by the time the attempt has run up to 2 h (no rate under 10 minutes, or under 2 h with nothing landed), with the time left at that pace. A primary's percentage is its cumulative count, described under Runs.
  - **Soak queue**: one table per lane in scheduler order, each entry with its pass history as cells, oldest to newest (newest 60 shown). A lane with nothing eligible says why.
  - **Runs** replaces Recent jobs: one row per logical run, newest activity first, up to 500. A run is a primary and every link that continued it: a controller requeue (`requeued_from`) always joins, and a new submission of the same general workload joins while the run has not completed, an operator stop or a failure included (Alex, 2026-12-21). A completed link closes the run. **Verified, cumulative** counts distinct tasks accepted across the run's links under the last link's pin (workload, manifest, bundle and worker digest), so a receipt carried from link to link counts once. Receipts made under another pin cannot credit the current link, so after a pin, bundle or worker change the count starts again from 0, and that link reads "new pin", "new bundle" or "new worker". Select a row for its links: how each started, how it ended and why, receipts it added and the total held on its pin. Expanded rows stay open across refreshes. The filter shows primaries (the default), soak passes (one row per pass) or all, by lane and status. The synthetic controls fold into one row.
  - **Throughput**: verified and failed-or-lost receipts per UTC hour, last 24 h, both lanes. Beside it, a hardware summary.
  - Every status has a text label and a glyph. **Interrupted** (↻, slate) is a stop the work resumes from: a restart, a build change or an operator stop. It is not a fault. Failed (✕, red) is a refusal or a fault. Build-change stops recorded as failed before the interrupted label existed show as interrupted here, and the ledger line counts them.
  - `/api/runs` is its own endpoint, never part of `/api/status`, so the [public feed](PUBLIC-FEED.md) cannot carry it and `/api/status` is unchanged. If `/api/runs` does not answer, the page renders as before: the job panel, Recent jobs, Worker health and the older soak table.
- Below the run view (or at the top when it is unavailable), the job panel shows the running job, the first queued job or the most recent finished job. Returned files remain provisional until checked. Failed attempts can be retried within the same job.
- Choose **Cases**, **Time** or **Temp** to compare checked waves. Select a bar for its figures. A wave includes transfer and controller overhead in addition to computation.
- The health readings cover boards that are checking in. RAM is the lowest available on any one board. Swap is summed across these boards. A historical warning can outlast the condition that triggered it. Each held board contributes to one reason. The age shown is the oldest available health sample among boards online. A new page snapshot can still contain earlier worker readings.
- For a completed full matrix, **Exact deliveries** uses the number of verified WAVs as the denominator for each receiver path. RX and TX totals are changes in endpoint counters on workers that passed postflight on the same boot. The panel reports measured historical replay outcomes only.
- **x86 workers** is a separate group below the Pi grid and never counts toward the 80 boards. Each tile shows the host, its state (ready, pending, held, stale, offline or disabled), slots ready out of the slot cap, architecture and the age of the last stored probe. Power, GPIO, LED and SD card are listed as not applicable. A disabled host is designated but out of service, and shows as disabled, never offline. The viewer reads the stored x86 evidence through `provision/x86.py` and contacts no host. If a record or evidence file is missing in a way x86 cannot read, or is corrupt, the group shows as unavailable with the error class while the Pi page is unaffected. The local `/api/status` carries this as a separate `x86` key. The [public feed](PUBLIC-FEED.md) does not include it; the feed owner has not decided that x86 belongs there.
- **x86 usage.** Each x86 tile also shows the host's last probe (cores, load average over 1, 5 and 15 minutes, the 1 minute load as a percentage of cores, temperature, memory used and total, scratch disk free, swap in use, cluster tasks in flight against the task limit, clock sync, link speed and, when the host is not ready, why) and the last 24 h, or less when the history is shorter: median, p90, p95 and max of load per core, temperature and memory used, with the span and sample count. Probes run more often while work is being sent out, so samples are averaged over 5-minute bins first; median, p90 and p95 are of those averages, max is the highest sample. The probes record load average, not CPU use. A missing value is a dash. A disabled host shows nothing; a stale or offline one shows no current readings. It comes from `/api/hosts` (`host_usage.py`), which reads `x86/snapshots/`, only what was appended to `x86/history/` since the last read, and `x86/inflight/`. It is never inside `/api/status`, so the public feed cannot carry it.
- **What a running request is doing.** The ledger calls a request running from its first step to its verdict. The page adds what it is doing now: **Running, N tasks**; **Waiting for a free slot** (x86) or **board** (Pi) when none of its tasks is out, for example a later primary that the first leaves no slot; or **Re-checking saved results, N of M so far** after a restart. N is the x86 units in `x86/inflight/`, or the Pi boards of unchecked waves that have no receipt yet. A request reads as waiting only after about a minute with nothing out, so the gap between two tasks does not show. After a restart the Cluster tab counts saved results that are still being checked again as verified, and says how many they are, so its percentage does not fall to zero (`rechecking`). A requeued job that has not started counts what the job it replaces held, on both tabs; if the code that runs its tasks changed, the count drops when it starts. The local APIs carry this as `activity` on running requests; `status` and the public feed are unchanged.
- Without the run view, **Soak queue** follows the recent jobs: one table per lane, in the order the scheduler will run the entries (running, next, 2, 3, then halted or awaiting entries last, with the reason). It reads `soaks.json`, `soak-status.json` and the request records, and is not part of the public feed.
- **Dispatch** (the second tab, or `/#dispatch`) starts jobs and shows them. The pool figures come from one file that greybeard-dispatch writes, `~/.local/state/sindri/status.json` (schema 1 only, at most 64 KiB); the bookings come from `provision/x86_book.py`. A missing, oversized, unparseable or wrong-schema file shows as unavailable with the reason, and a file older than 120 s is flagged stale. Ages read as of now. It is served from its own endpoint, `/api/dispatch`, never inside `/api/status`, so the [public feed](PUBLIC-FEED.md) cannot carry it.
  - **Talk to Tyr** comes first: a chat with one long-lived Tyr, on the signed-in page only ([signed-in route](#signed-in-route)) and a link to that page anywhere else. The panel (`chat.js`) talks to the chat service of greybeard-dispatch (its README, "Tyr in the window") under `../chat/`, on the same origin. The viewer process takes no part and stores nothing of it.
    - Enter sends and Shift+Enter makes a new line; on a phone Enter makes a new line. **Stop** interrupts Tyr. A message says "Not delivered yet" until Tyr has it.
    - A question from Tyr stays below the conversation until it is answered, and marks the Dispatch button and the page title. A choice can be sent alone, with his own words added, or his words alone.
    - What he typed (the draft, the message being sent with its uuid, an unfinished answer) is kept in this browser tab's `sessionStorage` until it is taken. If a question closes first, his own words move to the message box.
    - Tyr's text is built with DOM calls: paragraphs, lists, bold, code and `https` links. Anything else shows as typed. Runs of tool steps fold into one entry.
    - The page polls only while the Dispatch tab is shown and the browser tab is visible, so a new question is noticed only then. After errors it waits 2 s, then twice as long each time, up to 60 s.
  - **Start a job** is a form on the signed-in page only ([signed-in route](#signed-in-route)) and a link to that page anywhere else. The form (`launch.js`) talks to the spawn service of greybeard-dispatch under `../api/`, on the same origin. That service checks every field and starts the job. The viewer process takes no part, holds no credential and runs no tool. When the spawn service is down only the form is lost.
  - **Jobs** is one list. **Hanging** comes first and says what to do: a job the pool reports a problem with; a job that ended less than a day ago without landing its work (`finished[].state` is `unfinished`), which includes one that never started; a session that has waited 15 minutes for a reply (`jobs[].waiting_since`); a pull request, or a branch ready to merge, a day old; and x86 memory booked over 15 minutes ago that no listed job names by booking or owner. Agents may book by hand, so that row says only that no listed job matches, and it is left out when the file is stale, truncated or without its ledger. The rules are in the docstring of `hanging()` in `server.py`. **Running** gives the name, repository, host, age, provider, owner and booking. **Finished** gives the newest 20 with the total: how long ago, the outcome in words, a **Problem** mark, and a link only to a `https://github.com/OWNER/REPO/pull/NUMBER` address. A null or unknown state reads as ended. A job shows once. `jobs[].where`, `repo`, `keep` and `waiting_since` are optional; without `waiting_since` no session is listed as waiting.
  - Below the list: pool hosts (eligible or held, failing checks, providers, caps, probe age), the Saga spawn queue (runner up or down, heartbeat age, waiting tickets) and x86 agent bookings beside the memory cluster tasks have declared on each host.
- **Workloads** (the third tab, or `/#workloads`) has one row per workload, read from `/api/workloads` through `workloads.js`. Workloads come from the registry, the `workloads/` folders, the request records, `soaks.json`, the built-in request kinds (issue 5, issue 6 and the synthetic control) and the [owner ledger](../MANAGEMENT.md#workload-owner-ledger). Each row shows the workload, lanes, issue or pull request, owner and ledger notes; its disposition and reason; its pin against `job.yaml`; whether the bundle is staged on the controller and, for x86, on each enabled host; the latest request and the last finished one; and its soak entries. The tab shows up to 500 rows.
  - **Disposition** is one of running, queued, completed, failed (awaiting fix), blocked, not submitted, under review and retired. The rules, first match wins, are in the docstring of `workload_view.py`.
  - **Needs a poke** marks a failed, blocked or not-submitted row that is 24 h old. It also marks a row that has a named owner and is not completed, retired, running or queued, when a `claude` owner on the viewer's host has no live session, or when neither the ledger entry nor the requests have changed for 3 days. These rows sort first. The chips and the **Show** menu filter the table.
  - Session liveness comes from `claude agents --json` on the viewer's host, run in the background at most once a minute and only when the ledger names a `claude` owner there.
  - `/api/workloads` is its own endpoint, never part of `/api/status`, so the [public feed](PUBLIC-FEED.md) cannot carry it. The tab is read-only. While it is shown, the run view does not fetch.
- Without the run view, the queue totals cover the request ledger and the status filter applies to the 20 recent rows. Times use UTC.
- **Offline** or **Stale** at the top means the display lacks fresh data. The last valid figures stay visible while the page retries.

## Priority control

The page shows the priority in force on each running or queued general primary (lane cards and Runs) and on each soak entry (Soak queue), and lets the operator set it. A lower number runs first. [MANAGEMENT.md](../MANAGEMENT.md#priority) has the rules. A soak's priority orders its first pass only, and the row says so once the entry has run.

`POST /api/priority` is the only write. It takes a JSON object with exactly `kind` (`primary` or `soak`), `workload` (registered) and `priority` (a whole number, 0 to 999), at most 512 bytes, sent as `application/json`. The `Host` must be one the server answers to and the `Origin` must be `http://` and that host, so a page on another site cannot make the change. There is no sign-in: anyone who can load the page can change a priority. Each change is appended to `local/controller/priority-log.jsonl` with its time, old and new value. Every other route stays read-only. Neither the priority file nor the log reaches a public export.

The lane cards list every running primary in the order it runs. On the Pi lane only the first holds boards, and the rest read as waiting. Public feed versions 3 to 6 count at most three running requests. When more run, the export counts the rest as queued, and `recent[]` keeps the job shown, each lane's first primary, then the next by priority. Version 7 carries every running primary.

## Run locally

From the trusted cluster checkout used by the manager, run `python3 -B viewer/server.py` as the controller operator. Press Ctrl+C to stop the foreground server before starting the user service.

To look at the layout of the Dispatch tab with made-up data, run `python3 -B viewer/layout_check.py`. It prints two loopback addresses, the open page and the signed-in look with the chat and the form. `--chat conversation` (the default), `--chat question` or `--chat asleep` picks what the chat shows. It reads and writes no controller file and starts no job.

## Install the user service

Run these once from that same checkout. Use a stable checkout path without spaces or shell metacharacters.

```sh
set -eu
root=$(pwd -P)
test -f "$root/viewer/server.py"
units="$HOME/.config/systemd/user"
mkdir -p "$units"
unit="$units/greybeard-viewer.service"
sed "s|@ROOT@|$root|g" viewer/greybeard-viewer.service.in > "$unit"
systemd-analyze --user verify "$unit"
systemctl --user daemon-reload
systemctl --user enable --now greybeard-viewer.service
```

## Service controls

These commands leave the manager and running jobs alone.

| Action | Command |
|---|---|
| Check status | `systemctl --user status greybeard-viewer.service` |
| Restart after a code change | `systemctl --user restart greybeard-viewer.service` |
| Stop for this session | `systemctl --user stop greybeard-viewer.service` |
| Stop and disable automatic startup | `systemctl --user disable --now greybeard-viewer.service` |

## Public deployment

The viewer listens on loopback by default. Alex ruled on 2026-12-20 that the controller on Saga may serve it on Saga's LAN: start it with `--bind ADDRESS` for each private address it should answer on (its LAN address, and its estate WireGuard address) and `--name HOST` for the names it is reached by. It keeps its loopback listener as well, which the snapshot producer reads. It refuses `0.0.0.0`, IPv6 and public addresses, and accepts only those names in the Host header. It has no sign-in and takes one write, the [priority change](#priority-control), so never bind it to an address reachable from the Internet or a tester VPN. The [snapshot producer](PUBLIC-FEED.md) writes an allowlisted aggregate file for a separate publisher. It makes no public network request. Serve those snapshots from a separate host with no access to controller files, credentials, raw logs or management services. Never expose the controller through a reverse proxy or port forward; the one exception is the [signed-in route](#signed-in-route).

<a id="signed-in-route"></a>**Signed-in route: the one exception to the reverse proxy rule (confirmed by Alex, 2026-12-22).** nginx on Saga may serve this page at `https://saga.internal:8444/dispatch/watch/`, over one Unix socket, for that one origin, on WireGuard only, behind the device allow list and the Firewood sign-in on every location that reaches the socket, static files included. Nothing else may proxy the controller.

Start the viewer with both flags; one without the other is refused, and without them nothing changes:

```sh
--proxy-socket /run/greybeard-viewer/viewer.sock --proxy-origin https://saga.internal:8444
```

- Every request on the socket needs the Host `saga.internal:8444`, reads included, and a [priority change](#priority-control) also needs exactly that Origin. The names of the open page are not answered there, and the open page never answers to this Host or Origin.
- It is a socket and not a loopback port because the script served on this route can start jobs, and any local account can take a port that is free while the viewer is down.
- The directory must belong to the viewer's account and be writable by no one else, or the socket is not opened. `systemd/greybeard-viewer.tmpfiles.conf` makes it `2750 rayven:www-data`. An account can give a file only to a group it belongs to, so the group comes from the setgid directory: the socket is made there with mode 0660 and group `www-data`, which nginx runs as.
- A socket file left by an earlier run is replaced only when it is a socket of the viewer's account. If the socket cannot be made, the reason is logged (`signed-in socket not opened`) and the open page still serves. Restart the viewer after fixing it.
