# Cluster watch snapshot

[public_feed.py](public_feed.py) extracts one small read-only snapshot for a separate publisher. Its only network request is a GET to the workstation viewer on loopback. It has no credentials and does not connect to the website, the scheduler or a Pi. The public page can read the last accepted snapshot even if the workstation goes offline.

## Local handoff

With [the local viewer](README.md) running, use the trusted cluster checkout on Linux. The script needs only Python 3.9 or newer and its standard library.

```sh
set -eu
umask 077
mkdir -p local/cluster-watch
python3 -I -B viewer/public_feed.py --outbox local/cluster-watch
python3 -I -B viewer/public_feed.py --check < local/cluster-watch/cluster-watch.json
```

The output is `local/cluster-watch/cluster-watch.json`. Keep the directory private. With no arguments the producer prints the snapshot on standard output. The check command validates an input file offline. It does not update its time or establish that it is current.

The producer validates the whole snapshot before publishing a file, serializes concurrent writers, and replaces the file by rename in the same directory. The file is owner-only. A failed source read, a stale viewer, invalid evidence, a conflicting sequence or an older timestamp leaves the last good file untouched. An identical snapshot is a no-op. A nonzero exit indicates a failed export. Treat the last good file as historical until a new snapshot arrives. Do not change an old file's time to make it look new.

## Version 1

[The synthetic example](public-v1.json.example) is a fixed test vector. Every key is required. The validator rejects extra and repeated keys, non-finite measurements, booleans in integer fields and bodies over 16,384 bytes (the cap was 4,096 until version 2 and 8,192 until `recent` widened to 20 rows). Version 1 has no `recent` list.

| Field | Meaning |
| --- | --- |
| `version`, `seq`, `utc` | Schema 1, the original viewer snapshot's Unix time in seconds and its equivalent UTC timestamp. A new snapshot advances both. |
| `fleet` | Expected and enrolled boards. Ready, held, offline, pending and drained add up to enrolled. Pending includes boards awaiting the protected LED check. |
| `fleet.holds` | One reason per held board. Power, temperature, swap, memory and other must sum to held. |
| `fleet.peak_c`, `fleet.oldest_sample_s` | Peak temperature and oldest available online health sample age at collection. Missing readings are null. |
| `queue` | Counts of running, queued, completed and failed requests. |
| `job` | The running request, first waiting request or most recent finished request. Null for an empty ledger. General-runner and soak requests have no kind in either version: the producer shows the most recent request of a supported kind instead, or null, and leaves them out of `recent`. `queue` still counts every request. |
| `job.kind`, `job.status` | Fixed workload family and request state. The page supplies its own labels. |
| `job.verified`, `job.total` | Units the controller has accepted and units planned. |
| `job.assigned`, `job.received` | Current assignments and provisional returns. Never add returns to the verified total. |
| `job.waveforms`, `job.records` | Matrix bases contribute six waveforms each, fixed replay cases contribute one each. Each waveform contributes two receiver records. Both fields are null for synthetic tasks. |
| `job.last_wave` | The latest checked wave or null. Divide accepted units by positive seconds for observed throughput. Duration includes transfer time. Hide rates if seconds are unknown. The peak is in degrees Celsius. |

The feed excludes raw evidence, board and request identifiers, site credentials, private names, job titles, issue numbers, logs and receiver scores. Checked work is a measure of processing progress. Any formal modem verdict requires a separately qualified procedure.

## Version 2

Version 2 carries everything the local viewer shows: job titles and issue numbers, UTC start and finish times, the exact-deliveries outcome panel, memory and swap, historical warnings, up to 18 checked waves, failed attempts and up to 20 recent jobs. It adds one required field, `dispatch`, and the body cap is 16,384 bytes, the same for every version. The contract is the site's `docs/cluster-feed.md`. [The synthetic example](public-v2.json.example) is a fixed test vector. Version 1 stays the default and its output does not change.

