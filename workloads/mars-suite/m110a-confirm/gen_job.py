#!/usr/bin/env python3
"""Write ../m110a-confirm-{arm64,x86}/job.yaml from the plan, the CI bundle's pins and CI's measurements.

    python3 -I gen_job.py ARCH PINS.json COMMIT        (needs PyYAML)

ARCH is arm64 or x86. PINS.json is what make_bundle.py printed for that architecture's CI bundle, COMMIT the commit
of this repository CI built it from. The limits rest on the job directory's evidence.tsv, measured by CI.
"""
import json, math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "m110a-screen"
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import screen_lib as S

# Wall time of the slowest host over that of the CI runner. arm64: the screening run's longest task took 447 s on a
# Pi 4 and 73.7 s in CI, a ratio of 6.1. x86: as ../receiver-timing, whose slowest host is about 8 times slower.
SLOWER = {"arm64": 8, "x86": 8}
# Memory. arm64: the screening run's largest bound was 328 MiB on a Pi against 218.5 in CI, a ratio of 1.5. That was
# under the older, looser bound; it is kept as the allowance, with 1.2 on top. The 32 s messages need 249 MiB in CI,
# which that puts just over the screening run's 448, so this job reserves 512. The floor stays at the screening
# run's 675: no board reports 720 MiB available (the controller's reading of 80 boards, 2026-12-25: at most 716,
# 77 boards at 675 or more), so a higher floor would never be met.
PI = dict(peak_ram_mib=512, min_available_mib=675)
PI_OVER_CI = 1.5
X86_PEAK = 768                                           # CI ran every sample task with the address space capped at 1024


def evidence(job):
    lines = [l for l in (job / "evidence.tsv").read_text().splitlines() if not l.startswith("#")]
    head = lines[0].split("\t")
    return [dict(zip(head, l.split("\t"), strict=True)) for l in lines[1:]]


def spec(arch, pins, commit):
    job = HERE.parent / ("m110a-confirm-" + arch)
    ev = evidence(job)
    walls = sorted(float(e["task_wall_s"]) for e in ev)
    bound = max(float(e["peak_bound_mib"]) for e in ev)
    projected = SLOWER[arch] * walls[-1]
    assert projected <= 1800, projected                 # no task near one hour
    machine = {"x86": "x86_64", "arm64": "arm64"}[arch]
    assert pins["architecture"] == machine
    plan = S.plan()
    assert pins["plan_sha256"] == S.sha(S.encode(plan)), "the bundle's plan is not this plan"
    assert pins["patch_sha256"] == S.sha((SHARED / "modem.patch").read_bytes())
    tasks = [dict(id=k, group="screen", seed=t["channel_seed"], network="loopback") for k, t in plan.items()]
    common = ["--task-id", "{task_id}", "--seed", "{seed}", "--attempt-dir", "{attempt_dir}"]
    top = dict(cpus=1, scratch_mib=128, output_mib=1, expected_seconds=int(SLOWER[arch] * walls[len(walls) // 2]))
    if arch == "arm64":
        assert 1.2 * PI_OVER_CI * bound < PI["peak_ram_mib"], bound
        top.update(PI)
    else:
        assert 1.5 * bound < X86_PEAK, bound
        top.update(peak_ram_mib=X86_PEAK, min_available_mib=640)
    top["timeout_seconds"] = int(math.ceil((2 * projected + 120) / 60) * 60)
    build = dict(architecture=machine, binaries=pins["binaries"],
                 command="bash workloads/mars-suite/m110a-confirm/build.sh m110a-confirm-%s, run by "
                         ".github/workflows/m110a-confirm.yml: Alex-Pennington/mARScom-modem at %s with "
                         "../m110a-screen/modem.patch, static, g++ 13.3 on Ubuntu 24.04"
                         % (arch, (SHARED / "modem_commit.txt").read_text().strip()))
    if arch == "x86":
        build["static_only"] = True
    return dict(
        schema_version=2, project="mars-suite", job_name="m110a-confirm-" + arch,
        source=dict(repository="https://github.com/Alex-Pennington/greybeard-pi-cluster", git_commit=commit,
                    working_directory="workloads/mars-suite/m110a-confirm"),
        bundle=dict(sha256=pins["bundle"]["sha256"]), build=build,
        target=dict(architecture=machine,
                    os="Ubuntu 24.04 LTS x86_64" if arch == "x86" else "Raspberry Pi OS Lite 64-bit Trixie",
                    dependencies=["the system's Python " + ("3.12" if arch == "x86" else "3.13"),
                                  "NumPy 2.1.3, bundled under pylib/", "every binary is static"]),
        tasks=tasks,
        commands=dict(screen=dict(argv=["/usr/bin/python3", "-I", "screen_task.py", *common, "--work-dir", "{work_dir}"],
                                  exit_codes=[0])),
        smoke=dict(task=S.SMOKE, boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_screen.py", *common, "--exit", "{exit}"],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=top,
        outputs=["result.json  (what each receiver cell delivered and cost)", "receipt.sha256  (SHA-256 of result.json)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] not in SLOWER:
        sys.exit(__doc__)
    import yaml
    out = HERE.parent / ("m110a-confirm-" + sys.argv[1]) / "job.yaml"
    out.write_text("# Review manifest, never a shell script. Written by ../m110a-confirm/gen_job.py; do not edit by hand.\n"
                   + yaml.safe_dump(spec(sys.argv[1], json.loads(Path(sys.argv[2]).read_text()), sys.argv[3]),
                                    sort_keys=False, width=120))
    print(f"wrote {out}")
