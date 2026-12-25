"""Offline checks of the upgrade check's plan, scorer and job files. No receiver runs.

  python3 -I test_upgrade.py            (from the repository checkout)
"""

import sys
import types
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import upgrade
from upgrade import KAT, NAMED, require

ROWS = upgrade.all_rows(upgrade.offline_rows())
BY = {r["replay_id"]: r for r in ROWS}


def plan_checks():
    upgrade.coverage(ROWS)                                     # the two CSV tables
    for lane in upgrade.LANES:
        todo = upgrade.assignments(ROWS, lane)
        ids = [t for t, _, _ in todo]
        require(len(ids) == len(set(ids)) and ids[0] == KAT, "task identities")
        for task, row, pairs in todo:
            require(pairs and len(pairs) == len(set(pairs)), "observations of " + task)
            require(upgrade.estimate(row, pairs, "arm64") < 1800, "a task is planned over 30 minutes: " + task)
            require(row["panel"] != "H", "panel H is not rebuilt offline")
            require(task == KAT or task.partition("-")[0] == row["id"], "task ID and row")
        # x86_64 is the cross-check: the same tasks with the same observations, for the inputs of
        # the named, locked, timing and cut-off groups and for no other input.
        full = {task: (row["id"], pairs) for task, row, pairs in todo}
        cut = upgrade.assignments(ROWS, lane, "x86_64")
        require(all(full[task] == (row["id"], pairs) for task, row, pairs in cut), "x86_64 is not a subset")
        want = {row["id"] for _, row, _ in todo[1:] if set(upgrade.groups(row)) & set(upgrade.X86_GROUPS)}
        require({row["id"] for _, row, _ in cut[1:]} == want and cut[0][0] == KAT, "x86_64 scope")
    # Each named case is seen by all six profiles and by the candidate, across the two lanes.
    for rid in NAMED:
        row = BY[rid]
        seen = set(upgrade.observations(row, "public")) | set(upgrade.observations(row, "reference"))
        require({p for p, _ in seen} == {"MF", "ML", "KF", "KL", "BF", "BL"}
                and {("MF", "cand"), ("ML", "cand"), ("MF", "stock"), ("ML", "stock")} <= seen, "named " + rid)
    # The known hang: no input of that base and simulator, and KL never on it.
    hang = [r for r in ROWS if (r.get("block_id"), r["sim"]) == upgrade.HANG]
    require(len(hang) == 2 and not any(upgrade.observations(r, lane) for r in hang for lane in upgrade.LANES),
            "the KL hang case is selected")
    forced = dict(hang[0], mode="2400S")                       # the guard, were the rule ever widened
    require(upgrade.groups(forced) == [], "hang guard")
    # Panels the README calls complete.
    count = Counter((r["panel"], r["stimulus"]) for r in ROWS
                    if upgrade.observations(r, "public") or upgrade.observations(r, "reference"))
    panel = Counter((r["panel"], r["stimulus"]) for r in ROWS)
    for key in (("V", "positive"), ("X", "positive"), ("L", "positive"), ("N", "truncated"), ("N", "null"),
                ("D", "positive"), ("S", "positive")):
        require(count[key] == panel[key] and count[key], f"panel {key} is not complete")
    require((panel["V", "positive"], panel["X", "positive"], panel["L", "positive"], panel["N", "truncated"],
             panel["N", "null"]) == (1920, 1920, 288, 360, 721), "panel sizes")
    # Split parts: both halves keep the whole input and its seed; the first half holds every
    # stock and study observation, the second every candidate one.
    for lane in upgrade.LANES:
        for row in upgrade.selected(ROWS, lane)[1:]:
            got = upgrade.parts(row, lane)
            require(sum((p for _, p in got), []) and sorted(sum((p for _, p in got), [])) ==
                    sorted(upgrade.observations(row, lane)), "parts lose an observation")
            if len(got) == 2:
                require(all(a not in ("cand", "off") and p not in ("BF", "BL") for p, a in got[0][1])
                        and all(a in ("cand", "off") or p in ("BF", "BL") for p, a in got[1][1]), "part order")