```sh
python3 -I -B viewer/public_feed.py --version 2 --outbox local/cluster-watch   # writes cluster-watch-v2.json
python3 -I -B viewer/public_feed.py --check < local/cluster-watch/cluster-watch-v2.json
python3 -I -B viewer/publish_feed.py --url URL --outbox local/cluster-watch/cluster-watch-v2.json
```

The v2 file has its own name, and the publisher keeps its sent and rejected sequences in `publish-state-v2.json` beside it, so the two versions never settle each other's sequence. The publisher picks the validator from the version the file claims. The unit templates still publish version 1. `--check` accepts either version.

The validator enforces every rule of the contract: exact keys, counts as integers, bounds, sums, enums, two decimal places on the numbers version 2 adds, the 80-character title set, times no later than `utc`, `last_wave` equal to the last row of `waves`, the first `recent` row equal to `job`, and the cap. A failed check keeps the last good file.

`dispatch` says whether the dispatcher is handing out work, apart from the ticket's status. No file records it, so the producer asks the user service manager, read-only and with a 5 second timeout, `systemctl --user is-active greybeard-manage.service`.

| Value | Rule |
| --- | --- |
| `active` | A request is running or queued and the manager service is active. |
| `paused` | A request is running or queued and the manager service is not active (stopped, failed or restarting). |
| `idle` | No request is running or queued. The manager is not consulted. |

If the service manager cannot be asked, or answers with anything unexpected, the export fails and the last good file stays. A running manager can still be waiting on boards, so `active` means the dispatcher is up, not that boards are being assigned this minute. Truncation follows the contract's list bounds: the newest 18 waves and the recent rows the viewer sends, 20 at most (`RECENT_ROWS` in `viewer/server.py`; no more rows than jobs in `queue`). The largest realistic body, with 20 recent rows, is 6,014 bytes compact, 6,662 with default separators and 8,954 indented.

## Version 3

Version 3 is version 2 plus general jobs and soaks, on the operator's ruling that the public page reports soaks. It adds kind `general`, a `unit` on the job and every recent row (`base_cases`, `fixed_cases` or `tasks`) and a nullable `soak` block on both. The contract is the site's `docs/cluster-feed.md` at d92d263. [The synthetic example](public-v3.json.example) is a fixed test vector: a soak running its third pass. The cap is 16,384 bytes. Versions 1 and 2 stay as they were, and their output is byte-identical. Version 1 stays the default.

```sh
python3 -I -B viewer/public_feed.py --version 3 --outbox local/cluster-watch   # writes cluster-watch-v3.json
python3 -I -B viewer/public_feed.py --check < local/cluster-watch/cluster-watch-v3.json
python3 -I -B viewer/publish_feed.py --url URL --outbox local/cluster-watch/cluster-watch-v3.json
```

The v3 file has its own name, and the publisher keeps its sequences in `publish-state-v3.json`. The publisher picks the validator from the version the file claims, and `--check` accepts all three. The unit templates still publish version 1.

In version 3 general and soak jobs are shown, not hidden, and the queue counts them. The job is the running primary, else the running soak, else the first queued request, else the latest. Version 2 still hides general requests, so `public_kind()` takes the version: kind `general` exists only for 3.

| Field | Source |
| --- | --- |
| `job.kind`, `unit` | `general` for a general-runner request. Its unit is the job file's declared unit when it declares one, else `tasks`. The job file schema declares none today. Matrix, replay and synthetic keep their own unit. |
| `job.total` | Progress file, else the registered job file's task count. |
| `job.waveforms`, `records`, `outcome` | Null for a general job. |
| `waves[]`, `last_wave` | The general runner's checked waves. A wave counts the units its check settled, so a wave lost to a controller restart is left out. `seconds` is null, because the runner records no wave duration. |
| `job.issue`, `recent[].issue` | A general request's recorded issue (a soak records the one it was approved for), else the reviewed `GENERAL_ISSUES` entry in `viewer/server.py` for its workload, else null. The map applies to past ledger rows as well, because it is read at export time. It is an integer 1 to 100000 or null, as in every version. |
| `soak.pass` | The ledger's `soak_pass`. |
| `soak.stop` | The ledger's `until-removed`, `{passes: N}` or `{until: EPOCH}`, as `{"rule": "until-removed"}`, `{"rule": "passes", "passes": N}` or `{"rule": "deadline", "deadline": T}`. An unreadable stop, or a deadline more than 366 days past `utc`, refuses the export. |
| `soak.repeats` | The public issue of the soak's primary request, resolved the same way as `job.issue`, or null when that request has none and its workload is unmapped. |
| `soak.yielded` | The ledger's `paused` marker, true only while the pass is running or queued. |

