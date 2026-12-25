#!/usr/bin/env python3
"""The task plan, the limits, and the two job files and their verifier cases written from them.

    python3 -I gen_job.py write ARCH PINS.json COMMIT    writes ../flops-{x86,arm64}/job.yaml (needs PyYAML)
    python3 -I gen_job.py cases ARCH PORTABLE TUNED      writes ../flops-{x86,arm64}/qualify/ from two attempts
    python3 -I gen_job.py list ARCH                      prints the smoke task and its tuned twin, for ci_measure.sh

ARCH is x86 or arm64. PINS.json is what make_bundle.py printed for the bundle, COMMIT the commit of this
repository it was built from. PORTABLE and TUNED are the attempt directories (each holding flops.json) of the
tasks flops/portable/r001 and flops/tuned/r001, run from that bundle on a machine of that architecture.
"""
import json, shutil, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VARIANTS = ("portable", "tuned")
# Repeats of each variant. A job file cannot send a task to a chosen host, so the count is what spreads the
# tasks: 240 tasks over 80 boards, and 128 over the x86 slots so that the slowest host still gets a few.
REPEATS = {"arm64": 120, "x86": 64}
MACHINE = {"x86": "x86_64", "arm64": "arm64"}
# One limit for every task (README.md, "Memory and run time"): the measured peak is 100 MiB.
RESOURCES = dict(cpus=1, peak_ram_mib=160, scratch_mib=8, timeout_seconds=600, output_mib=1, min_available_mib=512,
                 expected_seconds=60)


def task_id(variant, repeat):
    return "flops/%s/r%03d" % (variant, repeat)


SMOKE = task_id("portable", 1)


def plan(arch):
    """One dict per task. The variants alternate, so both see the same hosts at the same time of the run."""
    return [dict(id=task_id(v, r), group="flops", seed=r, params=dict(variant=v))
            for r in range(1, REPEATS[arch] + 1) for v in VARIANTS]


def spec(arch, pins, commit):
    machine = MACHINE[arch]
    same = ["--task-id", "{task_id}", "--variant", "{param.variant}", "--seed", "{seed}", "--attempt-dir", "{attempt_dir}"]
    build = dict(architecture=machine, binaries=pins["binaries"],
                 command="bash workloads/cluster/flops/build.sh flops-%s, run by .github/workflows/flops.yml: "
                         "static, gcc 13.3 on Ubuntu 24.04, natively on each architecture" % arch)
    if arch == "x86":
        build["static_only"] = True
    return dict(
        schema_version=2, project="cluster", job_name="flops-" + arch,
        source=dict(repository="https://github.com/Alex-Pennington/greybeard-pi-cluster", git_commit=commit,
                    working_directory="workloads/cluster/flops"),
        bundle=dict(sha256=pins["bundle"]["sha256"]), build=build,
        target=dict(architecture=machine,
                    os="Ubuntu 24.04 LTS x86_64" if arch == "x86" else "Raspberry Pi OS Lite 64-bit Trixie",
                    dependencies=["none on the worker: the one binary is static",
                                  "the controller's Python 3 for the verifier, standard library only"]),
        tasks=plan(arch),
        commands=dict(flops=dict(argv=["build/flops", *same], exit_codes=[0])),
        smoke=dict(task=SMOKE, boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify.py", *same, "--exit", "{exit}", "--smoke", SMOKE],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=dict(RESOURCES),
        outputs=["flops.json  (per kernel: times, counted operations, checksum, residual; the host facts)",
                 "runner.log  (the same rates as text)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


def cases(arch, portable, tuned):
    """qualify/ of one job: two real attempts that must be accepted, and four copies of the portable one, each
    changed in a single way, that must be rejected."""
    out = HERE.parent / ("flops-" + arch) / "qualify"
    good = json.loads((Path(portable) / "flops.json").read_text())
    other = {"x86": "aarch64", "arm64": "x86_64"}[arch]

    def changed(edit):
        text = (Path(portable) / "flops.json").read_text()
        old, new = edit(good)
        assert text.count(old) == 1, old
        return text.replace(old, new)

    lu = next(k for k in good["kernels"] if k["name"] == "lu_d_100")
    chol = next(k for k in good["kernels"] if k["name"] == "chol_cd_33")
    files = {
        "good": (Path(portable) / "flops.json").read_text(),
        "good-tuned": (Path(tuned) / "flops.json").read_text(),
        "other-task": (Path(portable) / "flops.json").read_text(),
        "wrong-checksum": changed(lambda g: ('"hash": "%s"' % lu["hash"],
                                             '"hash": "%s"' % (lu["hash"][:-1] + ("0" if lu["hash"][-1] != "0" else "1")))),
        "wrong-value": changed(lambda g: ('"value": %.17g' % chol["value"], '"value": %.17g' % (chol["value"] * 1.001))),
        "other-build": changed(lambda g: ('"arch": "%s"' % g["build"]["arch"], '"arch": "%s"' % other)),
    }
    rows = [dict(name="good", task=SMOKE, exit=0, expect="accept"),
            dict(name="good-tuned", task=task_id("tuned", 1), exit=0, expect="accept"),
            dict(name="other-task", task=task_id("portable", 2), exit=0, expect="reject"),
            dict(name="wrong-checksum", task=SMOKE, exit=0, expect="reject"),
            dict(name="wrong-value", task=SMOKE, exit=0, expect="reject"),
            dict(name="other-build", task=SMOKE, exit=0, expect="reject")]
    if out.exists():
        shutil.rmtree(out)
    for name, text in files.items():
        (out / name).mkdir(parents=True)
        (out / name / "flops.json").write_text(text)
    (out / "cases.json").write_text(json.dumps(rows, indent=1) + "\n")
    print(f"wrote {out}")


def main(argv):
    if len(argv) == 2 and argv[0] == "list":
        for variant in VARIANTS:
            print(task_id(variant, 1), variant, 1)
        return 0
    if len(argv) == 4 and argv[0] == "cases":
        cases(*argv[1:])
        return 0
    if len(argv) != 4 or argv[0] != "write":
        sys.exit(__doc__)
    import yaml
    _, arch, pins, commit = argv
    out = HERE.parent / ("flops-" + arch) / "job.yaml"
    out.parent.mkdir(exist_ok=True)
    out.write_text("# Review manifest, never a shell script. Written by ../flops/gen_job.py; do not edit by hand.\n"
                   + yaml.safe_dump(spec(arch, json.loads(Path(pins).read_text()), commit), sort_keys=False, width=120))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
