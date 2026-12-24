#!/usr/bin/env python3
"""Run demonstration tasks from an unpacked bundle as a worker would, verify each and print its evidence.tsv line. CI only.

    python3 -I ci_run.py ARCH BUNDLE OUT SHARD/SHARDS      the job's tasks, one shard of them
    python3 -I ci_run.py ARCH BUNDLE OUT cases             the committed verifier cases, against the real bundle
    python3 -I ci_run.py ARCH OLD NEW compare              the records of two runs of all modes: is every decode the same?
    python3 -I ci_run.py ARCH BUNDLE OUT MODE[,MODE] [demo_task.py options]     chosen modes, not verified

One CPU, the address-space cap of a slot (peak_ram_mib + 256 MiB). Every 20 ms it adds up the resident memory of the
task and all its children, and notes the largest address space of any one process.
"""
import json, os, re, resource, subprocess, sys, time
sys.dont_write_bytecode = True
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import modes, record

def peak_mib(arch, mode):
    """The job file's limit; before anything was measured, one that is surely large enough."""
    if not (HERE / "evidence.tsv").is_file():
        return 448
    import gen_job
    own = {m: gen_job.limits(arch, m, gen_job.evidence())[0] for m in modes.MODES}
    return own[mode] if arch == "x86" else max(own.values())          # an arm64 job file has one limit for all its tasks


def family(pid):
    kids = {}
    for d in filter(str.isdigit, os.listdir("/proc")):
        try:
            stat = Path(f"/proc/{d}/stat").read_text()
            kids.setdefault(int(stat[stat.rindex(")") + 2:].split()[1]), []).append(int(d))
        except (OSError, ValueError):
            pass
    out = [pid]
    for p in out:
        out += kids.get(p, [])
    return out


def watch(cmd, cwd, log, cap_mib, work):
    """(exit, wall seconds, peak resident MiB of all, peak address space MiB of one, peak MiB of files in work)"""
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MALLOC_ARENA_MAX="2")       # as the workers do

    def limits():
        os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
        resource.setrlimit(resource.RLIMIT_AS, (cap_mib << 20,) * 2)
    began, rss, space, files = time.monotonic(), 0, 0, 0
    with open(log, "wb") as f:
        p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=f, stderr=f, env=env, preexec_fn=limits)
        while p.poll() is None:
            total = 0
            for pid in family(p.pid):
                try:                                          # a process can end while it is read
                    total += int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
                    space = max(space, *(int(l.split()[1]) << 10 for l in Path(f"/proc/{pid}/status").read_text().splitlines()
                                         if l.startswith("VmPeak")), 0)
                except (OSError, ValueError, IndexError, TypeError):
                    pass
            rss, held = max(rss, total), 0
            for f_ in work.rglob("*"):
                try:
                    held += f_.stat().st_size
                except OSError:
                    pass
            files = max(files, held)
            time.sleep(0.02)
    return p.returncode, time.monotonic() - began, rss / 2**20, space / 2**20, files / 2**20


def cases(arch, bundle):
    failed, folder = 0, HERE.parent / ("recording-decode-" + arch) / "qualify"
    for c in json.loads((folder / "cases.json").read_text()):
        r = subprocess.run(["python3", "-I", "verify_decode.py", "--task-id", c["task"], "--mode", c["task"].split("/")[1], "--seed", "1",
                            "--attempt-dir", str(folder / c["name"]), "--exit", str(c["exit"]), "--smoke", "decode/C3200S/s1"],
                           cwd=bundle, capture_output=True, text=True)
        good = (r.returncode == 0) == (c["expect"] == "accept")
        failed |= not good
        print("CASE", "ok" if good else "::error::WRONG VERDICT", c["name"], (r.stdout + r.stderr).strip(), flush=True)
    return failed


