"""The Dispatch tab's job list and launch form, run under node with a stub DOM. No browser, no network.

The real app.js and launch.js run at an address and against scripted answers; the test reads what the page
shows and what it asked for."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")
PR = "https://github.com/Alex-Pennington/pc-ale-2/pull/7"
SIGNED, OPEN = "/dispatch/watch/", "/"

HARNESS = r"""
const vm = require("vm"), fs = require("fs");
const plan = JSON.parse(fs.readFileSync(0, "utf8"));
class Node {
  constructor(tag) { Object.assign(this, {tag, children: [], dataset: {}, style: {}, hidden: false, className: "",
    value: "", checked: false, disabled: false, open: false, on: {}});
    this.classList = {add() {}, remove() {}, toggle() {}, contains: () => false}; }
  set textContent(v) { this.children = [String(v)]; }
  get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); }
  set innerHTML(v) { throw new Error("innerHTML"); }
  append(...c) { this.children.push(...c.map(x => x instanceof Node ? x : String(x))); }
  replaceChildren(...c) { this.children = []; this.append(...c); }
  closest() { return new Node("table"); }
  querySelector(q) { return q === "a" ? this.children.find(c => c.tag === "a") || null : pick(q); }
  querySelectorAll() { return []; }
  addEventListener(type, run) { (this.on[type] ||= []).push(run); }
  setAttribute() {}
  removeAttribute() {}
}
const ids = {}, radios = {};
const at = id => ids[id] ||= new Node("div");
for (const [name, value, id] of [["provider", "claude"], ["provider", "codex", "launch-codex"], ["where", "pool"], ["where", "local", "launch-local"]]) {
  const node = id ? at(id) : new Node("input");
  let checked = value === "claude" || value === "pool";
  Object.defineProperty(node, "checked", {get: () => checked, set(on) {
    if (on) for (const other of radios[name]) if (other !== node) other.checked = false;
    checked = on; }});
  node.value = value;
  (radios[name] ||= []).push(node);
}
function pick(q) {
  let m = /^input\[name=(\w+)\]:checked$/.exec(q);
  if (m) return radios[m[1]].find(r => r.checked);
  m = /^input\[value=(\w+)\]$/.exec(q);
  return m ? Object.values(radios).flat().find(r => r.value === m[1]) : new Node("x");
}
at("launch-form").hidden = true;
const document = {getElementById: at, createElement: tag => new Node(tag), createElementNS: (ns, tag) => new Node(tag),
  querySelector: () => new Node("x"), querySelectorAll: () => [], addEventListener() {}, hidden: false};
const asked = [];
const context = {document, Node, location: {hash: "#dispatch", search: "", pathname: plan.at}, history: {replaceState() {}},
  fetch: async (url, opts) => {
    asked.push([(opts.method || "GET") + " " + url, opts.credentials, opts.redirect, opts.body ? JSON.parse(opts.body) : null]);
    const key = (opts.method || "GET") + " " + url, script = (plan.answers || {})[key];
    const answer = Array.isArray(script) ? (script.length > 1 ? script.shift() : script[0]) : script;
    if (answer === undefined || answer === "down") throw new TypeError("network");
    if (answer === "redirect") return {type: "opaqueredirect", status: 0, ok: false, json: async () => { throw new Error(); }};
    return {type: "basic", status: answer.status || 200, ok: (answer.status || 200) < 300,
      json: async () => { if (answer.html) throw new SyntaxError("html"); return answer.body; }};
  },
  setTimeout: (run, ms) => { if (ms === 2000) setImmediate(run); return 0; }, clearTimeout() {}, setInterval: () => 0,
  AbortController, console, performance, matchMedia: () => ({matches: false, addEventListener() {}})};
context.window = context;
vm.createContext(context);
const settle = async () => { for (let i = 0; i < 60; i++) await new Promise(setImmediate); };
const links = node => typeof node === "string" ? [] :
  (node.tag === "a" ? [[node.textContent, node.href, node.target, node.rel]] : []).concat(...node.children.map(links));
