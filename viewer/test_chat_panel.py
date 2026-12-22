"""The chat panel (chat.js), run under node with a small DOM, a hand-moved clock and a scripted chat service.

No browser, no network. app.js and chat.js are the real files. Each test is a short script that drives the page
and checks it with node's assert; the sample answers follow greybeard-dispatch README, "Tyr in the window"."""
import http.client
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import unittest

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")

HARNESS = r"""
const vm = require("vm"), fs = require("fs"), assert = require("assert").strict, {webcrypto} = require("crypto");
class Node {
  constructor(tag) { Object.assign(this, {tag, kids: [], dataset: {}, style: {}, hidden: false, className: "", value: "", attrs: {},
    disabled: false, readOnly: false, open: false, on: {}, parent: null, scrollTop: 0, scrollHeight: 0, clientHeight: 0});
    this.classList = {add() {}, remove() {}, toggle() {}, contains: () => false}; }
  get children() { return this.kids.filter(k => k instanceof Node); }
  get textContent() { return this.kids.map(k => typeof k === "string" ? k : k.textContent).join(""); }
  set textContent(v) { this.kids = [String(v)]; }
  set innerHTML(v) { throw new Error("innerHTML"); }
  get firstChild() { return this.kids[0] || null; }
  get lastElementChild() { return this.children.at(-1) || null; }
  get firstElementChild() { return this.children[0] || null; }
  get nextSibling() { const all = this.parent.kids; return all[all.indexOf(this) + 1] || null; }
  put(at, list) { for (const k of list) { if (k instanceof Node) { k.remove(); k.parent = this; }
    this.kids.splice(at === null ? this.kids.length : at++, 0, k instanceof Node ? k : String(k)); } }
  append(...c) { this.put(null, c); }
  prepend(...c) { this.put(0, c); }
  before(...c) { this.parent.put(this.parent.kids.indexOf(this), c); }
  insertBefore(node, ref) { this.put(ref ? this.kids.indexOf(ref) : null, [node]); }
  replaceChildren(...c) { this.kids = []; this.append(...c); }
  remove() { if (this.parent) this.parent.kids = this.parent.kids.filter(k => k !== this); this.parent = null; }
  closest() { return new Node("table"); }
  all(test) { return this.children.flatMap(k => [...(test(k) ? [k] : []), ...k.all(test)]); }
  querySelector(q) { return this.all(k => k.tag === q)[0] || null; }
  querySelectorAll(q) { return this.all(k => k.tag === q); }
  addEventListener(type, run) { (this.on[type] ||= []).push(run); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  removeAttribute(k) { delete this.attrs[k]; }
  focus() {}
}
const kept = new Map();                       // sessionStorage: outlives a reload
const settle = async () => { for (let i = 0; i < 40; i++) await new Promise(setImmediate); };
const state = more => Object.assign({state: "ready", reason: "Tyr is listening.", since: 1, host: "munin", session_id: "s",
  question: null, pending: [], epoch: "e1", last: 0}, more);
const NEVER = state({state: "down", reason: "Not started yet. The first message starts Tyr."});
const IDLE = state({state: "down", reason: "Stopped after 4 h idle to give the memory back. The next message starts Tyr again."});
const ASK = {question_id: "q1", questions: [{question: "Merge it?", header: "Merge", multiSelect: false,
  options: [{label: "Yes", description: "Merge now"}, {label: "No", description: "Leave it"}]}]};

// One page load. at: the address, hash: the tab. Its polls wait in p.polls until the test answers them.
async function load({at = "/dispatch/watch/", hash = "#dispatch", coarse = false, storage = true} = {}) {
  const ids = {}, p = {asked: [], polls: [], posts: [], timers: [], now: 1000, seq: 0};
  p.at = id => { if (!ids[id]) { ids[id] = new Node("div"); ids[id].id = id; } return ids[id]; };
  for (const name of ["cluster", "host", "dispatch", "workloads"]) {
    const b = new Node("button"); b.dataset.view = name; b.textContent = name; p.at("views").append(b); p[name] = b;
  }
  for (const id of ["chat-panel", "chat-question", "chat-note", "chat-stop", "chat-newer"]) p.at(id).hidden = true;
  const main = new Node("main");
  p.document = {getElementById: p.at, createElement: t => new Node(t), createElementNS: (n, t) => new Node(t), hidden: false,
    title: "Cluster watch · Greybeard", on: {}, querySelector: q => q === "main" ? main : new Node("x"), querySelectorAll: () => [],
    addEventListener(type, run) { (p.document.on[type] ||= []).push(run); }};
  class Clock extends Date { static now() { return p.now; } }
  const context = {document: p.document, Node, location: {hash, search: "", pathname: at}, history: {replaceState() {}}, URL, console,
    performance, AbortController, crypto: webcrypto, Date: Clock, addEventListener() {},
    matchMedia: q => ({matches: q.includes("coarse") && coarse, addEventListener() {}}), setInterval: () => 0,
    setTimeout: (run, ms) => { p.timers.push({id: ++p.seq, run, due: p.now + (ms || 0), ms}); return p.seq; },
    clearTimeout: id => { p.timers = p.timers.filter(t => t.id !== id); },
    sessionStorage: {getItem: k => { if (!storage) throw new Error("denied"); return kept.has(k) ? kept.get(k) : null; },
      setItem: (k, v) => { if (!storage) throw new Error("denied"); kept.set(k, String(v)); },
      removeItem: k => { if (!storage) throw new Error("denied"); kept.delete(k); }},
    fetch: (url, opts = {}) => new Promise((done, lost) => {
      if (!String(url).includes("/chat/")) return lost(new TypeError("network"));
      const call = {url, opts, method: opts.method || "GET", body: opts.body ? JSON.parse(opts.body) : null, open: true};
      const end = (f, v) => { call.open = false; p.polls = p.polls.filter(c => c !== call); p.posts = p.posts.filter(c => c !== call); f(v); };
      call.answer = (status, body) => { end(done, {type: "basic", status, ok: status < 300,
        json: async () => { if (body === undefined) throw new SyntaxError("html"); return body; }}); return settle(); };
      call.redirect = () => { end(done, {type: "opaqueredirect", status: 0, ok: false, json: async () => { throw new Error(); }}); return settle(); };
      call.fail = () => { end(lost, new TypeError("network")); return settle(); };
      opts.signal?.addEventListener("abort", () => { if (call.open) { call.aborted = true; end(lost, new Error("AbortError")); } });
      p.asked.push(call);
      (call.method === "GET" ? p.polls : p.posts).push(call);
    })};
  context.window = context;
  vm.createContext(context);
  for (const file of process.argv.slice(1)) vm.runInContext(fs.readFileSync(file, "utf8"), context);
  p.seen = 0;
  p.poll = () => { assert.equal(p.polls.length, 1, "exactly one poll is open"); return p.polls[0]; };
  p.post = () => { assert.equal(p.posts.length, 1, "exactly one POST is open"); return p.posts[0]; };
  p.wait = () => Number(new URL(p.poll().url, "https://x/dispatch/watch/").searchParams.get("wait"));
  // The service answers the open poll with these events and this state.
  p.say = (events = [], st = {}, more = {}) => p.poll().answer(200, Object.assign({epoch: "e1", reset: false,
    events: events.map(e => Object.assign({id: ++p.seen, ts: p.seen}, e)), last: p.seen, state: state(st)}, more));
  p.fire = async (id, type, more = {}) => { let stopped = false;
    const node = typeof id === "string" ? p.at(id) : id;
    for (const run of node.on[type] || []) run(Object.assign({target: node, preventDefault() { stopped = true; }}, more));
    await settle(); return stopped; };
  p.tab = async name => { p[name].on.click.forEach(run => run({target: p[name]})); await p.fire("views", "click"); };
  p.look = async hidden => { p.document.hidden = hidden; for (const run of p.document.on.visibilitychange || []) run({}); await settle(); };
  p.pass = async ms => { p.now += ms; const due = p.timers.filter(t => t.due <= p.now); p.timers = p.timers.filter(t => t.due > p.now);
    due.forEach(t => t.run()); await settle(); };
  p.type = async text => { p.at("chat-text").value = text; await p.fire("chat-text", "input"); };
  p.send = () => p.fire("chat-form", "submit");
  p.text = id => p.at(id).textContent;
  p.log = () => p.at("chat-log").children.map(k => k.textContent);
  p.buttons = id => p.at(id).querySelectorAll("button");
  p.press = async (id, label) => { const b = p.buttons(id).find(b => b.textContent.startsWith(label));
    assert.ok(b, "a button " + label); if (b.type === "submit") return p.fire(id, "submit"); await p.fire(b, "click"); };
  await settle();
  return p;
}
(async () => { await eval("(async () => {" + fs.readFileSync(0, "utf8") + "\n})()"); console.log("done"); })()
  .catch(error => { console.error(error); process.exit(1); });
"""


