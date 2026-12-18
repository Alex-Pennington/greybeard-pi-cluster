"""Private unattended collection for the single-station endurance trial."""
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

LOCAL = Path(__file__).resolve().parents[1]/'local'


def fetch(folder, command):
    target, key, pins = (LOCAL/'station').read_text().splitlines()
    return subprocess.check_output(['ssh','-F','/dev/null','-i',key,'-oIdentitiesOnly=yes',
        '-oBatchMode=yes','-oStrictHostKeyChecking=yes','-oGlobalKnownHostsFile=/dev/null',
        '-oUserKnownHostsFile='+pins,'-oUpdateHostKeys=no','-oConnectTimeout=10',
        target,'cd '+folder+' && '+command], timeout=45, stderr=subprocess.DEVNULL)


def report(rows):
    first, last = rows[0], rows[-1]
    if last['phase'] != 'passed':
        return 'Incomplete or failed. Inspect private evidence.'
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


def main(folder):
    if not re.fullmatch('endurance-[0-9]{8}', folder):
        raise ValueError('campaign name')
    os.umask(0o077)
    out = LOCAL/folder
    out.mkdir(exist_ok=True)
    deadline = time.monotonic()+26*3600
    while time.monotonic() < deadline:
        try:
            row = json.loads(fetch(folder, 'cat current.json'))
            if row['phase']=='running' and time.time()-row['utc'] > 180:
                active = fetch(folder, 'systemctl --user is-active greybeard-endurance || true')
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
    raise SystemExit(main(sys.argv[1]))
