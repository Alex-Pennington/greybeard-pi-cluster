"""Cluster watch and Host health: which panel is on which tab, how an address picks the tab, and the links in
"Needs a look". The real app.js and runs.js run under node with a stub DOM. No browser, no network."""
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")

CLUSTER = {"pulse", "attention", "lanes", "soak-runs", "runs", "work", "queue", "soak", "tp-heading", "wave-heading"}
HOST = {"hh", "hh-detail", "hh-pi", "hw-heading", "fleet-heading", "x86", "health-heading"}


class Tabs(HTMLParser):
    """Each direct child of <main> that has a data-view, with every id inside it; and the tab buttons."""
    FLAT = {"input", "br", "img", "meta", "link", "option", "source", "hr", "col", "wbr"}

    def __init__(self):
        super().__init__()
        self.depth, self.part, self.parts, self.buttons, self.views = None, None, [], [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "main":
            self.depth = 0
        if self.depth is None or tag in self.FLAT or tag == "main":
            return
        self.depth += 1
        if self.depth == 1 and "data-view" in a:
            self.part = [a["data-view"], set()]
            self.parts.append(self.part)
        if self.part and "id" in a:
            self.part[1].add(a["id"])
        if a.get("id") == "views":
            self.views = self.depth
        elif self.views and tag == "button":
            self.buttons.append([a.get("data-view"), ""])

    def handle_endtag(self, tag):
        if self.depth is None or tag in self.FLAT:
            return
        if tag == "main":
            self.depth = None
            return
        if self.views == self.depth:
            self.views = None
        self.depth -= 1
        if self.depth == 0:
            self.part = None

    def handle_data(self, data):
        if self.views and self.buttons and data.strip():
            self.buttons[-1][1] += data.strip()


def page():
    found = Tabs()
    found.feed((HERE / "index.html").read_text())
    parts = {}
    for view, inside in found.parts:
        parts.setdefault(view, set()).update(inside)
    return found.buttons, parts


class Layout(unittest.TestCase):
    def test_the_buttons(self):
        buttons, _ = page()
        self.assertEqual(buttons, [["cluster", "Cluster watch"], ["host", "Host health"], ["tyr", "Tyr"],
                                   ["dispatch", "Dispatch"], ["workloads", "Workloads"]])

    def test_each_panel_is_on_its_tab(self):
        _, parts = page()
        self.assertTrue(CLUSTER <= parts["cluster"], CLUSTER - parts["cluster"])
        self.assertTrue(HOST <= parts["host"], HOST - parts["host"])
        self.assertFalse(HOST & parts["cluster"])
        self.assertFalse(CLUSTER & parts["host"])

    def test_each_tab_hides_the_others_and_no_app_js_shows_both_cluster_tabs(self):
        css = (HERE / "style.css").read_text()
        for name in ("tyr", "dispatch", "workloads"):
            self.assertIn("main:not([data-view=%s]) > [data-view=%s]" % (name, name), css)
        for name in ("cluster", "host"):
            # Without app.js (wkhtmltoimage) main has no data-view and shows both, as the one Cluster tab did.
            self.assertIn("main[data-view]:not([data-view=%s]) > [data-view=%s]" % (name, name), css)
        self.assertNotRegex(css, r"main\[data-view=\w+\] > \[data-view=cluster\]")

    def test_the_buttons_wrap_rather_than_widen_the_page(self):
        rule = re.search(r"\n\.views \{([^}]*)\}", (HERE / "style.css").read_text()).group(1)
        self.assertIn("flex-wrap: wrap", rule)
        self.assertIn("max-width: 100%", rule)


APP = r"""
const vm = require("vm"), fs = require("fs");
const plan = JSON.parse(fs.readFileSync(0, "utf8"));
class Node {
  constructor(tag) { Object.assign(this, {tag, children: [], dataset: {}, style: {}, hidden: false, className: "", on: {}, attrs: {}});
    this.classList = {add() {}, remove() {}, toggle() {}, contains: () => false}; }
  set textContent(v) { this.children = v === "" ? [] : [String(v)]; }
  get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); }
  get firstChild() { return this.children[0]; }
  appendChild(c) { this.children.push(c); return c; }
  removeChild(c) { this.children.splice(this.children.indexOf(c), 1); }
  append(...c) { this.children.push(...c); }
  replaceChildren(...c) { this.children = c; }
  remove() {}
  closest(q) { return this.view ? this : this.up ? this.up.closest(q) : null; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  addEventListener(type, run) { (this.on[type] ||= []).push(run); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute() {}
  scrollIntoView() { scrolled.push(this.id); }
}
const scrolled = [], asked = [], replaced = [], ids = {};
const main = new Node("main");
const at = id => { if (!ids[id]) { ids[id] = new Node("div"); ids[id].id = id; } return ids[id]; };
for (const name of ["cluster", "host", "tyr", "dispatch", "workloads"]) {
  const b = new Node("button"); b.dataset.view = name; at("views").append(b);
}
// A few sections with their tab, so an anchor to a section opens its tab.
for (const [id, view] of [["x86", "host"], ["queue", "cluster"], ["runs", "cluster"]]) {
  const part = at(id); part.view = true; part.dataset.view = view;
}
at("tiles").up = (() => { const f = new Node("section"); f.view = true; f.dataset.view = "host"; return f; })();
const listeners = {};
const location = {hash: plan.hash, search: "", pathname: plan.at};
const document = {getElementById: id => plan.missing && plan.missing.includes(id) ? null : at(id), createElement: tag => new Node(tag),
  createElementNS: (ns, tag) => new Node(tag), createTextNode: String, querySelector: q => q === "main" ? main : new Node("x"),
  querySelectorAll: () => [], addEventListener() {}, hidden: false, title: "Cluster watch · Greybeard", activeElement: null};
class XHR { open(m, path) { this.path = path; } setRequestHeader() {} send() { asked.push(this.path); } }
const context = {document, Node, XMLHttpRequest: XHR, location,
  history: {replaceState: (s, t, url) => { replaced.push(url); }}, AbortController, console, performance, URLSearchParams,
  fetch: path => { asked.push(path); return new Promise(() => {}); },
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  addEventListener: (type, run) => { (listeners[type] ||= []).push(run); },
  matchMedia: () => ({matches: false, addEventListener() {}})};
context.window = context;
vm.createContext(context);
for (const file of process.argv.slice(1)) vm.runInContext(fs.readFileSync(file, "utf8"), context);
const out = [];
const look = () => ({view: main.dataset.view, replaced: replaced.slice(-1)[0], asked: asked.splice(0), scrolled: scrolled.splice(0),
  pressed: at("views").children.filter(b => b.attrs["aria-pressed"] === "true").map(b => b.dataset.view)});
setImmediate(() => {
  out.push(look());
  for (const hash of plan.then || []) {
    location.hash = hash;
    for (const run of listeners.hashchange || []) run({});
    out.push(look());
  }
  console.log(JSON.stringify(out));
});
"""


@unittest.skipUnless(NODE, "node is not installed")
class Address(unittest.TestCase):
    def go(self, hash, at="/", then=()):
        done = subprocess.run([NODE, "-e", APP, str(HERE / "app.js")], input=json.dumps(dict(hash=hash, at=at, then=list(then))),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_the_old_tab_name_and_a_bare_address_open_cluster_watch_on_both_pages(self):
        for at in ("/", "/dispatch/watch/"):
            for hash in ("", "#cluster", "#nonsense"):
                first = self.go(hash, at)[0]
                self.assertEqual((first["view"], first["pressed"], first["replaced"]), ("cluster", ["cluster"], at), (at, hash))

    def test_host_health_has_its_own_address(self):
        for at in ("/", "/dispatch/watch/"):
            first = self.go("#host", at)[0]
            self.assertEqual((first["view"], first["pressed"], first["replaced"]), ("host", ["host"], "#host"))

    def test_a_link_to_a_section_opens_the_tab_that_holds_it(self):
        self.assertEqual(self.go("#x86")[0]["view"], "host")
        self.assertEqual(self.go("#queue")[0]["view"], "cluster")
        self.assertEqual(self.go("#tiles")[0]["view"], "host")       # an id inside a section of the tab

    def test_a_link_followed_on_the_page_changes_the_tab(self):
        out = self.go("", then=["#host", "#cluster", "#x86", "#workloads", "#tyr"])
        self.assertEqual([o["view"] for o in out], ["cluster", "host", "cluster", "host", "workloads", "tyr"])
        self.assertEqual(out[3]["scrolled"], ["x86"])

    def test_host_usage_is_asked_for_on_host_health_only(self):
        self.assertIn("api/hosts", self.go("#host")[0]["asked"])
        self.assertNotIn("api/hosts", self.go("")[0]["asked"])


RUNS = r"""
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
  querySelectorAll() { return []; }
  addEventListener() {}
  setAttribute() {}
}
class XHR {
  open(m, path) { this.path = path; } setRequestHeader() {}
  send() { const body = bodies[this.path]; this.status = body ? 200 : 404; this.responseText = JSON.stringify(body || null);
    Promise.resolve().then(() => this.onload()); }
}
const ids = {};
const document = {getElementById: id => ids[id] ||= new Node("div"), createElement: tag => new Node(tag),
  createElementNS: (ns, tag) => new Node(tag), createTextNode: String, querySelector: () => new Node("main"), activeElement: null};
const context = {document, XMLHttpRequest: XHR, setTimeout: () => 0, clearTimeout() {}, console, Date, Math, JSON};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
setImmediate(() => setImmediate(() => {
  const links = n => typeof n === "string" ? [] : (n.tag === "a" ? [n.href] : []).concat(...n.children.map(links));
  console.log(JSON.stringify(ids["attention-items"].children.map(li => [li.textContent, links(li)])));
}));
"""


@unittest.skipUnless(NODE, "node is not installed")
class Attention(unittest.TestCase):
    def test_items_about_a_host_lead_to_host_health_and_the_rest_do_not(self):
        counts = dict(running=0, queued=0, completed=0, interrupted=0, failed=0)
        status = dict(version=1, generated_at=1, stale=False, queue={}, recent=[], waves=[],
                      fleet=dict(held=2, holds=dict(power=2), ready=78, expected=80), x86=dict(available=False, reason="unreadable"))
        runs = dict(version=1, runs=[], lanes=dict(arm64=dict(empty_reason="Nothing eligible.")),
                    run_counts=dict(primary=counts, soak=counts), soak_queue=dict(lanes=[]))
        done = subprocess.run([NODE, "-e", RUNS, str(HERE / "runs.js")],
                              input=json.dumps({"api/status": status, "api/runs": runs}), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        items = {text.split(" ")[0] + " " + text.split(" ")[1]: links for text, links in json.loads(done.stdout)}
        self.assertEqual(items["2 Pi"], ["#host"])
        self.assertEqual(items["x86 status"], ["#x86"])
        self.assertEqual(items["The arm64"], [])

    def test_the_held_item_promises_no_return_it_cannot_keep(self):
        counts = dict(running=0, queued=0, completed=0, interrupted=0, failed=0)
        status = dict(version=1, generated_at=1, stale=False, queue={}, recent=[], waves=[],
                      fleet=dict(held=2, holds=dict(swap=1, power=1), ready=78, expected=80), x86=dict(available=False, reason="unreadable"))
        runs = dict(version=1, runs=[], lanes={}, run_counts=dict(primary=counts, soak=counts), soak_queue=dict(lanes=[]))
        done = subprocess.run([NODE, "-e", RUNS, str(HERE / "runs.js")],
                              input=json.dumps({"api/status": status, "api/runs": runs}), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        held = next(text for text, _ in json.loads(done.stdout) if text.startswith("2 Pi"))
        self.assertNotIn("readmits", held)
        self.assertNotIn("five minutes", held)
        self.assertIn("Host health", held)

    def test_a_deploy_or_an_operator_stop_is_not_an_item(self):
        counts = dict(running=0, queued=0, completed=0, interrupted=0, failed=0)
        status = dict(version=1, generated_at=1, stale=False, queue={}, recent=[], waves=[],
                      fleet=dict(held=0, holds={}, ready=80, expected=80), x86=dict(available=True, hosts=[], slots_ready=0))

        def cut(*why):
            return [dict(n=n, status="interrupted", failure=f) for n, f in enumerate(why)]
        built, stop, real = "reviewed build changed", "operator stop", "controller restart limit"

        def run(title, *why):
            return dict(kind="primary", key=title, title=title, status="running", started=1, restarts=len(why),
                        links=cut(*why) + [dict(n=9, status="running", failure=None)])
        runs = dict(version=1, runs=[run("a/planned", built, built, stop, built), run("a/real", real, built, real, real)],
                    lanes={}, run_counts=dict(primary=counts, soak=counts),
                    soak_queue=dict(lanes=[dict(lane="arm64", rows=[
                        dict(workload="b/planned", passes=cut(built, built, built, stop)),
                        dict(workload="b/real", passes=cut(real, real, built, real))])]))
        done = subprocess.run([NODE, "-e", RUNS, str(HERE / "runs.js")],
                              input=json.dumps({"api/status": status, "api/runs": runs}), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        text = [t for t, _ in json.loads(done.stdout)]
        self.assertEqual(len(text), 2, text)
        self.assertIn("b/real soak: 3 of its last 4 passes were interrupted (last: controller restart limit).", text[0])
        self.assertIn("a/real: 3 unplanned restarts since", text[1])


if __name__ == "__main__":
    unittest.main()
