"""The Workloads tab in the page: groups, order, search, what is kept, and what a refresh leaves alone. The real
workloads.js runs under node with a small DOM. No browser, no network."""
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import subprocess
import unittest

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")
NOW = 1798538400            # 2026-12-29 10:00 UTC
HOUR, DAY = 3600, 86400
STORE = "greybeard-workloads-1"
HOSTILE = "<img src=x onerror=alert(1)>"

APP = r"""
const vm = require("vm"), fs = require("fs");
const plan = JSON.parse(fs.readFileSync(0, "utf8"));
let made = 0, active = null, picked = null;
class Node {
  constructor(tag) { Object.assign(this, {tag, childNodes: [], parentNode: null, dataset: {}, hidden: false, className: "", on: {}, attrs: {}, id: "", n: ++made}); }
  get firstChild() { return this.childNodes[0] || null; }
  get children() { return this.childNodes.filter(c => c.tag !== "#text"); }
  get options() { return this.childNodes; }
  set textContent(v) { this.childNodes.forEach(c => { c.parentNode = null; }); this.childNodes = []; if (this.tag === "#text") this.data = String(v);
    else if (v !== "") this.appendChild(text(v)); }
  get textContent() { return this.tag === "#text" ? this.data : this.childNodes.map(c => c.textContent).join(""); }
  set innerHTML(v) { throw new Error("innerHTML"); }
  detach() { if (this.contains(active)) active = null; const p = this.parentNode; if (p) p.childNodes.splice(p.childNodes.indexOf(this), 1); this.parentNode = null; }
  contains(o) { while (o) { if (o === this) return true; o = o.parentNode; } return false; }
  insertBefore(c, at) { c.detach(); this.childNodes.splice(at ? this.childNodes.indexOf(at) : this.childNodes.length, 0, c); c.parentNode = this; return c; }
  appendChild(c) { return this.insertBefore(c, null); }
  removeChild(c) { if (c.parentNode !== this) throw new Error("not a child"); c.detach(); return c; }
  replaceChild(c, old) { this.insertBefore(c, old); return this.removeChild(old); }
  closest(q) { let n = this; while (n && n.tag !== q) n = n.parentNode; return n; }
  querySelectorAll(q) { return [].concat(...this.childNodes.map(c => (c.tag === q ? [c] : []).concat(c.querySelectorAll(q)))); }
  addEventListener(type, run) { (this.on[type] = this.on[type] || []).push(run); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  focus() { active = this; }
}
const text = v => { const n = new Node("#text"); n.data = String(v); return n; };
const ids = {}, at = id => ids[id] || (ids[id] = Object.assign(new Node("div"), {id}));
plan.show.forEach(v => { const o = new Node("option"); o.value = v; at("wl-filter").appendChild(o); });
["job", "from", "pr", "submitted", "state"].forEach(k => { const th = new Node("th"), b = new Node("button"); b.setAttribute("data-sort", k);
  th.appendChild(b); at("wl-columns").appendChild(th); });
const main = new Node("main"); main.dataset.view = "workloads";
const document = {getElementById: at, createElement: t => new Node(t), createTextNode: text, querySelector: () => main, get activeElement() { return active; }};
const kept = plan.kept == null ? {} : {[plan.store]: plan.kept};
const localStorage = {getItem(k) { if (plan.locked) throw new Error("locked"); return k in kept ? kept[k] : null; },
  setItem(k, v) { if (plan.locked) throw new Error("locked"); kept[k] = v; }};
let body = null; const timers = [];
class XHR { open(m, path) { this.path = path; } setRequestHeader() {}
  send() { this.status = body ? 200 : 503; this.responseText = JSON.stringify(body); Promise.resolve().then(() => this.onload()); } }
const getSelection = () => ({isCollapsed: !picked, containsNode: node => node.contains(picked)});
const context = {document, window: {localStorage, getSelection}, localStorage, location: {hash: ""}, XMLHttpRequest: XHR, console, clearTimeout() {},
  setTimeout: run => { timers.push(run); return timers.length; }};
vm.createContext(context);
const fire = (node, type) => { let n = node; const event = {target: node}; while (n) { (n.on[type] || []).forEach(run => run(event)); n = n.parentNode; } };
const button = (key, value) => at("wl-rows").querySelectorAll("button").filter(b => b.getAttribute(key) === value)[0];
const look = () => ({
  rows: at("wl-rows").childNodes.map(tr => ({kind: tr.className.split(" ")[0], text: tr.childNodes.map(td => td.textContent), n: tr.n,
    links: tr.querySelectorAll("a").map(a => a.href), tags: [...new Set(["img", "script"].filter(t => tr.querySelectorAll(t).length))],
    fold: (tr.querySelectorAll("button")[0] || {attrs: {}}).attrs["aria-expanded"]})),
  focus: active && (active.id || active.getAttribute("data-open") || active.getAttribute("data-fold") || active.href), find: at("wl-find").value,
  sorted: at("wl-columns").childNodes.filter(th => th.attrs["aria-sort"]).map(th => [th.childNodes[0].getAttribute("data-sort"), th.attrs["aria-sort"]]),
  options: at("wl-filter").options.map(o => o.textContent), age: at("wl-age").textContent, problems: at("wl-problems").hidden ? "" : at("wl-problems").textContent,
  poke: at("wl-poke").hidden ? "" : at("wl-poke").textContent, empty: at("wl-empty").hidden ? "" : at("wl-empty").textContent, kept: kept[plan.store] || null});
const settle = () => new Promise(done => setImmediate(() => setImmediate(done)));
(async () => {
  body = plan.data;
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
  await settle();
  const out = [look()];
  for (const [what, a, b] of plan.steps) {
    if (what === "data") { body = a; timers.splice(0).forEach(run => run()); }
    else if (what === "sort") fire(at("wl-columns").childNodes.filter(th => th.childNodes[0].getAttribute("data-sort") === a)[0].childNodes[0], "click");
    else if (what === "set") { at(a).value = b; fire(at(a), a === "wl-find" ? "input" : "change"); }
    else if (what === "focus") (button(a, b) || at(a)).focus();
    else if (what === "link") at("wl-rows").querySelectorAll("a").filter(x => x.href.endsWith(a))[b].focus();
    else if (what === "select") picked = a === null ? null : at("wl-rows").querySelectorAll("span").concat(at("wl-rows").querySelectorAll("dd")).filter(x => x.textContent === a)[0];
    else fire(button(what, a), "click");
    await settle();
    out.push(look());
  }
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


class Options(HTMLParser):
    def __init__(self):
        super().__init__()
        self.at, self.found, self.ids = None, {}, set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.ids.add(a.get("id"))
        if tag == "select":
            self.at = a.get("id")
        elif tag == "option":
            self.found.setdefault(self.at, []).append(a["value"])


PAGE = Options()
PAGE.feed((HERE / "index.html").read_text())


def job(name, stage="finished", hours=1, who=None, pr=None, **more):
    ended = NOW - int(hours * HOUR) if stage == "finished" else None
    kind = dict(review="under-review", queued="queued", running="running", look="blocked", finished="completed")[stage]
    return dict(dict(workload=name, kind="general", lanes=["arm64"], issue=None, pull=pr, prs=[pr] if pr else [], stage=stage,
                     state=stage + " now", disposition=kind, reason="because", since=ended, ended=ended, submitted=NOW - int(hours * HOUR),
                     submitted_from="opened", submitter=dict(name=who, detail=who, source="declared" if who else None), sent_back=False,
                     poke=False, poke_reason=None, checks=[], soaks=[], owner={}, pin={}, bundle={}, latest=None, last_finished=None,
                     blocker=None, notes=None, retired=None), **more)


def answer(*rows, **more):
    return dict(dict(version=1, generated_at=NOW, stale=False, rows=list(rows), rows_total=len(rows), counts={}, problems={},
                     rules=dict(poke_after_s=DAY, quiet_after_s=3 * DAY), liveness={}), **more)


ROWS = (job("p/old", hours=200, who="Tyr", pr=5), job("q/new", hours=2, who="Tyr", pr=100), job("p/undated", submitted=None),
        job("p/mid", hours=30, who="Sindri", pr=9), job("p/run", "running", 3, "Ymir", 98), job("q/ask", "review", 1, pr=101, kind="submission"),
        job("q/ask", "look", 5, "Tyr", 90, poke=True, poke_reason="blocked for 2 d", issue=7))


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    def go(self, data, *steps, kept=None, **more):
        plan = dict(data=data, steps=steps, kept=kept if kept is None or isinstance(kept, str) else json.dumps(kept), store=STORE,
                    show=PAGE.found["wl-filter"], **more)
        done = subprocess.run([NODE, "-e", APP, str(HERE / "workloads.js")], input=json.dumps(plan), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def heads(self, look):
        return [(r["text"][0], r["fold"]) for r in look["rows"] if r["kind"] == "wl-head"]

    def names(self, look):
        return [r["text"][0] for r in look["rows"] if r["kind"] == "wl-row"]

    def test_by_stage_newest_first_and_old_ones_folded(self):
        first = self.go(answer(*ROWS))[0]
        self.assertEqual(self.heads(first), [("Waiting for review (1)", "true"), ("Running (1)", "true"), ("Needs a look (1)", "true"),
                                             ("Finished, last 7 days (3)", "true"), ("Older (1)", "false")])
        self.assertEqual(self.names(first), ["askq", "runp", "askq", "newq", "midp", "undatedp"])
        self.assertEqual(first["sorted"], [["submitted", "descending"]])
        self.assertEqual(first["age"], "As of 10:00. Times are UTC.")
        self.assertEqual(first["poke"], "1 needs a poke")
        self.assertIn("Waiting for review (1)", first["options"])
        row = first["rows"][1]
        self.assertEqual((row["text"][:5], row["links"]), (["askq", "Not known", "PR 101", "today 09:00", "review now"],
                                                           ["https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/101"]))

    def test_nothing_waits_for_review(self):
        rows = self.go(answer(job("p/a")))[0]["rows"]
        self.assertEqual([r["text"][0] for r in rows], ["Waiting for review (0)", "Nothing waits for review.", "Finished, last 7 days (1)", "ap"])

    def test_every_column_sorts_both_ways_within_its_group_and_unknown_is_last(self):
        done = [r for r in ROWS if r["stage"] == "finished"][1:]
        out = self.go(answer(*done), *[["sort", k] for k in ("submitted", "job", "job", "from", "from", "pr", "pr", "state")])
        self.assertEqual([self.names(o) for o in out[1:8]],
                         [["midp", "newq", "undatedp"], ["midp", "newq", "undatedp"], ["undatedp", "newq", "midp"],
                          ["midp", "newq", "undatedp"], ["newq", "midp", "undatedp"], ["newq", "midp", "undatedp"], ["midp", "newq", "undatedp"]])
        self.assertEqual([o["sorted"][0] for o in out[1:4]], [["submitted", "ascending"], ["job", "ascending"], ["job", "descending"]])

    def test_groups_by_submitter_project_and_none(self):
        out = self.go(answer(*ROWS), ["set", "wl-group", "submitter"], ["set", "wl-group", "project"], ["set", "wl-group", "none"])
        self.assertEqual([h for h, _ in self.heads(out[1])], ["Sindri (1)", "Tyr (3)", "Ymir (1)", "Not known (2)"])
        self.assertEqual([h for h, _ in self.heads(out[2])], ["p (4)", "q (3)"])
        self.assertEqual((self.heads(out[3]), len(self.names(out[3]))), ([], 7))

    def test_a_search_finds_in_folded_groups(self):
        out = self.go(answer(*ROWS), *[["set", "wl-find", t] for t in ("old", "tyr", "#101", "pr 5", "RUNNING now", "7", "nobody", "")])
        self.assertEqual([self.names(o) for o in out[1:7]],
                         [["oldp"], ["askq", "newq", "oldp"], ["askq"], ["oldp"], ["runp"], ["askq"]])
        self.assertEqual(out[7]["empty"], "No job matches.")
        self.assertEqual(self.names(out[8]), self.names(out[0]))        # and folds them again

    def test_the_show_menu(self):
        rows = ROWS + (job("p/back", "look", 4, sent_back=True), job("p/gone", hours=500, disposition="retired"),
                       job("p/x86", "queued", 9, disposition="running"))
        want = {"": 10, "poke": 1, "review": 1, "sent-back": 1, "queued": 1, "running": 1, "failed-awaiting-fix": 0, "blocked": 2,
                "not-submitted": 0, "completed": 4, "retired": 1}
        self.assertEqual(set(want), set(PAGE.found["wl-filter"]))
        out = self.go(answer(*rows), *[["set", "wl-filter", f] for f in PAGE.found["wl-filter"]])
        for value, label, look in zip(PAGE.found["wl-filter"], out[0]["options"], out[1:]):
            self.assertTrue(label.endswith("(%d)" % want[value]), label)
            if value:
                self.assertEqual(len(self.names(look)), want[value], value)

    def test_choices_survive_a_refresh_and_a_reload(self):
        key = "job:q/new"
        out = self.go(answer(*ROWS), ["data-open", key], ["data-fold", "stage:older"], ["data-fold", "stage:running"], ["sort", "job"],
                      ["data", answer(*ROWS, generated_at=NOW + 5)])
        self.assertEqual([r["text"] for r in out[4]["rows"]], [r["text"] for r in out[5]["rows"]])
        self.assertEqual(len([r for r in out[5]["rows"] if r["kind"] == "wl-details"]), 1)
        again = self.go(answer(*ROWS), kept=out[5]["kept"])[0]
        self.assertEqual([r["text"] for r in again["rows"]], [r["text"] for r in out[5]["rows"]])
        self.assertEqual(self.heads(again)[1], ("Running (1)", "false"))
        out = self.go(answer(*ROWS), ["set", "wl-find", "tyr"], ["set", "wl-filter", "poke"], ["set", "wl-group", "project"])
        again = self.go(answer(*ROWS), kept=out[-1]["kept"])[0]
        self.assertEqual((again["find"], [r["text"] for r in again["rows"]]), ("tyr", [r["text"] for r in out[-1]["rows"]]))

    def test_a_refresh_leaves_what_did_not_change_alone(self):
        key = "job:q/new"
        changed = [dict(r, state="running, one more") if r["workload"] == "p/run" else r for r in ROWS]
        changed.append(job("p/just-in", "review", 0.1))
        out = self.go(answer(*ROWS), ["data-open", key], ["focus", "data-open", key], ["data", answer(*changed)],
                      ["focus", "data-open", "job:p/run"], ["data", answer(*ROWS)], ["focus", "wl-find", ""], ["data", answer(*changed)])
        nodes = [{r["n"] for r in o["rows"]} for o in out]
        self.assertEqual(len(nodes[2] - nodes[3]), 2)           # the changed row and the header whose count changed
        self.assertEqual((out[3]["focus"], out[5]["focus"], out[7]["focus"]), (key, "job:p/run", "wl-find"))

    def test_a_refresh_gives_the_focus_back_to_a_link(self):
        key, repo = "job:q/new", "https://github.com/Alex-Pennington/greybeard-pi-cluster/"
        changed = [dict(r, state="one more") if r["workload"] == "q/new" else r for r in ROWS]
        for at in (0, 1):               # the link in the row, then the one in the open details
            out = self.go(answer(*ROWS), ["data-open", key], ["link", "pull/100", at], ["data", answer(*changed)])
            self.assertEqual(out[3]["focus"], repo + "pull/100")
            self.assertNotEqual([r["n"] for r in out[2]["rows"]], [r["n"] for r in out[3]["rows"]])

    def test_a_refresh_leaves_a_row_with_selected_text_until_the_selection_is_gone(self):
        key = "job:q/new"
        changed = [dict(r, state="one more", reason="another") if r["workload"] == "q/new" else
                   dict(r, state="two more") if r["workload"] == "p/mid" else r for r in ROWS]
        for chosen in ("finished now", "because"):      # in the row, then in its details
            out = self.go(answer(*ROWS), ["data-open", key], ["select", chosen if chosen != "finished now" else "new", None],
                          ["data", answer(*changed)], ["select", None], ["data", answer(*changed)])
            kept = lambda look: [r["n"] for r in look["rows"] if r["text"][0] == "newq" or r["kind"] == "wl-details"]
            said = lambda look: " ".join(t for r in look["rows"] for t in r["text"])
            row = 0 if chosen == "finished now" else 1
            self.assertEqual(kept(out[3])[row], kept(out[2])[row])
            self.assertIn("two more", said(out[3]))                 # the others do change
            self.assertNotEqual(kept(out[5])[row], kept(out[2])[row])
            self.assertIn("one more", said(out[5]))

    def test_open_details_follow_a_pull_request_to_its_job(self):
        asks = lambda name: job(name, "review", 1, pr=101, kind="submission")
        for before, after in ((asks("p/x"), job("p/x", "queued", 1, pr=101)), (asks("PR 101"), asks("p/x"))):
            out = self.go(answer(before), ["data-open", "pr101:" + before["workload"]], ["data", answer(after)])
            self.assertEqual(len([r for r in out[2]["rows"] if r["kind"] == "wl-details"]), 1, before["workload"])
        out = self.go(answer(asks("p/x")), ["data-open", "pr101:p/x"], ["data", answer(job("p/x", pr=7))])   # another one's run
        self.assertEqual([r for r in out[2]["rows"] if r["kind"] == "wl-details"], [])

    def test_state_sorts_finish_dates_by_time(self):
        rows = [job("p/a", hours=50, state="Finished 9 Dec 10:00"), job("p/b", hours=30, state="Finished 10 Dec 10:00"),
                job("p/c", hours=1, state="Finished today 09:00")]
        out = self.go(answer(*rows), ["sort", "state"], ["sort", "state"])
        self.assertEqual([self.names(o) for o in out[1:]], [["ap", "bp", "cp"], ["cp", "bp", "ap"]])

    def test_a_narrow_window_does_not_cut_a_date(self):
        style = (HERE / "style.css").read_text()     # the date keeps its own width; only the name may be cut
        self.assertIn("grid-template-columns: fit-content(42%) max-content minmax(0, 1fr) auto auto;", style)
        self.assertNotIn(".wl-at { font-size: 13px; color: var(--muted); overflow: hidden", style)

    def test_a_lost_answer_keeps_the_page(self):
        out = self.go(answer(*ROWS), ["data", None], ["data", dict(version=2)])
        for look in out[1:]:
            self.assertEqual([r["n"] for r in look["rows"]], [r["n"] for r in out[0]["rows"]])
            self.assertIn("Retrying", look["age"])

    def test_stored_garbage_is_ignored(self):
        plain = [r["text"] for r in self.go(answer(*ROWS))[0]["rows"]]
        for kept in ("{", "null", "7", "[]", dict(group="x", sort="__proto__", dir=3, filter="constructor", find=7, folds=[1], open="x"),
                     dict(sort="job", dir="up", folds={"stage:running": "yes"}, open={"a": 1}), dict(find="x" * 101)):
            self.assertEqual([r["text"] for r in self.go(answer(*ROWS), kept=kept)[0]["rows"]], plain, kept)
        out = self.go(answer(*ROWS), ["data-fold", "stage:older"], locked=True)
        self.assertIn(("Older (1)", "true"), self.heads(out[1]))

    def test_hostile_text_stays_text(self):
        bad = job(HOSTILE + "/x", "look", who=HOSTILE, state=HOSTILE, reason=HOSTILE, notes=HOSTILE, pull="1/../../evil", issue="javascript:alert(1)",
                  prs=["9", 3, -1], blocker=dict(text=HOSTILE, date=HOSTILE), poke=True, poke_reason=HOSTILE, owner=dict(text=HOSTILE))
        out = self.go(answer(bad, problems={HOSTILE: HOSTILE}), ["data-open", "job:" + HOSTILE + "/x"])[1]
        whole = " ".join(t for r in out["rows"] for t in r["text"])
        self.assertGreater(whole.count(HOSTILE), 7)
        self.assertEqual([r["tags"] for r in out["rows"] if r["tags"]], [])
        self.assertEqual([a for r in out["rows"] for a in r["links"]], ["https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/3"])
        self.assertIn(HOSTILE, out["problems"])
        self.assertNotIn("innerHTML", (HERE / "workloads.js").read_text())

    def test_the_page_has_what_the_script_asks_for(self):
        import re
        asked = set(re.findall(r'\$\("([\w-]+)"\)', (HERE / "workloads.js").read_text()))
        self.assertEqual(asked - PAGE.ids, set())


if __name__ == "__main__":
    unittest.main()
