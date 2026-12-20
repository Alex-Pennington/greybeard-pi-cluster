"""Private unattended collection for the single-station endurance trial."""
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from endurance_evidence import assess, describe
from ethernet import checked_mbps

LOCAL = Path(__file__).resolve().parents[1]/'local'


def fetch(folder, command):
    target, key, pins = (LOCAL/'station').read_text().splitlines()
    return subprocess.check_output(['ssh','-F','/dev/null','-i',key,'-oIdentitiesOnly=yes',
        '-oBatchMode=yes','-oStrictHostKeyChecking=yes','-oGlobalKnownHostsFile=/dev/null',
        '-oUserKnownHostsFile='+pins,'-oUpdateHostKeys=no','-oConnectTimeout=10',
        target,'cd '+folder+' && '+command], timeout=45, stderr=subprocess.DEVNULL)


def report(rows):
    first, last = rows[0], rows[-1]
    if first.get('observe_rx') and last['phase'] in ('passed', 'review'):
        return describe(assess(rows))
    if last['phase'] != 'passed':
        return 'Incomplete or failed. Inspect private evidence.'
    checked_mbps(first['baseline'])
    if (first['elapsed'] != 0 or last['elapsed'] < 86400 or
            last['bits'] != last['batches']*6400000 or
            any(b['elapsed']-a['elapsed'] > 125 or b['batches'] < a['batches']
                for a,b in zip(rows,rows[1:]))):
        raise ValueError('duration, progress or evidence gap')
    for r in rows:
        if (r['start'] != first['start'] or r['code'] != first['code'] or
                r['peak_C'] >= 75 or r['min_KiB'] <= 131072 or
                r['latest'] != first['baseline']):
            raise ValueError('health or identity mismatch')
    return (f"Passed {last['elapsed']} seconds, {last['batches']} batches, "
            f"{last['bits']} repeated synthetic bits, {last['peak_C']} C peak, "
            f"{last['min_KiB']} KiB minimum available memory.")


def atomic_write(path, raw):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_bytes(raw)
    os.replace(tmp, path)


def snapshot(folder):
    """Fetch a single private snapshot. Only archive after a terminal record."""
    if not re.fullmatch('endurance-[0-9]{8}(-[a-z])?', folder):
        raise ValueError('campaign name')
    os.umask(0o077)
    out = LOCAL / folder
    out.mkdir(exist_ok=True)
    if (out/'operator-stop.json').exists():
        raise ValueError('operator stopped this run, preserve the partial evidence')
    raw = fetch(folder, 'cat trace.jsonl')
    # A remote append can be in flight. Keep only complete JSON lines.
    raw = raw[:raw.rfind(b'\n') + 1]
    if not raw:
        raise ValueError('no complete record')
    for name in ('trace.partial', 'trace.jsonl'):
        saved = out / name
        if saved.exists() and not raw.startswith(saved.read_bytes()):
            raise ValueError('source truncated or changed')
    rows = [json.loads(line) for line in raw.splitlines()]
    latest = rows[-1]
    running = latest['phase'] == 'running'
    if not running and json.loads(fetch(folder, 'cat current.json')) != latest:
        raise ValueError('terminal snapshot mismatch')
    atomic_write(out / ('trace.partial' if running else 'trace.jsonl'), raw)
    atomic_write(out / 'current.json', json.dumps(latest).encode())
    if latest['phase'] == 'failed':
        atomic_write(out / 'report.txt', b'Failed. Inspect private evidence.\n')
        atomic_write(out / 'summary.json', json.dumps(dict(phase='failed',
                     elapsed=latest.get('elapsed'), batches=latest.get('batches'))).encode())
        print('Failed. Inspect private evidence.')
        return 1
    summary = assess(rows, partial=True)
    if running and time.time() - latest['utc'] > 180:
        raise ValueError('stale checkpoint')
    if not running:
        atomic_write(out / 'report.txt', (describe(summary)+'\n').encode())
    atomic_write(out / 'summary.json', json.dumps(summary, indent=2).encode())
    print(describe(summary))
    print('Diagnostics', summary['deltas'], 'Unavailable', summary['missing_or_reset'])
    print('Checkpoints', len(rows), 'RX drops', summary['rx_dropped'],
          'current C', latest['temp_C'], 'longest interval', summary['max_gap'])
    if summary['paging_checked']:
        print('Paging counters unchanged. Backing writes (4 KiB units)', summary['writes_4KiB'])
    return int(summary['phase'] == 'review')


def main(folder):
    if not re.fullmatch('endurance-[0-9]{8}(-[a-z])?', folder):
        raise ValueError('campaign name')
    os.umask(0o077)
    out = LOCAL/folder
    out.mkdir(exist_ok=True)
    if (out/'operator-stop.json').exists():
        raise ValueError('operator stopped this run, preserve the partial evidence')
    deadline = time.monotonic()+26*3600
    while time.monotonic() < deadline:
        try:
            row = json.loads(fetch(folder, 'cat current.json'))
            if row['phase']=='running' and time.time()-row['utc'] > 180:
                unit = 'greybeard-endurance'
                if row.get('observe_rx'):
                    unit += '-' + folder.split('-', 1)[1]
                active = fetch(folder, 'systemctl --user is-active ' + unit + ' || true')
                if active.strip() != b'active':
                    row['phase'] = 'interrupted'
            (out/'current.tmp').write_text(json.dumps(row))
            os.replace(out/'current.tmp',out/'current.json')
            if row['phase'] != 'running':
                raw = fetch(folder,'cat trace.jsonl')
                (out/'trace.jsonl').write_bytes(raw)
                rows = [json.loads(line) for line in raw.splitlines()]
                try:
                    summary = report(rows)
                except (ValueError, KeyError) as error:
                    summary = 'Review required. '+str(error)
                (out/'report.txt').write_text(summary+'\\n')
                return 0 if summary.startswith('Passed') else 1
        except (subprocess.SubprocessError, json.JSONDecodeError):
            with (out/'connection-errors').open('a') as f:
                print(datetime.datetime.now(datetime.timezone.utc).isoformat(), file=f)
        time.sleep(120)
    (out/'report.txt').write_text('Collection timeout. Check the station trace.\\n')
    return 1


if __name__=='__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--snapshot':
        raise SystemExit(snapshot(sys.argv[2]))
    raise SystemExit(main(sys.argv[1]))