@unittest.skipUnless(NODE, "node is not installed")
class Panel(unittest.TestCase):
    def run_page(self, script):
        done = subprocess.run([NODE, "-e", HARNESS, str(HERE / "app.js"), str(HERE / "chat.js")], input=script,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "done"), done.stderr)

    # ---- where it lives and when it asks

    def test_the_open_page_shows_the_link_and_never_asks(self):
        self.run_page("""
          for (const at of ["/", "/dispatch/", "/x/dispatch/watch/y"]) {
            const p = await load({at});
            assert.equal(p.asked.length, 0);
            assert.equal(p.at("chat-panel").hidden, true);
            assert.equal(p.at("chat-link").hidden, false);
          }""")

    def test_the_signed_in_page_asks_once_at_a_time_from_the_last_event(self):
        self.run_page("""
          const p = await load();
          assert.deepEqual([p.at("chat-panel").hidden, p.at("chat-link").hidden], [false, true]);
          assert.match(p.poll().url, /^\\.\\.\\/chat\\/events\\?after=0&/);
          assert.equal(p.wait(), 0);
          assert.deepEqual([p.poll().opts.credentials, p.poll().opts.redirect, p.poll().opts.cache], ["same-origin", "manual", "no-store"]);
          await p.say([{kind: "tyr", text: "Hello"}]);
          assert.match(p.poll().url, /after=1&epoch=e1&wait=25$/);""")

    def test_it_polls_only_while_the_panel_is_visible(self):
        self.run_page("""
          const p = await load({hash: ""});
          const events = () => p.asked.filter(c => /events/.test(c.url));
          assert.equal(events().length, 0);
          await p.poll().answer(200, state());      // the question check, not the long poll
          await p.tab("dispatch");
          await p.say();
          const open = p.poll();
          await p.tab("cluster");
          assert.ok(open.aborted); assert.equal(p.polls.length, 0);
          for (let i = 0; i < 4; i++) { await p.pass(50000); if (p.polls.length) await p.poll().answer(200, state()); }
          assert.equal(events().length, 2);
          await p.tab("dispatch");
          assert.equal(p.wait(), 0);
          await p.look(true);
          assert.equal(p.polls.length, 0);
          await p.look(false);
          assert.equal(p.wait(), 0);
          assert.doesNotMatch(p.text("chat-state"), /answer/);""")

    def test_errors_make_the_delay_grow_and_a_good_answer_resets_it(self):
        self.run_page("""
          const p = await load();
          const delays = [];
          for (let i = 0; i < 8; i++) {
            await (i % 2 ? p.poll().fail() : p.poll().answer(502));
            assert.equal(p.polls.length, 0);
            let waited = 0;
            while (!p.polls.length) { await p.pass(1000); waited++; assert.ok(waited < 100); }
            delays.push(waited);
          }
          assert.deepEqual(delays, [2, 4, 8, 16, 32, 60, 60, 60]);
          assert.match(p.text("chat-state"), /chat service does not answer/);
          await p.say();
          assert.equal(p.text("chat-state"), "Tyr is listening");
          await p.poll().fail(); await p.pass(2000);
          assert.equal(p.polls.length, 1);""")

    def test_a_poll_that_never_ends_is_given_up(self):
        self.run_page("""
          const p = await load(); await p.say();
          const open = p.poll();
          await p.pass(24000); assert.ok(open.open);
          await p.pass(12000); assert.ok(open.aborted);""")

    def test_an_empty_answer_at_once_does_not_make_a_storm(self):
        self.run_page("""
          const p = await load(); await p.say(); await p.say();
          assert.equal(p.polls.length, 0);
          await p.pass(1000); assert.equal(p.polls.length, 1);""")

    def test_it_asks_sooner_while_the_state_can_change_without_an_event(self):
        # The service ends a long poll for an event, not for a change of state alone.
        self.run_page("""
          const p = await load();
          await p.say([], IDLE); assert.equal(p.wait(), 25);
          await p.say([{kind: "alex", uuid: "u", text: "x"}], Object.assign({}, IDLE, {pending: [{uuid: "u", text: "x", ts: 1, status: "waiting"}]}));
          assert.equal(p.wait(), 2);
          await p.say([{kind: "delivered", uuid: "u"}], {state: "starting"}); assert.equal(p.wait(), 2);
          await p.say([{kind: "activity", text: "Bash: x"}], {state: "working"}); assert.equal(p.wait(), 25);
          await p.say([{kind: "turn_end", how: "done"}], {state: "working"}); assert.equal(p.wait(), 2);
          await p.say([{kind: "error", text: "gone"}], {state: "down", reason: "munin cannot be reached."}); assert.equal(p.wait(), 5);""")

    def test_reset_clears_and_draws_again(self):
        self.run_page("""
          const p = await load();
          await p.say([{kind: "tyr", text: "old"}, {kind: "tyr", text: "older"}]);
          p.seen = 0;
          await p.say([{kind: "tyr", text: "new"}], {}, {epoch: "e2", reset: true});
          assert.ok(!p.log().includes("old")); assert.equal(p.log().at(-1), "new");
          assert.match(p.poll().url, /after=1&epoch=e2/);""")

    # ---- the state line

    def test_the_state_line(self):
        self.run_page("""
          const wait = [{uuid: "u", text: "hi", ts: 1, status: "waiting"}];
          for (const [events, st, line] of [
            [[], NEVER, "Tyr is asleep, your message will wake it"], [[], IDLE, "Tyr is asleep, your message will wake it"],
            [[], Object.assign({}, NEVER, {pending: wait}), "Waking Tyr"], [[], Object.assign({}, IDLE, {pending: wait}), "Waking Tyr"],
            [[], {state: "starting", reason: "Starting Tyr on munin."}, "Waking Tyr"],
            [[], {state: "down", reason: "No room on munin: full. The message waits, unsent. Next try in 5 s.", pending: wait},
             "No room on munin: full. The message waits, unsent. Next try in 5 s."],
            [[], {state: "down", reason: "Tyr's process stopped (exit 1). Next try in 5 s."}, "Tyr's process stopped (exit 1). Next try in 5 s."],
            [[], {state: "working"}, "Tyr is working"],
            [[{kind: "activity", text: "Bash: Show the tree"}], {state: "working"}, "Tyr is working: Bash: Show the tree"],
            [[{kind: "activity", text: "a"}, {kind: "turn_end", how: "done"}], {state: "working"}, "Tyr is working"],
            [[], {state: "waiting_for_answer", question: ASK}, "Tyr is waiting for your answer"], [[], {}, "Tyr is listening"]]) {
            const p = await load(); await p.say(events, st);
            assert.equal(p.text("chat-state"), line);
          }""")

    def test_stop_shows_while_tyr_works(self):
        self.run_page("""
          const p = await load(); await p.say();
          assert.equal(p.at("chat-stop").hidden, true);
          await p.say([{kind: "activity", text: "a"}], {state: "working"});
          assert.equal(p.at("chat-stop").hidden, false);
          await p.fire("chat-stop", "click");
          assert.deepEqual([p.post().url, p.post().body, p.post().opts.headers["Content-Type"]], ["../chat/interrupt", {}, "application/json"]);
          await p.post().answer(409, {error: "Tyr is not doing anything to interrupt."});
          assert.equal(p.text("chat-note"), "Tyr is not doing anything to interrupt.");""")

    # ---- sending

    def test_a_message_is_sent_and_says_until_it_is_delivered(self):
        self.run_page("""
          const p = await load(); await p.say([], NEVER);
          await p.type("Look at the queue"); await p.send();
          const {url, body, opts} = p.post();
          assert.equal(url, "../chat/messages"); assert.equal(opts.credentials, "same-origin");
          assert.match(body.uuid, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
          assert.deepEqual(Object.keys(body).sort(), ["text", "uuid"]); assert.equal(body.text, "Look at the queue");
          await p.post().answer(202, {accepted: true, uuid: body.uuid});
          assert.equal(p.at("chat-text").value, "");
          assert.match(p.log()[0], /^Look at the queue.*Not delivered yet/);
          const pend = status => [{uuid: body.uuid, text: body.text, ts: 1, status}];
          await p.say([{kind: "alex", uuid: body.uuid, text: body.text}], Object.assign({}, NEVER, {pending: pend("waiting")}));
          assert.equal(p.log().length, 1);
          assert.match(p.log()[0], /Not delivered yet/);
          await p.say([{kind: "error", text: "e"}], {state: "down", reason: "x", pending: pend("unconfirmed")});
          assert.match(p.log()[0], /Not delivered yet/);
          await p.say([{kind: "delivered", uuid: body.uuid}], {state: "working"});
          assert.equal(p.log()[0], "Look at the queue");""")

    def test_a_failed_send_keeps_the_text_and_the_uuid_also_after_a_reload(self):
        self.run_page("""
          let p = await load(); await p.say();
          await p.type("one"); await p.send();
          const first = p.post().body.uuid;
          await p.post().fail();
          assert.equal(p.at("chat-text").value, "one"); assert.match(p.text("chat-note"), /did not answer.*still in the box/);
          await p.send(); assert.equal(p.post().body.uuid, first);
          await p.post().answer(503, {error: "Not configured."});
          assert.match(p.text("chat-note"), /Not configured\\./);
          p = await load(); await p.say();
          assert.equal(p.at("chat-text").value, "one");
          await p.send(); assert.equal(p.post().body.uuid, first);
          await p.post().answer(200, {accepted: false, uuid: first, duplicate: true});
          assert.equal(p.at("chat-text").value, "");
          await p.type("one"); await p.send(); assert.notEqual(p.post().body.uuid, first);
          p = await load(); assert.equal(p.at("chat-text").value, "one");""")

    def test_a_changed_text_is_a_new_message(self):
        self.run_page("""
          const p = await load(); await p.say();
          await p.type("one"); await p.send(); const first = p.post().body.uuid; await p.post().fail();
          await p.type("one more"); await p.send(); assert.notEqual(p.post().body.uuid, first);""")

    def test_a_send_that_was_taken_after_all_empties_the_box(self):
        self.run_page("""
          const p = await load(); await p.say();
          await p.type("one"); await p.send(); const uuid = p.post().body.uuid; await p.post().fail();
          await p.say([{kind: "alex", uuid, text: "one"}, {kind: "delivered", uuid}]);
          assert.equal(p.at("chat-text").value, ""); assert.equal(p.at("chat-note").hidden, true);
          assert.deepEqual(p.log(), ["one"]);
          assert.ok(![...kept.values()].some(v => v.includes("one")));""")

    def test_a_send_that_never_answers_is_given_up_and_the_box_opens_again(self):
        self.run_page("""
          const p = await load(); await p.say(); await p.type("one"); await p.send();
          assert.deepEqual([p.at("chat-text").readOnly, p.at("chat-send").disabled], [true, true]);
          await p.pass(30000);
          assert.deepEqual([p.at("chat-text").readOnly, p.at("chat-send").disabled, p.at("chat-text").value], [false, false, "one"]);""")

    def test_a_draft_survives_a_reload_and_storage_that_is_refused(self):
        self.run_page("""
          let p = await load(); await p.type("half a thou"); p = await load();
          assert.equal(p.at("chat-text").value, "half a thou");
          p = await load({storage: false}); await p.say(); await p.type("x"); await p.send();
          assert.equal(p.post().body.text, "x");""")

    def test_blank_text_is_not_sent(self):
        self.run_page("""
          const p = await load(); await p.say(); await p.type("  \\n "); await p.send(); assert.equal(p.posts.length, 0);""")

    def test_enter_sends_and_on_a_phone_it_makes_a_new_line(self):
        self.run_page("""
          let p = await load(); await p.type("x");
          assert.equal(await p.fire("chat-text", "keydown", {key: "Enter", shiftKey: true}), false);
          assert.equal(await p.fire("chat-text", "keydown", {key: "Enter", isComposing: true}), false);
          assert.equal(p.posts.length, 0);
          assert.equal(await p.fire("chat-text", "keydown", {key: "Enter"}), true);
          assert.equal(p.posts.length, 1);
          p = await load({coarse: true}); await p.type("x");
          assert.equal(await p.fire("chat-text", "keydown", {key: "Enter"}), false);
          assert.equal(p.posts.length, 0);
          await p.send(); assert.equal(p.posts.length, 1);""")

    def test_signed_out_says_so_links_to_the_sign_in_and_keeps_the_text(self):
        self.run_page("""
          for (const way of [c => c.answer(401), c => c.redirect()]) {
            const p = await load(); await p.say(); await p.type("keep me"); await p.send();
            await way(p.post()); await way(p.poll());
            assert.equal(p.at("chat-text").value, "keep me");
            for (const id of ["chat-state", "chat-note"]) {
              assert.match(p.text(id), /You are signed out\\./);
              assert.deepEqual(p.at(id).querySelectorAll("a").map(a => [a.textContent, a.href, a.target]), [["Sign in again", "../", "_blank"]]);
            }
            await p.look(true); await p.look(false);   // signed in on the other tab, and back
            await p.say();
            assert.equal(p.text("chat-state"), "Tyr is listening"); assert.equal(p.at("chat-note").hidden, true);
          }""")

    def test_messages_only_the_outbox_knows_are_shown_once(self):
        # After a service restart the events are gone and the message waits in pending.
        self.run_page("""
          const p = await load();
          const pending = [{uuid: "u1", text: "waiting one", ts: 0.5, status: "unconfirmed"}];
          await p.say([{kind: "error", text: "munin cannot be reached."}], {state: "down", reason: "r", pending});
          assert.equal(p.log().length, 2); assert.match(p.log()[0], /^waiting one.*Not delivered yet/);
          await p.say([{kind: "delivered", uuid: "u1"}], {state: "working"});
          assert.deepEqual(p.log(), ["waiting one", "munin cannot be reached."]);""")

    # ---- the question

    def test_a_question_shows_marks_the_tab_and_is_answered(self):
        self.run_page("""
          const p = await load();
          await p.say([Object.assign({kind: "question"}, ASK)], {state: "waiting_for_answer", question: ASK});
          assert.equal(p.at("chat-question").hidden, false);
          assert.match(p.text("chat-question"), /Merge it\\?.*Yes.*Merge now.*No.*Leave it/);
          assert.match(p.document.title, /^Tyr asks/); assert.match(p.dispatch.textContent, /\\?/);
          await p.press("chat-question", "Yes"); assert.equal(p.posts.length, 0);
          await p.press("chat-question", "No");
          assert.deepEqual(p.buttons("chat-question").map(b => b.attrs["aria-pressed"]).slice(0, 2), ["false", "true"]);
          await p.press("chat-question", "Answer");
          assert.deepEqual([p.post().url, p.post().body], ["../chat/answer", {question_id: "q1", answers: {"Merge it?": "No"}}]);
          await p.post().answer(200, {answered: true});
          assert.equal(p.at("chat-question").hidden, true);
          await p.say([{kind: "activity", text: "x"}], {state: "waiting_for_answer", question: ASK});   // written before the answer
          assert.equal(p.at("chat-question").hidden, true);
          await p.say([{kind: "answered", question_id: "q1", answers: {"Merge it?": "No"}}], {state: "working"});
          assert.equal(p.document.title, "Cluster watch · Greybeard"); assert.equal(p.dispatch.textContent, "dispatch");
          assert.match(p.log()[0], /Merge it\\?/); assert.equal(p.log()[2], "No");""")

    # ---- a question noticed on every tab

    def test_on_another_tab_it_asks_for_the_state_once_a_minute_and_marks_a_question(self):
        self.run_page("""
          for (const tab of ["cluster", "host", "workloads"]) {
            const p = await load({hash: tab === "cluster" ? "" : "#" + tab});
            assert.match(p.poll().url, /^\\.\\.\\/chat\\/state$/);
            assert.deepEqual([p.poll().opts.credentials, p.poll().opts.redirect], ["same-origin", "manual"]);
            await p.poll().answer(200, state());
            assert.equal(p.document.title, "Cluster watch · Greybeard");
            await p.pass(59000); assert.equal(p.polls.length, 0);
            await p.pass(1000); assert.match(p.poll().url, /chat\\/state$/);
            await p.poll().answer(200, state({state: "waiting_for_answer", question: ASK}));
            assert.match(p.document.title, /^Tyr asks/); assert.match(p.dispatch.textContent, /\\?/);
            await p.pass(60000); await p.poll().answer(200, state({state: "waiting_for_answer", question: ASK}));
            assert.match(p.document.title, /^Tyr asks/);
            await p.pass(60000); await p.poll().answer(200, state({state: "working"}));
            assert.equal(p.document.title, "Cluster watch · Greybeard"); assert.equal(p.dispatch.textContent, "dispatch");
            assert.ok(p.asked.every(c => /chat\\/state$/.test(c.url)));
          }""")

    def test_it_keeps_asking_while_the_browser_tab_is_in_the_background(self):
        self.run_page("""
          const p = await load(); await p.say();
          await p.look(true);
          assert.equal(p.polls.length, 0);
          await p.pass(60000); assert.match(p.poll().url, /chat\\/state$/);
          await p.poll().answer(200, state({state: "waiting_for_answer", question: ASK}));
          assert.match(p.document.title, /^Tyr asks/);
          await p.look(false);
          assert.match(p.poll().url, /events/);""")

    def test_after_an_error_or_a_sign_out_it_waits_longer_never_less_than_a_minute(self):
        self.run_page("""
          const p = await load({hash: ""});
          const gaps = [];
          for (let i = 0; i < 6; i++) {
            await [() => p.poll().answer(401, {}), () => p.poll().fail(), () => p.poll().redirect(), () => p.poll().answer(502)][i % 4]();
            let waited = 0;
            while (!p.polls.length) { await p.pass(1000); waited++; assert.ok(waited < 2000); }
            gaps.push(waited);
          }
          assert.deepEqual(gaps, [120, 240, 480, 600, 600, 600]);
          await p.poll().answer(200, state());
          await p.pass(59000); assert.equal(p.polls.length, 0);
          await p.pass(1000); assert.equal(p.polls.length, 1);""")

    def test_an_answer_that_never_comes_is_given_up_and_counts_as_an_error(self):
        self.run_page("""
          const p = await load({hash: ""});
          const open = p.poll();
          await p.pass(20000); assert.ok(open.aborted);
          await p.pass(119000); assert.equal(p.polls.length, 0);
          await p.pass(1000); assert.equal(p.polls.length, 1);""")

    def test_opening_the_dispatch_tab_stops_the_check_and_the_long_poll_takes_over(self):
        self.run_page("""
          const p = await load({hash: ""});
          const check = p.poll();
          await p.tab("dispatch");
          assert.ok(check.aborted);
          assert.match(p.poll().url, /events/); await p.say();
          for (let i = 0; i < 4; i++) { await p.pass(30000); await p.say(); }
          assert.ok(p.asked.slice(1).every(c => /events/.test(c.url)));
          await p.tab("host");
          await p.pass(59000); assert.equal(p.polls.length, 0);
          await p.pass(1000); assert.match(p.poll().url, /chat\\/state$/);""")

    def test_the_open_page_never_asks_for_the_state(self):
        self.run_page("""
          for (const at of ["/", "/dispatch/"]) {
            const p = await load({at, hash: ""});
            await p.pass(600000); await p.look(true); await p.pass(600000);
            assert.equal(p.asked.length, 0);
          }""")

    def test_several_choices_and_own_words(self):
        self.run_page("""
          const question = {question_id: "q2", questions: [
            {question: "Which?", header: "H", multiSelect: true, options: [{label: "A", description: ""}, {label: "B"}, {label: "C", description: null}]},
            {question: "Why?", header: null, multiSelect: false, options: []}]};
          const p = await load(); await p.say([], {state: "waiting_for_answer", question});
          await p.press("chat-question", "C"); await p.press("chat-question", "A");
          await p.press("chat-question", "Answer");
          assert.equal(p.posts.length, 0); assert.match(p.text("chat-note"), /Why\\?/);
          const own = p.at("chat-question").querySelectorAll("textarea");
          own[1].value = " because "; await p.fire(own[1], "input");
          await p.press("chat-question", "Answer");
          assert.deepEqual(p.post().body.answers, {"Which?": "A, C", "Why?": "because"});""")

    def test_a_poll_does_not_redraw_the_question_and_a_reload_keeps_the_answer(self):
        self.run_page("""
          let p = await load(); const st = {state: "waiting_for_answer", question: ASK};
          await p.say([], st);
          let own = p.at("chat-question").querySelector("textarea");
          own.value = "only the first"; await p.fire(own, "input"); await p.press("chat-question", "Yes");
          await p.pass(30000); await p.say([], JSON.parse(JSON.stringify(st)));
          assert.equal(p.at("chat-question").querySelector("textarea"), own);
          p = await load(); await p.say([], st);
          assert.equal(p.at("chat-question").querySelector("textarea").value, "only the first");
          await p.press("chat-question", "Answer");
          assert.deepEqual(p.post().body.answers, {"Merge it?": "Yes, only the first"});
          await p.post().answer(500);
          assert.equal(p.at("chat-question").hidden, false); assert.match(p.text("chat-note"), /did not/);""")

    def test_own_words_are_kept_when_the_question_closes_first(self):
        self.run_page("""
          const st = {state: "waiting_for_answer", question: ASK};
          let p = await load(); await p.say([], st); await p.type("draft");
          const own = p.at("chat-question").querySelector("textarea");
          own.value = "wait for me"; await p.fire(own, "input"); await p.press("chat-question", "Answer");
          await p.post().answer(409, {error: "No question is waiting."});
          assert.match(p.text("chat-note"), /No question is waiting/);
          p = await load(); await p.say([{kind: "turn_end", how: "done"}]);
          assert.equal(p.at("chat-question").hidden, true);
          assert.equal(p.at("chat-text").value, "draft\\n\\nwait for me");
          assert.match(p.text("chat-note"), /words are in the message box/);""")

    def test_an_answer_that_was_taken_after_all_is_not_put_back(self):
        self.run_page("""
          const p = await load(); await p.say([], {state: "waiting_for_answer", question: ASK});
          const own = p.at("chat-question").querySelector("textarea");
          own.value = "later"; await p.fire(own, "input"); await p.press("chat-question", "Answer"); await p.post().fail();
          await p.say([{kind: "answered", question_id: "q1", answers: {"Merge it?": "later"}}], {state: "working"});
          assert.equal(p.at("chat-text").value, "");
          assert.equal(p.at("chat-note").hidden, true);""")

    # ---- what is drawn

    def test_a_run_of_activity_folds_into_one_entry(self):
        self.run_page("""
          const p = await load();
          await p.say([..."abc"].map(text => ({kind: "activity", text})).concat({kind: "tyr", text: "So."},
            {kind: "turn_end", how: "done"}, {kind: "activity", text: "A message from another session: hi"}, {kind: "activity", text: "d"},
            {kind: "error", text: "red"}, {kind: "unheard_of", text: "z"}));
          const log = p.at("chat-log").children;
          assert.equal(log.length, 5);
          assert.equal(log[0].querySelector("summary").textContent, "2 earlier steps");
          assert.match(log[0].textContent, /ab.*c/);
          assert.deepEqual(p.log().slice(1), ["So.", "A message from another session: hi", "d", "red"]);
          assert.match(log[4].className, /error/);""")

    def test_tyrs_text_is_drawn_safely(self):
        self.run_page(r"""
          const p = await load(), at = String.fromCharCode(96);
          const drawn = async text => { await p.say([{kind: "tyr", text}]); return p.at("chat-log").lastElementChild; };
          const tags = node => node.children.map(k => k.tag + (k.children.length ? "(" + tags(k) + ")" : "")).join(" ");
          let n = await drawn("One\nstill one\n\n**Two** " + at + "a <b>" + at + "\n\n- x\n- y\n  1. in\n\n3) three\n\n# Head\n\n" + at.repeat(3) + "sh\n<i>&\n\n- no\n" + at.repeat(3) + "\nend");
          assert.equal(tags(n), "p p(strong code) ul(li li(ol(li))) ol(li) p(strong) pre(code) p");
          assert.equal(n.querySelector("pre").textContent, "<i>&\n\n- no");
          assert.equal(n.children[3].start, 3);
          assert.equal(n.children[0].textContent, "One\nstill one");
          n = await drawn("<img src=x onerror=alert(1)> <script>x</script>");
          assert.equal(tags(n), "p"); assert.equal(n.textContent, "<img src=x onerror=alert(1)> <script>x</script>");
          n = await drawn("[a](https://ok.example/x?y=1) **see https://b.example/z.** [c](http://no.example) [d](javascript:alert(1)) " +
            "[e](https://good@evil.example/) data:text/html,x " + at + "https://in.code" + at + " [f](https://x.example/\"onclick)");
          const links = n.querySelectorAll("a");
          assert.deepEqual(links.map(a => a.href).slice(0, 2), ["https://ok.example/x?y=1", "https://b.example/z"]);
          assert.ok(links.every(a => a.href.startsWith("https://") && !a.href.includes("@") && a.target === "_blank" && a.rel === "noopener noreferrer"));
          assert.ok(n.textContent.includes("[d](javascript:alert(1))") && n.textContent.includes("[c](http://no.example)"));
          n = await drawn(at.repeat(3) + "\nnever closed"); assert.equal(n.querySelector("pre").textContent, "never closed");
          const began = process.hrtime.bigint();
          for (const s of ["[", "**a", at, "- ", "https://", "\n", "[a](https://", " "]) await drawn(s.repeat(30000 / s.length | 0) + "x");
          assert.ok(process.hrtime.bigint() - began < 5000000000n, "long odd text takes too long");""")

    def test_alex_text_and_labels_are_plain_text(self):
        self.run_page("""
          const p = await load();
          await p.say([{kind: "alex", uuid: "u", text: "<b>**x**</b>"}], {state: "waiting_for_answer", question: {question_id: "q",
            questions: [{question: "<i>q</i>", options: [{label: "<u>l</u>", description: "<s>"}]}]}});
          assert.equal(p.log()[0], "<b>**x**</b>"); assert.match(p.text("chat-question"), /<i>q<\\/i>.*<u>l<\\/u><s>/);""")

    def test_a_malformed_event_or_state_does_not_stop_the_panel(self):
        self.run_page("""
          const p = await load();
          await p.say([{kind: "question", question_id: 3, questions: "x"}, {kind: "answered", answers: null}, {kind: "tyr"}, {kind: "tyr", text: "ok"}],
            {question: {question_id: "q", questions: [null, {question: null, options: "x"}]}, pending: "x"});
          assert.equal(p.log().at(-1), "ok"); assert.equal(p.polls.length, 1);
          await p.poll().answer(200, null); await p.pass(2000); assert.equal(p.polls.length, 1);""")

    def test_it_follows_the_end_unless_he_reads_back(self):
        self.run_page("""
          const p = await load(), log = p.at("chat-log");
          Object.assign(log, {scrollHeight: 1000, clientHeight: 300});
          await p.say([{kind: "tyr", text: "a"}]); assert.equal(log.scrollTop, 1000);
          log.scrollTop = 200; await p.fire("chat-log", "scroll"); log.scrollHeight = 1200;
          await p.say([{kind: "tyr", text: "b"}]);
          assert.equal(log.scrollTop, 200); assert.equal(p.at("chat-newer").hidden, false);
          await p.fire("chat-newer", "click");
          assert.equal(log.scrollTop, 1200); assert.equal(p.at("chat-newer").hidden, true);
          log.clientHeight = 0; log.scrollTop = 0; await p.fire("chat-log", "scroll");   // the tab is not shown
          log.clientHeight = 300; await p.say([{kind: "tyr", text: "c"}]); assert.equal(log.scrollTop, 1200);""")


