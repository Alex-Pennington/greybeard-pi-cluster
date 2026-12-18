"""Check private station traces and print only aggregate results."""
import json
import sys
from pathlib import Path


def verify(functional, soak):
    def load(path):
        return [json.loads(line) for line in Path(path).read_text().splitlines()]

    runs, sustained = load(functional), load(soak)
    for trace in (runs, sustained):
        before, after = trace[0]['start'], trace[-1]['end']
        for record in (before, after):
            if (record['alerts'] != [] or record['system'] != 'running' or
                    record['watchdog'] != 'active' or record['ntp'] != 'yes' or
                    record['speed'] != 1000 or not record['zram']):
                raise ValueError("Health evidence missing or failed")
        for name in ('carrier', 'net', 'zram'):
            if before[name] != after[name]:
                raise ValueError(f"Inspect changes in {name}")
    if [r.get('workers') for r in runs[2:-1]] != [1, 2, 3, 4] or runs[1]['storage_MiB'] != 8:
        raise ValueError("Incomplete functional test")
    result = sustained[-1]
    if result['seconds'] < 300 or result['batches'] < 2:
        raise ValueError("Incomplete sustained test")
    if any(r['errors'] != result['errors'] for r in runs[2:-1]):
        raise ValueError("Synthetic aggregate mismatch")
    samples = [r['health'] for r in sustained]
    return dict(seconds=result['seconds'], batches=result['batches'],
                peak_C=max(s[0] for s in samples), min_KiB=min(s[1] for s in samples),
                errors=result['errors'], functional_seconds=[r['seconds'] for r in runs[2:-1]])


if __name__ == '__main__':
    print(json.dumps(verify(*sys.argv[1:])))
