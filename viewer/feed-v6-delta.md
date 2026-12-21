# Cluster watch version 6: what the producer sends

Version 6 is version 5 plus the `interrupted` status (Alex, 2026-12-21: "when we interrupt a workflow,
label it interrupted instead of failed"). The contract is greybeard-marscomap `docs/cluster-feed.md`
on `feat/cluster-watch-v6`, and the producer is checked against the receiver at 0096151
(`viewer/test_feed_contract.py`, `ContractV6Test`). Everything else is version 5, with `version` 6.

## The delta

| Where | Version 5 | Version 6 |
| --- | --- | --- |
| `queue` | 4 keys: `running`, `queued`, `completed`, `failed` | adds the required `interrupted`, an integer 0 to 100000, in every sum |
| `job.status`, `recent[].status` | `running`, `queued`, `completed`, `failed` | adds `interrupted`, terminal |
| `finished` on an interrupted row | n/a | required, the stop time, not before `started`, not after `utc` |
| `started` on an interrupted row | n/a | may be `null` (stopped before any work was dispatched) |
| `soak.yielded` on an interrupted row | n/a | `false` |
| `dispatch` beside an interrupted `job` | n/a | `idle` or `paused`, never `active` |

An interrupted job follows the failed-job rules for `verified` (0 to `total`), `waveforms`, `records`
(`null` for `general`) and `outcome` (`null`). The producer also sends `assigned` and `received` as 0.
A resume is a new request, so a new row; nothing links the two rows (no `resumed_from`).

## What the producer sends in each version while the ledger holds interrupted requests

- Version 6: the rows, `queue.interrupted` and the rules above.
- Version 5 (the installed publisher): `queue` keeps its four keys, and no interrupted request is counted in
  any of them, so it is not counted as failed. An interrupted row is left out of `recent[]`. If the
  newest request is interrupted, the newest carriable row is shown as the job, as for any row the
  contract cannot carry. `throughput` still counts the tasks the interrupted request verified: it is
  read from the wave ledger, not from request status.
- Versions 1 to 4: as version 5 for the queue and rows; the receiver refuses `interrupted` there.

The installed publisher stays on version 5. Version 6 is written with
`python3 viewer/public_feed.py --version 6 --outbox DIR` to `DIR/cluster-watch-v6.json`, and published by
`viewer/publish_feed.py --outbox DIR/cluster-watch-v6.json`, which reads the version from the file and
keeps `publish-state-v6.json`. Move the installed unit to version 6 only once the site's receiver is live.

Producer-side rules the receiver does not check: an interrupted job holds no board (`assigned` and
`received` are 0), and an interrupted row with no stop time is left out of `recent[]` and noted in the
drop log under the rule `stopped`.
