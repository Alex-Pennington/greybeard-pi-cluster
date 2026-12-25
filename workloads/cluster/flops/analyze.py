#!/usr/bin/env python3
"""Print the flops comparison from the returned receipts. Standard library only.

    python3 -I analyze.py [--pi-boards 80] [--pi-tasks 1] [--x86-slots MODEL=N ...] [--names] DIR [DIR ...]

DIR holds accepted receipts (*.zip, the requests' accepted/ folders, both jobs together) or unpacked attempts
(any flops.json below it). Tasks are grouped by architecture and CPU model, as each task read it.

A task's figure for a kernel is its best repeat: counted operations over the shortest time. A group's figure is
the median over its tasks. Tables:
  1  per group and variant: median single-core rate per kernel, the range over tasks, the repeat-to-repeat
     variation inside a task (cv), and how many tasks and workers it rests on
  2  each x86 group over each arm64 group, per kernel
  3  tuned over portable, per group
  4  the whole cluster, per kernel: group rate x slots, summed. --pi-boards and --pi-tasks set the slots of every
     arm64 group (shared by the workers seen, when the boards report more than one model); --x86-slots MODEL=N
     those of the x86 groups whose CPU model contains MODEL (repeat it per model). An x86 group with no such
     option gets the number of slots that returned a receipt.
Worker names are private to the controller and are not printed; --names prints the x86 host labels.
"""
import argparse, io, json, re, statistics, sys, zipfile
from pathlib import Path

KERNELS = [("lu_d_1000", "LU solve, double, n 1000"), ("lu_d_100", "LU solve, double, n 100"),
           ("fir_cf_64", "FIR, complex single, 64 taps"), ("chol_cd_33", "Cholesky solve, complex double, n 33"),
           ("fft_cf_1024", "FFT, complex single, 1024"), ("fft_cd_1024", "FFT, complex double, 1024"),
           ("fft_cf_65536", "FFT, complex single, 65536"), ("fft_cd_65536", "FFT, complex double, 65536"),
           ("trans_d", "sin cos exp atan2, double"), ("trans_f", "sin cos exp atan2, single"),
           ("triad_d", "STREAM triad, 96 MiB")]
UNITS = {"flops": ("GFLOPS", 1e9), "calls": ("Mcalls/s", 1e6), "bytes": ("MB/s", 1e6)}
VARIANTS = ("portable", "tuned")


def read(paths):
    """[(worker name or None, flops.json)] of every receipt or attempt below the paths."""
    out = []
    for base in map(Path, paths):
        for f in sorted(base.rglob("*.zip")) if base.is_dir() else [base]:
            with zipfile.ZipFile(io.BytesIO(f.read_bytes())) as z:
                if "attempt/flops.json" in z.namelist():
                    out.append((json.loads(z.read("metrics.json")).get("name"), json.loads(z.read("attempt/flops.json"))))
        for f in sorted(base.rglob("flops.json")) if base.is_dir() else []:
            out.append((None, json.loads(f.read_text())))
    return out


def group_of(t):
    host = t["host"]
    model = host.get("cpu_model") or "unnamed CPU"
    if host.get("board_model"):
        model = "%s, %s" % (host["board_model"], model)
    return host["machine"], model


def groups(rows):
    """{(machine, model): {variant: [(worker, task)]}} of the measured tasks, and the count of the others."""
    out, skipped = {}, 0
    for worker, t in rows:
        if t.get("outcome") != "measured":
            skipped += 1
            continue
        out.setdefault(group_of(t), {}).setdefault(t["variant"], []).append((worker, t))
    return out, skipped


def rates(tasks, kernel):
    return [k["rate_best"] for _, t in tasks for k in t["kernels"] if k["name"] == kernel]


def figure(tasks, kernel):
    """The group's single-core figure: the median over tasks of each task's best repeat. None without tasks."""
    values = rates(tasks, kernel)
    return statistics.median(values) if values else None


