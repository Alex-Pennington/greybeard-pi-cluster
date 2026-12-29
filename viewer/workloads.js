"use strict";
// Workloads tab: every job that was submitted, by stage, newest first. Reads /api/workloads only, and only while the
// tab is shown. Read-only. What a row says is worked out on the server (workload_view.py); this file groups, sorts,
// searches and folds. Those choices are kept in localStorage. A refresh touches only the rows that changed, and none
// with selected text in it, so it moves no focus, closes nothing and does not disturb the search box.
// Text from jobs and pull requests goes in through textContent only.
// Plain ES2015 with XMLHttpRequest, like runs.js, so older engines (and the wkhtmltoimage renderer) run it.
(function () {
  const $ = id => document.getElementById(id);
  const main = document.querySelector("main");
  const REPO = "https://github.com/Alex-Pennington/greybeard-pi-cluster/";
  const STORE = "greybeard-workloads-1";
  const WEEK = 7 * 86400;
  const COLUMNS = 6;
  const STAGES = [["review", "Waiting for review"], ["queued", "Queued"], ["running", "Running"], ["look", "Needs a look"],
    ["finished", "Finished, last 7 days"], ["older", "Older"]];
  const RANK = {review: 0, queued: 1, running: 2, look: 3, finished: 4};
  const GROUPS = ["stage", "submitter", "project", "none"];
  const FIRST = {job: 1, from: 1, pr: -1, submitted: -1, state: 1};   // the direction a column starts with
  const FROM = {"declared": "named in the submission", "ledger": "the owner in the operator's ledger", "job name": "from the job's name"};
  const SINCE = {"opened": "when the pull request was opened", "first seen": "when the controller first saw the pull request",
    "merged": "when the pull request was merged; when it was opened is not known",
    "first request": "when it was first queued; no pull request is known"};
  const SOURCE = {registry: "Job registry", soaks: "Repeat runs", ledger: "Owner ledger", submissions: "Reviews", tickets: "Queue tickets",
    history: "Pull request history", x86: "x86 hosts"};
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  // The Show menu. Running and Queued follow the stage, so their numbers agree with the group headers.
  const SHOW = {
    "": ["All", () => true],
    "poke": ["Needs a poke", w => w.poke],
    "review": ["Waiting for review", w => w.stage === "review"],
    "sent-back": ["Sent back", w => w.sent_back],
    "queued": ["Queued", w => w.stage === "queued"],
    "running": ["Running", w => w.stage === "running"],
    "failed-awaiting-fix": ["Failed, needs a fix", w => w.disposition === "failed-awaiting-fix"],
    "blocked": ["Blocked or stopped", w => w.disposition === "blocked"],
    "not-submitted": ["Never queued", w => w.disposition === "not-submitted" && w.stage === "look"],
    "completed": ["Completed", w => w.disposition === "completed"],
    "retired": ["Retired", w => w.disposition === "retired"]};
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const view = {group: "stage", sort: "submitted", dir: -1, filter: "", find: "", folds: {}, open: {}};
  let data = null, timer = null;
  const drawn = {};      // row key -> {sig, node}: what is on the page now

  // ---- what is kept --------------------------------------------------------------------------------
  function flags(value) {
    const out = {};
    if (value && typeof value === "object" && !Array.isArray(value)) {
      Object.keys(value).slice(-200).forEach(k => { if (k.length < 200 && typeof value[k] === "boolean") out[k] = value[k]; });
    }
    return out;
  }
  function recall() {
    let kept = null;
    try { kept = JSON.parse(window.localStorage.getItem(STORE)); } catch (e) { return; }
    if (!kept || typeof kept !== "object") return;
    if (GROUPS.indexOf(kept.group) >= 0) view.group = kept.group;
    if (typeof kept.sort === "string" && has(FIRST, kept.sort) && (kept.dir === 1 || kept.dir === -1)) { view.sort = kept.sort; view.dir = kept.dir; }
    if (typeof kept.filter === "string" && has(SHOW, kept.filter)) view.filter = kept.filter;
    if (typeof kept.find === "string" && kept.find.length <= 100) view.find = kept.find;
    view.folds = flags(kept.folds);
    view.open = flags(kept.open);
  }
  function keep() {
    try { window.localStorage.setItem(STORE, JSON.stringify(view)); } catch (e) { /* private window: this page only */ }
  }

  // ---- small parts ---------------------------------------------------------------------------------
  function el(tag, text, css) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (css) node.className = css;
    return node;
  }
  function add(node, children) { children.forEach(child => { if (child) node.appendChild(child); }); return node; }
  const finite = Number.isFinite;
  const two = n => (n < 10 ? "0" : "") + n;
  function when(t) {
    if (!finite(t)) return "\u2014";
    const d = new Date(t * 1000), today = new Date(data.generated_at * 1000);
    const time = two(d.getUTCHours()) + ":" + two(d.getUTCMinutes());
    if (d.getUTCFullYear() !== today.getUTCFullYear()) return d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + d.getUTCFullYear() + " " + time;
    if (d.getUTCMonth() === today.getUTCMonth() && d.getUTCDate() === today.getUTCDate()) return "today " + time;
    return d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + time;
  }
  function span(s) {
    if (!finite(s) || s < 0) return "\u2014";
    if (s < 3600) return Math.floor(s / 60) + " m";
    if (s < 86400) return Math.floor(s / 3600) + " h";
    return Math.floor(s / 86400) + " d " + Math.floor(s / 3600) % 24 + " h";
  }
  function link(n, kind) {     // the address is made from the whole number alone
    if (!Number.isInteger(n) || n < 1) return null;
    const a = el("a", (kind === "pull" ? "PR " : "Issue ") + n);
    a.href = REPO + (kind === "pull" ? "pull/" : "issues/") + n;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }
  function parts(w) {
    const at = w.workload.indexOf("/");
    return at > 0 ? {project: w.workload.slice(0, at), job: w.workload.slice(at + 1)} : {project: null, job: w.workload};
  }
  const who = w => (w.submitter && w.submitter.name) || null;
  const keyOf = w => (w.kind === "submission" ? "pr" + w.pull + ":" : "job:") + w.workload;
  function count(r) {
    if (!r) return "";
    if (finite(r.completed) && finite(r.total) && r.total > 0) return r.completed + " of " + r.total;
    return finite(r.completed) ? r.completed + " " + (r.unit || "tasks") : "";
  }

  // ---- which rows, in which order ------------------------------------------------------------------
  function found(w, words) {
    if (!words.length) return true;
    const text = [w.workload, who(w) || "not known", (w.submitter && w.submitter.detail) || "", w.state,
      (w.prs || []).map(n => "pr " + n + " #" + n).join(" "), w.pull ? "pr " + w.pull + " #" + w.pull : "",
      w.issue ? "issue " + w.issue + " #" + w.issue : ""].join(" ").toLowerCase();
    return words.every(word => text.indexOf(word) >= 0);
  }
  function value(w) {
    if (view.sort === "job") return parts(w).job.toLowerCase();
    if (view.sort === "from") return who(w) && who(w).toLowerCase();
    if (view.sort === "pr") return w.pull || w.issue;
    if (view.sort === "state") {     // "Finished 28 Dec 23:20" goes by its time, not by how it reads
      const text = w.state.toLowerCase();
      return RANK[w.stage] + (finite(w.ended) && text.indexOf("finished ") === 0 ? "finished " + ("00000000000" + Math.floor(w.ended)).slice(-12) : text);
    }
    return w.submitted;
  }
  function compare(a, b) {     // what is not known comes last, whatever the direction
    const x = value(a), y = value(b), none = (x == null) - (y == null);
    if (none) return none;
    if (x != null && x !== y) return (x < y ? -1 : 1) * view.dir;
    return (b.submitted || 0) - (a.submitted || 0) || (a.workload < b.workload ? -1 : a.workload > b.workload ? 1 : (b.pull || 0) - (a.pull || 0));
  }
  function groups(rows, whole) {
    const made = [], by = {};
    const put = (key, name, w) => {
      if (!has(by, key)) { by[key] = {key: key, name: name, rows: []}; made.push(by[key]); }
      if (w) by[key].rows.push(w);
    };
    if (view.group === "none") {
      rows.forEach(w => put("none", null, w));
    } else if (view.group === "stage") {
      STAGES.forEach(s => put("stage:" + s[0], s[1], null));
      rows.forEach(w => {
        const old = w.stage === "finished" && !(w.ended >= data.generated_at - WEEK);
        put("stage:" + (old ? "older" : has(RANK, w.stage) ? w.stage : "look"), "", w);
      });
      return made.filter(g => g.rows.length || (whole && g.key === "stage:review"));
    } else {
      const none = view.group === "submitter" ? "Not known" : "No project";
      rows.forEach(w => { const name = view.group === "submitter" ? who(w) : parts(w).project; put(view.group + ":" + (name || ""), name || none, w); });
      made.sort((a, b) => (a.name === none) - (b.name === none) || (a.name.toLowerCase() < b.name.toLowerCase() ? -1 : 1));
    }
    return made;
  }

  // ---- one row -------------------------------------------------------------------------------------
  function cell(label, css) {
    const td = el("td", null, css);
    td.setAttribute("data-label", label);
    return td;
  }
  function jobRow(w, key, open) {
    const p = parts(w), tr = el("tr", null, "wl-row" + (w.poke ? " poke" : ""));
    const job = cell("Job", "wl-job");
    add(job, [el("span", p.job, "wl-name"), p.project ? el("span", p.project, "wl-project") : null]);
    const from = cell("From", who(w) ? "wl-from" : "wl-from wl-none");
    from.appendChild(el("span", who(w) || "Not known"));
    const pull = cell("Pull request", "wl-pr");
    pull.appendChild(link(w.pull, "pull") || link(w.issue, "issue") || el("span", "\u2014", "wl-none"));
    const at = cell("Submitted", finite(w.submitted) ? "wl-at" : "wl-at wl-none");
    at.appendChild(el("span", finite(w.submitted) ? when(w.submitted) : "No date"));
    const says = cell("State", "wl-state " + (has(RANK, w.stage) ? w.stage : "look"));
    says.appendChild(el("span", w.state, "wl-says"));
    if (w.poke) says.appendChild(el("span", "Needs a poke: " + w.poke_reason, "wl-pokewhy"));
    const more = el("td", null, "wl-act"), button = el("button", "Details", "wl-more");
    button.type = "button";
    button.setAttribute("data-open", key);
    button.setAttribute("aria-expanded", String(open));
    button.setAttribute("aria-label", "Details of " + p.job);
    more.appendChild(button);
    return add(tr, [job, from, pull, at, says, more]);
  }

  function details(w) {
    const list = el("dl", null, "wl-dl");
    const fact = (name, text, css) => {
      if (text == null || text === "") return;
      const box = el("div");
      const dd = typeof text === "string" ? el("dd", text, css) : add(el("dd", null, css), [text]);
      list.appendChild(add(box, [el("dt", name), dd]));
    };
    const s = w.submitter || {};
    fact("Why", w.reason);
    if (w.blocker) fact("Blocker" + (w.blocker.date ? ", " + w.blocker.date : ""), w.blocker.text, "wl-warn");
    if (w.checks && w.checks.length && w.checks.join("; ") !== w.reason) fact("Problems found", w.checks.join("; "), "wl-warn");
    fact("From", s.name ? (s.detail && s.detail !== s.name ? s.detail + ", " : "") + (FROM[s.source] || "") :
      "Not known. A submitter can say it with submit.py --by NAME.");
    fact("Submitted", finite(w.submitted) ? when(w.submitted) + ", " + (SINCE[w.submitted_from] || "") : "Not known");
    const links = el("span");
    (w.prs || []).slice(0, 20).map(n => link(n, "pull")).concat(w.issue && (w.prs || []).indexOf(w.issue) < 0 ? [link(w.issue, "issue")] : [])
      .filter(Boolean).forEach((a, i) => { if (i) links.appendChild(document.createTextNode(", ")); links.appendChild(a); });
    if (links.firstChild) fact("On GitHub", links);
    if (w.lanes && w.lanes.length) fact("Runs on", w.lanes.map(l => l === "arm64" ? "Pi boards (arm64)" : "x86 hosts (" + l + ")").join(" and "));
    const o = w.owner || {};
    if (o.text) {
      fact("Owner", o.text + (o.kind ? " (" + o.kind + ")" : "") + (o.live === true ? ", session live" + (o.state ? ", " + o.state : "") :
        o.live === false ? ", session not live" : ""));
    }
    if (w.kind !== "submission") {
      const p = w.pin || {}, b = w.bundle || {}, r = w.latest, f = w.last_finished;
      fact("Job file", p.registered ? "pin " + p.short + (p.matches === true ? ", matches job.yaml" : p.matches === false ?
        ", but job.yaml is " + p.file_short : ", no job.yaml") : "not registered" + (p.file_short ? ", job.yaml is " + p.file_short : ""),
      p.matches === false ? "wl-warn" : "");
      if (b.staged === true || b.staged === false) {
        const held = b.hosts ? Object.keys(b.hosts).sort().map(h => h + (b.hosts[h] ? " yes" : " no")).join(", ") : "";
        fact("Bundle", (b.staged ? "staged on the controller" : "not staged on the controller") +
          (held ? "; on x86 hosts: " + held : b.pending ? "; x86 hosts: checking" : ""), b.staged ? "" : "wl-warn");
      }
      if (r) {
        const doing = r.status === "running" && r.activity && typeof activityText === "function" ? activityText(r.activity, r.lane) : null;
        fact("Latest request", (r.soak ? "soak pass" + (finite(r.soak_pass) ? " " + r.soak_pass : "") : "primary") + ", " +
          (doing ? doing.text.toLowerCase() : r.status) + (count(r) ? ", " + count(r) : "") + (r.failure ? ", " + r.failure : ""));
      } else {
        fact("Latest request", "never requested");
      }
      if (f) {
        fact("Last finished", when(f.finished) + ", " + (f.soak ? "soak, " : "") + f.status + (count(f) ? ", " + count(f) : "") +
          (f.failure ? ", " + f.failure : ""));
      }
      if (w.soaks && w.soaks.length) {
        fact("Soak", w.soaks.map(k => "priority " + (k.priority == null ? "?" : k.priority) + ", " + k.passes + ", " + k.state).join("; "));
      }
    }
    if (w.retired) fact("Retired", w.retired);
    fact("Notes", w.notes);
    return list;
  }

  // ---- drawing -------------------------------------------------------------------------------------
  // `make` runs only when `sig` is new, so a row that did not change keeps its nodes, its focus and its selection.
  function part(key, sig, make) {
    const old = has(drawn, key) ? drawn[key] : null;
    if (old && old.sig === sig) return old;
    let node;
    try { node = make(); } catch (e) { node = add(el("tr"), [el("td", "This row cannot be shown.", "wl-none")]); }
    return {sig: sig, node: node, key: key};
  }
  function tableRows(shown, folding) {
    const out = [], day = new Date(data.generated_at * 1000).toISOString().slice(0, 10);
    groups(shown, folding).forEach(g => {
      const folded = folding && (has(view.folds, g.key) ? view.folds[g.key] : g.key === "stage:older");
      if (g.name !== null) {
        const count = g.rows.length;
        out.push(part("group " + g.key, [g.name, count, folded, folding].join("|"), () => {
          const th = el("th", null, "wl-group");
          th.colSpan = COLUMNS;
          th.setAttribute("scope", "colgroup");
          const title = folding && count ? el("button") : el("span", null, "wl-title");
          if (folding && count) {
            title.type = "button";
            title.setAttribute("data-fold", g.key);
            title.setAttribute("aria-expanded", String(!folded));
          }
          add(title, [document.createTextNode(g.name + " "), el("span", "(" + count + ")", "wl-count")]);
          return add(el("tr", null, "wl-head"), [add(th, [title])]);
        }));
        if (!count) {
          out.push(part("empty " + g.key, "", () => {
            const td = el("td", "Nothing waits for review.", "wl-none");
            td.colSpan = COLUMNS;
            return add(el("tr", null, "wl-nothing"), [td]);
          }));
        }
      }
      if (folded) return;
      g.rows.sort(compare).forEach(w => {
        const key = keyOf(w), open = view.open[key] === true, sig = day + open + JSON.stringify(w);
        out.push(part("row " + key, sig, () => jobRow(w, key, open)));
        if (open) {
          out.push(part("more " + key, sig, () => {
            const td = add(el("td"), [details(w)]);
            td.colSpan = COLUMNS;
            return add(el("tr", null, "wl-details"), [td]);
          }));
        }
      });
    });
    return out;
  }
  function selected(node) {
    const s = window.getSelection ? window.getSelection() : null;
    return !!s && !s.isCollapsed && s.containsNode(node, true);
  }
  // `hold` (a refresh, not a click): a row with selected text in it keeps its nodes until the selection is gone.
  function place(body, rows, hold) {
    const active = document.activeElement, fold = active && active.getAttribute && active.getAttribute("data-fold");
    const more = active && active.getAttribute && active.getAttribute("data-open");
    const inside = active && active.href ? Object.keys(drawn).filter(k => drawn[k].node.contains(active))[0] : null;
    const href = inside ? active.href : null;
    if (hold) rows = rows.map(r => has(drawn, r.key) && drawn[r.key] !== r && selected(drawn[r.key].node) ? drawn[r.key] : r);
    const wanted = {};
    rows.forEach(r => { wanted[r.key] = r; });
    Object.keys(drawn).forEach(key => {      // first what goes, so that what stays need not be moved
      if (!has(wanted, key) || wanted[key] !== drawn[key]) {
        if (drawn[key].node.parentNode === body) {
          if (has(wanted, key)) body.replaceChild(wanted[key].node, drawn[key].node); else body.removeChild(drawn[key].node);
        }
        delete drawn[key];
      }
    });
    rows.forEach((r, i) => {
      if (body.childNodes[i] !== r.node) body.insertBefore(r.node, body.childNodes[i] || null);
      drawn[r.key] = r;
    });
    if ((!fold && !more && !inside) || document.activeElement === active) return;
    const again = inside ? has(drawn, inside) && Array.prototype.filter.call(drawn[inside].node.querySelectorAll("a"), a => a.href === href)[0]
      : Array.prototype.filter.call(body.querySelectorAll("button"), b =>
        fold ? b.getAttribute("data-fold") === fold : b.getAttribute("data-open") === more)[0];
    if (again) again.focus({preventScroll: true});
  }
  function text(node, words) { if (node.textContent !== words) node.textContent = words; }
  function controls() {
    Array.prototype.forEach.call($("wl-filter").options, o => {
      text(o, SHOW[o.value][0] + " (" + data.rows.filter(SHOW[o.value][1]).length + ")");
    });
    const poked = data.rows.filter(SHOW.poke[1]).length, chip = $("wl-poke");
    chip.hidden = !poked && view.filter !== "poke";
    text(chip, view.filter === "poke" ? "Show all jobs" : poked + (poked === 1 ? " needs a poke" : " need a poke"));
    chip.setAttribute("aria-pressed", String(view.filter === "poke"));
    Array.prototype.forEach.call($("wl-columns").querySelectorAll("button"), b => {
      if (b.getAttribute("data-sort") === view.sort) b.parentNode.setAttribute("aria-sort", view.dir > 0 ? "ascending" : "descending");
      else b.parentNode.removeAttribute("aria-sort");
    });
    const order = $("wl-order"), pick = view.sort + (view.dir > 0 ? " up" : " down");
    if (order.value !== pick) order.value = pick;
  }
  function notes() {
    const live = data.liveness || {}, out = [];
    [data.problems || {}, data.notices || {}].forEach(p => Object.keys(p).forEach(k => {
      if (p[k]) out.push((has(SOURCE, k) ? SOURCE[k] : k) + ": " + p[k]);
    }));
    $("wl-problems").hidden = !out.length;
    text($("wl-problems"), out.join(" \u00B7 "));
    const r = data.rules || {};
    text($("wl-rules"), "A job needs a poke when it has failed, is blocked or was never queued for " + span(r.poke_after_s) +
      ", or when its owner has gone quiet: a session on this host that is not live, or no ledger update and no request for " +
      span(r.quiet_after_s) + ". Owners and blocker notes come from the operator's ledger (./fleet workload note)." +
      (live.available === false && live.reason ? " Whether a session is live is not known here: " + live.reason + "." : ""));
  }
  // Details that are open on a pull request's row stay open on the row that takes its place.
  function follow() {
    const now = {};
    data.rows.forEach(w => { now[keyOf(w)] = true; });
    let moved = false;
    Object.keys(view.open).forEach(key => {
      const m = /^pr(\d+):(.*)$/.exec(key);
      if (!m || now[key]) return;
      const n = Number(m[1]), unnamed = m[2] === "PR " + m[1];
      const next = data.rows.filter(w => unnamed ? w.pull === n : w.workload === m[2] && (w.prs || []).indexOf(n) >= 0)[0];
      if (!next) return;
      view.open[keyOf(next)] = view.open[key];
      delete view.open[key];
      moved = true;
    });
    if (moved) keep();
  }
  function render(hold) {
    if (!data) return;
    const d = new Date(data.generated_at * 1000);
    text($("wl-age"), "As of " + two(d.getUTCHours()) + ":" + two(d.getUTCMinutes()) + ". Times are UTC." + (data.stale ? " Stale." : ""));
    try { controls(); notes(); } catch (e) { /* the table still renders */ }
    follow();
    const words = view.find.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = data.rows.filter(w => SHOW[view.filter][1](w) && found(w, words));
    // A search or a filter shows every hit, also in a folded group. Its headers then do not fold.
    place($("wl-rows"), tableRows(shown, !words.length && !view.filter), hold);
    const cut = data.rows_total > data.rows.length;
    $("wl-empty").hidden = shown.length > 0 && !cut;
    text($("wl-empty"), !data.rows.length ? "No jobs found." : !shown.length ? "No job matches." :
      cut ? "Showing " + data.rows.length + " of " + data.rows_total + " jobs." : "");
  }

  // ---- polling -------------------------------------------------------------------------------------
  function get(path) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("GET", path);
      xhr.timeout = 8000;
      xhr.setRequestHeader("Cache-Control", "no-store");
      xhr.onload = () => {
        if (xhr.status !== 200) return reject(new Error(String(xhr.status)));
        try { resolve(JSON.parse(xhr.responseText)); } catch (e) { reject(e); }
      };
      xhr.onerror = xhr.ontimeout = () => reject(new Error("network"));
      xhr.send();
    });
  }
  function valid(d) {
    return d && d.version === 1 && Array.isArray(d.rows) && finite(d.generated_at) &&
      d.rows.every(w => w && typeof w.workload === "string" && typeof w.stage === "string" && typeof w.state === "string");
  }
  function poll() {
    clearTimeout(timer);
    if (main.dataset.view !== "workloads") {
      timer = setTimeout(poll, 5000);
      return;
    }
    get("api/workloads").then(answer => {
      if (!valid(answer)) throw new Error("shape");
      data = answer;
      render(true);
    }).catch(() => {
      text($("wl-age"), data ? "Retrying. This is the last answer." : "Workloads unavailable");
    }).then(() => { timer = setTimeout(poll, 5000); });
  }

  // ---- what the reader does ------------------------------------------------------------------------
  function changed() { keep(); render(); }
  function sortBy(key, dir) { view.sort = key; view.dir = dir; changed(); }
  // An engine that cannot run app.js (wkhtmltoimage) still opens this tab from #workloads.
  if (!main.dataset.view && location.hash === "#workloads") main.dataset.view = "workloads";
  recall();
  $("wl-group").value = view.group;
  $("wl-filter").value = view.filter;
  $("wl-find").value = view.find;
  $("wl-group").addEventListener("change", event => { view.group = event.target.value; changed(); });
  $("wl-filter").addEventListener("change", event => { view.filter = event.target.value; changed(); });
  $("wl-find").addEventListener("input", event => { view.find = event.target.value.slice(0, 100); changed(); });
  $("wl-order").addEventListener("change", event => { const p = event.target.value.split(" "); sortBy(p[0], p[1] === "up" ? 1 : -1); });
  $("wl-poke").addEventListener("click", () => { view.filter = view.filter === "poke" ? "" : "poke"; $("wl-filter").value = view.filter; changed(); });
  $("wl-columns").addEventListener("click", event => {
    const key = event.target.getAttribute("data-sort");
    if (key) sortBy(key, view.sort === key ? -view.dir : FIRST[key]);
  });
  $("wl-rows").addEventListener("click", event => {
    const b = event.target.closest ? event.target.closest("button") : event.target;
    if (!b) return;
    const fold = b.getAttribute("data-fold"), more = b.getAttribute("data-open"), open = b.getAttribute("aria-expanded") === "true";
    if (fold) view.folds[fold] = open;
    else if (more && open) delete view.open[more];
    else if (more) view.open[more] = true;
    else return;
    changed();
  });
  $("refresh").addEventListener("click", poll);
  Array.prototype.forEach.call($("views").children, b => b.addEventListener("click", () => setTimeout(poll, 0)));
  poll();
})();