def scorer_checks():
    """Whatever a receiver reports, outcome() returns a record; only qualification raises."""
    fake = types.ModuleType("score")

    def evaluate(p, v, data, expected, row, frames):
        require(data.get("ok"), "refused evidence")
        return dict(payload_exact=True, mode="2400S", bytes=len(expected))

    fake.evaluate = evaluate
    sys.modules["score"] = fake
    import up_score

    row = dict(BY["V-Q543.kg7hf.m110d_chan"])
    cases = [
        ({"ok": 1, "markers": {}}, "scored", "none"),
        ({"ok": 1, "markers": {"file 2400 30": 1}}, "scored", "fallback"),            # ML, whole record
        ({"ok": 1, "markers": {"block 2400 30": 4, "file 2400 30": 1}}, "scored", "live"),
        ({"ok": 1, "markers": {"file 2400 30": 9, "block 75 4": 1}}, "scored", "live"),
        ({"ok": 1, "markers": {"fit 1 2": 1}}, "scored", "unexpected"),
        ({"ok": 1, "markers": "garbage"}, "scored", "unexpected"),
        ({"ok": 1}, "scored", "unexpected"),
        ({"markers": {"block 2400 30": 1}, "messages": [{"data": "00", "complete": True}]}, "unscored", "live"),
        ({"markers": {}, "messages": "x"}, "unscored", "none"),
        ({"failed": "TimeoutExpired: 900 s"}, "failed", None),
        ({"skipped": "task budget"}, "skipped", None),
        (None, "failed", None),
    ]
    for data, status, path in cases:
        for arm in upgrade.ORDER:
            out = up_score.outcome("ML", arm, data, b"x", row, 48000)
            require(out["status"] == status and (out["attribution"] or {}).get("path") == path,
                    f"outcome {data!r}: {out['status']} {out['attribution']}")
            require(set(out) == {"status", "reason", "score", "attribution", "lag", "delivered"}, "outcome fields")
    a = up_score.attribution("ML", "off", {"markers": {"block 2400 30": 2}})
    b = up_score.attribution("ML", "off", {"markers": {"block 150 1440": 2}})
    c = up_score.attribution("MF", "cand", {"markers": {"file 300 36": 1}})
    require(not a["in_scope"] and b["in_scope"] and b["modes"] == ["150L"] and c["path"] == "file"
            and c["modes"] == ["300S"] and c["in_scope"], "attribution scope")
    require(up_score.lag({"blocks": [[1, 0, 100, 150], [1, 1, 200, 900]]}) ==
            dict(first=50, last=700, max=700, records=2) and up_score.lag({"blocks": "x"}) is None, "lag")
    kat = dict(row, id=KAT)
    for data in ({"failed": "x"}, {"ok": 1, "markers": {}, "clock": dict(fallback=0, drops=0, settled=1)}):
        try:
            up_score.outcome("ML", "cand", data, b"x", kat, 48000)
        except ValueError:
            continue
        raise AssertionError("qualification accepted a failure or a missing trace")
    del sys.modules["score"]


def job_checks():
    sys.path.insert(0, str(HERE.parents[2] / "provision"))
    import general_job
    import up_package

    up_package.audit(None, None)
    for lane in upgrade.LANES:
        for arch, _, _ in up_package.ARCHES:
            name = up_package.job_name(lane, arch)
            spec = general_job.load((HERE.parent / name / "job.yaml").read_bytes())
            r = spec["resources"]
            require(r["peak_ram_mib"] <= 512 and r["min_available_mib"] <= 640 and r["timeout_seconds"] <= 3600
                    and r["cpus"] == 1 and spec.get("network") == "loopback", "resources " + name)
            require(bool(spec["build"].get("static_only")) == (arch == "x86_64"), "static_only " + name)
            require(("bin/reference" in spec["build"]["binaries"]) == (lane == "reference"), "lane boundary " + name)
            found = general_job.warnings(HERE.parent / name / "job.yaml", spec)
            require(not found, "loader warnings for %s: %s" % (name, found))


if __name__ == "__main__":
    plan_checks()
    scorer_checks()
    job_checks()
    print("upgrade check: plan, scorer and job files agree")
