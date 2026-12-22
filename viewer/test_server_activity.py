"""What a running request is doing now (server.activity): tasks in flight, waiting, or re-checking saved results.

Scratch pool only. The pages are run under node with a stub DOM. No browser, no network."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

import public_feed as feed
import server
import workload_view
from test_server_runs import FULL, HERE, SHORT, SWEEP, Ledger, put

NODE = shutil.which("node")
OTHER = "mars-suite/kg7hf-110a-x86"

# Loads app.js and runs.js as the page does, answers its requests from stdin and prints what the page says.
HARNESS = r"""
const vm = require("vm"), fs = require("fs");
const bodies = JSON.parse(fs.readFileSync(0, "utf8"));
class Node {
  constructor(tag) { Object.assign(this, {tag, children: [], dataset: {}, style: {}, hidden: false, className: ""});
    this.classList = {add() {}, remove() {}, toggle() {}, contains: () => false}; }
  set textContent(v) { this.children = v === "" ? [] : [String(v)]; }
  get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); }
  get firstChild() { return this.children[0]; }
  appendChild(c) { this.children.push(c); return c; }
  removeChild(c) { this.children.splice(this.children.indexOf(c), 1); }
  append(...c) { this.children.push(...c); }
  replaceChildren(...c) { this.children = c; }
  closest() { return new Node("table"); }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  addEventListener() {}
  setAttribute() {}
  removeAttribute() {}
}
class XHR {
  open(method, path) { this.path = path; }
  setRequestHeader() {}
  send() {
    const body = bodies[this.path];
    this.status = body ? 200 : 404;
    this.responseText = JSON.stringify(body || null);
    Promise.resolve().then(() => this.onload());
  }
}
const ids = {};
const document = {getElementById: id => ids[id] ||= new Node("div"), createElement: tag => new Node(tag),
  createElementNS: (ns, tag) => new Node(tag), createTextNode: text => String(text), querySelector: () => new Node("main"),
  querySelectorAll: () => [], addEventListener() {}, body: new Node("body"), documentElement: new Node("html"),
  hidden: false, activeElement: null};
const context = {document, Node, XMLHttpRequest: XHR, location: {hash: "", search: ""},
  history: {replaceState() {}}, localStorage: {getItem: () => null, setItem() {}}, URLSearchParams, AbortController,
  fetch: path => Promise.resolve({ok: Boolean(bodies[path]), json: () => Promise.resolve(bodies[path])}),
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {}, console, performance,
  addEventListener() {}, matchMedia: () => ({matches: false, addEventListener() {}})};
