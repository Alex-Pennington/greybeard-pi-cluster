# SPDX-License-Identifier: GPL-3.0-or-later
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

EXPECTED = {
    'smoke': (33126403, 44, '02e47b2422204a3c5bce2ea66bb0d03b16a84095a83f45d79fe5847ad778149b'),
    'repro0': (4802604, 48, '0555d416b1aeaff240da5d28d1543f80a6d77bc8d2447ce7a7ca56710103c601'),
    'repro1': (4802604, 48, '0555d416b1aeaff240da5d28d1543f80a6d77bc8d2447ce7a7ca56710103c601'),
    'repro2': (4908437, 43, '5bb36eac274e184d8e65ba3ca37fcf4286733b350ecd04dfa4ca9bf3939cc050'),
    'repro3': (29126423, 48, 'b48979e7553bf2d0c5346e12dc5b09be8dd46c2d69e7b1a273edf6ef41e60ca5'),
    'repro4': (29126423, 48, 'b48979e7553bf2d0c5346e12dc5b09be8dd46c2d69e7b1a273edf6ef41e60ca5'),
    'repro5': (4809789, 50, '6647a15e1b346aa5b341ebe34231d5fd9d7196c91b03c3b893418ace1a77997a'),
    'repro6': (4808973, 43, 'c83313f9780d72e858559bea7d3161d07f2f146efabe1af5aa5b565483daa907'),
    'repro7': (4904431, 48, '21f5ed4aaa3ce55a74f05084458b93a2d9ff2402906a67b8b3411aac951ccbf7'),
    'repro8': (4907361, 38, '609d09a08054286cd4f49de2552441aba518ea084a9edaea6ad6738d153a48e2'),
    'null-repro9': (33126401, 20, '1ab01c67f1ba0b5f0a6d9ad78872f62e20fadb9cf4e3d16712227f05dd2c5fbc'),
    'null-repro10': (33126402, 27, 'a61221d110ae8eb6f399c799675fdd352864025b6e96064e777a004f250fdd1a'),
    'low-34126401': (34126401, 60, 'faf630623f26aa9f3b83c8e84d599866dd754cd588620f23c8cdd94405de3740'),
    'high-34126401': (34126401, 60, 'faf630623f26aa9f3b83c8e84d599866dd754cd588620f23c8cdd94405de3740'),
    'null-34126401': (34126401, 60, 'faf630623f26aa9f3b83c8e84d599866dd754cd588620f23c8cdd94405de3740'),
    'low-34126402': (34126402, 60, 'c62cfd873d08e1d7d3bd76d76600e6bd23b9b2d49e7041c5f8e017280b3e9124'),
    'high-34126402': (34126402, 60, 'c62cfd873d08e1d7d3bd76d76600e6bd23b9b2d49e7041c5f8e017280b3e9124'),
    'null-34126402': (34126402, 60, 'c62cfd873d08e1d7d3bd76d76600e6bd23b9b2d49e7041c5f8e017280b3e9124'),
    'low-34126403': (34126403, 28, '89be31fafc24c0d2bdbb1539b9f1944200f1227141dd273797377d0df2cabccc'),
    'high-34126403': (34126403, 28, '89be31fafc24c0d2bdbb1539b9f1944200f1227141dd273797377d0df2cabccc'),
    'null-34126403': (34126403, 28, '89be31fafc24c0d2bdbb1539b9f1944200f1227141dd273797377d0df2cabccc'),
    'low-34126404': (34126404, 53, '111437e2959b6e7d2e84c7bd3009cec4717cc0212fdea335497d761107502df8'),
    'high-34126404': (34126404, 53, '111437e2959b6e7d2e84c7bd3009cec4717cc0212fdea335497d761107502df8'),
    'null-34126404': (34126404, 53, '111437e2959b6e7d2e84c7bd3009cec4717cc0212fdea335497d761107502df8'),
    'low-34126405': (34126405, 56, 'cb506dec04ad4e815ee5a0b096421d6cff58a9a6e0b79a81f73d982dcfedeb60'),
    'high-34126405': (34126405, 56, 'cb506dec04ad4e815ee5a0b096421d6cff58a9a6e0b79a81f73d982dcfedeb60'),
    'null-34126405': (34126405, 56, 'cb506dec04ad4e815ee5a0b096421d6cff58a9a6e0b79a81f73d982dcfedeb60'),
    'low-34126406': (34126406, 12, 'cc86ee505a78418dd836009a116ffdd089c11cb2a51fb8464e52402a4e4f6f02'),
    'high-34126406': (34126406, 12, 'cc86ee505a78418dd836009a116ffdd089c11cb2a51fb8464e52402a4e4f6f02'),
    'null-34126406': (34126406, 12, 'cc86ee505a78418dd836009a116ffdd089c11cb2a51fb8464e52402a4e4f6f02'),
    'low-34126407': (34126407, 30, '28c21fe837b795f607692ce923fa3b52cd82eeeaef556a7f19b01d395c45f332'),
    'high-34126407': (34126407, 30, '28c21fe837b795f607692ce923fa3b52cd82eeeaef556a7f19b01d395c45f332'),
    'null-34126407': (34126407, 30, '28c21fe837b795f607692ce923fa3b52cd82eeeaef556a7f19b01d395c45f332'),
    'low-34126408': (34126408, 54, '7fb57e3681ed3f53ac58c48ded8b369e8be01a510cf25549df02761f77d2134a'),
    'high-34126408': (34126408, 54, '7fb57e3681ed3f53ac58c48ded8b369e8be01a510cf25549df02761f77d2134a'),
    'null-34126408': (34126408, 54, '7fb57e3681ed3f53ac58c48ded8b369e8be01a510cf25549df02761f77d2134a'),
    'low-34126409': (34126409, 14, 'bfb5f05ffee89ddaba91cf227409fe59c4deaf7f7572b89ec72f9af8c451b246'),
    'high-34126409': (34126409, 14, 'bfb5f05ffee89ddaba91cf227409fe59c4deaf7f7572b89ec72f9af8c451b246'),
    'null-34126409': (34126409, 14, 'bfb5f05ffee89ddaba91cf227409fe59c4deaf7f7572b89ec72f9af8c451b246'),
    'low-34126410': (34126410, 35, '9468632e394846f9996e231503a1517d4ea9c2bc83c7dec539be712feef121ac'),
    'high-34126410': (34126410, 35, '9468632e394846f9996e231503a1517d4ea9c2bc83c7dec539be712feef121ac'),
    'null-34126410': (34126410, 35, '9468632e394846f9996e231503a1517d4ea9c2bc83c7dec539be712feef121ac'),
    'low-34126411': (34126411, 22, 'cac8e4eba63a21a66d8497f5b6404f9fca39210d088ff9098e2ffe8dda5f9048'),
    'high-34126411': (34126411, 22, 'cac8e4eba63a21a66d8497f5b6404f9fca39210d088ff9098e2ffe8dda5f9048'),
    'null-34126411': (34126411, 22, 'cac8e4eba63a21a66d8497f5b6404f9fca39210d088ff9098e2ffe8dda5f9048'),
    'low-34126412': (34126412, 24, '087023f8f96aebf0ef09bc7bd013db7eacc3bccfdde9d43c95b54e27697efec8'),
    'high-34126412': (34126412, 24, '087023f8f96aebf0ef09bc7bd013db7eacc3bccfdde9d43c95b54e27697efec8'),
    'null-34126412': (34126412, 24, '087023f8f96aebf0ef09bc7bd013db7eacc3bccfdde9d43c95b54e27697efec8'),
    'low-34126413': (34126413, 48, 'dae4d697d4f2f31a0c0ecbd7eb8a30cca5323ca8bf2be803ffff1eedf1894135'),
    'high-34126413': (34126413, 48, 'dae4d697d4f2f31a0c0ecbd7eb8a30cca5323ca8bf2be803ffff1eedf1894135'),
    'null-34126413': (34126413, 48, 'dae4d697d4f2f31a0c0ecbd7eb8a30cca5323ca8bf2be803ffff1eedf1894135'),
    'low-34126414': (34126414, 46, 'f850139d953e678cae5b87539db9ca485ee81cd8c6f159a7396bc82214cb694e'),
    'high-34126414': (34126414, 46, 'f850139d953e678cae5b87539db9ca485ee81cd8c6f159a7396bc82214cb694e'),
    'null-34126414': (34126414, 46, 'f850139d953e678cae5b87539db9ca485ee81cd8c6f159a7396bc82214cb694e'),
    'low-34126415': (34126415, 33, 'fa28743f17a698e26ad7127049210646361e9969aa6ba7f0deeac4be535751f5'),
    'high-34126415': (34126415, 33, 'fa28743f17a698e26ad7127049210646361e9969aa6ba7f0deeac4be535751f5'),
    'null-34126415': (34126415, 33, 'fa28743f17a698e26ad7127049210646361e9969aa6ba7f0deeac4be535751f5'),
    'low-34126416': (34126416, 14, '5b6df0230465a9e78784273c3016ec7fc07333e98b429b702a5a310aa2666495'),
    'high-34126416': (34126416, 14, '5b6df0230465a9e78784273c3016ec7fc07333e98b429b702a5a310aa2666495'),
    'null-34126416': (34126416, 14, '5b6df0230465a9e78784273c3016ec7fc07333e98b429b702a5a310aa2666495'),
}

