"""Fixed I23 task identity and synthetic payload generation."""
import argparse
import hashlib
import random
from pathlib import Path

bridges = [7610104,*range(7660101,7660105),*range(7690101,7690105)]
jobs = {'smoke':7700100}
jobs.update({f'bridge/{i}':s for i,s in enumerate(bridges)})
jobs.update({f'fresh/{i}':7700101+i for i in range(24)})
arms = ['aligned','advance','delay','echo']

def digest(data):
    return hashlib.sha256(data).hexdigest()

def setup(worker):
    parser = argparse.ArgumentParser()
    parser.add_argument('--task-id',required=True)
    parser.add_argument('--seed',type=int,required=True)
    parser.add_argument('--attempt-dir',type=Path,required=True)
    if worker:
        parser.add_argument('--work-dir',type=Path,required=True)
    else:
        parser.add_argument('--exit',type=int,required=True)
    a = parser.parse_args()
    if not __debug__ or jobs.get(a.task_id)!=a.seed or (not worker and a.exit!=0):
        raise ValueError('unrecognized task, status or disabled checks')
    a.result = a.attempt_dir.resolve()/'result.json'
    a.truth = random.Random(a.seed).randbytes(240)
    return a
