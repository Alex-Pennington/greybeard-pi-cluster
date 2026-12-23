"""From the cluster root run python3 -B workloads/mars-suite/hf-phase4/generate.py."""
import sys
from pathlib import Path

import yaml
from design import cases

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'provision'))
import general_job as runner

PINS = {
    'arm64': ('077797b5cb64a4d95767fa4ab50e5a1c6cf57fff45d5ee8ab53a022dec0a18b2',
              '603002b71b8b5d17906a0444dc62675da8f7032e1fad5d10bed5f2706a3c4729'),
    'x86': ('d4a3fd006dc65276da7a99e5725bdacc12a2f5b9023d0d74298162996c9db4f3',
            '7971a519223044bc6c2bec4a2eb6e885f14d06c3ef60a8d98ee2c2b6dd08e78d')
}


def manifest(lane):
    bundle, binary = PINS[lane]
    arm = lane == 'arm64'
    arch = 'arm64' if arm else 'x86_64'
    args = ['{param.mode}','{param.profile}','{seed}','{attempt_dir}']
    spec = yaml.safe_load((ROOT/'workloads/_template/job.yaml').read_bytes())
    spec.update(project='mars-suite',job_name='hf-phase4-'+lane)
    spec['source'] = dict(repository='https://github.com/Alex-Pennington/mARScom-modem',
                          git_commit='0e2ea51229ec8b82153283721a0e6d657eb8f7e3',working_directory='.')
    spec['bundle']['sha256'] = bundle
    spec['build'].update(architecture=arch,command='bash experiments/hf-phase4/build.sh',
                         binaries={'trial':binary})
    if not arm:
        spec['build']['static_only'] = True
    spec['target'].update(architecture=arch,os='Raspberry Pi OS Lite 64-bit Trixie' if arm else 'Ubuntu 24.04 LTS x86_64')
    spec['tasks'] = [dict(id=key,group='paired',seed=seed,params=dict(mode=mode,profile=profile))
                     for key,mode,profile,seed in cases()]
    spec['commands'] = dict(paired=dict(argv=['trial']+args,exit_codes=[0]))
    spec['smoke'].update(task=spec['tasks'][0]['id'],boards=2 if arm else 1)
    spec['verifier'].update(argv=['/usr/bin/python3','-I','verify.py']+args+['{exit}'],
                            timeout_seconds=30,memory_mib=64)
    spec['resources'].update(peak_ram_mib=384,scratch_mib=8,timeout_seconds=1800 if arm else 200,
                             output_mib=1,min_available_mib=560,expected_seconds=360 if arm else 65)
    spec['outputs']=['result.tsv (ASCII header and six paired receiver results with hex payloads)']
    return yaml.safe_dump(spec,sort_keys=False).encode()


if __name__ == '__main__':
    for lane in PINS:
        raw = manifest(lane)
        job = runner.load(raw)
        dest = ROOT/'workloads/mars-suite'/job['job_name']
        dest.mkdir(exist_ok=True)
        (dest/'job.yaml').write_bytes(raw)
        print(job['job_name'],len(job['tasks']),runner.sha(raw))