def unit(tasks, kernel):
    return next(UNITS[k["unit"]] for _, t in tasks for k in t["kernels"] if k["name"] == kernel)


def geomean(values):
    return statistics.geometric_mean(values) if values else None


def flops_kernels(tasks):
    return [name for name, _ in KERNELS if rates(tasks, name) and unit(tasks, name)[0] == "GFLOPS"]


def seen(tasks):
    """How many workers a group's tasks ran on; the tasks themselves when the receipts name none."""
    return len({w for w, _ in tasks if w}) or len(tasks)


def slots(key, tasks, share, a):
    """(slots, how they were set) of one group in the cluster total. share is the group's part of the boards:
    1 unless the boards report more than one model, then by the workers seen of each."""
    machine, model = key
    if machine == "aarch64":
        boards = round(a.pi_boards * share)
        return boards * a.pi_tasks, "%d boards x %d" % (boards, a.pi_tasks)
    for want, n in a.x86_slots:
        if want.lower() in model.lower():
            return n, "given"
    return len({w for w, _ in tasks if w}), "slots that returned a receipt"


def fmt(v, digits=3):
    return "-" if v is None else "%.*f" % (digits, v)


def label(key, names, a):
    machine, model = key
    return "%s (%s)" % (model, machine) + ("" if not a.names or not names else ", " + ", ".join(sorted(names)))


