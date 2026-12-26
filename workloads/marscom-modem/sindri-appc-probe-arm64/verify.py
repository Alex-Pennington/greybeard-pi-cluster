import argparse
import hashlib
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--task-id', required=True)
parser.add_argument('--seed', required=True, type=int)
parser.add_argument('--attempt-dir', required=True, type=Path)
parser.add_argument('--exit', required=True, type=int)
a = parser.parse_args()
i = a.seed


def check(ok):
    if not ok:
        raise SystemExit('invalid result')


def mt19937(seed):
    # The standard C++ mt19937 engine's single uint32 seed initialization,
    # not Python random.Random's different seeding procedure.
    mask = 0xffffffff
    state = [seed & mask]
    for j in range(1, 624):
        state.append((1812433253 * (state[-1] ^ (state[-1] >> 30)) + j) & mask)
    while True:
        for j in range(624):
            x = (state[j] & 0x80000000) | (state[(j+1) % 624] & 0x7fffffff)
            state[j] = state[(j+397) % 624] ^ (x >> 1) ^ (0x9908b0df if x & 1 else 0)
        for x in state:
            x ^= x >> 11
            x ^= (x << 7) & 0x9d2c5680
            x ^= (x << 15) & 0xefc60000
            yield (x ^ (x >> 18)) & mask


def first_payload(seed, earlier):
    # Pinned paired.cpp: 6400 bit/s * .12 s * 9 frames / 8 = 864 bytes.
    block = 864
    rng = mt19937(0x561290ad ^ seed)
    payload = bytearray(next(rng) & 255 for _ in range(block + 20 + 4 + next(rng) % (block//4)))
    if earlier:
        start = 8 + next(rng) % (block//4)
        for j in range(32):
            if j % 8 == 0:
                payload[start+j//8] = 0
            payload[start+j//8] |= ((0x4b65a5b2 >> (31-j)) & 1) << (j%8)
    return bytes(payload)


r = json.loads((a.attempt_dir/'result.json').read_bytes())
check(a.exit == 0 and r['task'] == a.task_id == f'panel/{i}' and r['seed'] == i)
check(0 <= i < 119 and len(r['rows']) == 72)
batch, cell = divmod(i, 7)
prefix = ['continuous_', 'continuous_6400_', 'probe_decoy_'][cell // 3]
seed = [3400001, 3600001, 3500001][cell // 3] + 1000*(cell % 3) + 1000000*batch
snr = 24 + 3*(cell % 3) + 3*(3 <= cell <= 5)
flags = 'first_exact first_clean second_exact second_clean extra_clean'.split()
binary = 'first_present first_eom second_present second_eom'.split()
bits = bytearray()
totals = {str(k): [0]*4 for k in (-1, 0, 1)}
identities = {k: [] for k in (-1, 0, 1)}
for n, x in enumerate(r['rows']):
    arm = n % 3 - 1
    earlier = n//3 % 2
    check(x['arm'] == arm and x['snr'] == snr and x['seed'] == seed+n//6)
    check(x['test'] == prefix + ('ordinary', 'earlier_block')[earlier])
    check(all(type(x[k]) is int and x[k] in (0, 1) for k in flags[:-1] + binary + ['first_aligned']))
    check(all(type(x[k]) is int and x[k] >= 0 for k in ('first_bits','second_bits','burst_count','extra_clean')))
    first_data, second_data = bytes.fromhex(x['first_hex']), bytes.fromhex(x['second_hex'])
    check(len(first_data) == x['first_bits']//8 and len(second_data) == x['second_bits']//8)
    target = first_payload(x['seed'], earlier)
    fe = int(bool(x['first_present'] and x['first_eom'] and x['first_bits'] == len(target)*8 and first_data == target))
    se = int(bool(cell != 6 and x['second_present'] and x['second_eom'] and x['second_bits'] == 512 and second_data == bytes([0xa5])*64))
    check(fe == x['first_exact'] and se == x['second_exact'])
    fc, sc, extra = x['first_clean'], x['second_clean'], x['extra_clean']
    check(x['first_present'] or (not first_data and x['first_bits'] == 0 and x['first_eom'] == fc == 0))
    check(x['second_present'] or (not second_data and x['second_bits'] == 0 and x['second_eom'] == sc == 0 and x['second_start'] == -1))
    check(not x['second_present'] or x['second_start'] >= 0)
    check(x['first_aligned'] == int(bool(x['first_present'] and x['first_bits'] % 8 == 0)))
    check(x['wrong'] == int((fc > fe) or (sc > se)))
    check(0 <= extra <= x['burst_count'] <= 255)
    check(x['burst_count'] >= extra + x['first_present'] + x['second_present'])
    bits.extend([fe,fc,se,sc,extra])
    for j, v in enumerate([sc == se == 1, fc > fe, sc > se, extra]):
        totals[str(arm)][j] += v
    identities[arm].append(bool(sc and se))
for arm, values in totals.items():
    check(r[arm] == values)
if i < 7:
    # Reference panels must match the frozen current reproduction data,
    # including wrong first counts (never disguise those as exact).
    expected = json.loads(Path(__file__).with_name('expected.json').read_bytes())['current'][str(seed)]
    check([totals[str(arm)][0] for arm in (-1, 0, 1)] == expected['exact'])
    check([totals[str(arm)][1] for arm in (-1, 0, 1)] == expected['first_wrong'])
    gains = [j for j, (d,p) in enumerate(zip(identities[0], identities[1])) if p and not d]
    check(gains == expected['gained_indices'] and len(gains) == expected['gains'])
    check(not any(d and not p for d,p in zip(identities[0], identities[1])))
if i == 0:
    check(hashlib.sha256(bits).hexdigest() == 'f149cc8d280dd905bcfacf71b450b4265ff840be2a3e1ce74550b265fade8c9b')