class Files(unittest.TestCase):
    def test_the_chat_comes_first_on_the_tab_and_its_script_is_loaded(self):
        page = (HERE / "index.html").read_text()
        places = [page.index('id="%s"' % name) for name in ("chat", "launch", "dispatch-jobs")]
        self.assertEqual(places, sorted(places))
        self.assertLess(page.index('src="app.js"'), page.index('src="chat.js"'))
        link = re.search(r'<p id="chat-link">.*?</p>', page).group()
        self.assertIn('href="https://saga.internal:8444/dispatch/"', link)
        self.assertRegex(page, r'<div id="chat-panel" hidden>')

    def test_every_part_the_script_names_is_in_the_page(self):
        page = (HERE / "index.html").read_text()
        for name in set(re.findall(r'"(chat-[a-z]+)"', (HERE / "chat.js").read_text())) - {"chat-steps"}:
            if re.search(r'byId\("%s"\)|show\("%s"' % (name, name), (HERE / "chat.js").read_text()):
                self.assertIn('id="%s"' % name, page)

    def test_the_script_uses_no_address_from_the_root_and_no_inline_style(self):
        script = (HERE / "chat.js").read_text()
        self.assertNotRegex(script, r"""["'`]/(?:api|dispatch)|\.style\b|cssText|localStorage""")


