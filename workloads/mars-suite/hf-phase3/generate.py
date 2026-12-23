"""From the cluster root run python3 -B workloads/mars-suite/hf-phase3/generate.py."""
import sys
from pathlib import Path

import yaml
from design import cases

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'provision'))
import general_job as runner

PINS = {
    'arm64': ('b567c7abc7d26ecafc380f01e4faef47cd464162be3d4d4916448cd75dfce738',
              '18a96668803dab1d51fafc67162959bea0e29164d1546fa45daeaca3a7102875'),
    'x86': ('17346773b6b697abe7c4d299b5c3a6e1b35c9a3b058950fce9353b1b9acc95de',
            'cd9512f84ab1c92c29178558435511603ba5dcb67483c5a0dc0939198c11a958')
}


def manifest(lane):
    bundle, binary = PINS[lane]
    arm = lane == 'arm64'
    arch = 'arm64' if arm else 'x86_64'
    args = ['{param.mode}','{param.profile}','{seed}','{attempt_dir}']
    spec = yaml.safe_load((ROOT/'workloads/_template/job.yaml').read_bytes())
    spec.update(project='mars-suite',job_name='hf-phase3-'+lane)
    spec['source'] = dict(repository='https://github.com/Alex-Pennington/mARScom-modem',
                          git_commit='38bf8779190171ce34759ff5e82b3993910cbd04',working_directory='.')
    spec['bundle']['sha256'] = bundle
    spec['build'].update(architecture=arch,command='bash experiments/hf-phase3/build.sh',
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
