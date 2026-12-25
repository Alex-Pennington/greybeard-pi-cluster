"""Plan, merge and verifier tests. Pure Python: no receiver is run. python3 -B -m unittest discover -s ."""
import json, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import appc_gate_lib as G
import merge

TABLE = G.costs()


def trials(plan, name):
    out = []
    for task in plan.values():
        for i in task["items"]:
            if i["set"] == name:
                out += [(i["mode"], i["channel"], i["snr"], i["seed"] + t) for t in range(i["trials"])]
    return out


class Plan(unittest.TestCase):
    def test_every_planned_trial_exactly_once(self):
        want = dict(calib=13200, heldout1=20000, calib_other=26400, heldout3=20000, heldout4=81000)
        for job, names in G.JOB_SETS.items():
            plan = G.plan(job, TABLE)
            for name in names:
                if name in want:
                    got = trials(plan, name)
                    self.assertEqual(len(got), want[name], name)
                    self.assertEqual(len(set(got)), len(got), name)

    def test_job1_never_uses_job2_seeds(self):
        for task in G.plan("gate1", TABLE).values():
            for i in task["items"]:
                first, last = i["seed"], i["seed"] + i.get("trials", 1) - 1
                for lo, hi in ((300001, 300100), (400001, 400100)):
                    self.assertFalse(first <= hi and last >= lo, i)

    def test_tasks_are_within_the_limit(self):
        for job in G.JOB_SETS:
            for name, task in G.plan(job, TABLE).items():
                self.assertLessEqual(sum(G.projected(i, TABLE) for i in task["items"]), 2100, name)

    def test_timing_grid(self):
        self.assertEqual(len(G.timing_items()), 960)


def record(item, seed, **kw):
    r = dict(rec=1, mode=item["mode"], channel=item["channel"], snr=item["snr"], seed=seed, exact=1, eom=1, min_snr=20.0,
             max_raw=0.001, max_soft=0.0001, pass2=1, probe_err=0, probes=20, blocks=2, clean=1, variant=0, settled=1)
    r.update(kw)
    return json.dumps(r, separators=(",", ":"))


def row(item, records, **kw):
    rs = [json.loads(l) for l in records]
    exact = [r for r in rs if r["exact"]]
    n = item["trials"]
    p = dict(mode=item["mode"], channel=item["channel"], snr_db=item["snr"], trials=n, detected=len(rs), mode_ok=len(rs),
             exact=len(exact), clean=sum(r["clean"] for r in rs), clean_exact=sum(r["clean"] for r in exact),
             wrong_pass=sum(r["clean"] for r in rs if not r["exact"]))
    ber = kw.pop("ber", 0.0)
    worst = max([r["max_raw"] for r in exact], default=0.0)
    best = min([r["max_raw"] for r in rs if not r["exact"]] + [1.0])
    line = ('{"mode":"%s","channel":"%s","snr_db":%d,"trials":%d,"detected":%d,"mode_ok":%d,"exact":%d,"clean":%d,'
            '"clean_exact":%d,"wrong_pass":%d,"exact_per_1000":%.1f,"wrong_pass_per_1000":%.1f,"payload_ber":%.2e,'
            '"worst_raw_ber_exact":%.4f,"best_raw_ber_failed":%.4f,"seeds":"%d-%d"}') % (
        *(p[k] for k in ("mode", "channel", "snr_db", "trials", "detected", "mode_ok", "exact", "clean", "clean_exact",
                         "wrong_pass")), 1000 * p["exact"] / n, 1000 * p["wrong_pass"] / n, ber, worst, best,
        item["seed"], item["seed"] + n - 1)
    return dict(item=item, point=line, records="".join(l + "\n" for l in records), cpu_s=1.0, wall_s=1.0, peak_kib=1,
                floor_kib=1)


POINT = dict(set="calib", channel="poor", mode="3200S", snr=9, seed=1, trials=6)