class SampleChat(unittest.TestCase):
    """layout_check.py: the stand-in for the chat service keeps the contract the panel reads."""
    def setUp(self):
        import layout_check
        self.layout = layout_check

    def look(self, kind):
        look = self.layout.signed_in(0, None, self.layout.SampleChat(kind))
        port = look.server_address[1]
        threading.Thread(target=look.serve_forever, daemon=True).start()
        self.addCleanup(look.server_close)
        self.addCleanup(look.shutdown)

        def ask(method, path, body=None):
            link = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            link.request(method, "/dispatch/chat/" + path, None if body is None else json.dumps(body))
            answer = link.getresponse()
            found = json.loads(answer.read())
            link.close()
            return answer.status, found
        return ask

    def test_the_three_states(self):
        for kind, state in (("conversation", "working"), ("question", "waiting_for_answer"), ("asleep", "down")):
            code, body = self.look(kind)("GET", "events?after=0&epoch=&wait=0")
            self.assertEqual((code, set(body), body["state"]["state"]), (200, {"epoch", "reset", "events", "last", "state"}, state))
            self.assertEqual(bool(body["state"]["question"]), kind == "question")
            self.assertEqual(bool(body["events"]), kind != "asleep")
            self.assertEqual([e["id"] for e in body["events"]], list(range(1, body["last"] + 1)))

    def test_messages_answers_and_stop(self):
        ask = self.look("question")
        question = ask("GET", "state")[1]["question"]
        message = dict(uuid="3b1f0c1e-7a52-4c39-9d5b-0a4a5f0a7c11", text="hi")
        self.assertEqual([ask("POST", "messages", message)[0] for _ in "ab"], [202, 200])
        good = dict(question_id=question["question_id"], answers={q["question"]: "Yes" for q in question["questions"]})
        self.assertEqual([ask("POST", "answer", dict(good, question_id="x"))[0], ask("POST", "answer", good)[0],
                          ask("POST", "answer", good)[0]], [400, 200, 409])
        kinds = [e["kind"] for e in ask("GET", "events?after=0&epoch=&wait=0")[1]["events"]]
        self.assertTrue({"alex", "answered"} <= set(kinds))
        self.assertTrue(ask("GET", "events?after=1&epoch=old&wait=0")[1]["reset"])
        ask = self.look("conversation")
        self.assertEqual([ask("POST", "interrupt", {})[0] for _ in "ab"], [200, 409])


if __name__ == "__main__":
    unittest.main()
