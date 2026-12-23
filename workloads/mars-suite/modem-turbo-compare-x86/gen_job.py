#!/usr/bin/env python3
"""Write job.yaml (schema_version 2, x86 slots) from tasks.tsv, evidence.tsv, builds.tsv and the bundle's pins.

Usage: python3 -I gen_job.py PINS.json [OUT]     (default OUT: job.yaml beside this file; needs PyYAML)
PINS.json is what make_compare_bundle.py prints.
Limits per class (a rate of `test`, a mode and channel of `short`), from the larger of its old and new measurement:
  peak_ram_mib    limits.py's formula (../modem-110-full-x86): max(1.2 x resident, 1.2 x VmPeak - 256), up to 64 MiB,
                  at least MIN_PEAK_MIB
  timeout_seconds TIME_MARGIN x time + 120 s, time = the larger of wall and CPU seconds (a slot has one core), rounded up to 60 s, at least 300 s, at most 3600 s
  scratch_mib     1.5 x the largest size of the task's files, rounded up to 64 MiB
"""
import json, statistics, sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "modem-110-full-x86")]
import limits as L
import plan as P
import verify_compare as V

TIME_MARGIN = 4.0            # 2 for a host half as fast as the measuring one, 2 for signals that need more turbo rounds
MIN_PEAK_MIB = 128           # the serial decoder peaked 25% higher on the cluster than where it was measured; 64 leaves no room for that
HOST_FACTOR = 2.0            # the slowest host the limits allow for, against the measuring host; jafnhar is slower (README)
HEADER = """# Review manifest, never a shell script (schema_version 2, provision/general_job.py in greybeard-pi-cluster).
# Written by gen_job.py from tasks.tsv, evidence.tsv, builds.tsv and the pins of make_compare_bundle.py; do not edit.
# source.git_commit is the NEW build's commit; the OLD build's commit is in build.command and builds.tsv.
"""


def evidence():
    """{class: the largest of its measurements}."""
    out = {}
    for e in P.table("evidence.tsv"):
        c = out.setdefault(e["class"], dict(builds=set()))
        c["builds"].add(e["build"])
        for k in ("vmpeak_mib", "rss_mib", "disk_mib", "wall_s", "cpu_s"):
            c[k] = max(c.get(k, 0.0), float(e[k]))
        c["time_s"] = max(c["wall_s"], c["cpu_s"])
    return out


def limits(e):
    return dict(peak_ram_mib=max(L.peak_ram_mib(e["vmpeak_mib"], e["rss_mib"]), MIN_PEAK_MIB),
                timeout_seconds=min(max(L.up(TIME_MARGIN * e["time_s"] + L.TIME_PAD_S, 60), L.MIN_TIMEOUT_S), L.CAP_S),
                scratch_mib=max(L.up(L.DISK_MARGIN * e["disk_mib"], 64), 64))


def spec(pins):
    ev, commits, tasks, walls = evidence(), P.builds(), [], []
    for t in P.tasks().values():
        names = P.TEST if t["set"] == "test" else P.SHORT
        tasks.append(dict(id=t["task"], group=t["set"], seed=int(t["seed"]), params=dict(build=t["build"], **{k: t[k] for k in names}),
                          resources=limits(ev[t["class"]])))
        walls.append(ev[t["class"]]["time_s"])
    top = {k: max(t["resources"][k] for t in tasks) for k in ("peak_ram_mib", "scratch_mib", "timeout_seconds")}
    commands = {s: dict(argv=["/usr/bin/python3", "-I", "compare_task.py", s, "{task_id}", "{param.build}", "{seed}",
                              *("{param.%s}" % k for k in names), "{attempt_dir}", "{work_dir}"], exit_codes=[0])
                for s, names in (("test", P.TEST), ("short", P.SHORT))}
    return dict(
        schema_version=2, project="mars-suite", job_name=HERE.name,
        source=dict(repository="https://github.com/Alex-Pennington/mARScom-modem", git_commit=commits["new"], working_directory="."),
        bundle=dict(sha256=pins["bundle"]["sha256"]),
        build=dict(architecture="x86_64", command=(
            f"two native static builds on Ubuntu 24.04 x86_64 with g++ 13.3, README 'Build the bundle': build/new from {commits['new']} "
            f"(source.git_commit), build/old from {commits['old']}; scripts and conformance/ are the new commit's for both; "
            "NumPy 2.1.3 cp312 manylinux x86_64 wheel under pylib/"),
            binaries=pins["binaries"], static_only=bool(pins["static_only"])),
        target=dict(architecture="x86_64", os="Ubuntu 24.04 LTS x86_64",
                    dependencies=["python3.12 (the Ubuntu 24.04 system interpreter, run as /usr/bin/python3 -I)",
                                  "NumPy 2.1.3 is bundled under pylib/ (hash-pinned wheel)", "every binary is static"]),
        tasks=tasks, commands=commands,
        smoke=dict(task=V.SMOKE_TASK, boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_compare.py", "--task-id", "{task_id}", "--seed", "{seed}",
                            "--attempt-dir", "{attempt_dir}", "--exit", "{exit}"],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=dict(cpus=1, **top, output_mib=1, min_available_mib=640, expected_seconds=int(statistics.median(walls))),
        outputs=["record.json  (test: the file sweep/one.py writes; short: the line appc_sim prints)",
                 "trials.jsonl  (short only: appc_sim --records, one line per detected trial)",
                 "task.json  (the task, its parameters, the build's commit and binary hashes, CPU and wall time)",
                 "exit, runner.log"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    out = Path(sys.argv[2]) if len(sys.argv) == 3 else HERE / "job.yaml"
    out.write_text(HEADER + yaml.safe_dump(spec(json.loads(Path(sys.argv[1]).read_text())), sort_keys=False, width=100))
    print(f"wrote {out}")
