"""Read-only controller check. Record a private time series without host identifiers."""
from collections import Counter
import json
import os
import time
import control


def summarize(status):
    jobs = status['jobs']
    counts = Counter(j['state'] for j in jobs)
    alerts = []
    if counts['failed']:
        alerts.append('failed_jobs')
    if counts['running'] > 1 or len({j['id'] for j in jobs}) != len(jobs):
        alerts.append('queue_invariant')
    for j in jobs:
        if (j['state'] not in ('queued','running','done','failed')
                or not 0 <= j['completed'] <= 64
                or j['state']=='done' and j['completed'] != 64
                or j['workers'] not in (1,2,3,4)):
            alerts.append('invalid_record')
            break
    if status['temp_C'] >= 75 or status['available_KiB'] <= 131072:
        alerts.append('health_limit')
    return dict(temp_C=status['temp_C'], available_KiB=status['available_KiB'],
                jobs=dict(counts), alerts=alerts)


def main():
    os.umask(0o077)
    try:
        row = summarize(control.rpc('status'))
    except Exception as exc:
        row = dict(alerts=['station_status_unavailable'], error=type(exc).__name__)
    row['timestamp'] = time.time()
    line = json.dumps(row, allow_nan=False)
    with (control.LOCAL/'health.jsonl').open('a') as f:
        print(line, file=f)
    print(line)
    return int(bool(row['alerts']))


if __name__ == '__main__':
    raise SystemExit(main())
