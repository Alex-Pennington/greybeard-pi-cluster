#!/usr/bin/env python3
"""Each demonstration task's limits, and the two job files written from them.

    python3 -I gen_job.py write ARCH PINS.json COMMIT      writes ../recording-decode-{x86,arm64}/job.yaml (needs PyYAML)

ARCH is x86 or arm64. PINS.json is what make_bundle.py printed for the CI bundle, COMMIT the commit of this repository
that CI built it from. The limits come from evidence.tsv, which CI measured on hosted runners of both architectures.
"""
import json, math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import modes

SEED, SMOKE = 1, "decode/C3200S/s1"
# Wall time of the slowest node over that of the hosted runner of its architecture. arm64: a Pi 4 is 5 to 7 times
# slower. x86: the factor of ../receiver-timing/README.md.
SLOWER = {"arm64": 7, "x86": 8}
LIMIT_S = 600                                    # no task may be projected to run longer than this on the slowest node
CAP_MIB = 256                                    # a slot caps a process at peak_ram_mib plus this much address space


def up(x, step):
    return int(math.ceil(x / step - 1e-9)) * step


def evidence():
    """{(arch, mode): dict(wall_s, rss_mib, space_mib)}, the largest figures of all lines."""
    out = {}
    lines = [l.split("\t") for l in (HERE / "evidence.tsv").read_text().splitlines() if not l.startswith("#")]
    for line in lines[1:]:
        e = dict(zip(lines[0], line, strict=True))
        kept = out.setdefault((e["arch"], e["mode"]), dict(wall_s=0.0, rss_mib=0.0, space_mib=0.0))
        for k in kept:
            kept[k] = max(kept[k], float(e[k]))
    return out


def limits(arch, mode, ev):
    """(peak_ram_mib, timeout_seconds, projected seconds on the slowest node) of one task."""
    e = ev[arch, mode]
    projected = SLOWER[arch] * e["wall_s"]
    assert projected <= LIMIT_S, f"{arch} {mode} projects to {projected:.0f} s"
    peak = max(256, up(max(1.2 * e["rss_mib"], 1.2 * e["space_mib"] - CAP_MIB), 64))
    return peak, max(300, up(2 * projected + 120, 60)), projected


def spec(arch, pins, commit):
    ev, machine = evidence(), {"x86": "x86_64", "arm64": "arm64"}[arch]
    own = {mode: limits(arch, mode, ev) for mode in modes.MODES}
    tasks = []
    for mode in modes.MODES:
        task = dict(id=f"decode/{mode}/s{SEED}", group="decode", seed=SEED, params=dict(mode=mode))
        if modes.receiver(mode) == "serial":
            task["network"] = "loopback"                      # m110_lan delivers its bits over a TCP socket
        if arch == "x86":
            task["resources"] = dict(peak_ram_mib=own[mode][0], timeout_seconds=own[mode][1], scratch_mib=64)
        tasks.append(task)
    common = ["--task-id", "{task_id}", "--mode", "{param.mode}", "--seed", "{seed}", "--attempt-dir", "{attempt_dir}"]
    peak = max(p for p, _, _ in own.values())
    build = dict(architecture=machine, binaries=pins["binaries"],
                 command="bash workloads/mars-suite/recording-decode/build.sh recording-decode-%s, run by "
                         ".github/workflows/recording-decode.yml: Alex-Pennington/mARScom-modem at %s, static, g++ 13.3 on "
                         "Ubuntu 24.04" % (arch, (HERE.parent / "receiver-timing" / "modem_commit.txt").read_text().strip()))
    if arch == "x86":
        build["static_only"] = True
    return dict(
        schema_version=2, project="mars-suite", job_name="recording-decode-" + arch,
        source=dict(repository="https://github.com/Alex-Pennington/greybeard-pi-cluster", git_commit=commit,
                    working_directory="workloads/mars-suite/recording-decode"),
        bundle=dict(sha256=pins["bundle"]["sha256"]), build=build,
        target=dict(architecture=machine, os="Ubuntu 24.04 LTS x86_64" if arch == "x86" else "Raspberry Pi OS Lite 64-bit Trixie",
                    dependencies=["the system's Python " + ("3.12" if arch == "x86" else "3.13"),
                                  "NumPy 2.1.3, bundled under pylib/", "every binary is static"]),
        tasks=tasks,
        commands=dict(decode=dict(argv=["/usr/bin/python3", "-I", "demo_task.py", *common, "--work-dir", "{work_dir}"], exit_codes=[0])),
        smoke=dict(task=SMOKE, boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_decode.py", *common, "--exit", "{exit}", "--smoke", SMOKE],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=dict(cpus=1, scratch_mib=64, output_mib=1, expected_seconds=int(sorted(p for _, _, p in own.values())[len(own) // 2]),
                       peak_ram_mib=peak, min_available_mib=max(640, peak + 256),
                       timeout_seconds=max(t for _, t, _ in own.values())),
        outputs=["clean.txt, noisy.txt  (one decode record per recording)", "demo.json  (how the two recordings were made)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


def main(argv):
    if len(argv) != 4 or argv[0] != "write":
        sys.exit(__doc__)
    import yaml
    _, arch, pins, commit = argv
    out = HERE.parent / ("recording-decode-" + arch) / "job.yaml"
    out.parent.mkdir(exist_ok=True)
    out.write_text("# Review manifest, never a shell script. Written by ../recording-decode/gen_job.py; do not edit by hand.\n"
                   + yaml.safe_dump(spec(arch, json.loads(Path(pins).read_text()), commit), sort_keys=False, width=120))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
