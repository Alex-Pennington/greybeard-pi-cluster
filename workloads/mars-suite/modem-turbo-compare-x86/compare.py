#!/usr/bin/env python3
"""The App C receiver before and after the fix of modem issue #62, from the accepted receipts. Standard library only.

Usage: python3 -I compare.py ACCEPTED_DIR [DIR ...]
Each DIR holds accepted receipts (*.zip). Every receipt is checked again with the verifier's rules (plan.py).
test:  per rate, over the seeds with both builds: runs, blocks, blocks lost and hard (lost, or more than 8 turbo rounds)
       by each build, blocks lost only by one of them (the same block of the same signal), and the receiver's CPU time.
short: per mode and channel: exact messages, payload bit error rate and CPU time of each build.
Every missing task is named. While one is missing or a receipt is refused there is no verdict and the exit is 1. With
all of them the verdict states, per rate and in total, which build lost fewer blocks and decoded more messages
exactly; it is a count, not a significance test, and it says nothing about MIL-STD pass lines. Exit 0.
"""
import sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import plan as P

FILES = ("record.json", "trials.jsonl", "task.json", "exit")


def receipts(folders):
    """(name, {file: text}) for every ZIP; a ZIP that cannot be read gives None for its files."""
    for folder in map(Path, folders):
        if not folder.is_dir():
            raise SystemExit(f"{folder}: not a directory")
        for f in sorted(folder.glob("*.zip")):
            try:
                with zipfile.ZipFile(f) as z:
                    names = set(z.namelist())
                    yield str(f), {n: z.read("attempt/" + n).decode() for n in FILES if "attempt/" + n in names}
            except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                yield str(f), None


def collect(folders):
    """-> ({task: counts}, [refusals])."""
    plan, got, raw, refused = P.tasks(), {}, {}, []
    for name, files in receipts(folders):
        try:
            P.need(files is not None, "not a readable receipt")
            P.need("task.json" in files, "no task.json: not a receipt of this job")
            task = P.load(files["task.json"], "task.json").get("task")
            P.need(isinstance(task, str) and task in plan, f"task {task!r} is not in tasks.tsv")
            counts = P.check(plan[task], files)
            same = {k: v for k, v in counts.items() if k != "cpu"}
            P.need(task not in raw or raw[task] == same, f"{task}: a second receipt with other counts")
            raw[task] = same
            got.setdefault(task, counts)
        except (P.Reject, KeyError, TypeError, ValueError, AttributeError) as e:
            refused.append(f"{name}: {e}")
    return got, refused


def pairs(got, kind):
    """{class: [(old counts or None, new counts or None)]} in plan order."""
    out = {}
    for t in P.tasks().values():
        if t["set"] == kind and t["build"] == "old":
            base = t["task"][:-len("old")]
            out.setdefault(t["class"], []).append((got.get(base + "old"), got.get(base + "new")))
    return out


def test_row(both):
    """The sums over the signals decoded by both builds."""
    s = dict(runs=len(both), blocks=0, lost_old=0, lost_new=0, hard_old=0, hard_new=0, only_old=0, only_new=0, cpu_old=0.0, cpu_new=0.0)
    for o, n in both:
        s["blocks"] += len(o["lost"])
        for k, r in (("old", o), ("new", n)):
            s["lost_" + k] += sum(r["lost"])
            s["hard_" + k] += sum(r["hard"])
            s["cpu_" + k] += r["cpu"]
        s["only_old"] += sum(a and not b for a, b in zip(o["lost"], n["lost"], strict=True))
        s["only_new"] += sum(b and not a for a, b in zip(o["lost"], n["lost"], strict=True))
    return s


def better(old, new, what, more=False):
    if old == new:
        return f"both builds {what} {old}"
    return f"{'new' if (new > old) == more else 'old'} is better: {what} {old} old, {new} new"


def report(got, refused):
    """-> (text, complete)."""
    plan, lines = P.tasks(), []
    missing = [t for t in plan if t not in got]
    complete = not missing and not refused
    test, short = pairs(got, "test"), pairs(got, "short")
    head = ("rate", "runs", "blocks", "lost old", "lost new", "hard old", "hard new", "only old", "only new", "CPU s old", "CPU s new")
    form = "{:<8}" + "{:>10}" * (len(head) - 1)
    lines += ["test: blocks of the signals decoded by both builds. lost: a wrong or missing payload bit; hard: lost or more than "
              f"{P.HARD_ROUNDS} turbo rounds; only: lost by that build and not by the other.", form.format(*head)]
    total = []
    for name, signals in [*test.items(), ("total", None)]:
        both = total if signals is None else [p for p in signals if None not in p]
        s = test_row(both)
        if signals is not None:
            total += both
        planned = sum(map(len, test.values())) if signals is None else len(signals)
        row = [name, f"{s['runs']}/{planned}", *(s[k] for k in ("blocks", "lost_old", "lost_new", "hard_old", "hard_new", "only_old", "only_new")),
               f"{s['cpu_old']:.0f}", f"{s['cpu_new']:.0f}"]
        lines.append(form.format(*row))
    head = ("mode-channel", "exact old", "exact new", "BER old", "BER new", "CPU s old", "CPU s new")
    form = "{:<16}" + "{:>11}" * (len(head) - 1)
    lines += ["", "short: exact messages, payload bit error rate.", form.format(*head)]
    for name, [(o, n)] in short.items():
        cells = [[f"{r['exact']}/{r['trials']}", f"{r['ber']:.2e}", f"{r['cpu']:.0f}"] if r else ["missing"] * 3 for r in (o, n)]
        lines.append(form.format(name, *(c[i] for i in range(3) for c in cells)))
    lines.append("")
    lines += [f"MISSING {t}" for t in missing] + [f"REFUSED {r}" for r in refused]
    if not complete:
        lines.append(f"NO VERDICT: {len(missing)} of {len(plan)} tasks missing, {len(refused)} receipts refused.")
        return "\n".join(lines), False
    lines.append(f"VERDICT, all {len(plan)} tasks:")
    for name, signals in [*test.items(), ("test total", total)]:
        s = test_row(signals)
        lines.append(f"  {name}: {better(s['lost_old'], s['lost_new'], 'lost blocks')} of {s['blocks']}")
    exact = [sum(p[i]["exact"] for [p] in short.values()) for i in (0, 1)]
    lines.append(f"  short total: {better(*exact, 'exact messages', more=True)} of {sum(p[0]['trials'] for [p] in short.values())}")
    return "\n".join(lines), True


def main(argv):
    if not argv:
        sys.exit(__doc__)
    text, complete = report(*collect(argv))
    print(text)
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
