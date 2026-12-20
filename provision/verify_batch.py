"""Controller-side independent checks. All raw records stay in the run directory."""
from collections import Counter
import json
import math

from power_window import power_ok
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reference"))
import pilot  # noqa: E402


def demand(ok, error):
    if not ok:
        raise ValueError(error)


def verify(folder):
    selected = (folder / "selected").read_text().splitlines()
    health = Path((folder / "health").read_text().strip())
    raw = {p.stem: json.loads(p.read_bytes()) for p in folder.glob("*.json")}
    demand(1 <= len(selected) <= 64 and sorted(raw) == selected, "Check worker count")
    tasks = list(pilot.tasks())
    totals = Counter()
    receipts, starts, ends, temps, boots = {}, [], [], [], set()
    manifest = raw[selected[0]]["manifest"]
    digest = pilot.digest(pilot.canonical(manifest))
    for rank, name in enumerate(selected):
        rec = raw[name]
        seen = json.loads((health / (name + ".json")).read_bytes())
        boots.add(seen["boot"])
        expected = dict(tasks=tasks, code_sha256=pilot.build(), python=seen["python"])
        demand(pilot.canonical(rec["manifest"]) == pilot.canonical(expected)
               and rec["manifest"] == manifest, "Source, runtime or manifest mismatch")
        ids = list(range(rank, 64, len(selected)))
        demand(len(rec["rows"]) == len(ids) and len(rec["samples"]) == len(ids) + 1,
               "Incomplete task assignment or telemetry")
        for sample in rec["samples"]:
            demand(power_ok(sample) and 0 < sample["temp"] < 75000
                   and sample["available"] > 131072, "Health check failed")
            temps.append(sample["temp"])
        starts.append(rec["samples"][0]["utc"])
        ends.append(rec["samples"][-1]["utc"])
        for index, (i, row) in enumerate(zip(ids, rec["rows"])):
            task = tasks[i]
            demand(row.get("hw_class") == "pi4" and row.get("arch") == "aarch64",
                   "Result hardware class mismatch")
            demand(row["host"] == name and seen["name"] == name
                   and seen["boot"] == row["boot"] and row["model"] == seen["model"]
                   and row["flags"] == [s["flags"] for s in rec["samples"][index:index+2]], "Host or health mismatch")
            demand(pilot.canonical(row["task"]) == pilot.canonical(task)
                   and row["manifest"] == digest and type(row["errors"]) is int
                   and 0 <= row["errors"] <= task["bits"] and 0 < row["seconds"] < 125
                   and row["rss_KiB"] > 0, "Invalid task result")
            totals[task["eb_n0_db"]] += row["errors"]
            receipts[i] = row
    streams = {s for task in tasks for s in task["streams"].values()}
    demand(len(boots) == len(selected) and len(streams) == 128
           and sorted(receipts) == list(range(64)), "Missing or duplicate results")
    for task in tasks[::16]:
        n, p = 16 * task["bits"], pilot.expected(task)
        demand(abs(totals[task["eb_n0_db"]] - n*p) <= 6*math.sqrt(n*p*(1-p)), "Control failed")
    accepted = folder / "accepted"
    accepted.mkdir(mode=0o700, exist_ok=True)
    for i, row in receipts.items():
        pilot.publish(accepted / f"{i}.json", row)
    (accepted / "manifest.json").write_bytes(pilot.canonical(manifest))
    demand(len(list(accepted.iterdir())) == 65, "Unexpected accepted files")
    elapsed = float((folder / "finish").read_text()) - float((folder / "start").read_text())
    result = dict(workers=len(selected), tasks=len(receipts), streams=len(streams),
                  bits=sum(t["bits"] for t in tasks), errors=[totals[k] for k in (None, 0, 3, 6)],
                  peak_c=max(temps)/1000, peak_kib=max(row["rss_KiB"] for row in receipts.values()),
                  worker_window_s=round(max(ends)-min(starts), 3),
                  dispatch_elapsed_s=round(elapsed, 3), verified=True,
                  # Grouped by class like the synthetic campaign. The 64-task pilot is Pi-only.
                  classes={"pi4": dict(arch="aarch64", workers=len(selected), tasks=len(receipts))})
    (folder / "summary").write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    print(json.dumps(verify(Path(sys.argv[1]))))
