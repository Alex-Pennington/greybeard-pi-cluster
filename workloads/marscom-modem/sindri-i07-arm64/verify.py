# SPDX-License-Identifier: GPL-3.0-or-later
"""Recompute the complete roster, waveform fingerprint and numerical decisions."""
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from task import evidence


def unique(kv):
    if len(kv) != len(dict(kv)):
        raise ValueError('duplicate field')
    return dict(kv)


def check():
    name, seed, folder, code = sys.argv[1:]
    p = Path(folder, 'result.json')
    if code != '0' or p.stat().st_size > 4096:
        return False
    r = json.loads(p.read_text(), object_pairs_hook=unique)
    for key in ('cpu_ns', 'rss_kib'):
        v = r.pop(key)
        if type(v) is not int or not 0 < v < 2**63:
            return False
    want = evidence(name, int(seed))
    if name == 'smoke':
        counts = [(r[0], r[1], r[2]) for r in want['rows']]
        if counts != [(d, 359, min(359, (2880-d)//8)) for d in (0, 6, 8, 9, 12, 16, 20, 25)]:
            return False
    return json.dumps(r, sort_keys=True, allow_nan=False) == json.dumps(want, sort_keys=True)


if __name__ == '__main__':
    try:
        ok = check()
    except (ValueError, TypeError, KeyError, AttributeError, OSError, OverflowError):
        ok = False
    sys.exit(0 if ok else 1)