A yielded soak shown as the job makes `dispatch` `paused`. A yielded soak behind a running primary waits for the boards, so its row reads `queued` and `queue.queued` counts it, although the ledger still holds it as running. Only the primary is a running ticket, so `queue.running` is at most 1, and the producer allows a yielded soak only as far as the viewer's yielded count stays within `queue.queued`. A yielded soak shown as the job reads `queued` with `assigned` 0 and keeps the passes it has verified. There is no `soak` dispatch value.

The validator enforces the whole contract: each version 2 rule, a unit that matches the kind for matrix, replay and synthetic, any of the three for general, the soak block's keys and bounds, `pass` at most `passes`, a deadline at most 366 days after `utc`, `yielded` only on a running or queued row, `dispatch` `paused` for a yielded job, waves only for matrix and general jobs, and the first `recent` row equal to `job` including `unit` and `soak`. The largest realistic body, with 20 recent rows, is 9,846 bytes compact, 10,767 with default separators and 14,689 indented.

## Version 4

Version 4 is version 3 plus an `x86` key: totals for the x86 worker hosts that sit beside the 80 boards, on the feed owner's ruling of 2026-12-20 (issue 14). The contract is the site's `docs/cluster-feed.md` at 2016b6a. [The synthetic example](public-v4.json.example) is a fixed test vector: Munin ready on 4 slots and Saga disabled. The cap is 16,384 bytes. Versions 1, 2 and 3 stay as they were, and their output is byte-identical. Version 1 stays the default, and the unit templates still publish it.

```sh
python3 -I -B viewer/public_feed.py --version 4 --outbox local/cluster-watch   # writes cluster-watch-v4.json
python3 -I -B viewer/public_feed.py --check < local/cluster-watch/cluster-watch-v4.json
python3 -I -B viewer/publish_feed.py --url URL --outbox local/cluster-watch/cluster-watch-v4.json
```

The v4 file has its own name, and the publisher keeps its sequences in `publish-state-v4.json`. `--check` accepts all four versions.

`x86` is an object or `null`. The x86 hosts are never counted in `fleet`. No host name, address, architecture or per-host row is in the body.

| Field | Source |
| --- | --- |
| `x86.hosts` | Count of the viewer's `/api/status` `x86.hosts[]` by `state`: `ready`, `pending`, `held`, `offline`, `stale`, `disabled`. |
| `x86.slots_cap` | Sum of `slots` over enabled hosts, whatever their state. A disabled host's cap is not counted, so it is 0 when none is enabled. |
| `x86.slots_ready` | Sum of `slots` over `ready` hosts. |
| `x86.oldest_probe_s` | The largest `probe_age_s` among enabled hosts that are not offline, capped at 604800 (a week or older reads as a week). Null when none has a readable age. |

`x86` is `null` when the viewer's `x86` key is missing, `available` is false, no host is designated, or the group is malformed or breaks the contract's agreement rules. x86 trouble never fails the Pi export. The validator enforces the whole version 3 contract on the rest of the body, the required `x86` key, the six counts (each 0 to 64, at most 64 together), the slot bounds (`slots_cap` is 0 exactly when no host is enabled, else `enabled` to `16 x enabled`; `slots_ready` is 0 exactly when none is ready, else `ready` to `16 x ready`; `slots_ready` at most `slots_cap` less the enabled hosts that are not ready) and `oldest_probe_s` null when no enabled host has a probe. The largest valid body, with 20 recent rows, is 9,994 bytes compact, 10,935 with default separators and 14,921 indented (the site measures its own worst case at 10,761, 11,724 and 15,782).

