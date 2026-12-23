"""The Dispatch tab's Finished list in app.js, run under node with a stub DOM. No browser, no network."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")
PR = "https://github.com/Alex-Pennington/pc-ale-2/pull/7"

# Loads the whole of app.js, renders each /api/dispatch body from stdin and prints the Finished section.
HARNESS = r"""
const vm = require("vm"), fs = require("fs");
class Node {
  constructor(tag) { Object.assign(this, {tag, children: [], dataset: {}, style: {}, hidden: false, className: ""});
    this.classList = {add() {}, remove() {}, toggle() {}, contains: () => false}; }
  set textContent(v) { this.children = [String(v)]; }
  get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); }
  set innerHTML(v) { throw new Error("innerHTML"); }
  append(...c) { this.children.push(...c); }
  replaceChildren(...c) { this.children = c; }
  closest() { return new Node("table"); }
  querySelector() { return new Node("x"); }
  querySelectorAll() { return []; }
  addEventListener() {}
  setAttribute() {}
  removeAttribute() {}
}
const ids = {};
const document = {getElementById: id => ids[id] ||= new Node("div"), createElement: tag => new Node(tag),
  createElementNS: (ns, tag) => new Node(tag), querySelector: () => new Node("x"), querySelectorAll: () => [],
  addEventListener() {}, body: new Node("body"), documentElement: new Node("html"), hidden: false};
const context = {document, Node, location: {hash: "", search: ""}, history: {replaceState() {}},
  localStorage: {getItem: () => null, setItem() {}}, fetch: () => new Promise(() => {}), URLSearchParams,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {}, AbortController, console,
  addEventListener() {}, matchMedia: () => ({matches: false, addEventListener() {}})};
context.window = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
const links = node => typeof node === "string" ? [] :
  (node.tag === "a" ? [[node.textContent, node.href, node.target, node.rel]] : []).concat(...node.children.map(links));
const out = JSON.parse(fs.readFileSync(0, "utf8")).map(body => {
  context.body = body;
  vm.runInContext("renderDispatch(body)", context);
  return {hidden: ids["dispatch-finished"].hidden, count: ids["dispatch-finished-count"].textContent,
    rows: ids["dispatch-finished-rows"].children.map(tr =>
      ({cells: tr.children.map(td => td.textContent), links: links(tr)}))};
});
console.log(JSON.stringify(out));
"""


def job(**over):
    out = dict(name="job", host="munin", repo="pc-ale-2", finished=0, age_s=90, state="pr", url=PR, problem=False)
    out.update(over)
    return out


@unittest.skipUnless(NODE, "node is not installed")
class FinishedList(unittest.TestCase):
    def render(self, *bodies):
        done = subprocess.run([NODE, "-e", HARNESS, str(HERE / "app.js")], input=json.dumps(bodies),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def rows(self, *jobs, total=None):
        return self.render(dict(sindri=dict(available=True, finished=list(jobs),
                                            finished_total=len(jobs) if total is None else total)))[0]

    def test_missing_empty_or_unavailable_shows_nothing(self):
        for out in self.render(None, {}, dict(sindri=dict(available=True)),
                               dict(sindri=dict(available=True, finished=[], finished_total=0)),
                               dict(sindri=dict(available=False, finished=[job()]))):
            self.assertEqual((out["hidden"], out["rows"], out["count"]), (True, [], ""))

    def test_a_row_and_its_link(self):
        row, = self.rows(job())["rows"]
        self.assertEqual(row["cells"], ["job", "pc-ale-2", "munin", "1 m 30 s ago",
                                        "PR open, waiting for you · PR #7"])
        self.assertEqual(row["links"], [["PR #7", PR, "_blank", "noopener noreferrer"]])

    def test_the_words_for_each_state(self):
        words = {"pr": "PR open, waiting for you", "ready": "ready to merge", "merged": "merged",
                 "closed": "closed, not merged", "no-changes": "no changes", "unfinished": "did not finish"}
        out = self.rows(*[job(state=state, url=None) for state in words])
        self.assertEqual([row["cells"][4] for row in out["rows"]], list(words.values()))

    def test_null_and_unknown_states_and_a_null_repo(self):
        for state in (None, "reverted", "constructor", "__proto__"):
            with self.subTest(state=state):
                linked, bare, hostile = self.rows(job(state=state), job(state=state, url=None, repo=None),
                                                  job(state=state, url="javascript:alert(1)"))["rows"]
                self.assertEqual(linked["cells"][4], "ended, see the PR · PR #7")
                self.assertEqual((bare["cells"][1], bare["cells"][4]), ("—", "ended, outcome not recorded"))
                self.assertEqual((hostile["cells"][4], hostile["links"]), ("ended, outcome not recorded", []))

    def test_the_page_refuses_a_hostile_url_and_shows_a_hostile_name_as_text(self):
        urls = ["javascript:alert(1)", "https://github.com.evil.test/a/b/pull/1", PR + "/files", PR + "\n",
                "https://github.com/a/../pull/1", "https://github.com/a/b/pull/1?x", [PR]]
        out = self.rows(*[job(url=url, name="<img src=x>") for url in urls])
        for row in out["rows"]:
            self.assertEqual((row["links"], row["cells"][0], row["cells"][4]),
                             ([], "<img src=x>", "PR open, waiting for you"))

    def test_problem_is_said_in_words(self):
        bad, good = self.rows(job(problem=True, state="unfinished", url=None), job(url=None))["rows"]
        self.assertEqual(bad["cells"][4], "Problem did not finish")
        self.assertNotIn("Problem", good["cells"][4])

    def test_a_closed_job_that_did_not_finish_says_so(self):
        rows = self.rows(job(state="unfinished", url=None, closed=True), job(state="unfinished", url=None, closed="yes"),
                         job(state="merged", url=None, closed=True))["rows"]
        self.assertEqual([row["cells"][4] for row in rows], ["did not finish, closed", "did not finish", "merged"])

    def test_total_shows_only_when_more_exist(self):
        self.assertEqual(self.rows(*[job()] * 20, total=30)["count"], "Newest 20 of 30")
        self.assertEqual(self.rows(job())["count"], "")


if __name__ == "__main__":
    unittest.main()
