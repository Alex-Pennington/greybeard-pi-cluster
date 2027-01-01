# SPDX-License-Identifier: GPL-3.0-or-later
"""One native/trial waveform. Preserve adverse scientific results."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cw49
from cw49 import cw40


def digest(data):
    return hashlib.sha256(data).hexdigest()


def result(s):
    x = cw40.cw29.cw08.c.parse(s)
    return dict(counts=[x.acq, x.ok, x.wid, x.il, x.k, x.attempt, x.eom, x.end, x.blocks],
                size=len(x.got), payload=digest(x.got), raw=x.raw, trace=digest(s.encode()))


def summarize(task, seed, mode, wave, rows):
    base, trial = [cw49.unpack(row, i) for i, row in enumerate(rows)]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            cw49.score(seed, mode, wave, rows)
        gate = 'checked'
    except ValueError:
        gate = 'hold'
    a, b = base[2], trial[2]
    if base[0] != trial[0]:
        raise ValueError('inconsistent truth')
    return dict(task=task, seed=seed, mode=mode, truth=digest(base[0]), wave=wave,
                native=result(a[1]), prior=result(a[2]), split=result(cw49.final(a)),
                trial=result(cw49.final(b)), gate=gate, rejected=sum(x[4] for x in trial[1]),
                cpu_ns=base[4], split_ns=base[5], trial_ns=trial[5], peak_kib=max(base[6], trial[6]))


def main(task, number, dest, work):
    mode = 'clean' if task == 'smoke' else task.split('-')[0]
    seed = int(number)
    modes = cw49.CONTROLS if mode in cw49.CONTROLS else cw49.cw46.MODES
    first = (seed + (seed//100) + modes.index(mode)) % 2
    rows = [None, None]
    hashes = set()
    for i in (first, 1-first):
        path = Path(work)/str(i)
        proc = subprocess.run(['./paired', number, mode, '10', path, str(i)],
                              capture_output=True, text=True, check=True, timeout=75)
        hashes.add(digest(path.read_bytes()))
        rows[i] = [proc.stdout.splitlines(), proc.stderr.splitlines()]
    if len(hashes) != 1:
        raise ValueError('different waveforms')
    row = summarize(task, seed, mode, hashes.pop(), rows)
    (Path(dest)/'result.json').write_text(json.dumps(row, sort_keys=True)+'\n')


if __name__ == '__main__':
    main(*sys.argv[1:])