class Merge(unittest.TestCase):
    def test_split_sums_like_one_run(self):
        records = [record(POINT, s, exact=s % 3 > 0, clean=int(s == 3), max_raw=s / 1000) for s in range(1, 7) if s != 5]
        records = [l.replace('"exact":true', '"exact":1').replace('"exact":false', '"exact":0') for l in records]
        whole = row(POINT, records)
        parts = []
        for first, n in ((1, 3), (4, 3)):
            item = dict(POINT, seed=first, trials=n)
            parts.append((item, row(item, [l for l in records if first <= json.loads(l)["seed"] < first + n])))
        self.assertEqual(merge.point_line(POINT, parts)[0], whole["point"])

    def test_payload_length_is_about_one_and_a_half_blocks(self):
        for seed in (1, 100001, 2**40):
            self.assertTrue(int(0.8 * 644) <= merge.payload_length("3200S", seed) <= 644 * 1.2)

    def fake(self, drop=None, double=False):
        plan = {G.SMOKE: dict(kind="smoke", items=[G.SMOKE_SIM])}
        points = G.sim_points("repeat")
        plan["repeat/0000"] = dict(kind="sim", items=points)
        rows = [row(p, [record(p, p["seed"] + t) for t in range(p["trials"]) if (p, t) != (points[0], drop)]) for p in points]
        if drop is not None:     # the point line still says all trials were detected
            rows[0] = dict(rows[0], point=row(points[0], [record(points[0], points[0]["seed"] + t) for t in range(100)])["point"])
        got = {G.SMOKE: dict(items=[row(G.SMOKE_SIM, [record(G.SMOKE_SIM, 900001)])]), "repeat/0000": dict(items=rows)}
        return merge.sets(plan, got)["repeat"]

    def test_rebuild(self):
        records, lines, approx = merge.rebuild("repeat", self.fake())
        self.assertEqual((len(records), len(lines), approx), (800, 8, []))

    def test_missing_record_fails(self):
        with self.assertRaises(merge.MergeError):
            merge.rebuild("repeat", self.fake(drop=5))

    def test_missing_part_fails(self):
        points = self.fake()
        points.pop(next(iter(points)))
        with self.assertRaises(merge.MergeError):
            merge.rebuild("repeat", points)

    def test_tasks_missing_doubled_extra(self):
        plan = {"a": dict(items=[1])}
        good = dict(task_id="a", plan_sha256="x", items=[dict(item=1)])
        self.assertEqual(list(merge.collect(plan, [good], "x")), ["a"])
        for bad in ([], [good, good], [good, dict(good, task_id="b")]):
            with self.assertRaises(merge.MergeError):
                merge.collect(plan, bad, "x")

    def test_mismatch_with_the_reference_is_reported(self):
        line = record(POINT, 1)
        n, differ = merge.compare([line], [], [line])
        self.assertEqual((n, differ), (1, []))
        _, differ = merge.compare([record(POINT, 1, exact=0)], [], [line])
        self.assertEqual(len(differ), 1)


class Verify(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=HERE))
        self.addCleanup(shutil.rmtree, self.dir)
        for name in ("appc_gate_lib.py", "verify_gate.py", "modem_commit.txt"):
            shutil.copy(HERE / name, self.dir / name)
        (self.dir / "build").mkdir()
        for name in ("appc_sim", "appc_tx", "appc_rx"):
            (self.dir / "build" / name).write_bytes(name.encode())
        plan = {"calib/0000": dict(kind="sim", items=[POINT])}
        (self.dir / "plan.json").write_bytes(G.encode(plan))

    def attempt(self, change=lambda r: None):
        records = [record(POINT, 1), record(POINT, 2, exact=0, clean=1)]           # one miss, one wrong pass
        r = dict(schema=G.SCHEMA, task_id="calib/0000", seed=1, modem_commit=(HERE / "modem_commit.txt").read_text().strip(),
                 plan_sha256=G.sha((self.dir / "plan.json").read_bytes()),
                 binaries={k: G.sha(k.encode()) for k in ("appc_sim", "appc_tx", "appc_rx")},
                 items=[{k: v for k, v in row(POINT, records, ber=0.01).items()}], host={}, task_wall_s=1.0, peak_bound_kib=1)
        change(r)
        a = self.dir / "attempt"
        shutil.rmtree(a, ignore_errors=True)
        a.mkdir()
        data = G.encode(r)
        (a / "result.json").write_bytes(data)
        (a / "receipt.sha256").write_text(G.sha(data) + "\n")
        return subprocess.run([sys.executable, "-I", str(self.dir / "verify_gate.py"), "--task-id", "calib/0000", "--seed", "1",
                               "--attempt-dir", str(a), "--exit", "0"], capture_output=True).returncode

    def test_a_valid_miss_and_wrong_pass_are_accepted(self):
        self.assertEqual(self.attempt(), 0)

    def test_single_differences_are_rejected(self):
        def point(old, new):
            return lambda r: r["items"][0].update(point=r["items"][0]["point"].replace(old, new))
        for change in (lambda r: r.update(seed=2), lambda r: r["binaries"].update(appc_sim="0" * 64),
                       lambda r: r.update(modem_commit="0" * 40), point('"exact":1,', '"exact":2,'),
                       lambda r: r["items"][0].update(records=r["items"][0]["records"].splitlines()[0] + "\n"),
                       lambda r: r["items"][0].update(records=r["items"][0]["records"] * 2)):
            self.assertEqual(self.attempt(change), 1)


if __name__ == "__main__":
    unittest.main()
