#!/usr/bin/env python3
"""The task plan, each task's limits, and the two job files written from them.

    python3 -I gen_job.py write ARCH PINS.json COMMIT   writes ../receiver-timing-{x86,arm64}/job.yaml (needs PyYAML)
    python3 -I gen_job.py list ARCH ROW                 prints ROW's tasks at the first seed, for ci_measure.sh

ARCH is x86 or arm64. PINS.json is what make_bundle.py printed for the CI bundle, COMMIT the commit of this repository
that CI built it from. The limits come from evidence.tsv, measured by CI on hosted runners of both architectures.
"""
import json, math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# One row of the modem's conformance table per mode. `clean` runs the mode with no channel at all; `poor` runs the
# row's own channel and SNR. The standard gives the serial modes no ITU Poor line, so theirs is the fading line named.
SERIAL = ("110D-75L-2f-5ms-5hz", "110D-300L-2f-5ms-5hz", "110D-2400L-2f-2ms-1hz", "110D-4800Z-2f-2ms-0p5hz")
ROWS = SERIAL + ("110D-C-3200VL-poor", "110D-C-6400VL-poor", "110D-C-9600VL-poor",
                 "110D-D-wid0L-poor", "110D-D-wid7L-poor", "110D-D-wid10L-poor", "110D-D-wid13L-poor")
LENGTHS = (120, 296)                     # seconds; multiples of 8 give whole bytes at 75 bps. Two, for the growth.
SHORT = {("arm64", SERIAL[0]): (120,)}              # 75 bps does not safely fit a board at 160 s (README)
SEEDS = {"arm64": (1, 2), "x86": (1, 2, 3, 4)}
SMOKE = ("110D-C-3200VL-poor", "clean", 120, 1)
# Wall time of the slowest host over that of the CI runner that measured evidence.tsv. x86: jafnhar is about 5 times
# slower than Munin (ENGINEERING_LOG.md, 2026-12-22), and CI ran 110D-C-9600VL 1.6 times faster than Gangleri did.
# arm64: an assumption, no Pi 4 time of these receivers exists yet.
SLOWER = {"x86": 8, "arm64": 8}
TARGET_S, PAD_S = 1800, 120
PI = dict(peak_ram_mib=448, min_available_mib=675)      # as ../modem-110-short
FEEDER_MIB = 70           # the Python that feeds the receiver, resident (measured: 64 to 67)
# Making the signal needs this much whatever the mode: the largest sample over all rows of that length. Per row the
# runner's sampling can miss the peak (110D-D-wid0L poor 296 s: 204 in one CI run, over 240 in the next).
SIGNAL_MIB = {120: 162, 296: 255}
GUARD_BELOW = 16          # the runner's own guard trips first, so a receiver that grows too large is still a measurement


def up(x, step):
    return int(math.ceil(x / step - 1e-9)) * step


def evidence():
    """{(arch, row, channel, seconds): dict} from evidence.tsv, the larger figure where a task was measured twice."""
    out = {}
    lines = [l for l in (HERE / "evidence.tsv").read_text().splitlines() if not l.startswith("#")]
    head = lines[0].split("\t")
    for line in lines[1:]:
        e = dict(zip(head, line.split("\t"), strict=True))
        kept = out.setdefault((e["arch"], e["row"], e["channel"], int(e["seconds"])), {})
        for k in ("task_wall_s", "runner_peak_mib", "peak_mib", "vmpeak_mib"):
            kept[k] = max(kept.get(k, 0.0), float(e[k]))
    return out


def plan(arch):
    """One dict per task: id, row, channel, seconds, seed."""
    return [dict(id=f"timing/{row}/{channel}/{seconds}s/s{seed}", row=row, channel=channel, seconds=seconds, seed=seed)
            for seed in SEEDS[arch] for row in ROWS for channel in ("clean", "poor")
            for seconds in SHORT.get((arch, row), LENGTHS)]


def limits(arch, t, ev):
    """peak_ram_mib and timeout_seconds of one task, and its projected wall time on the slowest host."""
    e = ev[arch, t["row"], t["channel"], t["seconds"]]
    projected = SLOWER[arch] * e["task_wall_s"]
    assert projected <= TARGET_S, f"{t['id']} projects to {projected:.0f} s"
    resident = max(e["runner_peak_mib"], e["peak_mib"] + FEEDER_MIB, SIGNAL_MIB[t["seconds"]])
    if arch == "arm64":          # an arm64 job file has one limit for all its tasks
        assert 1.1 * resident < PI["peak_ram_mib"] - GUARD_BELOW and 1.2 * e["vmpeak_mib"] < PI["peak_ram_mib"] + 256, t["id"]
        return PI["peak_ram_mib"], None, projected
    # A slot caps the address space of a process at peak_ram_mib + 256 (provision/x86_task.py).
    peak = max(256, up(max(1.2 * resident, 1.2 * e["vmpeak_mib"] - 256), 64))
    return peak, max(300, up(2 * projected + PAD_S, 60)), projected


