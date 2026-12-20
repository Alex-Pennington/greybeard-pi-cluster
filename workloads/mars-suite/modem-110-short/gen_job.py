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
PEAK_RAM_MIB = V.MAX_RSS_MB          # one figure: resources.peak_ram_mib, --max-rss-mb and the verifier's --max-rss-mb
HEADER = """# Review manifest, never a shell script (schema_version 2, provision/general_job.py in greybeard-pi-cluster).
# Written by gen_job.py from rows.txt and the pins make_bundle.py prints; do not edit by hand.
# One task = one table row, one group, data seed 1 and channel seed 1 (param chan_seed).
"""
# Resource limits, from the measurements in README "Memory budget and admission threshold".
RESOURCES = dict(cpus=1, peak_ram_mib=PEAK_RAM_MIB, scratch_mib=64, timeout_seconds=3600, output_mib=1,
                 min_available_mib=660, expected_seconds=900)
BUILD_COMMAND = ("cross-compiled on x86-64 from git_commit with g++-aarch64-linux-gnu 13, Release, per "
                 "conformance/cluster.md; the bundle also carries the pinned NumPy 2.1.3 cp313 aarch64 wheel "
                 "under pylib/; see README 'Build the bundle'")
DEPENDENCIES = ["python3 (3.13, the Trixie system interpreter, run as python3 -I)",
                "NumPy 2.1.3 is bundled under pylib/ (hash-pinned wheel); no python3-numpy or python3-scipy package is needed"]


def run_argv(extra, peak_ram=PEAK_RAM_MIB):
    return ["/usr/bin/python3", "-I", "conformance/run_line.py", "{param.row}", "--build", "build",
            "--out", "{attempt_dir}/records", "--work", "{work_dir}/work", "--max-rss-mb", str(peak_ram),
            "--data-seed", "{seed}", "--chan-seed", "{param.chan_seed}",
            "--modem-commit", COMMIT, "--no-git-metadata", *extra]


def verifier_argv(peak_ram=PEAK_RAM_MIB):
    return ["/usr/bin/python3", "-I", "verify_task.py", "--group", "{group}", "--row", "{param.row}",
            "--data-seed", "{seed}", "--chan-seed", "{param.chan_seed}", "--attempt-dir", "{attempt_dir}",
            "--max-rss-mb", str(peak_ram)]


def task(group, row, **p):
    return dict(id=f"{group}/{row}/d1c1", group=group, seed=1, params=dict(row=row, chan_seed=1, **p))


def render(pins, job_name, tasks, commands, smoke_task, resources):
    """The manifest for one workload that shares this bundle shape, the verifier and the pins."""
    return dict(
        schema_version=2, project="mars-suite", job_name=job_name,
        source=dict(repository="https://github.com/Alex-Pennington/mARScom-modem", git_commit=COMMIT,
                    working_directory="."),
        bundle=dict(sha256=pins["bundle"]["sha256"]),
        build=dict(architecture="arm64", command=BUILD_COMMAND, binaries=pins["binaries"]),
        target=dict(architecture="arm64", os="Raspberry Pi OS Lite 64-bit Trixie", dependencies=DEPENDENCIES),
        tasks=tasks, commands=commands,
        smoke=dict(task=smoke_task, boards=2, expect_exit=0),
        verifier=dict(argv=verifier_argv(resources["peak_ram_mib"]), accept_exit=[0], timeout_seconds=60,
                      memory_mib=256),
        resources=resources,
        outputs=["records/<row>__<record class>__d1c1.json  (exactly one JSON record per attempt, a few kB; record class is precheck-zero, precheck-known-bad or short-run)",
                 "exit  (the process exit status, written by the worker)",
                 "runner.log  (the runner's console output)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


def spec(pins):
    rows = (HERE / "rows.txt").read_text().split()
    tasks = [task("smoke", V.SMOKE_ROW)]
    tasks += [task("zero", r) for r in rows]
    tasks += [task("knownbad", r) for r in rows]
    tasks += [task("short", r, seconds=V.short_seconds(r)) for r in rows]
    commands = dict(
        smoke=dict(argv=run_argv(["--precheck", "zero", "--seconds", "30"]), exit_codes=[0]),
        zero=dict(argv=run_argv(["--precheck", "zero", "--seconds", "30"]), exit_codes=[0]),
        knownbad=dict(argv=run_argv(["--precheck", "known-bad", "--seconds", "30"]), exit_codes=[0, 1]),
        short=dict(argv=run_argv(["--seconds", "{param.seconds}"]), exit_codes=[0, 1]))
    return render(pins, "modem-110-short", tasks, commands, tasks[0]["id"], dict(RESOURCES))


def write(out, spec_):
    out.write_text(HEADER + yaml.safe_dump(spec_, sort_keys=False, width=100))
    print(f"wrote {out}")


def main(argv):
    if len(argv) not in (2, 3):
        sys.exit(__doc__)
    out = Path(argv[2]) if len(argv) == 3 else HERE / "job.yaml"
    write(out, spec(json.loads(Path(argv[1]).read_text())))


if __name__ == "__main__":
    main(sys.argv)
