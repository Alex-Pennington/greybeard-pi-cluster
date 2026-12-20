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

[The synthetic example](public-v1.json.example) is a fixed test vector. Every key is required. The validator rejects extra and repeated keys, non-finite measurements, booleans in integer fields and bodies over 4,096 bytes.

| Field | Meaning |
| --- | --- |
| `version`, `seq`, `utc` | Schema 1, the original viewer snapshot's Unix time in seconds and its equivalent UTC timestamp. A new snapshot advances both. |
| `fleet` | Expected and enrolled boards. Ready, held, offline, pending and drained add up to enrolled. Pending includes boards awaiting the protected LED check. |
| `fleet.holds` | One reason per held board. Power, temperature, swap, memory and other must sum to held. |
| `fleet.peak_c`, `fleet.oldest_sample_s` | Peak temperature and oldest available online health sample age at collection. Missing readings are null. |
| `queue` | Counts of running, queued, completed and failed requests. |
| `job` | The running request, first waiting request or most recent finished request. Null for an empty ledger. |
| `job.kind`, `job.status` | Fixed workload family and request state. The page supplies its own labels. |
| `job.verified`, `job.total` | Units the controller has accepted and units planned. |
| `job.assigned`, `job.received` | Current assignments and provisional returns. Never add returns to the verified total. |
| `job.waveforms`, `job.records` | Matrix bases contribute six waveforms each, fixed replay cases contribute one each. Each waveform contributes two receiver records. Both fields are null for synthetic tasks. |
| `job.last_wave` | The latest checked wave or null. Divide accepted units by positive seconds for observed throughput. Duration includes transfer time. Hide rates if seconds are unknown. The peak is in degrees Celsius. |

The feed excludes raw evidence, board and request identifiers, site credentials, private names, job titles, issue numbers, logs and receiver scores. Checked work is a measure of processing progress. Any formal modem verdict requires a separately qualified procedure.

## Publication boundary

The receiving site and publisher are separate from this producer. A publisher needs only the validated file and its own site-issued, publish-only credential. Keep controller credentials on the controller. Keep the local viewer on loopback.

The proposed publishing interval is one minute. Forward only the latest valid snapshot, preserving its sequence and time on retries. Display relative age, flag delays after five minutes and mark figures as out of date after thirty minutes. A desktop outage should become visible through the age of the last update.

This repository change enables no transfer, timer or public listener. A production handoff requires approval of the host arrangement and page wording.

## Verification

```sh
python3 -B -m unittest discover -s viewer
python3 -I -B viewer/public_feed.py --check < viewer/public-v1.json.example
```
