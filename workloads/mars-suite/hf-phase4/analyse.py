"""Compare complete private sets of verified results. Requires Python 3.10+."""
import argparse
import csv
import hashlib
import importlib.util
from pathlib import Path
from statistics import mean, stdev

from design import cases


def load_scorer(path):
    # Load only the reviewed source checkout, never code from a receipt.
    if hashlib.sha256(path.read_bytes()).hexdigest() != "540e6d35f8ab15cbc6730131759acc4fb99b3fc7a1e0b7d0fc1c4227696deadc":
        raise ValueError("use verify.py from the pinned modem revision")
    spec = importlib.util.spec_from_file_location('hf_phase4_verifier', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compare(rows, alg):
    stock, other = rows['stock'], rows[alg]
    return dict(
        ber_regression=int(other['errors'] > stock['errors']),
        ber_gain=int(other['errors'] < stock['errors']),
        delta_ber=(other['errors']-stock['errors'])/stock['bits'],
        delivery_gain=int(other['delivered'] > stock['delivered']),
        delivery_loss=int(other['delivered'] < stock['delivered']),
        new_mode=int(other['mode_error'] > stock['mode_error']),
        new_eom=int(other['eom_error'] > stock['eom_error']),
        new_false=int(other['false_delivery'] > stock['false_delivery']),
        new_late=int(other['late'] > stock['late']),
        delta_cpu_ms=(other['cpu_us']-stock['cpu_us'])/1000,
        delta_first_ms=((other['first']-stock['first'])/48
                        if min(stock['first'],other['first']) >= 0 else None))


def summarise(group):
    out = dict(n=len(group))
    for field in ('ber_regression','ber_gain','delivery_gain','delivery_loss','new_false','new_late','mode_error',
                  'eom_error','delivered','false_delivery','late','new_mode','new_eom','retries','selected','extra','slow_pushes','errors','bits','reduced','frames'):
        out[field] = sum(r[field] for r in group)
    out['inactive'] = sum(r['frames']==0 for r in group)
    out['max_push_us'] = max(r['peak_push_us'] for r in group)
    out['max_flush_us'] = max(r['flush_us'] for r in group)
    out['ber'] = out['errors']/out['bits']
    out['max_burst'] = max(r['longest'] for r in group)
    out['peak_process_kib'] = max(r['rss_kib'] for r in group)
    for field in ('delta_ber','delta_cpu_ms','delta_first_ms','cpu_us','wall_us','backlog_us','peak_push_us','flush_us'):
        values = [r[field] for r in group if r[field] is not None]
        out['mean_'+field] = mean(values) if values else None
        if field == 'delta_first_ms':
            out['first_pairs'] = len(values)
        if field == 'delta_ber':
            out['halfwidth95'] = ({12: 2.201, 32: 2.0395}[len(values)] * stdev(values) / len(values)**.5
                                  if len(values) in (12,32) else None)
    return out


def write_csv(path, rows):
    with path.open('x', newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def report(scorer, roots, out):
    detail, differences, groups = [], [], {}
    for task,mode,profile,seed in cases():
        lanes = {lane: scorer.assess(mode,profile,seed,root/task)
                 for lane,root in roots.items()}
        for path in scorer.PATHS:
            for alg in scorer.POLICIES:
                key = path,alg
                a,b = (lane[key] for lane in lanes.values())
                same = a['fingerprint']==b['fingerprint']
                differences.append(dict(task=task,path=path,policy=alg,same_samples=int(same),
                    same_counts=int(same and all(a[k]==b[k] for k in
                        ('errors','exact','longest','mode_error','eom_error','delivered','false_delivery',
                         'frames','reduced','retries','selected','extra','first','blocks')))))
                for lane, rows in lanes.items():
                    context = dict(lane=lane, mode=mode, profile=profile, path=path, policy=alg)
                    pair = compare({p:rows[path,p] for p in scorer.POLICIES}, alg)
                    row = dict(task=task,seed=seed,**context,**rows[key],**pair)
                    detail.append(row)
                    if not task.startswith('smoke/'):
                        groups.setdefault(tuple(context.items()),[]).append(row)
    out.mkdir(exist_ok=False)
    write_csv(out/'paired.csv',detail)
    write_csv(out/'cells.csv',[dict(**dict(k),**summarise(v)) for k,v in groups.items()])
    write_csv(out/'architecture.csv',differences)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for name in ('verifier','arm64','x86','output'):
        parser.add_argument(name,type=Path)
    args = parser.parse_args()
    report(load_scorer(args.verifier),dict(arm64=args.arm64,x86=args.x86),args.output)