### Rows the contract cannot carry (versions 3, 4 and 5)

The version 3, 4 and 5 producer heals around a request the contract cannot carry, so one malformed ledger row never freezes the feed. Each viewer `recent` row is checked with the rules the validator applies to a `recent[]` row, by name: `keys`, `kind`, `status`, `total` (an integer from 1), `verified`, `completed`, `identity` (title, issue, `started` and `finished`; a finish needs a start, except on a `failed` row, which may finish without ever starting, as the site accepts since greybeard-marscomap 321d07f; the finish is still not before the start when there is one and not after the snapshot), `unit` and `soak`. A row that fails, or cannot be projected at all (`projection`), is left out. Nothing is repaired or invented. The one value clamped is `finished`, into `started` to the snapshot time.

- If the current job cannot be carried, or its live detail is refused, the newest carriable row is shown as the job with no live detail (as for an unsupported job in versions 1 and 2), and `recent[0]` is that row. When the request that cannot be carried was running or queued, `queue` stops counting that one request, so the queue still agrees with the job shown. A finished request leaves `queue` unchanged.
- `recent[]` stays newest first, `recent[0]` equals `job`, and no status appears more often than `queue` counts it; rows beyond a count are trimmed.
- The whole snapshot is still refused for what a row cannot fix, such as a malformed `fleet` or `queue`, and when no row can stand in for a job that `queue` still counts.
- Journal: the export writes one line per rule, status and kind to standard error, at most once an hour each (the memory is `.row-drops-vN.json` in the outbox folder): `cluster-feed: row left out rule=total status=failed kind=general count=1 index=3`. It never logs a title or any row data. A refused export logs `cluster-feed: export refused check=<function:line or row rule> error=<type>` before the usual "Cluster watch export unavailable" exit.

