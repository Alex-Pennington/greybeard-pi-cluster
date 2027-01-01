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
import cw40


def digest(data):
    return hashlib.sha256(data).hexdigest()


def result(s):
    x = cw40.cw29.cw08.c.parse(s)
    return dict(counts=[x.acq, x.ok, x.wid, x.il, x.k, x.attempt, x.eom, x.end, x.blocks],
                size=len(x.got), payload=digest(x.got), raw=x.raw, trace=digest(s.encode()))


def summarize(task, seed, mode, wave, lines, records):
    payload, cpu, extra, rss, peak, used, mask = lines[0].split()
    label, scan = records[-1].split()
    if label != 'scan' or used != '0':
        raise ValueError('cost or shadow')
    # The pinned offline scorer checks the full branch and observer traces.
    # A rejected proposal, loss or unsafe output must reach analysis as a hold.
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            pair, _ = cw40.score(seed, mode, wave, lines, records, False)
    except ValueError:
        pair = 'hold'
    return dict(task=task, seed=seed, mode=mode, truth=digest(bytes.fromhex(payload)),
                wave=wave, native=result(lines[1]), trial=result(lines[2]),
                prefix=lines[3].startswith('prefix '), gate=pair, mask=int(mask),
                cpu_ns=int(cpu), scan_ns=int(scan), shadow_ns=int(extra),
                base_kib=int(rss), peak_kib=int(peak))


def main(task, number, dest, work):
    mode = 'clean' if task == 'smoke' else task.split('-')[0]
    wave = Path(work)/'input'
    proc = subprocess.run(['./paired', number, *cw40.cw39.args(mode), wave],
                          capture_output=True, text=True, check=True, timeout=140)
    row = summarize(task, int(number), mode, digest(wave.read_bytes()),
                    proc.stdout.splitlines(), proc.stderr.splitlines())
    (Path(dest)/'result.json').write_text(json.dumps(row, sort_keys=True)+'\n')


if __name__ == '__main__':
    main(*sys.argv[1:])