context.window = context;
vm.createContext(context);
for (const file of process.argv.slice(1)) vm.runInContext(fs.readFileSync(file, "utf8"), context);
setImmediate(() => setImmediate(() => {
  const find = (node, test) => typeof node === "string" ? [] :
    (test(node) ? [node] : []).concat(...node.children.map(c => find(c, test)));
  const pills = node => find(node, n => /^(st|badge|pos) /.test(n.className)).map(n =>
    [n.textContent.replace(/^[\u25B6\u2026\u2713\u21BB\u2715]/, ""), n.className]);
  const title = (node, tag) => { const hit = find(node, n => n.tag === tag)[0]; return hit ? hit.textContent.replace(/^#[0-9]+ /, "") : ""; };
  const lanes = ids.lanes ? find(ids.lanes, n => /^rv-job/.test(n.className)).map(n => [title(n, "h3"), pills(n)[0]]) : [];
  const runs = ids["run-rows"] ? ids["run-rows"].children.map(tr => [title(tr, "div"), pills(tr)[0]]) : [];
  const soak = ids["soak-queue"] || Object.values(ids).find(n => find(n, c => c.className === "rv-soak").length);
  const turns = soak ? find(soak, n => n.tag === "tr").map(tr => pills(tr)[0]).filter(Boolean) : [];
  const job = ids["job-state"] ? [(ids.title || {}).textContent, ids["job-state"].textContent,
    ids["job-state"].className] : null;
  console.log(JSON.stringify({lanes, runs, turns, job}));
}));
"""


def render(status, runs):
    done = subprocess.run([NODE, "-e", HARNESS, str(HERE / "app.js"), str(HERE / "runs.js")],
                          input=json.dumps({"api/status": status, "api/runs": runs}),
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def doing(state="running", tasks=None, completed=None, total=None):
    return dict(state=state, tasks=tasks, completed=completed, total=total)


class Activity(Ledger):
    def setUp(self):
        super().setUp()
        server._flying.clear()
        self.addCleanup(server._flying.clear)
        self.units = 0

    def running(self, workload=FULL, quiet=True, **more):
        """A running request. quiet: no receipt has landed lately."""
        key = self.request(workload=workload, status="running", total=100, **more)
        if quiet:
            os.utime(self.pool / "jobs" / (key + "-1") / "accepted", (1000, 1000))
        return key

    def fly(self, key, count):
        paths = []
        for _ in range(count):
            self.units += 1
            paths.append(self.pool / "x86" / "inflight" / ("u%d.json" % self.units))
            put(paths[-1], dict(request=key + "-1"))
        return paths

    def wave(self, key, n, boards, landed=(), checked=False):
        folder = self.pool / "jobs" / (key + "-1") / ("wave-%04d" % n)
        put(folder / "plan", dict(assignments={board: {} for board in boards}))
        for board in landed:
            (folder / (board + ".zip")).write_bytes(b"z")
        if checked:
            put(folder / "checked", dict(accepted=list(boards), failed={}, peaks={}))

    def activities(self):
        return {r["links"][-1]["n"] and r["workload"]: r.get("activity") for r in server.runs_snapshot()["runs"]}

    def of(self, key):
        return server.activity(server.spool.get(key))


class X86(Activity):
    def test_one_request_with_tasks_and_one_without(self):
        first = self.running(FULL)
        self.running(OTHER)
        self.fly(first, 18)
        self.assertEqual(self.activities(), {FULL: doing(tasks=18), OTHER: doing("waiting", 0)})
        data = server.runs_snapshot()
        self.assertEqual({r["status"] for r in data["runs"]}, {"running"})  # the meaning of status stands
        self.assertEqual(data["run_counts"]["primary"]["running"], 2)
        self.assertEqual([p["activity"]["state"] for p in data["lanes"]["x86_64"]["primaries"]],
                         ["running", "waiting"])
        snapshot = server.snapshot()
        self.assertEqual({r["title"]: r["activity"]["state"] for r in snapshot["recent"]},
                         {FULL: "running", OTHER: "waiting"})
        self.assertEqual(snapshot["job"]["status"], "running")
        rows = {r["workload"]: r for r in workload_view.snapshot(server, background=False)["rows"]}
        self.assertEqual(rows[FULL]["latest"]["activity"], doing(tasks=18))
        self.assertEqual(rows[OTHER]["latest"]["activity"], doing("waiting", 0))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_says_which_is_working(self):
        first = self.running(FULL)
        self.running(OTHER)
        self.fly(first, 18)
        out = render(server.snapshot(), server.runs_snapshot())
        want = {FULL: ["Running, 18 tasks", "st running"], OTHER: ["Waiting for a free slot", "st waiting"]}
        self.assertEqual(dict(out["lanes"]), want)
        self.assertEqual(dict(out["runs"]), want)
        self.assertEqual(out["job"][1:], ["Running, 18 tasks", "badge running"])


class Pi(Activity):
    def test_boards_of_unchecked_waves_without_a_receipt_are_the_tasks_in_flight(self):
        first = self.running(SHORT)
        second = self.running(SWEEP)
        self.wave(first, 0, ["a", "b"], landed=["a", "b"], checked=True)
        self.wave(first, 1, ["a", "b", "c"], landed=["a"])
        self.wave(first, 2, ["d"])
        self.wave(second, 0, ["e", "f"], checked=True)
        self.assertEqual(self.activities(), {SHORT: doing(tasks=3), SWEEP: doing("waiting", 0)})

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_speaks_of_boards(self):
        first = self.running(SHORT)
        self.running(SWEEP)
        self.wave(first, 0, ["a"])
        out = render(server.snapshot(), server.runs_snapshot())
        self.assertEqual(dict(out["lanes"]), {SHORT: ["Running, 1 task", "st running"],
                                              SWEEP: ["Waiting for a free board", "st waiting"]})


class Crediting(Activity):
    def test_saved_results_being_rechecked(self):
        key = self.running(FULL)
        root = self.pool / "jobs" / (key + "-1")
        put(root / "progress", dict(completed=2625, total=4752, wave=0, assigned=0, crediting=True))
        self.assertEqual(self.of(key), doing("rechecking", completed=2625, total=4752))
        put(root / "progress", dict(crediting=True))
        self.assertEqual(self.of(key), doing("rechecking"))
        put(root / "progress", dict(completed=2625, total=4752, crediting=False))
        self.assertEqual(self.of(key), doing("waiting", 0))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_says_so(self):
        key = self.running(FULL)
        put(self.pool / "jobs" / (key + "-1") / "progress",
            dict(completed=2625, total=4752, crediting=True))
        out = render(server.snapshot(), server.runs_snapshot())
        self.assertEqual(out["runs"][0][1], ["Re-checking saved results, 2,625 of 4,752 so far", "st rechecking"])


class BetweenTasks(Activity):
    def test_a_gap_does_not_read_as_waiting_until_it_has_lasted(self):
        key = self.running(FULL)
        unit, = self.fly(key, 1)
        with patch.object(server.time, "monotonic", return_value=500.0):
            self.assertEqual(self.of(key), doing(tasks=1))
        unit.unlink()
        with patch.object(server.time, "monotonic", return_value=505.0):
            self.assertEqual(self.of(key), doing())
        with patch.object(server.time, "monotonic", return_value=501.0 + server.GAP_S):
            self.assertEqual(self.of(key), doing("waiting", 0))

    def test_a_restarted_viewer_reads_a_fresh_receipt_as_work(self):
        key = self.running(FULL, quiet=False, accepted=[1])
        self.assertEqual(self.of(key), doing())
        os.utime(self.pool / "jobs" / (key + "-1") / "accepted", (time.time() - server.GAP_S - 5,) * 2)
        self.assertEqual(self.of(key), doing("waiting", 0))

    def test_only_a_running_request_has_an_activity(self):
        key = self.request(workload=FULL, status="queued", total=100)
        self.assertIsNone(self.of(key))


class Percentage(Activity):
    def test_a_restart_keeps_the_results_it_is_checking_again_in_the_count(self):
        key = self.running(FULL)
        self.fly(key, 2)
        before = server.snapshot()
        self.assertNotIn("rechecking", before["job"])
        root = self.pool / "jobs" / (key + "-1")
        put(root / "credit", dict(candidates=["a", "b", "c", "d"], decided={"a": {}}))
        status = server.snapshot()
        self.assertEqual((status["job"]["rechecking"], status["recent"][0]["rechecking"]), (3, 3))
        self.assertEqual(status["job"]["completed"], before["job"]["completed"])
        if NODE:
            self.assertIn(", 3 of them being checked again", self.verified(status))
            self.assertTrue(self.verified(status).startswith("%d of 100 " % (before["job"]["completed"] + 3)))
        put(root / "credit", dict(candidates=["a"], decided={"a": {}}))
        self.assertNotIn("rechecking", server.snapshot()["job"])
        (root / "credit").write_text("{")
        self.assertNotIn("rechecking", server.snapshot()["job"])

    def test_a_requeued_job_that_waits_its_turn_keeps_its_results(self):
        first = self.running(FULL, accepted=[1, 2, 3])
        held = server.snapshot()["job"]["completed"]
        item = server.spool.get(first)
        self.assertGreater(held, 0)
        path = self.pool / "requests" / first / "job"
        put(path, dict(item, status="interrupted"))
        second = self.request(workload=FULL, status="queued", attempts=0, requeued_from=first)
        status, row = server.snapshot(), server.runs_snapshot()["runs"][0]
        self.assertEqual((status["job"]["status"], status["job"]["completed"], status["job"]["rechecking"]), ("queued", 0, held))
        self.assertEqual((row["status"], row["cumulative"]), ("queued", held))
        path = self.pool / "requests" / second / "job"
        put(path, dict(server.spool.get(second), manifest="f" * 64))
        self.assertNotIn("rechecking", server.snapshot()["job"])
        self.assertEqual(server.runs_snapshot()["runs"][0]["cumulative"], 0)

    def verified(self, status):
        script = HARNESS.replace("console.log(JSON.stringify({lanes, runs, turns, job}));",
                                 "console.log(JSON.stringify(ids.verified.textContent));")
        done = subprocess.run([NODE, "-e", script, str(HERE / "app.js"), str(HERE / "runs.js")], text=True, timeout=30,
                              input=json.dumps({"api/status": status, "api/runs": server.runs_snapshot()}), capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)


class Feed(Activity):
    def test_every_public_version_is_byte_for_byte_the_same(self):
        first = self.running(FULL)
        self.running(OTHER)
        self.running(SHORT)
        self.fly(first, 3)
        put(self.pool / "jobs" / (first + "-1") / "credit", dict(candidates=["a", "b"], decided={}))
        now = 1797900000

        def bodies():
            status, seven = server.snapshot(), server.feed7_snapshot()
            projected = [feed.project(status, now)]
            projected += [p(status, now, lambda: True) for p in (
                feed.project_v2, feed.project_v3, feed.project_v4, feed.project_v5, feed.project_v6)]
            projected.append(feed.project_v7(seven, now, lambda: True))
            return status, [json.dumps(body).encode() for body in projected]

        with patch.object(server.time, "time", return_value=float(now)):
            status, with_activity = bodies()
            self.assertIn("activity", json.dumps(status))
            with patch.object(server, "activity", return_value=None):
                status, without = bodies()
                self.assertNotIn("activity", json.dumps(status))
        self.assertEqual(with_activity, without)


if __name__ == "__main__":
    unittest.main()
