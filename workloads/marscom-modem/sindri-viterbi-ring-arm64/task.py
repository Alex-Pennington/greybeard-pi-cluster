import argparse
import hashlib
import json
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('--task-id', required=True)
parser.add_argument('--seed', required=True, type=int)
parser.add_argument('--attempt-dir', required=True, type=Path)
parser.add_argument('--work-dir', required=True, type=Path)
a = parser.parse_args()
i = a.seed
work = a.work_dir.resolve()
result = dict(task=a.task_id, seed=i)
modes = '75S 75L 150S 150L 300S 300L 600S 600L 1200S 1200L 2400S 2400L 4800S'.split()
grid = [(m, ch, level if ch == 'noise' else 0)
        for m, level in zip(modes, [-4,-4,-2,-2,-2,-2,0,0,5,5,9,9,16])
        for ch in ('clean', 'noise')]
grid += [(m, ch, 8) for ch in ('poor', 'moderate') for m in modes[4:12:2]]
import array
import random

def digest(data):
    return hashlib.sha256(data).hexdigest()


order = ['base', 'ring', 'ring', 'base']
if i % 2:
    order = ['ring', 'base', 'base', 'ring']
if i < 12:
    for arm in ('base', 'ring'):
        data = subprocess.check_output(['./property-'+arm])
        result[arm] = [len(data), digest(data)]
    result['runs'] = [[arm, *subprocess.check_output(
        ['./bench-'+arm, lag, steps, '40'], text=True).split()]
        for lag in ('35', '128') for steps in ('720', '32768') for arm in order]
else:
    mode, channel, level = grid[(i-12)//2]
    result['case'] = [mode, channel, level]
    p, wav = work/'payload', work/'test.wav'
    p.write_bytes((b'DE AAM402 STREAM 173 THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG 0123456789 '*4)[:200])
    subprocess.run(['./tx', '--mode', mode, '--lead', '0.5', '--tail', '1.0', p, wav],
                   check=True, capture_output=True)
    data = wav.read_bytes()
    if channel == 'noise':
        rng = random.Random(173000 + 10*(level+20) + 7*len(mode))
        sigma = 7000 * (8 / 10**(level/10))**0.5
        samples = array.array('h', data[44:])
        noisy = array.array('h', (max(-32768, min(32767, round(x+rng.gauss(0, sigma))))
                                  for x in samples))
        wav.write_bytes(data[:44] + noisy.tobytes())
    elif channel != 'clean':
        (work/'source').write_bytes(data[44:])
        subprocess.run([Path.cwd()/'channel', 'source', 'dest', '--preset', channel,
                        '--snr', '8', '--seed', '173'], cwd=work, check=True, capture_output=True)
        pcm = (work/'dest').read_bytes()
        if len(pcm) != len(data)-44:
            raise ValueError('channel length')
        wav.write_bytes(data[:44]+pcm)
    result['audio'] = digest(wav.read_bytes())
    chunk = {'clean': '480', 'noise': '1919'}.get(channel, '479')
    result['runs'] = []
    for j, arm in enumerate(order[:2]):
        prefix = str(work/str(j))
        proc = subprocess.run(['./rx-'+arm, '--chunk', chunk, '--expect', p, '--dump',
                               prefix, wav], capture_output=True, text=True)
        lines = proc.stdout.splitlines()
        summary, = [line for line in lines if line.startswith('file=')]
        fields = dict(x.split('=', 1) for x in ('whole_ok='+summary.split(' whole_ok=')[1]).split())
        times = [float(fields.pop('cpu_'+k)) for k in ('whole','stream')]
        blocks = [x for x in lines if x.startswith('  block ')]
        outputs = [Path(prefix+'.'+k+'.bin').read_bytes().hex() for k in ('whole','stream')]
        result['runs'].append([arm, times, proc.returncode, fields, blocks, outputs])
(a.attempt_dir/'result.json').write_text(json.dumps(result, indent=2) + '\n')
