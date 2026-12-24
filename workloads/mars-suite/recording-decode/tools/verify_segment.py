#!/usr/bin/env python3
"""The controller's check of one task. Standard library only. pack.py puts it at the bundle's root.

    python3 -I verify_segment.py --group GROUP --task-id ID --seed N --mode MODE --attempt-dir DIR --exit CODE

Group segment: decode.txt is a whole record of this task's own segment, made by the bundle's own receiver, and nothing
else came back. A record without a decoded burst is a result too. Group smoke: the synthetic recording that
demo_task.py made was decoded without an error. Exit 0 accepts.
"""
import argparse, hashlib, json, sys
sys.dont_write_bytecode = True
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
FROM_RUNNER = {"exit", "runner.log"}          # what the worker adds to an attempt


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for piece in iter(lambda: f.read(1 << 20), b""):
            h.update(piece)
    return h.hexdigest()


def check(a):
    import modes, record
    folder = Path(a.attempt_dir)
    here = {str(p.relative_to(folder)) for p in folder.rglob("*") if not p.is_dir()} - FROM_RUNNER
    if a.group == "smoke":
        want, name = {"clean.txt", "noisy.txt", "demo.json"}, "clean"
        meta = dict(receiver=modes.receiver(a.mode), mode=modes.tool_name(a.mode), known=modes.plan(a.mode, a.seed)["clean"]["known"])
    else:
        want, name = {"decode.txt"}, "seg-" + a.task_id.partition("/")[2]
        meta = json.loads((ROOT / "segments" / (name + ".json")).read_text())
    if a.exit != 0 or here != want:
        return f"exit {a.exit}, files {sorted(here)}"
    facts = record.read((folder / ("clean.txt" if a.group == "smoke" else "decode.txt")).read_text())
    expected = dict(task_id=a.task_id, segment=name, receiver_sha256=sha(ROOT / record.RECEIVERS[meta["receiver"]]),
                    modem_commit=(ROOT / "modem_commit.txt").read_text().strip(), expected_mode=meta["mode"] or "none",
                    known=meta["known"])
    if a.group != "smoke":
        expected["input_sha256"] = sha(ROOT / "segments" / (name + ".wav"))
    for key, value in expected.items():
        if facts[key] != value:
            return f"{key} is {facts[key]!r}, not {value!r}"
    if a.group == "smoke" and not record.exact(facts):
        return "the known signal was not decoded without an error"
    return None


def main(argv):
    p = argparse.ArgumentParser()
    p.add_argument("--group", required=True, choices=("segment", "smoke"))
    p.add_argument("--seed", required=True, type=int)
    p.add_argument("--exit", required=True, type=int)
    for name in ("--task-id", "--mode", "--attempt-dir"):
        p.add_argument(name, required=True)
    try:
        why = check(p.parse_args(argv))
    except Exception as e:                    # anything unreadable is not a result
        why = f"{type(e).__name__}: {e}"
    if why:
        print("rejected: " + why, file=sys.stderr)
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
