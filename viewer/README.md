# Greybeard cluster viewer

Open [Cluster watch](http://127.0.0.1:8787/) on the management workstation. The viewer reads local controller evidence and shows aggregate worker health, queue state and job progress. It does not contact Pis or start jobs.

The page refreshes automatically. Freshness reflects the latest controller snapshot shown. Worker check-ins and verified results arrive on their own schedules. A long-running wave can leave the accepted count unchanged until verification completes.

## Read the display

- The top panel shows the running job, the first queued job or the most recent finished job. Returned files remain provisional until checked. Failed attempts can be retried within the same job.
- Choose **Cases**, **Time** or **Temp** to compare checked waves. Select a bar for its figures. A wave includes transfer and controller overhead in addition to computation.
- The health readings cover boards that are checking in. RAM is the lowest available on any one board. Swap is summed across these boards. A historical warning can outlast the condition that triggered it. Each held board contributes to one reason. The age shown is the oldest available health sample among boards online. A new page snapshot can still contain earlier worker readings.
- For a completed full matrix, **Exact deliveries** uses the number of verified WAVs as the denominator for each receiver path. RX and TX totals are changes in endpoint counters on workers that passed postflight on the same boot. The panel reports measured historical replay outcomes only.
- **x86 workers** is a separate group below the Pi grid and never counts toward the 80 boards. Each tile shows the host, its state (ready, pending, held, stale, offline or disabled), slots ready out of the slot cap, architecture and the age of the last stored probe. Power, GPIO, LED and SD card are listed as not applicable. A disabled host is designated but out of service, and shows as disabled, never offline. The viewer reads the stored x86 evidence through `provision/x86.py` and contacts no host. If a record or evidence file is missing in a way x86 cannot read, or is corrupt, the group shows as unavailable with the error class while the Pi page is unaffected. The local `/api/status` carries this as a separate `x86` key. The [public feed](PUBLIC-FEED.md) does not include it; the feed owner has not decided that x86 belongs there.
- **Soak queue** follows the recent jobs: one table per lane, in the order the scheduler will run the entries (running, next, 2, 3, then halted or awaiting entries last, with the reason). It reads `soaks.json`, `soak-status.json` and the request records, and is not part of the public feed.
- **Dispatch** (the second tab, or `/#dispatch`) shows the agent pool: pool hosts (eligible or held, failing checks, providers, caps, probe age), running pool jobs (name, host, provider, mode, owner, age, booking), the Saga spawn queue (runner up or down, heartbeat age, waiting tickets) and x86 agent bookings beside the memory cluster tasks have declared on each host. The pool figures come from one file that greybeard-dispatch writes, `~/.local/state/sindri/status.json` (schema 1 only, at most 64 KiB); the bookings come from `provision/x86_book.py`. A missing, oversized, unparseable or wrong-schema file shows as unavailable with the reason, and a file older than 120 s is flagged stale. Ages read as of now. It is served from its own endpoint, `/api/dispatch`, never inside `/api/status`, so the [public feed](PUBLIC-FEED.md) cannot carry it.
- The queue totals cover the request ledger. The status filter applies to the 20 recent rows. Times use UTC.
- **Offline** or **Stale** at the top means the display lacks fresh data. The last valid figures stay visible while the page retries.

## Run locally

From the trusted cluster checkout used by the manager, run `python3 -B viewer/server.py` as the controller operator. Press Ctrl+C to stop the foreground server before starting the user service.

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

The viewer listens on loopback by default. Alex ruled on 2026-12-20 that the controller on Saga may serve it on Saga's LAN: start it with `--bind ADDRESS` for each private address it should answer on (its LAN address, and its estate WireGuard address) and `--name HOST` for the names it is reached by. It keeps its loopback listener as well, which the snapshot producer reads. It refuses `0.0.0.0`, IPv6 and public addresses, and accepts only those names in the Host header. It stays read-only with no sign-in, so never bind it to an address reachable from the Internet or a tester VPN. The [snapshot producer](PUBLIC-FEED.md) writes an allowlisted aggregate file for a separate publisher. It makes no public network request. Serve those snapshots from a separate host with no access to controller files, credentials, raw logs or management services. Never expose the controller through a reverse proxy or port forward.
