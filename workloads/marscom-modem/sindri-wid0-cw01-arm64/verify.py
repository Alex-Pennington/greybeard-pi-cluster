# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconstruct the transmitted payload independently. Preserve valid negative evidence."""
import hashlib
import json
from pathlib import Path
import re
import sys


def check(cond):
    if not cond:
        raise ValueError('invalid CW01 evidence')


def truth(seed):
    mask = (1 << 64)-1
    def rot(x, n):
        return ((x << n) | (x >> (64-n))) & mask
    x = seed ^ (13 * 0xD1B54A32D192ED03 & mask)
    v = []
    for _ in range(4):
        x = (x+0x9E3779B97F4A7C15) & mask
        t = ((x ^ (x >> 30))*0xBF58476D1CE4E5B9) & mask
        t = ((t ^ (t >> 27))*0x94D049BB133111EB) & mask
        v.append(t ^ (t >> 31))
    data = bytearray()
    for _ in range(15-seed%2):
        r = (rot(v[1]*5 & mask, 7)*9 & mask) >> 11
        data.append(32+int(((r+1)/float(1 << 53))*95))
        t = v[1] << 17 & mask
        v[2] ^= v[0]
        v[3] ^= v[1]
        v[1] ^= v[2]
        v[0] ^= v[3]
        v[2] ^= t
        v[3] = rot(v[3], 45)
    return hashlib.sha256(data).hexdigest()


def unique(pairs):
    check(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def verify(task, number, folder, status):
    seed = int(number)
    check(status == '0')
    if task == 'smoke':
        check(seed == 26124400)
        mode = 'clean'
    else:
        mode = task.split('-')[0]
        check(task == f'{mode}-{seed}')
        if seed in (26124102, 26124205):
            check(mode in ('cw', 'dual'))
        else:
            i = seed-26124300
            check(0 <= i < 52 and mode in (('cw', 'sweep', 'dual') if i < 32 else
                  ('clean',) if i < 36 else ('null',) if i < 44 else ('nullcw',)))
    r = json.loads((Path(folder)/'result.json').read_text(), object_pairs_hook=unique)
    check(set(r) == set('task seed mode order wave truth arms pair'.split()))
    check((r['task'], r['seed'], r['mode']) == (task, seed, mode) and type(r['seed']) is int)
    check(r['order'] == ('01' if (seed+int(mode=='dual'))%2 == 0 else '10'))
    check(re.fullmatch('[0-9a-f]{64}', r['wave']) and r['truth'] == truth(seed))
    check(set(r['arms']) == {'0', '1'})
    pair = ''
    for name in '01':
        arm = r['arms'][name]
        check(set(arm) == set('counts size payload mhz state'.split()))
        a, n, h, z = (arm[k] for k in ('counts','size','payload','mhz'))
        check(isinstance(a, list) and len(a) == 13 and all(type(t) is int for t in a+[n,z]))
        check(all(t in (0,1) for t in a[:3]) and min(a[4:]) >= 0 and min(a[8],a[9],a[12]) > 0)
        check(0 <= n <= 10000 and re.fullmatch('[0-9a-f]{64}', h))
        check(n or h == hashlib.sha256(b'').hexdigest())
        check(z == 0 or (name == '1' and 300000 <= z <= 2700000))
        check((a[3] >= 0) if a[2] else (a[3] == -1))
        same = h == r['truth'] and n == 15-seed%2 and a[:4] == [1,1,1,n*8]
        state = 'M' if not a[2] else 'E' if same and not mode.startswith('null') else 'W'
        check(state == arm['state'])
        pair += state
    check(pair == r['pair'])
    old, new = r['arms']['0'], r['arms']['1']
    if not new['mhz']:
        check(old['counts'][:8] == new['counts'][:8] and old['payload'] == new['payload']
              and old['size'] == new['size'])
    if task == 'smoke':
        check(pair == 'EE' and not new['mhz'])


if __name__ == '__main__':
    verify(*sys.argv[1:])