const table = id => at(id).children.map(tr => ({cells: tr.children.map(td => td.textContent), links: links(tr)}));
(async () => {
  for (const file of process.argv.slice(1)) vm.runInContext(fs.readFileSync(file, "utf8"), context);
  await settle();
  const seen = [];
  for (const step of plan.steps || []) {
    if (step.render) { context.body = step.render; vm.runInContext("renderDispatch(body)", context); }
    for (const [id, more] of Object.entries(step.set || {})) Object.assign(at(id), more);
    for (const [id, type] of step.fire || []) for (const run of at(id).on[type] || []) run({target: at(id), preventDefault() {}});
    await settle();
  }
  const out = {asked, tables: {}, text: {}, hidden: {}, links: {}, value: {}, disabled: {}, css: {}};
  for (const id of Object.keys(ids)) {
    Object.assign(out.text, {[id]: at(id).textContent}); out.hidden[id] = at(id).hidden; out.links[id] = links(at(id));
    out.value[id] = at(id).value; out.disabled[id] = at(id).disabled; out.css[id] = at(id).className;
    if (id.endsWith("-rows")) out.tables[id] = table(id);
  }
  console.log(JSON.stringify(out));
})();
"""


class Page(unittest.TestCase):
    def page(self, at=OPEN, answers=None, steps=()):
        files = [str(HERE / "app.js")] + [str(p) for p in [HERE / "launch.js"] if p.exists()]
        done = subprocess.run([NODE, "-e", HARNESS, *files], capture_output=True, text=True, timeout=30,
                              input=json.dumps(dict(at=at, answers=answers or {}, steps=list(steps))))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)


def live(**over):
    return dict(dict(name="a-1222-aaaa", host="munin", provider="claude", mode="session", owner="tyr-x", booking="bk-1",
                     age_s=700, keep=False, repo="pc-ale-2", where="pool", ended=False, waiting_since=None), **over)


def ended(**over):
    return dict(dict(name="z-1222-zzzz", host="munin", repo="pc-ale-2", finished=0, age_s=90, state="merged", url=PR,
                     problem=False), **over)


def hung(kind, **over):
    return dict(dict(kind=kind, name="h-1222-hhhh", host="munin", repo="pc-ale-2", url=None, booking=None, mib=None,
                     since=1766412300, age_s=3 * 86400), **over)


@unittest.skipUnless(NODE, "node is not installed")
class JobList(Page):
    def list(self, jobs=(), finished=(), hanging=(), **over):
        sindri = dict(dict(available=True, stale=False, age_s=10, jobs=list(jobs), finished=list(finished),
                           finished_total=len(finished)), **over)
        return self.page(steps=[dict(render=dict(sindri=sindri, hanging=hanging if hanging is None else list(hanging)))])

    def cells(self, out, which):
        return [row["cells"] for row in out["tables"]["dispatch-%s-rows" % which]]

    def test_each_hanging_row_says_what_to_do(self):
        out = self.list(hanging=[hung("stuck", url=PR), hung("waiting", name="b"), hung("pr", name="c", url=PR),
                                 hung("ready", name="d"), hung("booking", name="e", repo=None, mib=3072)])
        rows = self.cells(out, "hanging")
        self.assertEqual(rows[0], ["h-1222-hhhh", "pc-ale-2", "munin", "3 days", "reported stuck, look at it · PR #7"])
        self.assertRegex(rows[1][4], r"^waiting for your reply since .*[0-9]{2}:[0-9]{2}$")
        self.assertEqual([row[4] for row in rows[2:]], ["PR open 3 days, not merged · PR #7",
                                                      "ready to merge for 3 days, not merged",
                                                      "memory booked (3,072 MiB), no matching job"])
        self.assertEqual(out["tables"]["dispatch-hanging-rows"][0]["links"], [["PR #7", PR, "_blank", "noopener noreferrer"]])
        self.assertFalse(out["hidden"]["dispatch-hanging"])

    def test_a_job_shows_once(self):
        out = self.list(jobs=[live(), live(name="b"), live(name="c", ended=True)],
                        finished=[ended(name="c", state="unfinished"), ended(name="d", problem=True)],
                        hanging=[hung("waiting", name="b"), hung("stuck", name="d")], finished_total=9)
        self.assertEqual([[row[0] for row in self.cells(out, which)] for which in ("hanging", "job", "finished")],
                         [["b", "d"], ["a-1222-aaaa"], ["c"]])
        self.assertEqual(out["text"]["dispatch-jobs-count"], "2 hanging · 1 running · 9 finished in the last week")

    def test_a_running_row_reads_plainly_and_takes_the_new_fields(self):
        out = self.list(jobs=[live(keep=True), live(host="saga", where="saga", booking=None, provider="codex", mode="review"),
                              dict(name="old", host="munin", provider="claude", owner=None, booking=None, age_s=5),
                              live(host=None, where="saga")])
        self.assertEqual(self.cells(out, "job"), [
            ["a-1222-aaaa", "pc-ale-2", "munin", "11 m 40 s", "Claude, kept running for you to talk tofor tyr-x · bk-1"],
            ["a-1222-aaaa", "pc-ale-2", "saga", "11 m 40 s", "Codex, a reviewfor tyr-x"],
            ["old", "—", "munin", "5 s", "Claudefor —"],
            ["a-1222-aaaa", "pc-ale-2", "saga", "11 m 40 s", "Claudefor tyr-x · bk-1"]])

    def test_hostile_values_are_text_and_never_a_link(self):
        out = self.list(jobs=[live(name="<img src=x>")],
                        hanging=[hung("pr", name="<b>x</b>", url="javascript:alert(1)"), hung("constructor"), hung("__proto__")])
        self.assertEqual(self.cells(out, "job")[0][0], "<img src=x>")
        row, = out["tables"]["dispatch-hanging-rows"]
        self.assertEqual((row["cells"][0], row["links"]), ("<b>x</b>", []))

    def test_an_unavailable_or_old_list_says_so(self):
        out = self.list(available=False, reason="status file missing", hanging=[hung("stuck")])
        self.assertEqual((out["text"]["dispatch-jobs-note"], out["text"]["dispatch-jobs-empty"], out["hidden"]["dispatch-hanging"]),
                         ("Job list unavailable: status file missing.", "The job list is unavailable.", True))
        self.assertEqual(self.list(stale=True, age_s=300)["text"]["dispatch-jobs-note"], "This list is 5 m 0 s old.")
        self.assertEqual(self.list(hanging=None)["text"]["dispatch-jobs-note"], "What hangs could not be worked out.")
        self.assertTrue(self.list()["hidden"]["dispatch-jobs-note"])


OPTIONS = dict(user="alex", owner="web-alex", home="/home/op", repos=["/home/op/pc-ale-2", "/home/op/x/src", "/srv/src"],
               repos_notice="", agents=["claude", "scoped-worker"], default_agent="claude", default_role="web",
               default_codex_base="main", name_preview="web-1222-xxxx")
OK = {"GET ../api/options": dict(body=OPTIONS)}
JOB = dict(name="web-1222-ab12", where="pool", provider="claude", repo="/home/op/pc-ale-2", host="munin", state="spawned",
           session_id="4d15ebc9", where_to_look="The session appears in the Claude app.", outcome=None)
FILL = {"launch-task": dict(value="Fix it"), "launch-repo": dict(value="/home/op/pc-ale-2")}
GO = dict(set=FILL, fire=[["launch-form", "submit"]])


@unittest.skipUnless(NODE, "node is not installed")
class Launch(Page):
    def calls(self, out):
        return [call for call in out["asked"] if "../api/" in call[0]]

    def go(self, answers, *steps):
        return self.page(SIGNED, dict(OK, **answers), steps or [GO])

    def test_the_open_page_shows_the_link_and_never_asks_the_spawn_service(self):
        for at in (OPEN, "/dispatch/", "/dispatch/watch", "/x/dispatch/watch/y"):
            out = self.page(at, OK, [GO])
            self.assertEqual(self.calls(out), [])
            self.assertTrue(out["hidden"]["launch-form"])
            self.assertFalse(out["hidden"].get("launch-link", False))
            self.assertEqual({tuple(call[1:3]) for call in out["asked"]}, {("omit", "error")})

    def test_every_viewer_request_is_relative(self):
        for at in (OPEN, SIGNED):
            for call in self.page(at)["asked"]:
                self.assertRegex(call[0], r"^GET (\.\./)?api/")

    def test_the_signed_in_page_offers_the_form(self):
        out = self.page(SIGNED, OK)
        self.assertEqual(self.calls(out), [["GET ../api/options", "same-origin", "manual", None]])
        self.assertEqual((out["hidden"]["launch-form"], out["hidden"]["launch-link"]), (False, True))
        self.assertEqual(out["text"]["launch-who"], "Signed in as alex")
        self.assertEqual(out["text"]["launch-repo"], "pc-ale-2x/src/srv/src")
        self.assertEqual((out["text"]["launch-go"], out["text"]["launch-name"]), ("Launch on the pool", "web-1222-xxxx"))

    def test_the_search_narrows_the_repositories(self):
        out = self.go({}, dict(set={"launch-repo-filter": dict(value="PC-")}, fire=[["launch-repo-filter", "input"]]))
        self.assertEqual((out["text"]["launch-repo"], out["value"]["launch-repo"]), ("pc-ale-2", "/home/op/pc-ale-2"))

    def test_a_launch_sends_the_same_request_as_the_old_page(self):
        out = self.go({"POST ../api/launch": dict(status=202, body=dict(name=JOB["name"])),
                       "GET ../api/jobs/web-1222-ab12": [dict(body=dict(JOB, state="placing")), dict(body=JOB)]})
        post, = [call for call in out["asked"] if call[0].startswith("POST")]
        self.assertEqual(post, ["POST ../api/launch", "same-origin", "manual",
                                dict(where="pool", provider="claude", repo="/home/op/pc-ale-2", model="", base="", role="web",
                                     task="Fix it", agent="claude", keep_open=False)])
        self.assertEqual(out["text"]["launch-result"], "Launched web-1222-ab12 on munin.\nThe session appears in the "
                                                       "Claude app.\nSession id: 4d15ebc9")
        self.assertEqual((out["css"]["launch-result"], out["value"]["launch-task"], out["disabled"]["launch-go"]), ("ok", "", False))

    def test_codex_sends_no_agent_and_no_keep_open(self):
        out = self.go({"POST ../api/launch": dict(status=400, body=dict(error="No."))},
                      dict(set={"launch-codex": dict(checked=True), "launch-keep": dict(checked=True)}, fire=[["launch-form", "change"]]), GO)
        post, = [call for call in out["asked"] if call[0].startswith("POST")]
        self.assertEqual(sorted(post[3]), ["base", "model", "provider", "repo", "role", "task", "where"])
        self.assertEqual(post[3]["provider"], "codex")
        self.assertTrue(out["hidden"]["launch-keep-row"] and out["hidden"]["launch-agent-row"] and out["disabled"]["launch-local"])
        self.assertEqual((out["text"]["launch-result"], out["value"]["launch-task"]), ("No.", "Fix it"))

    def test_saga_is_claude_only(self):
        out = self.go({}, dict(set={"launch-local": dict(checked=True)}, fire=[["launch-form", "change"]]))
        self.assertEqual((out["text"]["launch-go"], out["disabled"]["launch-codex"]), ("Launch on Saga", True))

    def test_nothing_is_sent_without_a_task_or_a_repository(self):
        for lost in FILL:
            out = self.go({}, dict(set=dict(FILL, **{lost: dict(value=" " if lost == "launch-task" else "")}),
                                   fire=[["launch-form", "submit"]]))
            self.assertEqual([call for call in out["asked"] if call[0].startswith("POST")], [])
            self.assertEqual(out["css"]["launch-result"], "bad")

    def test_the_spawn_service_down_leaves_the_rest_of_the_tab(self):
        for answer in ("down", dict(status=502, html=True)):
            out = self.page(SIGNED, {"GET ../api/options": answer}, [dict(render=dict(
                sindri=dict(available=True, jobs=[live()], finished=[], finished_total=0), hanging=[]))])
            self.assertTrue(out["text"]["launch-notice"].startswith("Jobs cannot be started right now. The spawn service did not answer"))
            self.assertEqual((out["hidden"]["launch-form"], out["hidden"]["launch-retry"]), (True, False))
            self.assertEqual(len(out["tables"]["dispatch-job-rows"]), 1)

    def test_try_again_loads_the_form(self):
        out = self.page(SIGNED, {"GET ../api/options": ["down", dict(body=OPTIONS)]}, [dict(fire=[["launch-retry", "click"]])])
        self.assertFalse(out["hidden"]["launch-form"])

    def test_signed_out_keeps_the_task_and_links_to_the_sign_in(self):
        for answer in ("redirect", dict(status=401, body=dict(error="x"))):
            out = self.go({"POST ../api/launch": answer})
            self.assertEqual(out["text"]["launch-result"], "You are signed out. Nothing was started. Sign in again")
            self.assertEqual(out["links"]["launch-result"], [["Sign in again", "../", "_blank", "noopener noreferrer"]])
            self.assertEqual(out["value"]["launch-task"], "Fix it")
            out = self.page(SIGNED, {"GET api/status": answer})
            self.assertEqual(out["text"]["notice"], "You are signed out. Sign in again")

    def test_a_lost_answer_never_says_nothing_started(self):
        for answer in ("down", dict(status=504, html=True)):
            out = self.go({"POST ../api/launch": answer})
            self.assertIn("not known whether the job started", out["text"]["launch-result"])
        out = self.go({"POST ../api/launch": dict(status=202, body=dict(name=JOB["name"])), "GET ../api/jobs/web-1222-ab12": "down"})
        self.assertIn("web-1222-ab12 was accepted", out["text"]["launch-result"])
        self.assertIn("Do not start it again", out["text"]["launch-result"])
        self.assertFalse(out["disabled"]["launch-go"])

    def test_the_ends_of_a_launch(self):
        for body, start, css in ((dict(state="no_host", error="No pool host can take this job right now."), "web-1222-ab12: No pool", "bad"),
                                 (dict(state="failed", error="<b>refused</b>"), "web-1222-ab12: <b>refused</b>", "bad"),
                                 (dict(state="pending"), "web-1222-ab12: not confirmed yet. It may be running on munin.", "")):
            out = self.go({"POST ../api/launch": dict(status=202, body=dict(name=JOB["name"])),
                           "GET ../api/jobs/web-1222-ab12": dict(body=dict(JOB, **body))})
            self.assertTrue(out["text"]["launch-result"].startswith(start), out["text"]["launch-result"])
            self.assertEqual((out["css"]["launch-result"], out["value"]["launch-task"]), (css, "Fix it"))

    def test_recent_launches(self):
        jobs = [dict(JOB, keep_open=True, outcome=dict(state="pr", url=PR, detail="", problem="", warning="")),
                dict(JOB, name="b", state="failed", host=None, error="ccd_own.sh refused"),
                dict(JOB, name="c", outcome=dict(state="unfinished", detail="no commits", url="javascript:x", problem="held", warning=""))]
        out = self.go({"GET ../api/jobs": dict(body=dict(jobs=jobs))},
                      dict(set={"launch-recent": dict(open=True)}, fire=[["launch-recent", "toggle"]]))
        self.assertEqual([row["cells"] for row in out["tables"]["launch-recent-rows"]], [
            ["web-1222-ab12", "pc-ale-2", "munin", "Launched, kept running for youPR open. · PR #7"],
            ["b", "pc-ale-2", "—", "Failed: ccd_own.sh refused"],
            ["c", "pc-ale-2", "munin", "LaunchedUnfinished: no commits Stuck: held"]])
        self.assertEqual([row["links"] for row in out["tables"]["launch-recent-rows"]],
                         [[["PR #7", PR, "_blank", "noopener noreferrer"]], [], []])


class Files(unittest.TestCase):
    def test_no_address_in_the_page_starts_at_the_root(self):
        page = (HERE / "index.html").read_text()
        self.assertEqual(re.findall(r'(?:src|href|action)="(/[^"]*)"', page), [])
        for name in ("app.js", "launch.js", "runs.js", "workloads.js"):
            self.assertNotRegex((HERE / name).read_text(), r"""["'`]/(?:api|dispatch)""", name)

    def test_every_script_the_page_loads_is_served(self):
        import server
        page = (HERE / "index.html").read_text()
        for name in re.findall(r'<script src="([^"]+)"', page) + ["style.css"]:
            self.assertIn("/" + name, server.ASSETS)

    def test_no_script_writes_html(self):
        for path in HERE.glob("*.js"):
            self.assertNotRegex(path.read_text(), r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(", path.name)

    def test_the_place_for_the_chat_panel_is_empty_and_hidden(self):
        self.assertRegex((HERE / "index.html").read_text(), r'<section id="chat" [^>]*hidden></section>')


if __name__ == "__main__":
    unittest.main()
