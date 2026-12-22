#!/usr/bin/env python3
"""Write a replacement job's verified.tsv from the first job's accepted receipts. Standard library only.

Usage: python3 -I gen_verified.py --job JOB_DIR ACCEPTED_DIR
ACCEPTED_DIR is the first job's jobs/*/accepted directory, read only. JOB_DIR is the replacement job: the file written
is JOB_DIR/verified.tsv, one line per receipt: task ID, the record's received_sha256, the memory limit it carries.
Each receipt is checked with verify_full.py's record rules against the FIRST job's limits (limits.tsv beside this
file), its exit status against its result, and the smoke task against its known answer. One receipt that fails a
rule, or a second receipt of one task, stops the script and nothing is written.
"""
import json, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits as L
import verify_full as V


def receipt(path):
    """-> (task ID, received_sha256, peak_ram_mib) of one accepted receipt."""
    with zipfile.ZipFile(path) as z:
        task_id = json.loads(z.read("metrics.json"))["task"]
        names = [n for n in z.namelist() if n.startswith("attempt/records/")]
        V.need(len(names) == 1, f"receipt holds {len(names)} records, not one")
        code = z.read("attempt/exit").decode().strip()
        r = V.load_record(z.read(names[0]).decode())
    lim = V.load_limits().get(task_id.removeprefix("conformance/"))
    V.need(task_id.startswith("conformance/") and lim is not None, f"task {task_id!r} is not in limits.tsv")
    row, rx_path, seed = lim["row"], lim["rx_path"], int(lim["seed"])
    name = V.record_name(row, rx_path, seed, int(lim["segment"]))
    V.need(names == ["attempt/records/" + name], f"{task_id}: record {names[0]!r} is not {name}")
    V.check_record(r, row, rx_path, seed, lim)
    V.need(code == ("0" if r["result"] == "pass" else "1"), f"{task_id}: exit {code!r} does not match result {r['result']}")
    if task_id == V.SMOKE_TASK:
        for k, v in V.SMOKE_ANSWER.items():
            V.need(r[k] == v, f"smoke {k} {r[k]!r} is not the known answer {v!r}")
    return task_id, r["received_sha256"], lim["peak_ram_mib"]


def main(argv):
    job, args = L.job_argument(argv)
    if job == HERE or len(args) != 1:
        sys.exit(__doc__)
    found = {}
    files = sorted(Path(args[0]).iterdir())
    for f in files:
        try:
            task_id, sha, mib = receipt(f)
            V.need(task_id not in found, f"second receipt of {task_id}")
        except (V.Reject, OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as e:
            sys.exit(f"refused {f}: {e}")
        found[task_id] = (sha, mib)
    lines = ["\t".join(L.VERIFIED)]
    for key in L.read_limits():                                      # plan order
        task_id = "conformance/" + key
        if task_id in found:
            lines.append("\t".join((task_id, *found[task_id])))
    (job / "verified.tsv").write_text("\n".join(lines) + "\n")
    print(f"wrote {job / 'verified.tsv'}: {len(found)} tasks from {len(files)} receipts, 0 refused")


if __name__ == "__main__":
    main(sys.argv[1:])