def compare(old, new):
    """Every line of the 198 records and the 99 demo.json, but for processor time, memory and how long a decode took.
    When a serial receiver notices the end of a burst depends on the run, also with the same code: that is printed as a
    note, and only what is left counts as a difference."""
    def lines(path):
        return [re.sub(r"\b(decoded in|decode) [\d.]+ s\b", r"\1 - s", line) for line in path.read_text().splitlines()
                if not line.startswith(("cpu_s ", "peak_mib "))]
    def no_end(line):
        line = re.sub(r"^end_s [\d.]+$", "end_s -", line)
        line = re.sub(r"ends at [\d.]+ s of input \((EOM|signal gone)\), [\d.]+ s long", "ends", line)
        return re.sub(r"-[\d.]+ s of input\)", "- s of input)", line)
    differ, ends, peaks = 0, 0, []
    for mode in modes.MODES:
        for name in ("clean.txt", "noisy.txt", "demo.json"):
            a, b = old / mode / name, new / mode / name
            if lines(a) != lines(b):
                same = [*map(no_end, lines(a))] == [*map(no_end, lines(b))]
                differ, ends = differ + (not same), ends + same
                odd = [(x[:200], y[:200]) for x, y in zip(lines(a), lines(b)) if x != y]
                print("NOTE only the end of a burst:" if same else "::error::", mode, name, len(lines(a)), "and", len(lines(b)), "lines,", len(odd), "differ:", odd[:4], flush=True)
            if name != "demo.json":
                f, g = record.read(a.read_text()), record.read(b.read_text())
                peaks.append((float(g["peak_mib"]) - float(f["peak_mib"]), mode, name, f["peak_mib"], g["peak_mib"], f["peak_source"], g["peak_source"]))
    print(f"COMPARE {len(modes.MODES)} modes, {differ} files differ, {ends} more only in when a burst ended")
    print("COMPARE peak_mib, new minus old: lowest", min(peaks), "highest", max(peaks))
    for way in sorted({p[5:] for p in peaks}):
        print("COMPARE peak_source", *way, sum(p[5:] == way for p in peaks))
    return int(differ > 0)


def main(argv):
    arch, bundle, out, which, *extra = argv
    bundle, out = Path(bundle).resolve(), Path(out).resolve()
    if which == "compare":
        return compare(bundle, out)
    if which == "cases":
        return cases(arch, bundle)
    if "/" in which:
        shard, shards = map(int, which.split("/"))
        chosen = modes.MODES[shard::shards]
    else:
        chosen = which.split(",")
    failed = 0
    for mode in chosen:
        task = f"decode/{mode}/s1"
        attempt, work = out / (mode + "".join(extra)), out / "work"
        attempt.mkdir(parents=True)
        base = ["--task-id", task, "--mode", mode, "--seed", "1", "--attempt-dir", str(attempt)]
        code, wall, rss, space, files = watch(["python3", "-I", "demo_task.py", *base, "--work-dir", str(work), *extra], bundle,
                                       attempt / "runner.log", peak_mib(arch, mode) + 256, work)
        subprocess.run(["rm", "-rf", str(work)])
        log = (attempt / "runner.log").read_text(errors="replace")
        if code == 0 and not extra and (bundle / "verify_decode.py").is_file():
            v = subprocess.run(["python3", "-I", "verify_decode.py", *base, "--exit", "0"], cwd=bundle, capture_output=True, text=True)
            code, log = v.returncode, log + v.stdout + v.stderr
        if code:
            failed = 1
            print(f"::error title={task}::exit {code} " + log[-1500:].replace("\n", "|"), flush=True)
            continue
        print(log.strip(), flush=True)
        for name in ("clean", "noisy"):
            facts = record.read((attempt / (name + ".txt")).read_text())
            c = record.counts(facts)
            print("EVIDENCE", arch, mode, name, facts["length_s"], round(wall, 1), round(rss, 1), round(space, 1), round(files, 1), facts["cpu_s"],
                  facts["peak_mib"], c["sent_bursts"], c["found"], c["sent"], c["wrong"], c["missing"], c["extra"], c["eom"],
                  sum(f.stat().st_size for f in attempt.iterdir()), sep="\t", flush=True)
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