def verify(task,seed,dest,code):
    assert code=='0'
    expected,size,truth = EXPECTED[task]
    result = json.loads((Path(dest)/'result.json').read_text())
    assert set(result)=={'task','seed','wave','truth','stock','guard'}
    assert result['task']==task and result['truth']==truth
    assert type(result['seed']) is int and result['seed']==expected==int(seed)
    assert re.fullmatch('[0-9a-f]{64}',result['wave'])
    for name in ('stock','guard'):
        r = result[name]
        ints = {'acq','wid','eom','end','blocks','cpu_ns','wall_ns','rss_kib','length'}
        assert set(r)==ints|{'status','digest'}
        assert all(type(r[k]) is int for k in ints)
        assert all(r[k] in (0,1) for k in ('acq','wid','eom'))
        assert all(r[k]>0 for k in ('cpu_ns','wall_ns','rss_kib'))
        assert r['blocks']>=0 and r['length']>=0
        assert re.fullmatch('[0-9a-f]{64}',r['digest'])
        if not r['length']:
            assert r['digest']==sha256(b'').hexdigest()
        exact = (not task.startswith('null-') and r['acq'] and r['wid'] and r['end']==8*size
                 and r['length']==size and r['digest']==truth)
        label = 'M' if not r['eom'] else 'E' if exact else 'W'
        assert r['status']==label
        if task=='smoke':
            assert label=='E' and r['blocks']==10


if __name__=='__main__':
    if not __debug__:
        raise RuntimeError('enable assertions')
    verify(*sys.argv[1:])
