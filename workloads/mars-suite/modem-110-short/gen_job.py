#!/usr/bin/env python3
"""Write job.yaml (schema_version 2, the general runner contract) from rows.txt and the pins.

Usage: python3 -I gen_job.py PINS.json [OUT]
PINS.json is the output of make_bundle.py: bundle.sha256 and the SHA-256 of each ARM64 binary.
Needs PyYAML (python3-yaml). The tasks are one smoke, then 91 zero, 91 known-bad and 91 short rows from
rows.txt, each one task at data seed 1 and channel seed 1.
"""
import json, sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_task as V

COMMIT = V.PINNED_COMMIT
PEAK_RAM_MIB = V.MAX_RSS_MB          # one figure: resources.peak_ram_mib, --max-rss-mb and the verifier's guard
HEADER = """# Review manifest, never a shell script (schema_version 2, provision/general_job.py in greybeard-pi-cluster).
# Written by gen_job.py from rows.txt and the pins make_bundle.py prints; do not edit by hand.
# One task = one table row, one group, data seed 1 and channel seed 1 (param chan_seed).
"""


def run_argv(extra):
    return ["/usr/bin/python3", "-I", "conformance/run_line.py", "{param.row}", "--build", "build",
            "--out", "{attempt_dir}/records", "--work", "{work_dir}/work", "--max-rss-mb", str(PEAK_RAM_MIB),
            "--data-seed", "{seed}", "--chan-seed", "{param.chan_seed}", *extra]


def spec(pins):
    rows = (HERE / "rows.txt").read_text().split()
    task = lambda group, row, **p: dict(id=f"{group}/{row}/d1c1", group=group, seed=1,
                                        params=dict(row=row, chan_seed=1, **p))
    tasks = [task("smoke", V.SMOKE_ROW)]
    tasks += [task("zero", r) for r in rows]
    tasks += [task("knownbad", r) for r in rows]
    tasks += [task("short", r, seconds=V.short_seconds(r)) for r in rows]
    return dict(
        schema_version=2, project="mars-suite", job_name="modem-110-short",
        source=dict(repository="https://github.com/Alex-Pennington/mARScom-modem", git_commit=COMMIT,
                    working_directory="."),
        bundle=dict(sha256=pins["bundle"]["sha256"]),
        build=dict(architecture="arm64",
                   command=("cross-compiled on x86-64 from git_commit with g++-aarch64-linux-gnu 13, Release, "
                            "per conformance/cluster.md; see README 'Build the bundle'"),
                   binaries=pins["binaries"]),
        target=dict(architecture="arm64", os="Raspberry Pi OS Lite 64-bit Trixie",
                    dependencies=["python3 (3.11 or later)",
                                  "python3-numpy (1.26 or later; install prerequisite on the cluster side: apt install python3-numpy)",
                                  "python3-scipy (1.11 or later; install prerequisite on the cluster side: apt install python3-scipy)"]),
        tasks=tasks,
        commands=dict(
            smoke=dict(argv=run_argv(["--precheck", "zero", "--seconds", "30"]), exit_codes=[0]),
            zero=dict(argv=run_argv(["--precheck", "zero", "--seconds", "30"]), exit_codes=[0]),
            knownbad=dict(argv=run_argv(["--precheck", "known-bad", "--seconds", "30"]), exit_codes=[0, 1]),
            short=dict(argv=run_argv(["--seconds", "{param.seconds}"]), exit_codes=[0, 1])),
        smoke=dict(task=tasks[0]["id"], boards=2, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_task.py", "--group", "{group}", "--row", "{param.row}",
                            "--data-seed", "{seed}", "--chan-seed", "{param.chan_seed}",
                            "--attempt-dir", "{attempt_dir}", "--no-git-metadata"],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=dict(cpus=1, peak_ram_mib=PEAK_RAM_MIB, scratch_mib=250, timeout_seconds=3600, output_mib=1,
                       min_available_mib=675, expected_seconds=900),
        outputs=["records/<row>__<record class>__d1c1.json  (exactly one JSON record per attempt, a few kB; record class is precheck-zero, precheck-known-bad or short-run)",
                 "exit  (the process exit status, written by the worker)",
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
