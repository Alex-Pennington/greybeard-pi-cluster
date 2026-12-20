#!/usr/bin/env python3
"""Write job.yaml (schema_version 2, the general runner contract on x86 slots) from the tables and the pins.

Usage: python3 -I gen_job.py PINS.json [OUT]
PINS.json is the output of make_bundle.py: bundle.sha256, static_only and the SHA-256 of each x86-64 binary.
Needs PyYAML (python3-yaml). The modem commit is modem_commit.txt, the one place it is written.
One task per runnable row (91), data seed 1 and channel seed 1 (the task's single seed).
Per-task limits are limits.py's: each task carries them as resources.peak_ram_mib, timeout_seconds and
scratch_mib, and the file's top-level `resources` is their envelope.
"""
import json, statistics, sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits as L

COMMIT = (HERE / "modem_commit.txt").read_text().strip()
SMOKE_ROW = "110D-D-wid10L-doppler-shift-p75"
HEADER = """# Review manifest, never a shell script (schema_version 2, provision/general_job.py in greybeard-pi-cluster).
# Written by gen_job.py from rows.txt, limits.tsv, modem_commit.txt and the pins make_bundle.py prints; do not edit by hand.
# One task = one table row at full length, seed 1 (data and channel). Per-task limits are each task's resources (README "Limits").
"""
BUILD_COMMAND = ("native static build on Ubuntu 24.04 x86_64 from git_commit with g++ 13.3, Release (-O3 -DNDEBUG) and "
                 "-static, per conformance/cluster.md and README 'Build the bundle'; the bundle also carries the "
                 "pinned NumPy 2.1.3 cp312 manylinux x86_64 wheel under pylib/")
DEPENDENCIES = ["python3.12 (the Ubuntu 24.04 system interpreter, run as /usr/bin/python3 -I)",
                "NumPy 2.1.3 is bundled under pylib/ (hash-pinned wheel); no python3-numpy or python3-scipy package is needed",
                "every binary is static: no libstdc++ or other shared library is needed beyond the kernel"]


def spec(pins):
    lim = L.rows()
    tasks = []
    for rid, fam, dur, est_mem, est_wall, peak, timeout, scratch, profile, basis, flags in lim:
        tasks.append(dict(id=f"conformance/{rid}/d1c1", group="conformance", seed=1, params=dict(row=rid),
                          resources=dict(peak_ram_mib=peak, timeout_seconds=timeout, scratch_mib=scratch)))
    envelope = dict(cpus=1, peak_ram_mib=max(r[5] for r in lim), scratch_mib=max(r[7] for r in lim),
                    timeout_seconds=max(r[6] for r in lim), output_mib=1, min_available_mib=640,
                    expected_seconds=int(statistics.median(r[4] for r in lim)))
    return dict(
        schema_version=2, project="mars-suite", job_name="modem-110-full-x86",
        source=dict(repository="https://github.com/Alex-Pennington/mARScom-modem", git_commit=COMMIT,
                    working_directory="."),
        bundle=dict(sha256=pins["bundle"]["sha256"]),
        build=dict(architecture="x86_64", command=BUILD_COMMAND, binaries=pins["binaries"],
                   static_only=bool(pins["static_only"])),
        target=dict(architecture="x86_64", os="Ubuntu 24.04 LTS x86_64", dependencies=DEPENDENCIES),
        tasks=tasks,
        commands=dict(conformance=dict(
            argv=["/usr/bin/python3", "-I", "full_task.py", "{task_id}", "{seed}", "{attempt_dir}", "{work_dir}"],
            exit_codes=[0, 1])),
        smoke=dict(task=f"conformance/{SMOKE_ROW}/d1c1", boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_full.py", "--task-id", "{task_id}", "--seed", "{seed}",
                            "--attempt-dir", "{attempt_dir}", "--exit", "{exit}"],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=envelope,
        outputs=["records/<row>__conformance__d1c1.json  (exactly one JSON record per attempt, a few kB)",
                 "exit  (the runner's exit status: 0 pass, 1 fail; written by full_task.py)",
                 "runner.log  (the runner's console output)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


def main(argv):
    if len(argv) not in (2, 3):
        sys.exit(__doc__)
    out = Path(argv[2]) if len(argv) == 3 else HERE / "job.yaml"
    out.write_text(HEADER + yaml.safe_dump(spec(json.loads(Path(argv[1]).read_text())), sort_keys=False, width=100))
    print(f"wrote {out}")


if __name__ == "__main__":
    main(sys.argv)