The viewer shows a failed request that has no `finished` stamp (the ledger marks "reviewed build changed" failed without one) at the time its request record last changed (`last_changed()` in `viewer/server.py`, the record file's modification time, never earlier than its start and bounded like every time).

## Version 5

Version 5 is version 4 plus a `throughput` key, on the feed owner's ruling of 2026-12-20 (greybeard-marscomap#4): the page's Wave history panel says nothing useful about a short general job, so the site replaces it with the cluster's throughput over the last 24 hours. The contract is the site's `docs/cluster-feed.md` at 95684af, and the receiver was checked at 447c9ca. [The synthetic example](public-v5.json.example) is a fixed test vector. The cap is 16,384 bytes, and **a version 5 body must be compact**: the site's own worst case is 11,213 bytes compact and 16,605 indented. The producer writes `separators=(",", ":")`. Versions 1 to 4 stay as they were, and their output is byte-identical. Version 1 stays the default, and the unit templates still publish version 4 until the owner switches them after the site deploys.

```sh
python3 -I -B viewer/public_feed.py --version 5 --outbox local/cluster-watch   # writes cluster-watch-v5.json
python3 -I -B viewer/public_feed.py --check < local/cluster-watch/cluster-watch-v5.json
python3 -I -B viewer/publish_feed.py --url URL --outbox local/cluster-watch/cluster-watch-v5.json
```

The v5 file has its own name, and the publisher keeps its sequences in `publish-state-v5.json`. `--check` accepts all five versions. `waves[]` and every other version 4 key are unchanged.

**Version 6** adds the `interrupted` status and `queue.interrupted` (greybeard-marscomap `docs/cluster-feed.md` on `feat/cluster-watch-v6`, receiver checked at 0096151). [The delta](feed-v6-delta.md) lists the rules and what versions 1 to 5 send meanwhile, and [the example](public-v6.json.example) is a fixed test vector. `public_feed.py --version 6` writes `cluster-watch-v6.json`, and the publisher keeps `publish-state-v6.json`. The installed units stay on version 5 until the site's receiver is live.

`throughput` is an object or `null`, with three keys:

| Field | Meaning |
| --- | --- |
| `hour` | The start of the newest UTC hour, exactly on the hour, not after `utc` and at most 3600 s before it. |
| `checked` | 24 integers, 0 to 1,000,000, oldest first. Element 23 is the hour starting at `hour`, still partial. |
| `failed` | 24 integers, 0 to 1,000,000, same order. |

Definitions (agreed on the issue):

- `checked[h]` is the receipts the controller verified in waves that finished in UTC hour h, one per task, across all jobs and both hardware classes. The unit is the task, not the waveform: a matrix task with six waveforms counts 1.
- `failed[h]` is the failed and lost receipts in those waves. A refusal at the first step costs no attempt and is not counted.
- A wave counts in the hour it finishes. A wave in flight counts when it finishes, all of it in that hour.

The viewer computes the hourly counts in `viewer/server.py` (`hourly_throughput`) and carries them in `/api/status` as `throughput` (`hour` as Unix seconds, and the two lists). It reads only the controller's job ledger, never writes it, never follows a symlink, and skips any wave whose files it cannot read. Every layout that records a finish is read:

| Layout | Where | Checked | Failed | Finish |
| --- | --- | --- | --- | --- |
| General runner | `jobs/*/wave-NNNN/checked` | `verified` | `failed` plus `lost` | the wave's `finish` file, else when `checked` was written |
| Issue 6 matrix | `jobs/*/wave-NNNN/checked` | `accepted` | `failed` | the wave's `finish` file |
| Issue 5 replay | `jobs/*/qualification-1`, `qualification-2`, `fleet` | one per board in `plan` once `verified` exists | 0 (a failure fails the whole job) | the phase's `finish` file |
| Synthetic on the Pis | `jobs/*/attempt-NNN/decisions` | outcomes of each batch | tasks a failed batch did not return | when `decisions` was written |
| Synthetic on the x86 hosts | `x86/jobs/*/decisions`, and `x86-decisions` inside a Pi job | outcomes of each batch, less rows later moved to the Pis (`x86-dropped.json`) | the slice's tasks a failed batch did not return | when the file was written |

The old 64-task pilot folders (`summary` only, no wave record) have no finish stamp for a wave and are not read. A wave is read once and kept until its files change, a folder untouched since before the window is skipped without being read, and one pass examines at most 20,000 folders and files. A count above 1,000,000 in an hour is held at the bound. A failure in the ledger sends `throughput` as `null` and never fails the snapshot.

The producer checks the block with the contract's rules (`check_throughput`). A block that fails, or that the viewer could not build, is sent as `null`, and the failing check's name goes to the journal once an hour: `cluster-feed: throughput sent as null rule=check_throughput:NNN`. It never refuses the snapshot, and the log holds no figure. The largest valid body, with 20 recent rows and all 48 counts at 1,000,000, is 10,446 bytes compact in the producer's own worst case (the site measures its own at 11,213).

## Version 7

Version 7 carries what the viewer's Cluster and Workloads tabs show, on Alex's ruling of 2026-12-22 (greybeard-marscomap#4). It is a shape of its own: `fleet`, `x86` and `throughput` as in version 6, then `counts`, `lanes`, `soaks`, `runs` and `workloads`. `job`, `waves`, `recent` and `queue` are gone. The contract is the site's `docs/cluster-feed.md` at a77e743 (844a3ec adds notes on what the page shows). [The example](public-v7.json.example) is that file's own JSON example, verbatim. The cap is 65,536 bytes; versions 1 to 6 keep 16,384. **Version 7 is not switched on.** The site's version 7 receiver (greybeard-marscomap 844a3ec) is written and not deployed; `test_feed_contract.py` runs our bodies through it offline.

The producer reads `/api/feed7` on the loopback viewer, built by [feed7_view.py](feed7_view.py), with a 1 MiB read limit. Versions 1 to 6 keep reading `/api/status` with 64 KiB. Every public object is rebuilt from an explicit key list and checked. `counts`, `soaks`, `runs`, `workloads`, `lanes.pi` and `lanes.x86` are each `null` on their own when the viewer cannot read them or they break a rule. A row that breaks a rule is left out and still counted in `total`; a list with rows of which none is usable is `null`. The journal gets the block and the failing check's name, never data. `fleet` and `dispatch` are required.

```sh
python3 -I -B viewer/public_feed.py --version 7 | python3 -I -B viewer/public_feed.py --check
```

### Switching

One setting in the publisher's unit picks the version: `Environment=CLUSTER_FEED_VERSION` in [the service template](systemd/cluster-watch-publish.service.in). Run these from the controller's checkout, in order. `UNIT` is `~/.config/systemd/user/cluster-watch-publish.service`.

1. The site deploys its version 7 receiver and its owner confirms it. It still accepts version 6.
2. The viewer serves the source: `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8787/api/feed7` prints `200`. If not, restart `greybeard-viewer.service`.
3. Dry run, which writes nothing and warms the viewer: `python3 -I -B viewer/public_feed.py --version 7 | python3 -I -B viewer/public_feed.py --check`.
4. Install the unit from the template with the setting still `6`, keeping the old one:
   ```sh
   UNIT=~/.config/systemd/user/cluster-watch-publish.service
   cp "$UNIT" "$UNIT.v6"
   sed -e "s#@ROOT@#$PWD#g" -e 's#@URL@#https://marscom.app/admin/api/cluster#g' viewer/systemd/cluster-watch-publish.service.in > "$UNIT"
   systemctl --user daemon-reload && systemctl --user start cluster-watch-publish.service
   journalctl --user -u cluster-watch-publish.service -n 5    # sent seq ...
   ```
5. Switch:
   ```sh
   sed -i 's/^Environment=CLUSTER_FEED_VERSION=6$/Environment=CLUSTER_FEED_VERSION=7/' "$UNIT"
   systemctl --user daemon-reload && systemctl --user start cluster-watch-publish.service
   ```
6. Check: the journal says `sent seq`, `local/cluster-watch/publish-state-v7.json.sent` exists, `./fleet status` reports the feed fresh, and the public page shows the Cluster and Workloads views.

**Rollback**, at any point after step 4: set the line back to `6`, then `systemctl --user daemon-reload && systemctl --user start cluster-watch-publish.service`. The site takes version 6 after version 7. Old version 7 files may stay. To return to the unit as it was, copy `$UNIT.v6` over it and reload.

### A version mismatch refuses to send

The export and the send are two commands. The publisher sends nothing, exits 2 and logs `refused: version mismatch: ...` when the outbox file's name and content name different versions, when `CLUSTER_FEED_VERSION` is set and differs from the file, or when another version's file in the same folder is more than 180 s newer than the file to send. The last one catches a unit edited by hand on one line only. A hand export of another version into the publisher's folder can trip it; print to standard output instead. `./fleet status` reports whichever of the version 6 and 7 send records is newer.

### What the figures mean here

- Each lane lists its running primaries in `primaries`: up to 6 rows, the oldest `started` first, with `total` the number running. An empty list means none is running. If a primary that would be listed cannot be read, the whole lane is `null`, never a shorter list. One beyond the first 6 is only counted.
- Every title follows the contract's "Titles, version 7": the workload name, else the known job's title, else the name made to fit, else `General job`. No title drops a row, nulls a lane or holds back the snapshot.
- `x86` is `null` only when the group cannot be read. With no host designated it is an object of zeros, which needs a host records folder that can be listed and holds no record; a missing or unreadable folder, a file in its place or any bad record is `null`. Versions 4 to 6 still send `null` then.
- `throughput.hour` is sent as read, from 70 minutes before `utc` to 10 minutes after it. Versions 5 and 6 keep their window.
- A workload whose primary was interrupted and not queued again is `blocked`, with `latest.status` `interrupted`.
- `per_hour` divides the results the current attempt checked in the last 2 hours by the time it has run, up to 2 hours. The viewer's lane pace uses the same rule.
- The ledger keeps only the start of a soak's latest pause, so paused time is an estimate. For a Pi pass that was ever paused it is the run time of every Pi primary since the attempt started. For an x86 pass it is the run time of the primary that last paused it.
- A run that completed with failed tasks is `completed` with `checked` below `total`. The contract has no field for failed tasks, so a soak's `history` and `completed` count such a pass as completed.
- `checked` of a restarted run that has not started again is 0: its earlier receipts are credited when it starts.
- `runs` and `counts` cover every run on record, those of workloads since retired included. `workloads` and `soaks` leave out what was never submitted or is retired. A workload whose new pin is not enqueued is not in `workloads`, and may be in `soaks`.

## Publication boundary

The receiving site and publisher are separate from this producer. A publisher needs only the validated file and its own site-issued, publish-only credential. Keep controller credentials on the controller. Keep the local viewer on loopback.

The proposed publishing interval is one minute. Forward only the latest valid snapshot, preserving its sequence and time on retries. Display relative age, flag delays after five minutes and mark figures as out of date after thirty minutes. A desktop outage should become visible through the age of the last update.

This repository change enables no transfer, timer or public listener. A production handoff requires approval of the host arrangement and page wording.

## Publisher

[publish_feed.py](publish_feed.py) sends the file the producer wrote to the receiving site. It uses only the standard library and does one send per run, so a timer starts it. It has no default URL. Nothing is sent unless the caller passes `--url`, and plain `http` is accepted only for loopback.

```sh
python3 -I -B viewer/publish_feed.py --url URL [--outbox FILE] [--token-file FILE] [--state FILE]
```

- It validates the file with the producer's own validator and refuses to send an invalid one.
- It reads the Bearer token from `~/.config/marscom-cluster/token`. The directory must be mode 0700 and the file mode 0600, both owned by the running user. The token is never printed or logged.
- It sends the file's exact bytes with a 10 second timeout. After no answer, a timeout, a 5xx or a 429 it resends after 15, 30 and 60 seconds, switching to a newer valid snapshot if one has appeared, then stops for that run.
- `publish-state.json` beside the snapshot file holds the last sequence the site accepted and the sequences it rejected. A snapshot that is not newer is not sent.
- A 400, 413 or 409 answer is logged with the site's reason, truncated, and that sequence is never resent.
- The site also answers 401 to a good token while its login service starts, for example after a reboot. So a 401 does not stop the feed at once: the run ends without retrying the 401 and the next run tries again, for up to 30 minutes from the first 401 (`publish-state.json.refused` holds the times). An answer of 200, 400, 409 or 413 ends the refusal, and so does a gap of more than 10 minutes between two 401s. The site's contract says to stop at a 401; this is a deliberate difference.
- A 401 that lasts 30 minutes, or any 403, writes `publish-state.json.stop`. A 403 means the site recognized the token and it belongs to another account, so waiting does not help. While that file exists every run refuses to send. Fix the token, then remove the file.
- The unit shows as failed during a refusal, and `./fleet status` reports the feed as STALE after three minutes without a send.

| Exit | Meaning |
| --- | --- |
| 0 | Sent, or nothing new to send |
| 1 | Not delivered after the retries, or a 401 that has not yet lasted 30 minutes. The next run continues |
| 2 | Refused before sending: token files, invalid or missing snapshot, version mismatch, bad URL or stop marker |
| 3 | The site rejected the snapshot or the request |
| 4 | Token fault: a 403 or a lasting 401. The stop marker is written |

[The unit templates](systemd/) run the producer and then the publisher once a minute. They are templates. No unit is installed or enabled by this repository, and the site address is left for the owner to supply. The tests use a stub on loopback and compare the output with the site's validator when that repository is available locally.

## Verification

```sh
python3 -B -m unittest discover -s viewer
python3 -I -B viewer/public_feed.py --check < viewer/public-v1.json.example
python3 -I -B viewer/public_feed.py --check < viewer/public-v2.json.example
python3 -I -B viewer/public_feed.py --check < viewer/public-v3.json.example
python3 -I -B viewer/public_feed.py --check < viewer/public-v4.json.example
python3 -I -B viewer/public_feed.py --check < viewer/public-v5.json.example
python3 -B -m unittest discover -s viewer -p 'test_public_feed_v7.py'
```
