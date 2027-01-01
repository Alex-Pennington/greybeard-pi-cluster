# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconstruct the transmitted payload independently. Preserve valid negative evidence."""
import hashlib
import json
from pathlib import Path
import re
import sys


def check(cond):
    if not cond:
        raise ValueError('invalid CW40 evidence')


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


def result(r):
    check(set(r) == {'counts', 'size', 'payload', 'raw', 'trace'})
    check(type(r['raw']) is int and re.fullmatch('[0-9a-f]{64}', r['trace']))
    xs, n, h = r['counts'], r['size'], r['payload']
    check(type(xs) is list and len(xs) == 9 and all(type(x) is int for x in xs+[n]))
    a, v, w, il, k, attempt, eom, end, blocks = xs
    check(all(f in (0,1) for f in (a,v,attempt,eom)))
    check(-1 <= w <= 15 and -1 <= il <= 3 and k in (0,7,9))
    check(not v or (a and w >= 0 and il >= 0 and k))
    check(0 <= blocks <= 4096 and 0 <= n <= 65536)
    check(not attempt or v)
    check(not (blocks or n or eom) or attempt)
    check(0 <= end <= 524288 if eom else end == -1)
    check(re.fullmatch('[0-9a-f]{64}', h))
    check((n == 0) == (h == hashlib.sha256(b'').hexdigest()))
    return xs


def verify(task, number, folder, status):
    seed = int(number)
    check(status == '0')
    modes = 'dual dip third combined brief briefdip clean other cut null nullcw briefnoise'.split()
    mode = 'clean' if task == 'smoke' else task.split('-')[0]
    if task == 'smoke':
        check(seed == 26135904)
    else:
        check(mode in modes and task == f'{mode}-{seed}')
        check(seed in range(26134904,26135304,100) or seed in range(26136004,26136804,100))
    r = json.loads((Path(folder)/'result.json').read_text(), object_pairs_hook=unique)
    costs = ['cpu_ns','scan_ns','shadow_ns','base_kib','peak_kib','mask']
    check(set(r) == set(costs) | {'task','mode','seed','truth','wave','native','trial','prefix','gate'})
    check(type(r['seed']) is int and (r['task'],r['seed'],r['mode']) == (task,seed,mode))
    check(r['truth'] == truth(seed) and re.fullmatch('[0-9a-f]{64}', r['wave']))
    cpu, scan, extra, rss, peak, mask = (r[k] for k in costs)
    check(all(type(r[k]) is int for k in costs))
    check(min(cpu, rss) > 0 and min(scan, extra) >= 0 and peak >= rss and 0 <= mask < 8)
    pair = ''
    for arm in ('native','trial'):
        row = r[arm]
        x = result(row)
        wid = int(mode == 'other')
        ok = (x[:8] == [1,1,wid,1,7,1,1,120] and x[8] > 0 and
              row['size'] == 15 and row['payload'] == r['truth'])
        pair += 'M' if not x[6] else 'E' if ok else 'W'
    check(r['prefix'] is (not r['native']['counts'][6]))
    if r['gate'] != 'hold':
        if mode in modes[:6]:
            check(r['gate'] == pair and pair in ('EE','MM','ME','WM'))
            if pair in ('EE','MM'):
                check(r['native'] == r['trial'])
            elif pair == 'WM':
                check(r['trial']['size'] == 0)
        else:
            check(r['gate'] == 'control' and r['native'] == r['trial'])
            if mode in ('clean','other'):
                check(pair == 'EE')
            elif mode == 'cut':
                check(pair == 'MM')
            else:
                check(pair == 'MM' and not any(r['native']['counts'][i] for i in (1,5,6)))
    if task == 'smoke':
        check(r['gate'] == 'control' and pair == 'EE' and r['native']['counts'][8] == 4)


if __name__ == '__main__':
    verify(*sys.argv[1:])
