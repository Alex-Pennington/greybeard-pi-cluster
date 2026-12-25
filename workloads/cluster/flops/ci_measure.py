#!/usr/bin/env python3
"""Run the smoke task and its tuned twin from an unpacked bundle under the job files' limits, and verify each.

    python3 -I ci_measure.py ARCH BUNDLE_DIR OUT_DIR [RUNNER ...]

Used by .github/workflows/flops.yml on a hosted runner of each architecture, and by hand. ARCH is x86 or arm64.
RUNNER is an optional prefix for the binary, for example `qemu-aarch64-static` to try an arm64 bundle on x86.
Prints one evidence.tsv line per task, and leaves OUT_DIR/VARIANT/flops.json for `gen_job.py cases`.
Exit 1 when a task or its verification failed. Standard library only.
"""
import json, os, resource, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gen_job as G

MIB = 1 << 20


def main(arch, bundle, out, *runner):
    bundle, out, failed = Path(bundle).resolve(), Path(out).resolve(), 0
    space = (G.RESOURCES["peak_ram_mib"] + 256) * MIB                   # as both workers set it
    cpu = min(os.sched_getaffinity(0))
    for variant in G.VARIANTS:
        task, attempt = G.task_id(variant, 1), out / variant
        attempt.mkdir(parents=True, exist_ok=True)
        same = ["--task-id", task, "--variant", variant, "--seed", "1", "--attempt-dir", str(attempt)]
        start = time.monotonic()
        pid = os.fork()
        if pid == 0:
            os.chdir(bundle)
            os.sched_setaffinity(0, {cpu})
            if not runner:                                             # an emulator needs more address space
                resource.setrlimit(resource.RLIMIT_AS, (space, space))
            log = os.open(attempt / "runner.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
            os.dup2(log, 1)
            os.dup2(log, 2)
            argv = [*runner, str(bundle / "build" / "flops"), *same]
            os.execvp(argv[0], argv)
        _, status, usage = os.wait4(pid, 0)
        wall, code = time.monotonic() - start, os.waitstatus_to_exitcode(status)
        if code == 0:
            code = subprocess.run([sys.executable, "-I", "verify.py", *same, "--exit", "0", "--smoke", G.SMOKE],
                                  cwd=bundle).returncode
        if code != 0 or wall > G.RESOURCES["timeout_seconds"] or usage.ru_maxrss > G.RESOURCES["peak_ram_mib"] * 1024:
            failed = 1
            print(f"::error title={task}::exit {code}, {wall:.0f} s, {usage.ru_maxrss // 1024} MiB")
            continue
        t = json.loads((attempt / "flops.json").read_text())
        rates = {k["name"]: k["rate_best"] / (1e9 if k["unit"] == "flops" else 1e6) for k in t["kernels"]}
        print("EVIDENCE", arch + ("-emulated" if runner else ""), variant, "%.1f" % wall, "%.1f" % (usage.ru_maxrss / 1024),
              *("%.3f" % rates[k] for k in rates), t["host"]["cpu_model"] or "unnamed", sep="\t")
    return failed


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
