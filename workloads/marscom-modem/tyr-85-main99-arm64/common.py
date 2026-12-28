import argparse
from pathlib import Path
import random

modes = [str(r)+i for r in (75,150,300,600,1200,2400,4800)
         for i in ('S' if r == 4800 else 'SL')]
modes += ['C'+str(r)+i for r in (3200,4800,6400,8000,9600,12800)
          for i in (['US'] if r == 12800 else ['US','VS','S','M','L','VL'])]
modes += ['D'+str(r)+i for r in range(14)
          for i in (['US'] if r else [])+['S','M','L']]
assert len(set(modes))==len(modes)==99
cmodes=modes[13:44]
jobs={}
panels={}
for mode in ['C3200VL','75L','D0L','D12L']+modes:
    group='high' if mode.startswith(('D11','D12','D13')) else mode[0] if mode[0] in 'CD' else 'A'
    jobs['profile/'+mode]=(group.lower(),8500000+modes.index(mode))
for batch in (0,21,22):
    for fam,snr,base in [('3200',24,3400001),('6400',27,3600001),('decoy',24,3500001)]:
        for k in range(1 if fam=='decoy' else 3):
            name=f'pair/{batch}/{fam}/{k}'
            jobs[name]=('panel',base+batch*1000000+k*1000)
            panels[name]=(fam,snr+3*k,'-',12)
for mode in ['C3200VL']+cmodes:
    name='grid/'+mode
    jobs[name]=('grid',31000001+100*cmodes.index(mode))
    panels[name]=('3200',30,str(cmodes.index(mode)),4)
def setup(worker):
    p = argparse.ArgumentParser()
    p.add_argument('--task-id')
    p.add_argument('--seed',type=int)
    p.add_argument('--attempt-dir',type=Path)
    if worker:
        p.add_argument('--work-dir',type=Path)
    else:
        p.add_argument('--exit',type=int)
    a = p.parse_args()
    assert a.seed==jobs[a.task_id][1] and (worker or a.exit==0)
    a.result=a.attempt_dir.resolve()/'result.json'
    if a.task_id not in panels:
        a.mode=a.task_id.split('/')[1]
        a.family=a.mode[0] if a.mode[0] in 'CD' else 'A'
        a.truth=random.Random(a.seed).randbytes(64)
    return a
def score(data,events):
    out = []
    for e in events:
        b = bytes.fromhex(e['hex'])
        assert len(b)==e['n'] and type(e['ok']) is bool and type(e['eom']) is bool
        prefix = len(b)<len(data) and data.startswith(b)
        out.append(dict(exact=b==data,short=prefix,wrong=e['ok'] and b!=data,
                        false_end=e['eom'] and b!=data,
                        inverted=sum(x^y==255 for x,y in zip(b,data))))
    return out


def seal(obj):
    import hashlib, json
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',',':'),
                                     allow_nan=False).encode()).hexdigest()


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



def assess(a,traces):
    import re
    fam,snr,index,n=panels[a.task_id]
    mode=cmodes[int(index)][1:] if index!='-' else ('6400S' if fam=='6400' else '3200S')
    prefix={'decoy':'probe_decoy_', '3200':'continuous_', '6400':'continuous_6400_'}[fam]
    records=[[] for i in range(n*2)]
    costs=[[] for i in range(4)]
    for exe,arms in [('pair_stock',[-2]),('pair_candidate',[-1,0,1])]:
        lines=iter(traces[exe])
        for i,record in enumerate(records):
            for arm in arms:
                label,seed,db,k,join,size,digest,count,ticks=next(lines).split()
                assert label==prefix+['ordinary','earlier_block'][i%2]
                assert [int(seed),int(db),int(k)]==[a.seed+i//2,snr,arm]
                assert 480<int(join)<int(size)<9600000 and re.fullmatch('[0-9a-f]{16}',digest)
                assert 0<int(ticks)<1800000000 and 0<=int(count)<=1000
                costs[arm+2].append(int(ticks))
                events=[]
                for _ in range(int(count)):
                    start,detected,eom,clean,bits,frames,blocks,payload=next(lines).split(' ')
                    assert 'C'+detected in cmodes and eom in ('0','1') and clean in ('0','1')
                    assert 0<=int(start)<int(size) and min(int(bits),int(frames),int(blocks))>=0
                    assert len(bytes.fromhex(payload))==int(bits)//8
                    events.append((int(start),detected,int(eom),int(clean),int(bits),int(frames),int(blocks),payload))
                record.append(((join,size,digest),events))
        assert next(lines,None) is None
    summary={key:[0]*4 for key in ['recovered','wrong_first','wrong_second','extra_clean','reports','first_exact','false_end']}
    summary.update(default_diff=0,first_diff=0,lost_stock=0,lost_direct=0,gain_direct=0,
                   lost_exact=0,new_false_end=0,decoy_changes=0)
    for i,record in enumerate(records):
        assert len(record)==4 and len({x[0] for x in record})==1
        join=int(record[0][0][0])
        summary['default_diff']+=record[0]!=record[1]
        first=first_payload(a.seed+i//2,i%2)
        second=b'\xa5'*64 if fam!='decoy' else None
        heads=[]; hits=[]; exacts=[]; false=[]
        for k,(_,events) in enumerate(record):
            left=[x for x in events if x[0]<join-480]
            right=[x for x in events if x[0]>=join-480]
            heads.append(left[:1])
            def exact(group,target,expected):
                return bool(group and target and group[0][1]==expected and group[0][2] and
                            group[0][4]==len(target)*8 and bytes.fromhex(group[0][-1])==target)
            fe=exact(left,first,'6400S')
            se=exact(right,second,mode)
            hits.append(bool(se and right[0][3]))
            exacts.append(se)
            false.append([x for group,ok in [(left,fe),(right,se)] for j,x in enumerate(group) if x[2] and (j or not ok)])
            summary['recovered'][k]+=hits[-1]
            summary['first_exact'][k]+=fe
            summary['wrong_first'][k]+=int(bool(left and left[0][3] and not fe))
            summary['wrong_second'][k]+=int(bool(right and right[0][3] and not se))
            summary['extra_clean'][k]+=sum(x[3] for x in left[1:]+right[1:])
            summary['reports'][k]+=len(events)
            summary['false_end'][k]+=len(false[-1])
        summary['first_diff']+=any(h!=heads[0] for h in heads)
        summary['lost_stock']+=hits[0] and not hits[3]
        summary['lost_direct']+=hits[2] and not hits[3]
        summary['gain_direct']+=hits[3] and not hits[2]
        summary['lost_exact']+=(exacts[0] or exacts[2]) and not exacts[3]
        summary['new_false_end']+=any(x not in false[0] for x in false[3])
        summary['decoy_changes']+=fam=='decoy' and record[2]!=record[3]
    assert all(x>0 for x in summary["first_exact"])
    summary['cpu_us']=list(map(sum,costs))
    summary['worst_us']=list(map(max,costs))
    return summary