def main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pi-boards", type=int, default=80)
    p.add_argument("--pi-tasks", type=int, default=1, help="tasks at once on one board")
    p.add_argument("--x86-slots", action="append", default=[], metavar="MODEL=N")
    p.add_argument("--names", action="store_true")
    p.add_argument("dirs", nargs="+")
    a = p.parse_args(argv)
    a.x86_slots = [(m, int(n)) for m, n in (s.rsplit("=", 1) for s in a.x86_slots)]
    found, skipped = groups(read(a.dirs))
    if not found:
        sys.exit("no measured flops.json found")
    keys = sorted(found)
    hosts = {k: {re.sub(r"\.\d+$", "", w) for v in found[k].values() for w, _ in v if w and k[0] != "aarch64"} for k in keys}

    print("# flops: single-core floating-point rates\n")
    if skipped:
        print("%d tasks measured nothing (a tuned task on a CPU without the build's instruction set).\n" % skipped)
    for key in keys:
        for variant in VARIANTS:
            tasks = found[key].get(variant, [])
            if not tasks:
                continue
            workers = len({w for w, _ in tasks if w})
            temps = [t["host"][f] / 1000 for _, t in tasks for f in ("temp_mc_before", "temp_mc_after") if t["host"].get(f) is not None]
            loads = [t["host"]["load1_before"] for _, t in tasks if t["host"].get("load1_before") is not None]
            print("## %s, %s\n" % (label(key, hosts[key], a), variant))
            print("%d tasks on %s. Build: %s, `%s`. Temperature %s, load before %s.\n" % (
                len(tasks), "%d workers" % workers if workers else "an unnamed worker",
                tasks[0][1]["build"]["compiler"], tasks[0][1]["build"]["flags"],
                "%.0f to %.0f C" % (min(temps), max(temps)) if temps else "unreadable",
                "%.1f to %.1f" % (min(loads), max(loads)) if loads else "unreadable"))
            print("| Kernel | Unit | median | lowest task | highest task | cv in a task |\n|---|---|---:|---:|---:|---:|")
            for name, text in KERNELS:
                values = rates(tasks, name)
                if not values:
                    continue
                what, scale = unit(tasks, name)
                cvs = [k["cv"] for _, t in tasks for k in t["kernels"] if k["name"] == name]
                print("| %s | %s | %s | %s | %s | %.1f %% |" % (text, what, fmt(statistics.median(values) / scale),
                      fmt(min(values) / scale), fmt(max(values) / scale), 100 * statistics.median(cvs)))
            print()

    arm = [k for k in keys if k[0] == "aarch64"]
    x86 = [k for k in keys if k[0] != "aarch64"]
    for variant in VARIANTS:
        pairs = [(x, r) for x in x86 for r in arm if found[x].get(variant) and found[r].get(variant)]
        if not pairs:
            continue
        print("## x86 over ARM, %s: how many Pi cores one x86 core is worth\n" % variant)
        print("| Kernel | " + " | ".join("%s / %s" % (x[1], r[1]) for x, r in pairs) + " |\n|---|" + "---:|" * len(pairs))
        for name, text in KERNELS:
            cells = [(figure(found[x][variant], name), figure(found[r][variant], name)) for x, r in pairs]
            print("| %s | " % text + " | ".join(fmt(n / d, 2) if n and d else "-" for n, d in cells) + " |")
        means = []
        for x, r in pairs:
            both = [n for n in flops_kernels(found[x][variant]) if rates(found[r][variant], n)]
            means.append(geomean([figure(found[x][variant], n) / figure(found[r][variant], n) for n in both]))
        print("| geometric mean of the FLOPS kernels | " + " | ".join(fmt(m, 2) for m in means) + " |\n")

    both = [k for k in keys if all(found[k].get(v) for v in VARIANTS)]
    if both:
        print("## Tuned over portable\n")
        print("| Kernel | " + " | ".join(k[1] for k in both) + " |\n|---|" + "---:|" * len(both))
        for name, text in KERNELS:
            cells = [(figure(found[k]["tuned"], name), figure(found[k]["portable"], name)) for k in both]
            print("| %s | " % text + " | ".join(fmt(n / d, 2) if n and d else "-" for n, d in cells) + " |")
        print()

    for variant in VARIANTS:
        used = [k for k in keys if found[k].get(variant)]
        if not used:
            continue
        boards = sum(seen(found[k][variant]) for k in used if k[0] == "aarch64")
        counts = {k: slots(k, found[k][variant], seen(found[k][variant]) / boards if boards else 0, a) for k in used}
        print("## Whole cluster, %s: single-core rate x slots\n" % variant)
        print("Slots: " + "; ".join("%s %d (%s)" % (k[1], *counts[k]) for k in used) + ".\n")
        print("| Kernel | Unit | " + " | ".join(k[1] for k in used) + " | ARM total | x86 total | all |\n|---|---|" + "---:|" * (len(used) + 3))
        for name, text in KERNELS:
            if not any(rates(found[k][variant], name) for k in used):
                continue
            what, scale = next(unit(found[k][variant], name) for k in used if rates(found[k][variant], name))
            part = {k: (figure(found[k][variant], name) or 0.0) * counts[k][0] / scale for k in used}
            arm_sum, x86_sum = (sum(v for k, v in part.items() if (k[0] == "aarch64") == pi) for pi in (True, False))
            print("| %s | %s | " % (text, what) + " | ".join(fmt(part[k], 1) for k in used)
                  + " | %s | %s | %s |" % (fmt(arm_sum, 1), fmt(x86_sum, 1), fmt(arm_sum + x86_sum, 1)))
        print()

    print("""## What these numbers say

- They are rates of one CPU on small fixed kernels with counted operations. The ratio of two groups on a kernel
  says how many tasks of that shape one core does while the other does one. Pick the kernel nearest the work.
- A board runs one task with its other cores idle; an x86 host runs one task per slot, so an x86 figure already
  holds what its neighbours cost it, and how many neighbours were running is the scheduler's choice.
- The cluster total is a sum of single-core rates, not a measurement. More than one task on a board shares the
  board's memory and its memory bandwidth: use the triad row, not the FLOPS rows, to judge a larger --pi-tasks.
- They do not predict the speed of a modem on a station computer, or of any program on a machine that is not in
  the table. Cluster timing sizes cluster work only.""")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
