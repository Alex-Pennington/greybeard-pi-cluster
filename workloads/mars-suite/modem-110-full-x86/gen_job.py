#!/usr/bin/env python3
"""Write job.yaml (schema_version 2, the general runner contract on x86 slots) from the tables and the pins.

Usage: python3 -I gen_job.py PINS.json [OUT]
PINS.json is the output of make_bundle.py: bundle.sha256, static_only and the SHA-256 of each x86-64 binary.
Needs PyYAML (python3-yaml). The modem commit is modem_commit.txt, the one place it is written.
Two tasks per runnable row (182): `<row>` on the file decoders and `<row>__stream` on the live stream receivers,
data seed 1 and channel seed 1 (the task's single seed).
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
# One task = one table row at full length on one receive path (<row>: file decoders, <row>__stream: live stream receivers),
# seed 1 (data and channel). Per-task limits are each task's resources (README "Limits").
"""
BUILD_COMMAND = ("native static build on Ubuntu 24.04 x86_64 from git_commit with g++ 13.3, Release (m110-modem CMakeLists.txt sets CMAKE_CXX_FLAGS_RELEASE to -O2, without -DNDEBUG) and "
                 "-static, per conformance/cluster.md and README 'Build the bundle'; the bundle also carries the "
                 "pinned NumPy 2.1.3 cp312 manylinux x86_64 wheel under pylib/")
DEPENDENCIES = ["python3.12 (the Ubuntu 24.04 system interpreter, run as /usr/bin/python3 -I)",
                "NumPy 2.1.3 is bundled under pylib/ (hash-pinned wheel); no python3-numpy or python3-scipy package is needed",
                "every binary is static: no libstdc++ or other shared library is needed beyond the kernel"]


def order(lim):
    """Dispatch order. The general runner starts tasks in job.yaml order (after the smoke task).
    First a canary: the first Poor (longest-duration) row of each family on each path, so a failure
    in an 18,000 s row shows early. Then every other task longest first (est_wall_s), since the
    Poor rows set the pace (one per host at a time). Ties keep rows.txt order (stable sort)."""
    longest = max(r["duration_s"] for r in lim)
    canary, seen = [], set()
    for r in lim:
        key = (r["family"], r["rx_path"])
        if r["duration_s"] == longest and key not in seen:
            seen.add(key)
            canary.append(r)
    rest = sorted((r for r in lim if r not in canary), key=lambda r: -r["est_wall_s"])
    return canary + rest


def spec(pins):
    lim = order(L.rows())
    tasks = []
    for r in lim:
        tasks.append(dict(id=f"conformance/{r['task']}/d1c1", group="conformance", seed=1,
                          params=dict(row=r["row"], rx_path=r["rx_path"]),
                          resources=dict(peak_ram_mib=r["peak_ram_mib"], timeout_seconds=r["timeout_seconds"],
                                         scratch_mib=r["scratch_mib"])))
        if r["rx_path"] == "stream" and r["family"] == "serial":      # m110_lan: loopback TCP and datagram sockets
            tasks[-1]["network"] = "loopback"
    envelope = dict(cpus=1, peak_ram_mib=max(r["peak_ram_mib"] for r in lim), scratch_mib=max(r["scratch_mib"] for r in lim),
                    timeout_seconds=max(r["timeout_seconds"] for r in lim), output_mib=1, min_available_mib=640,
                    expected_seconds=int(statistics.median(r["est_wall_s"] for r in lim)))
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
        outputs=["records/<row>__conformance__d1c1.json, or records/<row>__conformance__d1c1__stream.json for a stream task  (exactly one JSON record per attempt, a few kB)",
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
