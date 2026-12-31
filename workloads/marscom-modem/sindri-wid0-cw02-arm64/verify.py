# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconstruct the transmitted payload independently. Preserve valid negative evidence."""
import hashlib
import json
from pathlib import Path
import re
import sys


def check(cond):
    if not cond:
        raise ValueError('invalid CW02 evidence')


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
    check(set(r) == {'counts', 'size', 'payload'})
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
    if task == 'smoke':
        check(seed == 26125200)
        mode = 'clean'
    else:
        mode = task.split('-')[0]
        check(task == f'{mode}-{seed}')
        if seed == 26124805:
            check(mode in ('cw', 'dual'))
        elif seed == 26124703:
            check(mode == 'nullcw')
        else:
            i = seed-26125100
            check(0 <= i < 48 and mode in (('cw','dual','sweep') if i<32 else
                  ('clean',) if i<36 else ('null','nullcw') if i<44 else ('other','othercw')))
    r = json.loads((Path(folder)/'result.json').read_text(), object_pairs_hook=unique)
    check(set(r) == {'task','seed','mode','order','arms','truth','wave'})
    check(type(r['seed']) is int and (r['task'],r['seed'],r['mode']) == (task,seed,mode))
    check(r['order'] == ('10' if (seed+int(mode in ('dual','nullcw','othercw'))) % 2 else '01'))
    check(re.fullmatch('[0-9a-f]{64}', r['wave']) and r['truth'] == truth(seed))
    check(set(r['arms']) == {'0','1'})
    old = r['arms']['0']['final']
    for tag in '01':
        arm = r['arms'][tag]
        check(set(arm) == {'fit','mask','fallback','cpu_ns','peak_kib','first','final'})
        fit, mask, fb, cpu, rss = [arm[k] for k in ('fit','mask','fallback','cpu_ns','peak_kib')]
        check(all(type(t) is int for t in (fit,mask,fb,cpu,rss)))
        check(0 <= mask <= 7 and min(cpu,rss) > 0 and (not fit or (tag=='1' and 300000 <= fit <= 2700000)))
        first = result(arm['first'])
        final = result(arm['final'])
        check(fb == int(bool(fit) and not first[6]))
        check(not mask or (fit and first[:5] == [1,1,0,1,7]))
        check(not fit or first[5] == int(mask.bit_count() >= 2))
        check(arm['final'] == (old if fb else arm['first']))
        check(fit or arm['final'] == old)
        if task == 'smoke':
            check(not fit and final[:8] == [1,1,0,1,7,1,1,120] and final[8] == 4)
            check(arm['final']['payload'] == r['truth'] and arm['final']['size'] == 15)


if __name__ == '__main__':
    verify(*sys.argv[1:])
