"""Check capture provenance, native execution and outcomes independently of benefit."""
import hashlib, json, re, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import setup, arms, score, positions, seal


def fnv(data):
    h = 1469598103934665603
    for x in data:
        h = ((h ^ x) * 1099511628211) % (1 << 64)
    return '%016x' % h


def sha(b):
    return hashlib.sha256(b).hexdigest()


def serial(row):
    h = row['native']
    assert int(h['frames'])==row['frames']
    for side in ('whole','stream'):
        e, = row[side]
        b = bytes.fromhex(e['hex'])
        assert e['n']==int(h[side+'_bytes']) and fnv(b)==h[side+'_hash']
        assert int(e['ok'])==int(h[side+'_ok']) and int(e['eom'])==int(h[side+'_eom'])
        assert e['sequence'] in (0,1) and e['sequence']<=int(e['eom'])
    assert row['detected']==h['mode'] and row['ended']==h['ended_early']
    assert row['fallback'] in (0,1) and 0<=row['early']<=len(row['blocks'])==int(h['blocks'])
    cat = bytearray()
    for block in row['blocks']:
        data = bytes.fromhex(block['hex'])
        assert len(data)==int(block['bytes'])
        assert all(block[k] in ('0','1') for k in ('pass','last','eom'))
        cat.extend(data)
    assert len(cat)==int(h['blocks_bytes']) and fnv(cat)==h['cat_hash']
    # An actual divergence matters. Preserve it only if the driver independently saw it.
    assert int(h['blocks_same'])==int(cat==b)==row['blocks_equal']
    assert int(h['blocks_pass'])==int(all(x['pass']=='1' for x in row['blocks']))


def other(a,row,side):
    events = row[side]
    evidence = row['native'][side]
    assert evidence['summary']==[side,len(events),row['frames']]
    assert evidence['digests']==[sha(bytes.fromhex(e['hex'])) for e in events]
    if a.family=='D' and side=='whole':
        assert len(events)==1
    for e in events:
        if a.family=='C':
            assert type(e['clean']) is bool
            assert e['ok']==(e['eom'] and e['detected']==a.mode[1:])
        else:
            wid,il = re.fullmatch(r'D(\d+)([USML]+)',a.mode).groups()
            match = e['detected']==wid and e['il']==dict(US='ultra-short',S='short',M='medium',L='long')[il]
            assert e['sync']==(match and e['acquired'] and e['checksum'])
            assert e['ok']==(e['eom'] and e['sync'])


def verify(a,r):
    assert r['task']==a.task_id and r['seed']==a.seed
    assert isinstance(r['rows'],list)
    assert [key for key,_ in r['rows']]==[key for key,_ in arms(a)]
    rows = dict(r['rows'])
    n = rows['full']['frames']
    turn,mid,late = positions(a,n)
    assert r['bounds']==[turn,mid,late]
    for label,data in arms(a):
        row = rows[label]
        assert row['fs']==(8000 if a.family=='D' else 48000)
        own = label in ('short','legacy')
        frames = row['frames']
        assert 0 < frames <= row['fs']*180
        change,_,cut = label.partition('-')
        stop = {'mid':mid,'late':late}.get(cut,frames if own else n)
        assert row['stop']==stop and row['truth']==sha(data)
        assert frames==(stop if a.kind=='marked' and cut=='late' else frames if own else n)
        # Reconstruct the ordered PCM segment commitment from the corresponding
        # uncut parent and independently computed silence for the removed suffix.
        assert re.fullmatch('[0-9a-f]{64}',row['pcm'])
        chunks = row['chunks']
        if own or label=='full':
            assert row['pcm']==row['source']
        assert all(re.fullmatch('[0-9a-f]{64}',x) for x in chunks)
        if own:
            assert chunks==[row['pcm']]
        else:
            parent=rows['full' if change in ('none','full') else change+'-full']
            assert row['source']==rows['full']['source'] and chunks[0]==rows['full']['chunks'][0]
            ends=[0,turn,mid,late,n]
            expected=[parent['chunks'][j] if end<=stop else sha(bytes(2*(end-start)))
                      for j,(start,end) in enumerate(zip(ends,ends[1:])) if end<=frames]
            assert chunks==expected
            if stop<n:
                assert row['pcm']!=parent['pcm']
        assert row['binding']==seal([a.task_id,a.seed,label,row['truth'],row['source'],
                                    row['fs'],frames,stop,chunks,row['pcm'],row['native']])
        for side in ('whole','stream'):
            assert isinstance(row[side],list) and row['scores'][side]==score(data,row[side])
            if a.family!='A':
                other(a,row,side)
            if a.task_id=='check':
                e, = row[side]
                assert e['ok'] and e['eom'] and bytes.fromhex(e['hex'])==data
        if a.family=='A':
            serial(row)
            if a.task_id=='check':
                assert row['blocks'][-1]['last']=='1' and row['blocks_equal']
    assert r['control']==[sha(a.truth[:32])]*2


if __name__=='__main__':
    if not __debug__:
        sys.exit(1)
    a=setup(False)
    verify(a,json.loads(a.result.read_text()))
