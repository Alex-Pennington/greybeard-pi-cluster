#!/usr/bin/env python3
"""Write ../m110a-screen-arm64/job.yaml from the plan, the CI bundle's pins and CI's measurements.

    python3 -I gen_job.py PINS.json COMMIT        (needs PyYAML)

PINS.json is what make_bundle.py printed for the CI bundle, COMMIT the commit of this repository CI built it from.
The limits rest on ../m110a-screen-arm64/evidence.tsv, measured by CI on a hosted arm64 runner.
"""
import json, math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import screen_lib as S

JOB = HERE.parent / "m110a-screen-arm64"
SLOWER = 8                 # a Pi 4 over the hosted arm64 runner: an assumption, as ../receiver-timing makes
PI = dict(peak_ram_mib=448, min_available_mib=675)      # as ../receiver-timing and ../modem-110-short


def evidence():
    lines = [l for l in (JOB / "evidence.tsv").read_text().splitlines() if not l.startswith("#")]
    head = lines[0].split("\t")
    return [dict(zip(head, l.split("\t"), strict=True)) for l in lines[1:]]


def spec(pins, commit):
    ev = evidence()
    wall = max(float(e["task_wall_s"]) for e in ev)
    bound = max(float(e["peak_bound_mib"]) for e in ev)
    projected = SLOWER * wall
    assert projected <= 1800, projected                 # no task near one hour
    assert 1.5 * bound < PI["peak_ram_mib"], bound
    plan = S.plan()
    assert pins["plan_sha256"] == S.sha(S.encode(plan)), "the bundle's plan is not this plan"
    tasks = [dict(id=k, group="screen", seed=t["channel_seed"], network="loopback") for k, t in plan.items()]
    common = ["--task-id", "{task_id}", "--seed", "{seed}", "--attempt-dir", "{attempt_dir}"]
    return dict(
        schema_version=2, project="mars-suite", job_name="m110a-screen-arm64",
        source=dict(repository="https://github.com/Alex-Pennington/greybeard-pi-cluster", git_commit=commit,
                    working_directory="workloads/mars-suite/m110a-screen"),
        bundle=dict(sha256=pins["bundle"]["sha256"]),
        build=dict(architecture="arm64", binaries=pins["binaries"],
                   command="bash workloads/mars-suite/m110a-screen/build.sh m110a-screen-arm64, run by "
                           ".github/workflows/m110a-screen.yml: Alex-Pennington/mARScom-modem at %s with modem.patch, "
                           "static, g++ 13.3 on Ubuntu 24.04" % (HERE / "modem_commit.txt").read_text().strip()),
        target=dict(architecture="arm64", os="Raspberry Pi OS Lite 64-bit Trixie",
                    dependencies=["the system's Python 3.13", "NumPy 2.1.3, bundled under pylib/", "every binary is static"]),
        tasks=tasks,
        commands=dict(screen=dict(argv=["/usr/bin/python3", "-I", "screen_task.py", *common, "--work-dir", "{work_dir}"],
                                  exit_codes=[0])),
        smoke=dict(task=S.SMOKE, boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_screen.py", *common, "--exit", "{exit}"],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=dict(cpus=1, scratch_mib=64, output_mib=1, expected_seconds=int(SLOWER * sorted(float(e["task_wall_s"]) for e in ev)[len(ev) // 2]),
                       **PI, timeout_seconds=int(math.ceil((2 * projected + 120) / 60) * 60)),
        outputs=["result.json  (what each receiver cell delivered and cost)", "receipt.sha256  (SHA-256 of result.json)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    import yaml
    out = JOB / "job.yaml"
    out.write_text("# Review manifest, never a shell script. Written by ../m110a-screen/gen_job.py; do not edit by hand.\n"
                   + yaml.safe_dump(spec(json.loads(Path(sys.argv[1]).read_text()), sys.argv[2]), sort_keys=False, width=120))
    print(f"wrote {out}")
