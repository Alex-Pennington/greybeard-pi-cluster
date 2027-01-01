# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconstruct the transmitted payload independently. Preserve valid negative evidence."""
import hashlib
import json
from pathlib import Path
import re
import sys


def check(cond):
    if not cond:
        raise ValueError('invalid CW49 evidence')


def truth(seed):
    mask = (1 << 64)-1
    def rot(x, n):
        return ((x << n) | (x >> (64-n))) & mask
    x = (seed & ~1) ^ (13 * 0xD1B54A32D192ED03 & mask)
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


def header_truth(seed):
    # First 15 low bytes from the generator used for the genuine header controls.
    mt = [seed]
    for i in range(1,624):
        mt.append((1812433253*(mt[-1] ^ (mt[-1] >> 30))+i) & 0xffffffff)
    msg = bytearray()
    for i in range(15):
        x = (mt[i] & 0x80000000) | (mt[i+1] & 0x7fffffff)
        v = mt[i+397] ^ (x >> 1) ^ (0x9908b0df if x & 1 else 0)
        v ^= v >> 11
        v ^= (v << 7) & 0x9d2c5680
        v ^= (v << 15) & 0xefc60000
        v ^= v >> 18
        msg.append(v & 255)
    return hashlib.sha256(msg).hexdigest()


def verify(task, number, folder, status):
    seed = int(number)
    check(status == '0')
    modes = 'dual dip third combined clean other cut null nullcw partial'.split()
    controls = 'lsingle lnine lcut ssingle snine scut'.split()
    mode = 'clean' if task == 'smoke' else task.split('-')[0]
    header = mode in controls
    if task == 'smoke':
        check(seed == 26139804)
    else:
        check(task == f'{mode}-{seed}')
        if header:
            check(seed in (26139604,26139704,26140404,26140504))
        else:
            check(mode in modes and any((seed & ~1) in range(b,b+400,100)
                                        for b in (26139204,26140004)))
    r = json.loads((Path(folder)/'result.json').read_text(), object_pairs_hook=unique)
    costs = ['cpu_ns','split_ns','trial_ns','peak_kib','rejected']
    arms = ['native','prior','split','trial']
    check(set(r) == set(costs+arms) | {'task','mode','seed','truth','wave','gate'})
    check(type(r['seed']) is int and (r['task'],r['seed'],r['mode']) == (task,seed,mode))
    check(r['truth'] == (header_truth(seed) if header else truth(seed)))
    check(re.fullmatch('[0-9a-f]{64}', r['wave']))
    check(all(type(r[k]) is int for k in costs))
    check(r['split_ns'] >= r['cpu_ns'] > 0 and r['trial_ns'] > 0)
    check(0 < r['peak_kib'] <= 65536 and r['rejected'] >= 0)
    check(r['gate'] in ('checked','hold'))
    pair = ''
    wid = int(mode == 'other' or mode in controls[3:])
    il = 3 if mode in controls[:3] else 1
    size = 15-seed%2
    for arm in arms:
        row = r[arm]
        x = result(row)
        ok = (x[:8] == [1,1,wid,il,7,1,1,8*size] and x[8] > 0 and
              row['size'] == size and row['payload'] == r['truth'])
        pair += 'M' if not x[6] else 'E' if ok else 'W'
    if r['gate'] == 'checked':
        if not mode.startswith('null'):
            check(r['split'] == r['trial'] and r['rejected'] == 0)
        if mode in modes[:4]:
            check(pair in ('EEEE','MMMM','MEEE','MMEE','WMMM'))
        elif mode.startswith('null'):
            check(pair == 'MMMM' and not any(r['trial']['counts'][i] for i in (1,5,6)))
        elif mode.endswith('cut') or mode == 'partial':
            check(pair == 'MMMM')
        else:
            check(pair == 'EEEE' and all(r[a] == r['native'] for a in arms))
            if header:
                check(r['native']['raw'] == (83 if wid else 50))
    if task == 'smoke':
        check(r['gate'] == 'checked' and pair == 'EEEE' and r['native']['counts'][8] == 4)


if __name__ == '__main__':
    verify(*sys.argv[1:])
