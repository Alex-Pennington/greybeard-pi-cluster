#!/usr/bin/env python3
"""Write ../<job>/job.yaml from the plan, the CI bundle's pins and CI's measurements.

    python3 -I gen_job.py write JOB PINS.json COMMIT     (needs PyYAML)
    python3 -I gen_job.py sample JOB SHARD NSHARDS       the task ids CI measures
    python3 -I gen_job.py plan JOB                       the plan's size and projected Pi 4 time

PINS.json is what make_bundle.py printed for the CI bundle, COMMIT the commit of this repository CI built it from.
The limits rest on cost.tsv and ../<job>/evidence.tsv, both measured by CI on a hosted arm64 runner.
"""
import json, statistics, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import appc_gate_lib as G

LIMITS = dict(peak_ram_mib=192, min_available_mib=512, scratch_mib=64, output_mib=4, timeout_seconds=3600)
SLOWEST_S = 2100                      # no task may be projected above 35 minutes


def projections(job, table):
    plan = G.plan(job, table)
    return plan, {k: sum(G.projected(i, table) for i in t["items"]) for k, t in plan.items() if k != G.SMOKE}


def sample(job, table):
    """Per set, the two longest-projected tasks and the one holding the single costliest item; and the smoke task."""
    plan, est = projections(job, table)
    ids = []
    for name in G.JOB_SETS[job]:
        mine = [k for k in est if k.startswith(name + "/")]
        picks = sorted(mine, key=est.get, reverse=True)[:2]
        picks.append(max(mine, key=lambda k: max(G.projected(i, table) for i in plan[k]["items"])))
        ids += [k for k in dict.fromkeys(picks)]
    return [G.SMOKE] + ids


def evidence(job):
    lines = [l for l in (HERE.parent / job / "evidence.tsv").read_text().splitlines() if l and not l.startswith("#")]
    head = lines[0].split("\t")
    return [dict(zip(head, l.split("\t"), strict=True)) for l in lines[1:]]


def spec(job, pins, commit):
    table = G.costs()
    plan, est = projections(G.JOBS[job], table)
    assert pins["plan_sha256"] == G.sha(G.encode(plan)), "the bundle's plan is not this plan"
    assert max(est.values()) <= SLOWEST_S, max(est.values())
    ev = evidence(job)
    bound = max(float(e["peak_bound_mib"]) for e in ev)
    assert 2 * bound <= LIMITS["peak_ram_mib"], bound
    for e in ev:                      # what CI measured, at the Pi factor, stays within the limit too
        assert G.PI_FACTOR * float(e["task_wall_s"]) <= SLOWEST_S, e
    tasks = [dict(id=k, group="gate", seed=G.task_seed(t)) for k, t in plan.items()]
    modem = (HERE / "modem_commit.txt").read_text().strip()
    common = ["--task-id", "{task_id}", "--seed", "{seed}", "--attempt-dir", "{attempt_dir}"]
    return dict(
        schema_version=2, project="mars-suite", job_name=job,
        source=dict(repository="https://github.com/Alex-Pennington/greybeard-pi-cluster", git_commit=commit,
                    working_directory="workloads/mars-suite/appc-gate"),
        bundle=dict(sha256=pins["bundle"]["sha256"]),
        build=dict(architecture="arm64", binaries=pins["binaries"],
                   command=f"bash workloads/mars-suite/appc-gate/build.sh {job}, run by .github/workflows/appc-gate.yml: "
                           f"Alex-Pennington/mARScom-modem at {modem}, third_party/m110b-appc unmodified, static, "
                           "g++ 13.3 on Ubuntu 24.04"),
        target=dict(architecture="arm64", os="Raspberry Pi OS Lite 64-bit Trixie",
                    dependencies=["the system's Python 3.13", "every binary is static"]),
        tasks=tasks,
        commands=dict(gate=dict(argv=["/usr/bin/python3", "-I", "gate_task.py", *common, "--work-dir", "{work_dir}"],
                                exit_codes=[0])),
        smoke=dict(task=G.SMOKE, boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_gate.py", *common, "--exit", "{exit}"],
                      accept_exit=[0], timeout_seconds=120, memory_mib=256),
        resources=dict(cpus=1, expected_seconds=int(statistics.median(est.values())), **LIMITS),
        outputs=["result.json  (every appc_sim point and record line, or every appc_rx output line and its cost)",
                 "receipt.sha256  (SHA-256 of result.json)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


def main(argv):
    if argv[:1] == ["write"] and len(argv) == 4:
        import yaml
        job = argv[1]
        out = HERE.parent / job / "job.yaml"
        out.write_text("# Review manifest, never a shell script. Written by ../appc-gate/gen_job.py; do not edit by hand.\n"
                       + yaml.safe_dump(spec(job, json.loads(Path(argv[2]).read_text()), argv[3]), sort_keys=False, width=120))
        print(f"wrote {out}")
    elif argv[:1] == ["sample"] and len(argv) == 4:
        print(*sample(G.JOBS[argv[1]], G.costs())[int(argv[2])::int(argv[3])])
    elif argv[:1] == ["plan"] and len(argv) == 2:
        plan, est = projections(G.JOBS[argv[1]], G.costs())
        print(len(plan), "tasks", round(sum(est.values()) / 3600, 1), "board-hours, median",
              round(statistics.median(est.values())), "s, slowest", round(max(est.values())), "s", max(est, key=est.get))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
