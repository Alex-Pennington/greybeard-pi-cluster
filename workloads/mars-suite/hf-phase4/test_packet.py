"""Validate both manifests and exercise reporting on synthetic records only."""
import csv
from pathlib import Path
import sys
import tempfile

import analyse
from design import cases
from generate import ROOT, manifest, runner


def fixture(scorer, mode, profile, seed):
    n = 372960 if mode == '4800S' else 889440
    lines = [f'{mode}\t{profile}\t{seed}\t{n}\t123456']
    for path in scorer.PATHS:
        for policy in scorer.POLICIES:
            meta = '1\t480\t1' if path == 'stream' else '0\t-1\t0'
            reduced = dict(stock=0,guarded=0,guided=1)[policy]
            retry = int(mode == '4800S' and profile == 'fade' and path == 'file' and policy == 'guarded')
            reduced += retry
            data = bytearray(scorer.payload(mode,seed))
            if policy == 'guided' and profile == 'stress':
                data[0] ^= 3
            lines.append(f'{path}\t{policy}\t{mode}\t1\t1\t{meta}\t10\t8\t9999\t8\t{reduced}\t{retry}\t{retry}\t0\t0\t0\t{data.hex()}')
    return '\n'.join(lines)+'\n'


def test(scorer):
    panel = list(cases())
    assert len(panel) == len({c[0] for c in panel}) == len({c[3] for c in panel}) == 161
    for lane in ('arm64','x86'):
        raw = (ROOT/f'workloads/mars-suite/hf-phase4-{lane}/job.yaml').read_bytes()
        assert raw == manifest(lane)
        spec = runner.load(raw)
        assert len(spec['tasks']) == len(panel)
        for t,(key,mode,profile,seed) in zip(spec['tasks'],panel):
            assert t['id'] == key
            ctx = runner.values(t,attempt_dir='attempt',exit=0)
            args = [mode,profile,str(seed),'attempt']
            assert runner.expand(spec['commands'][t['group']]['argv'],ctx) == ['trial']+args
            assert runner.expand(spec['verifier']['argv'],ctx) == ['/usr/bin/python3','-I','verify.py']+args+['0']
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for key,mode,profile,seed in panel:
            (root/key).mkdir(parents=True)
            (root/key/'result.tsv').write_text(fixture(scorer,mode,profile,seed))
        analyse.report(scorer,dict(arm64=root,x86=root),root/'report')
        with (root/'report/cells.csv').open() as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 240
        for r in rows:
            active = (r['mode'], r['profile'], r['path'], r['policy']) == ('4800S','fade','file','guarded')
            assert int(r['selected']) == (32 if active else 0)
            assert bool(r['halfwidth95']) == (int(r['n']) > 2)
            changed = r['policy']=='guided' and r['profile']=='stress'
            assert int(r['new_false']) == (int(r['n']) if changed else 0)
            assert int(r['ber_regression']) == (int(r['n']) if changed else 0)
            assert int(r['ber_gain']) == 0
            assert int(r['errors']) == (2*int(r['n']) if changed else 0)
            assert int(r['max_burst']) == (2 if changed else 0)
        with (root/'report/architecture.csv').open() as f:
            arch = list(csv.DictReader(f))
        assert len(arch) == len(panel)*6 and all(r['same_counts']=='1' for r in arch)
        key,mode,profile,seed = panel[0]
        lines = fixture(scorer,mode,profile,seed).splitlines()
        idx = next(i for i,x in enumerate(lines) if x.startswith('stream\tguarded'))
        fields = lines[idx].split('\t')
        for col, val in [(4,'0'),(13,'1'),(15,'-1')]:
            altered = fields.copy()
            altered[col] = val
            lines[idx] = '\t'.join(altered)
            (root/key/'result.tsv').write_text('\n'.join(lines)+'\n')
            try:
                scorer.assess(mode,profile,seed,root/key)
            except ValueError:
                continue
            raise AssertionError('accepted invalid guarded stream')
        (root/panel[0][0]/'result.tsv').unlink()
        try:
            analyse.report(scorer,dict(arm64=root,x86=root),root/'incomplete')
        except ValueError:
            return
        raise AssertionError('missing task accepted')


if __name__ == '__main__':
    test(analyse.load_scorer(Path(sys.argv[1])))
    print('Both manifests, 322 task and verifier commands, paired scoring and missing-result rejection passed.')