def spec(arch, pins, commit):
    ev, tasks, walls = evidence(), [], []
    machine = {"x86": "x86_64", "arm64": "arm64"}[arch]
    for t in plan(arch):
        peak, timeout, projected = limits(arch, t, ev)
        walls.append(projected)
        task = dict(id=t["id"], group="timing", seed=t["seed"],
                    params=dict(row=t["row"], channel=t["channel"], seconds=t["seconds"], guard=peak - GUARD_BELOW))
        if t["row"] in SERIAL:
            task["network"] = "loopback"                       # m110_lan delivers its bits over a TCP socket
        if arch == "x86":
            task["resources"] = dict(peak_ram_mib=peak, timeout_seconds=timeout, scratch_mib=64)
        tasks.append(task)
    smoke = "timing/%s/%s/%ds/s%d" % SMOKE
    common = ["--task-id", "{task_id}", "--row", "{param.row}", "--channel", "{param.channel}", "--seconds",
              "{param.seconds}", "--seed", "{seed}", "--guard-mib", "{param.guard}", "--attempt-dir", "{attempt_dir}"]
    top = dict(cpus=1, scratch_mib=64, output_mib=1, expected_seconds=int(sorted(walls)[len(walls) // 2]))
    if arch == "x86":
        top.update(peak_ram_mib=max(t["resources"]["peak_ram_mib"] for t in tasks), min_available_mib=640,
                   timeout_seconds=max(t["resources"]["timeout_seconds"] for t in tasks))
    else:
        top.update(PI, timeout_seconds=max(300, up(2 * max(walls) + PAD_S, 60)))
    build = dict(architecture=machine, binaries=pins["binaries"],
                 command="bash workloads/mars-suite/receiver-timing/build.sh receiver-timing-%s, run by "
                         ".github/workflows/receiver-timing.yml: Alex-Pennington/mARScom-modem at %s, static, g++ 13.3 on "
                         "Ubuntu 24.04" % (arch, (HERE / "modem_commit.txt").read_text().strip()))
    if arch == "x86":
        build["static_only"] = True
    python = "3.12" if arch == "x86" else "3.13"
    return dict(
        schema_version=2, project="mars-suite", job_name="receiver-timing-" + arch,
        source=dict(repository="https://github.com/Alex-Pennington/greybeard-pi-cluster", git_commit=commit,
                    working_directory="workloads/mars-suite/receiver-timing"),
        bundle=dict(sha256=pins["bundle"]["sha256"]), build=build,
        target=dict(architecture=machine, os="Ubuntu 24.04 LTS x86_64" if arch == "x86" else "Raspberry Pi OS Lite 64-bit Trixie",
                    dependencies=["the system's Python " + python, "NumPy 2.1.3, bundled under pylib/", "every binary is static"]),
        tasks=tasks,
        commands=dict(timing=dict(argv=["/usr/bin/python3", "-I", "timing_task.py", *common, "--work-dir", "{work_dir}"],
                                  exit_codes=[0])),
        smoke=dict(task=smoke, boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_timing.py", *common, "--exit", "{exit}", "--smoke", smoke],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=top,
        outputs=["timing.json  (the measurement)", "records/*.json  (the modem runner's own record of the decode)",
                 "console.log  (the modem runner's console output)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


def main(argv):
    if len(argv) == 3 and argv[0] == "list":
        ev = evidence() if (HERE / "evidence.tsv").is_file() else None
        for t in plan(argv[1]):
            if t["row"] == argv[2] and t["seed"] == 1:
                peak = limits(argv[1], t, ev)[0] if ev else 4000
                print(t["id"], t["row"], t["channel"], t["seconds"], t["seed"], peak, peak - GUARD_BELOW)
        return 0
    if len(argv) != 4 or argv[0] != "write":
        sys.exit(__doc__)
    import yaml
    _, arch, pins, commit = argv
    out = HERE.parent / ("receiver-timing-" + arch) / "job.yaml"
    out.parent.mkdir(exist_ok=True)
    out.write_text("# Review manifest, never a shell script. Written by ../receiver-timing/gen_job.py; do not edit by hand.\n"
                   + yaml.safe_dump(spec(arch, json.loads(Path(pins).read_text()), commit), sort_keys=False, width=120))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
