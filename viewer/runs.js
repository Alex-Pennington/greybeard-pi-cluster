"use strict";
// Run view: summary tiles, "Needs a look", one card per lane, the soak queue with pass strips, runs with
// their links, throughput and a hardware summary. Reads /api/status and /api/runs, and /api/intake (pending
// submissions and failed requests from the intake watch) for "Needs a look". Its one write is the priority
// control: POST /api/priority.
// When /api/runs does not answer, nothing here shows and app.js renders the page as before.
// Plain ES2015 with XMLHttpRequest, so older engines (and the wkhtmltoimage renderer) run it too.
(function () {
  const $ = id => document.getElementById(id);
  const main = document.querySelector("main");
  const STATUSES = ["running", "queued", "completed", "interrupted", "failed"];
  const GLYPH = {running: "\u25B6", queued: "\u2026", completed: "\u2713", interrupted: "\u21BB", failed: "\u2715",
    unreadable: "?"};
  const LABEL = {running: "Running", queued: "Queued", completed: "Completed", interrupted: "Interrupted",
    failed: "Failed", unreadable: "Unreadable"};
  const LANE_NAME = {arm64: "arm64 \u00B7 Pi lane", x86_64: "x86_64 \u00B7 x86 hosts"};
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const SVG = "http://www.w3.org/2000/svg";
  const state = {kind: "primary", lane: "", status: "", open: new Set(), status_data: null, runs: null, intake: null,
    prio: {}, timer: null};

  function el(tag, text, css) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (css) node.className = css;
    return node;
  }
  function fill(node, children) {
    while (node.firstChild) node.removeChild(node.firstChild);
    children.forEach(child => { if (child) node.appendChild(child); });
  }
  const finite = Number.isFinite;
  const num = n => finite(n) ? Math.round(n).toLocaleString("en-US") : "\u2014";
  const two = n => (n < 10 ? "0" : "") + n;
  function when(t) {
    if (!finite(t)) return "\u2014";
    const d = new Date(t * 1000);
    return d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + two(d.getUTCHours()) + ":" + two(d.getUTCMinutes());
  }
  function hhmm(t) {
    if (!finite(t)) return "\u2014";
    const d = new Date(t * 1000);
    return two(d.getUTCHours()) + ":" + two(d.getUTCMinutes());
  }
  function span(s) {
    if (!finite(s) || s < 0) return "\u2014";
    s = Math.floor(s);
    if (s < 3600) return Math.floor(s / 60) + " m";
    if (s < 86400) return Math.floor(s / 3600) + " h " + two(Math.floor(s / 60) % 60) + " m";
    return Math.floor(s / 86400) + " d " + Math.floor(s / 3600) % 24 + " h";
  }
  function pct(done, total) {
    if (!(total > 0) || !finite(done)) return "\u2014";
    const p = Math.floor(done * 1000 / total) / 10;
    return p === 0 && done > 0 ? "<0.1%" : p + "%";
  }
  const known = s => LABEL[s] ? s : "unreadable";
  function doing(status, activity, lane) {
    return status === "running" && activity && typeof activityText === "function" ? activityText(activity, lane) : null;
  }
  function pill(status, activity, lane) {
    const s = known(status);
    const now = doing(s, activity, lane);
    const node = el("span", null, "st " + (now ? now.css : s));
    node.appendChild(el("i", now && now.css !== "running" ? GLYPH.queued : GLYPH[s]));
    node.appendChild(document.createTextNode(now ? now.text : LABEL[s]));
    return node;
  }
  function bar(done, total, status, thin) {
    const outer = el("span", null, "rbar " + known(status) + (thin ? " thin" : ""));
    const inner = el("span");
    inner.style.width = (total > 0 && finite(done) ? Math.min(100, 100 * done / total) : 0).toFixed(2) + "%";
    outer.appendChild(inner);
    return outer;
  }
  function issueTag(n) { return Number.isInteger(n) ? el("span", "#" + n, "iss") : null; }
  function fact(list, term, value) {
    const row = el("div");
    row.appendChild(el("dt", term));
    row.appendChild(value instanceof Node ? wrap("dd", value) : el("dd", value));
    list.appendChild(row);
  }
  function wrap(tag, child) { const node = el(tag); node.appendChild(child); return node; }
  function now() { return state.runs ? state.runs.generated_at : Date.now() / 1000; }
  function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

  // ---- tiles and "Needs a look" ----------------------------------------------------------------------
  function hostName(h) { return String(h.name).replace(/^x86-/, ""); }
  function tile(key, value, small, sub) {
    const box = el("div", null, "rv-tile");
    box.appendChild(el("span", key, "k"));
    const v = el("span", value, "v");
    v.appendChild(el("small", small));
    box.appendChild(v);
    box.appendChild(el("span", sub, "s"));
    return box;
  }
  function renderTiles(st, rv) {
    const p = rv.run_counts.primary, k = rv.run_counts.soak;
    const tp = st.throughput || {checked: [], failed: []};
    const ok = tp.checked.reduce((a, b) => a + b, 0), bad = tp.failed.reduce((a, b) => a + b, 0);
    const fleet = st.fleet, x86 = st.x86;
    const tiles = [
      tile("Primary runs", num(p.running), " running", num(p.completed) + " completed \u00B7 " + num(p.interrupted) +
        " stopped \u00B7 " + num(p.failed) + " failed" + (p.queued ? " \u00B7 " + num(p.queued) + " queued" : "")),
      tile("Soak passes", num(k.completed), " completed", num(k.running) + " running \u00B7 " + num(k.interrupted) +
        " interrupted \u00B7 " + num(k.failed) + " failed"),
      tile("Verified, last 24 h", num(ok), " receipts", num(bad) + " failed or lost"),
      tile("Pi boards", num(fleet.ready), " / " + num(fleet.expected) + " ready",
        num(fleet.held) + " held" + (finite(fleet.peak_c) ? " \u00B7 peak " + Math.round(fleet.peak_c) + " \u00B0C" : ""))];
    if (x86 && x86.available === true) {
      tiles.push(tile("x86 slots", num(x86.slots_ready), " ready", x86.hosts.map(h =>
        hostName(h) + " " + (h.state === "disabled" ? "off" : num(h.slots_ready))).join(" \u00B7 ")));
    } else {
      tiles.push(tile("x86 slots", "\u2014", "", "x86 status unavailable"));
    }
    fill($("pulse"), tiles);
  }

  // A deploy or an operator's stop interrupts work by design: the controller requeues it, so nobody need look.
  function planned(failure) { return failure === "reviewed build changed" || failure === "operator stop"; }
  function renderAttention(st, rv) {
    const items = [];
    const fleet = st.fleet;
    if (fleet.held > 0) {
      const causes = Object.keys(fleet.holds || {}).filter(c => fleet.holds[c] > 0).map(c => fleet.holds[c] + " " + c);
      items.push(["held", plural(fleet.held, "Pi board") + " held" + (causes.length ? ": " + causes.join(", ") : "") +
        ". Host health says why each is held.", null, null, "#host"]);
    }
    (rv.soak_queue.lanes || []).forEach(lane => lane.rows.forEach(row => {
      const tail = (row.passes || []).filter(p => p.status !== "running" && p.status !== "queued").slice(-4);
      const cut = tail.filter(p => p.status === "interrupted" && !planned(p.failure));
      if (tail.length === 4 && cut.length >= 3) {
        items.push(["interrupted", row.workload + " soak: " + cut.length + " of its last 4 passes were interrupted" +
          (cut[cut.length - 1].failure ? " (last: " + cut[cut.length - 1].failure + ")" : "") + "."]);
      }
    }));
    rv.runs.forEach(r => {
      const cuts = r.links.filter(l => l.status === "interrupted" && !planned(l.failure)).length;
      if (r.kind !== "soak" && r.status === "running" && cuts >= 3) {
        items.push(["interrupted", r.title + ": " + cuts + " unplanned restarts since " + when(r.started) +
          (r.pin_reset ? ". Its count restarted when its pin or worker changed." : ".")]);
      }
      if (r.kind !== "soak" && r.status === "failed" && finite(r.finished) && now() - r.finished < 86400) {
        items.push(["failed", r.title + " failed at " + when(r.finished) + ": " + (r.links.length ?
          (r.links[r.links.length - 1].failure || "no reason recorded") : "no reason recorded") + "."]);
      }
    });
    Object.keys(rv.lanes).forEach(name => {
      const lane = rv.lanes[name];
      if (lane.empty_reason && !lane.primary && !lane.soak) {
        items.push(["queued", "The " + name + " lane is idle with no soak to run. " + lane.empty_reason]);
      }
    });
    if (st.x86 && st.x86.available !== true) {
      items.push(["failed", "x86 status unavailable: " + (st.x86.reason || "unknown"), null, null, "#x86"]);
    }
    if (rv.soak_queue.available === false) items.push(["failed", rv.soak_queue.problem || "Soak queue unavailable."]);
    // Intake watch rows come composed from /api/intake: {level, text, url, command}. Without it, none show.
    const intake = state.intake && state.intake.version === 1 && Array.isArray(state.intake.items) ?
      state.intake.items : [];
    intake.forEach(row => items.push([row.level, row.text, row.url, row.command]));
    $("attention").hidden = !items.length;
    fill($("attention-items"), items.map(item => {
      const li = el("li", null, ["held", "interrupted", "queued", "failed"].indexOf(item[0]) >= 0 ? item[0] : "queued");
      li.appendChild(el("i"));
      li.appendChild(el("span", item[1]));
      if (typeof item[2] === "string" && item[2].indexOf("https://github.com/") === 0) {
        const a = el("a", "open", "rv-link");
        a.href = item[2];
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        li.appendChild(document.createTextNode(" "));
        li.appendChild(a);
      }
      if (typeof item[3] === "string" && item[3]) {
        li.appendChild(document.createTextNode(" "));
        li.appendChild(el("code", item[3]));
      }
      // An item about a host leads to its section on the Host health tab (app.js opens the tab from the address).
      if (item[4]) {
        const show = el("a", "show", "rv-link");
        show.href = item[4];
        li.appendChild(document.createTextNode(" "));
        li.appendChild(show);
      }
      return li;
    }));
  }

  // ---- priority ----------------------------------------------------------------------------------------
  // state.prio holds, per control, what is typed and the last answer, so a refresh never loses either.
  function priorityControl(kind, workload, value, where, hint) {
    const key = [where, kind, workload].join(" ");
    const slot = state.prio[key] || (state.prio[key] = {});
    const box = el("span", null, "prio");
    const input = el("input");
    input.type = "number";
    input.min = "0";
    input.max = "999";
    input.step = "1";
    input.value = slot.typed != null ? slot.typed : finite(value) ? String(value) : "";
    input.dataset.prio = key;
    input.setAttribute("aria-label", "Priority of " + workload + (kind === "soak" ? " soak" : "") + ", lower runs first");
    const button = el("button", "Set");
    button.type = "button";
    button.dataset.prio = key + " set";
    input.addEventListener("input", () => { slot.typed = input.value; });
    input.addEventListener("keydown", event => { if (event.key === "Enter") setPriority(slot, kind, workload, input.value); });
    button.addEventListener("click", () => setPriority(slot, kind, workload, input.value));
    box.appendChild(input);
    box.appendChild(button);
    box.appendChild(el("span", finite(value) ? "now " + value : "not set", "prio-now"));
    if (slot.note) {
      const note = el("span", slot.note, "prio-note" + (slot.bad ? " bad" : ""));
      note.setAttribute("role", "status");
      box.appendChild(note);
    }
    if (hint) box.appendChild(el("span", hint, "prio-hint"));
    return box;
  }
  function answered(slot, text, bad) {
    slot.note = text;
    slot.bad = bad;
    renderAll();
  }
  function setPriority(slot, kind, workload, typed) {
    const text = String(typed).trim();
    if (!/^[0-9]{1,3}$/.test(text)) return answered(slot, "Not saved: enter a whole number from 0 to 999", true);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "api/priority");
    xhr.timeout = 8000;
    xhr.setRequestHeader("Content-Type", "application/json");
    xhr.onload = () => {
      let reply = null;
      try { reply = JSON.parse(xhr.responseText); } catch (e) { /* said below */ }
      if (xhr.status !== 200 || !reply || reply.ok !== true) {
        return answered(slot, "Not saved: " + (reply && typeof reply.error === "string" ? reply.error :
          "the controller answered " + xhr.status), true);
      }
      slot.typed = null;
      answered(slot, "Saved: " + reply.priority + " (was " + reply.previous + ")", false);
      poll();
    };
    xhr.onerror = xhr.ontimeout = () => answered(slot, "Not saved: the controller did not answer", true);
    answered(slot, "Saving\u2026", false);
    xhr.send(JSON.stringify({kind: kind, workload: workload, priority: Number(text)}));
  }
  function renderAll() {
    if (state.runs && state.status_data) render();
  }

  // ---- lane cards --------------------------------------------------------------------------------------
  function resources(name, st) {
    if (name === "arm64") {
      const f = st.fleet, holds = Object.keys(f.holds || {}).filter(c => f.holds[c] > 0).map(c => c + " " + f.holds[c]);
      return num(f.ready) + " of " + num(f.expected) + " boards ready \u00B7 " + num(f.held) + " held" +
        (holds.length ? " (" + holds.join(", ") + ")" : "");
    }
    const x = st.x86;
    if (!x || x.available !== true) return "x86 status unavailable";
    return num(x.slots_ready) + " slots ready \u00B7 " + x.hosts.map(h => hostName(h) + " " +
      (h.state === "disabled" ? "disabled" : h.slots_ready + "/" + h.slots)).join(" \u00B7 ");
  }
  function soakRow(rv, title) {
    let found = null;
    (rv.soak_queue.lanes || []).forEach(l => l.rows.forEach(r => { if (!found && r.workload === title) found = r; }));
    return found;
  }
  function jobBlock(row, kind, lane, rv, under, pace) {
    const box = el("div", null, "rv-job" + (under ? " under" : ""));
    const top = el("div", null, "rv-top");
    top.appendChild(pill(row.status, row.activity, row.lane));
    top.appendChild(el("span", kind === "soak" ? "Soak pass " + (row.soak_pass || "") : "Primary", "kind " + kind));
    const tag = issueTag(row.issue);
    if (tag) top.appendChild(tag);
    box.appendChild(top);
    box.appendChild(el("h3", row.title));
    const done = kind === "soak" ? row.current_completed : row.cumulative;
    const big = el("div", null, "rv-big");
    big.appendChild(el("strong", pct(done, row.total)));
    big.appendChild(el("span", num(done) + " of " + num(row.total) + " " + (row.unit || "tasks") + " verified"));
    box.appendChild(big);
    box.appendChild(bar(done, row.total, "running"));
    const facts = el("dl", null, "rv-facts");
    if (kind === "soak") {
      fact(facts, "Pass started", when(row.started) + " \u00B7 " + span(now() - row.started) + " ago");
      const entry = soakRow(rv, row.title);
      if (entry) fact(facts, "Entry", "priority " + entry.priority + " \u00B7 passes completed: " + entry.stop);
    } else {
      fact(facts, "Run started", when(row.started) + " \u00B7 " + span(now() - row.started) + " ago");
      if (row.links_total > 1) {
        fact(facts, "Current link", "since " + hhmm(row.link_started) + " \u00B7 " + span(now() - row.link_started));
        const bits = ["Link " + row.links_total + " of " + row.links_total];
        if (row.restarts) bits.push(plural(row.restarts, "restart"));
        if (row.resubmits) bits.push(plural(row.resubmits, "resubmit"));
        if (row.failed_attempts) bits.push(plural(row.failed_attempts, "failed attempt"));
        fact(facts, "Chain", bits.join(" \u00B7 "));
      }
      if (row.pin_reset) fact(facts, "Count", "restarted from 0 when the pin or worker changed; earlier links cannot credit it");
    }
    if (kind === "primary" && finite(row.priority)) {
      fact(facts, "Priority", priorityControl("primary", row.workload, row.priority, "lane"));
    }
    if (row.waiting && !(row.activity && row.activity.tasks > 0)) fact(facts, "Boards", "Waiting: the Pi lane runs one primary at a time, in priority order.");
    if (pace) {
      const p = pace;
      fact(facts, "Pace", p.per_hour === null ? "too early to say" :
        (Math.round(p.per_hour * 10) / 10) + " tasks/h over the last " + span(p.window_s) +
        (p.eta_s ? " \u00B7 \u2248 " + span(p.eta_s) + " left at that pace" : p.receipts ? "" : " \u00B7 nothing landed yet"));
    }
    box.appendChild(facts);
    return box;
  }
  function laneCard(name, st, rv) {
    const lane = rv.lanes[name];
    const card = el("section", null, "panel rv-lane");
    const head = el("div", null, "head");
    head.appendChild(el("h2", LANE_NAME[name] || name));
    head.appendChild(el("span", resources(name, st), "hint"));
    card.appendChild(head);
    const primaries = lane.primaries || (lane.primary ? [lane.primary] : []);
    primaries.forEach((row, i) => card.appendChild(jobBlock(row, "primary", lane, rv, i > 0,
      row.pace !== undefined ? row.pace : lane.pace)));
    if (lane.soak) {
      card.appendChild(jobBlock(lane.soak, "soak", lane, rv, Boolean(lane.primary), lane.primary ? null : lane.pace));
    }
    if (lane.paused_soak) {
      card.appendChild(el("p", "Soak pass " + (lane.paused_soak.soak_pass || "") + " of " + lane.paused_soak.title +
        " is paused while the primary runs (" + num(lane.paused_soak.current_completed) + " of " +
        num(lane.paused_soak.total) + " verified).", "hint rv-paused"));
    }
    if (!lane.primary && !lane.soak) card.appendChild(el("p", "Idle. No primary is running and no soak pass is active.", "muted"));
    const up = el("p", null, "rv-upnext");
    up.appendChild(el("span", "Up next"));
    if (lane.next) {
      up.appendChild(document.createTextNode(lane.next.kind === "soak" ? "Soak " : "Primary "));
      up.appendChild(el("b", lane.next.title));
      if (lane.next.kind === "soak" && finite(lane.next.priority)) up.appendChild(document.createTextNode(" \u00B7 priority " + lane.next.priority));
    } else if (lane.empty_reason) {
      up.appendChild(document.createTextNode("Nothing. " + lane.empty_reason));
    } else {
      up.appendChild(document.createTextNode("Nothing queued."));
    }
    card.appendChild(up);
    return card;
  }

  // ---- soak queue --------------------------------------------------------------------------------------
  function cellTitle(p) {
    let t = "Pass " + (p.n == null ? "?" : p.n) + " \u00B7 " + LABEL[known(p.status)];
    if (finite(p.started)) t += " \u00B7 " + when(p.started);
    if (finite(p.ended)) t += " \u2192 " + when(p.ended);
    if (p.failure) t += " \u00B7 " + p.failure;
    return t;
  }
  function renderSoak(rv) {
    const queue = rv.soak_queue;
    $("soak-runs-problem").hidden = !(queue.problem || queue.available === false);
    $("soak-runs-problem").textContent = queue.problem || (queue.available === false ? "Soak queue unavailable." : "");
    fill($("soak-runs-lanes"), (queue.lanes || []).map(lane => {
      const box = el("div", null, "rv-soak-lane");
      box.appendChild(el("h3", LANE_NAME[lane.lane] || lane.lane));
      if (!lane.rows.length) {
        box.appendChild(el("p", lane.empty_reason || "No soak entries in this lane.", "rv-empty"));
        return box;
      }
      if (lane.empty_reason) box.appendChild(el("p", lane.empty_reason, "rv-empty"));
      const table = el("table", null, "rv-soak");
      const head = el("tr");
      ["Turn", "Workload", "Priority", "Passes completed", "Pass history", "This pass"].forEach(h => head.appendChild(el("th", h)));
      table.appendChild(el("thead")).appendChild(head);
      const body = el("tbody");
      lane.rows.forEach(row => {
        const tr = el("tr", null, row.position === "running" ? "is-running" : row.position == null ? "is-off" : "");
        const turn = row.position === "running" ? ["Running", "run"] : row.position === "next" ? ["Next", "next"] :
          row.position == null ? ["Waiting", "off"] : [row.position, ""];
        const live = row.position === "running" ? doing("running", row.activity, lane.lane) : null;
        if (live && live.css !== "running") { turn[0] = live.text; turn[1] = "next"; } else if (live) turn[0] = live.text;
        tr.appendChild(wrap("td", el("span", turn[0], "pos " + turn[1])));
        const work = el("td");
        const name = el("div", null, "wl");
        const tag = issueTag(row.issue);
        if (tag) { name.appendChild(tag); name.appendChild(document.createTextNode(" ")); }
        name.appendChild(document.createTextNode(row.workload));
        work.appendChild(name);
        work.appendChild(el("div", row.state, "sub"));
        tr.appendChild(work);
        const ran = row.passes_total > 0;
        tr.appendChild(wrap("td", priorityControl("soak", row.workload, row.priority, "soak " + lane.lane,
          ran ? "Orders the first pass only; this one has run, so it takes its turn." : null)));
        tr.appendChild(el("td", row.stop));
        const hist = el("td");
        const strip = el("div", null, "strip");
        (row.passes || []).forEach(p => {
          const s = known(p.status);
          const cell = el("i", GLYPH[s], "cell " + s);
          cell.title = cellTitle(p);
          strip.appendChild(cell);
        });
        hist.appendChild(strip);
        const tally = {};
        (row.passes || []).forEach(p => { tally[p.status] = (tally[p.status] || 0) + 1; });
        const summary = STATUSES.filter(s => tally[s]).map(s => tally[s] + " " + s);
        if (row.passes_total > (row.passes || []).length) summary.push("newest " + row.passes.length + " of " + row.passes_total + " shown");
        hist.appendChild(el("div", summary.join(" \u00B7 ") || "no passes yet", "sub"));
        tr.appendChild(hist);
        const now_ = el("td");
        if (row.progress) {
          now_.appendChild(bar(row.progress.completed, row.progress.total, "running", true));
          now_.appendChild(el("span", num(row.progress.completed) + "/" + num(row.progress.total), "mono"));
        } else {
          now_.appendChild(el("span", "\u2014", "sub"));
        }
        tr.appendChild(now_);
        body.appendChild(tr);
      });
      table.appendChild(body);
      box.appendChild(table);
      return box;
    }));
  }

  // ---- runs --------------------------------------------------------------------------------------------
  function linkTable(r) {
    const table = el("table", null, "rv-links");
    const head = el("tr");
    ["Link", "How it started", "Ended", "Ran (UTC)", "Why it ended", "New receipts", "Held on its pin"]
      .forEach((h, i) => head.appendChild(el("th", h, i >= 5 ? "num" : "")));
    table.appendChild(el("thead")).appendChild(head);
    const body = el("tbody");
    r.links.forEach(l => {
      const tr = el("tr", null, l.pin_reset ? "reset" : "");
      tr.appendChild(el("td", String(l.n), "mono"));
      tr.appendChild(el("td", l.how));
      tr.appendChild(wrap("td", pill(l.status, l.n === r.links_total ? r.activity : null, r.lane)));
      const live = l.status === "running" || l.status === "queued";
      tr.appendChild(el("td", hhmm(l.started) + " \u2192 " + (live ? "now" : hhmm(l.ended)), "mono"));
      tr.appendChild(el("td", l.error ? "record unreadable: " + l.error : (l.failure || (live ? "\u2014" : ""))));
      tr.appendChild(el("td", "+" + num(l.added), "mono num"));
      tr.appendChild(el("td", num(l.held), "mono num"));
      body.appendChild(tr);
    });
    table.appendChild(body);
    return table;
  }
  function runRow(r, rows) {
    const open = state.open.has(r.key);
    const many = r.links_total > 1;
    const tr = el("tr", null, "rv-run" + (open ? " open" : "") + (many ? " expandable" : ""));
    const toggle = el("td", null, "tw");
    if (many) {
      const button = el("button", open ? "\u25BE" : "\u25B8");
      button.type = "button";
      button.dataset.key = r.key;
      button.setAttribute("aria-expanded", String(open));
      button.setAttribute("aria-label", (open ? "Hide" : "Show") + " the links of " + r.title);
      toggle.appendChild(button);
    }
    tr.appendChild(toggle);
    const work = el("td");
    const name = el("div", null, "wl");
    const tag = issueTag(r.issue);
    if (tag) { name.appendChild(tag); name.appendChild(document.createTextNode(" ")); }
    name.appendChild(document.createTextNode(r.title));
    work.appendChild(name);
    if (r.kind === "soak") work.appendChild(el("div", "soak pass " + (r.soak_pass || "?") + (r.yielded ? " \u00B7 paused for a primary" : ""), "sub"));
    if (r.kind === "control" && r.controls) {
      const c = r.controls;
      work.appendChild(el("div", plural(c.count, "control run") + (c.completed === c.count ? ", all completed" :
        ", " + c.completed + " completed"), "sub"));
    }
    if (r.error) work.appendChild(el("div", "row unreadable: " + r.error, "sub"));
    if (finite(r.priority)) {
      const line = wrap("div", el("span", "Priority ", "prio-now"));
      line.appendChild(priorityControl("primary", r.workload, r.priority, "run " + r.key));
      work.appendChild(line);
    }
    tr.appendChild(work);
    tr.appendChild(wrap("td", el("span", r.lane === "x86_64" ? "x86" : "Pi", "lane-tag " + r.lane)));
    tr.appendChild(wrap("td", pill(r.status, r.activity, r.lane)));
    const prog = el("td", null, "rv-progress");
    if (r.kind === "control" && r.controls) {
      prog.appendChild(bar(r.controls.completed, r.controls.count, r.status, true));
      prog.appendChild(el("span", r.controls.count + " \u00D7 " + num(r.total), "mono"));
    } else {
      prog.appendChild(bar(r.cumulative, r.total, r.status, true));
      prog.appendChild(el("span", num(r.cumulative) + " / " + num(r.total), "mono"));
    }
    tr.appendChild(prog);
    const chain = el("td");
    if (r.kind === "control") {
      chain.textContent = "\u2014";
    } else {
      chain.appendChild(el("span", plural(r.links_total, "link")));
      const bits = [];
      if (r.restarts) bits.push(plural(r.restarts, "restart"));
      if (r.resubmits) bits.push(plural(r.resubmits, "resubmit"));
      if (r.failed_attempts) bits.push(plural(r.failed_attempts, "failed attempt"));
      if (r.pin_reset) bits.push("count reset by a new pin or worker");
      if (bits.length) chain.appendChild(el("div", bits.join(", "), "sub"));
    }
    tr.appendChild(chain);
    const live = r.status === "running" || r.status === "queued";
    tr.appendChild(el("td", when(r.started) + " \u2192 " + (live ? "now" : when(r.finished)), "mono small"));
    tr.appendChild(el("td", finite(r.started) ? span((live ? now() : r.finished) - r.started) : "\u2014", "mono small"));
    rows.push(tr);
    if (open && many) {
      const extra = el("tr", null, "rv-linkrow");
      extra.appendChild(el("td"));
      const cell = el("td");
      cell.colSpan = 7;
      cell.appendChild(linkTable(r));
      const note = r.links_total > r.links.length ? "Newest " + r.links.length + " of " + r.links_total + " links shown. " : "";
      cell.appendChild(el("p", note + "Held counts distinct tasks under that link's pin (manifest, bundle and worker). " +
        "A link marked new pin, new bundle or new worker starts again from 0: receipts made under another pin cannot credit it.", "sub"));
      extra.appendChild(cell);
      rows.push(extra);
    }
  }
  function renderRuns() {
    const rv = state.runs, st = state.status_data;
    if (!rv) return;
    Array.prototype.forEach.call($("run-kind").children, b => b.setAttribute("aria-pressed", String(b.dataset.kind === state.kind)));
    const focused = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.key : null;
    const shown = rv.runs.filter(r => (!state.kind || (state.kind === "primary" ? r.kind !== "soak" : r.kind === "soak")) &&
      (!state.lane || r.lane === state.lane) && (!state.status || r.status === state.status));
    const rows = [];
    shown.forEach(r => runRow(r, rows));
    fill($("run-rows"), rows);
    if (focused) {
      const again = $("run-rows").querySelector("button[data-key='" + focused + "']");
      if (again) again.focus();
    }
    $("runs-empty").hidden = Boolean(shown.length);
    $("runs-empty").textContent = "No runs match these filters.";
    const q = st ? st.queue : null;
    let text = "Ledger: " + num(rv.requests) + " requests";
    if (q) text += " (" + STATUSES.filter(s => q[s]).map(s => num(q[s]) + " " + s).join(", ") + ")";
    text += ".";
    if (rv.legacy_failed) {
      text += " " + num(rv.legacy_failed) + " of the failed are build-change stops recorded before the interrupted label " +
        "existed; this view shows them as interrupted.";
    }
    if (rv.runs_total > rv.runs.length) text += " Showing the newest " + num(rv.runs.length) + " of " + num(rv.runs_total) + " runs.";
    $("runs-ledger").textContent = text;
  }

  // ---- throughput and hardware -------------------------------------------------------------------------
  function svg(tag, attrs, text) {
    const node = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach(k => node.setAttribute(k, attrs[k]));
    if (text != null) node.textContent = text;
    return node;
  }
  function renderThroughput(st) {
    const t = st.throughput;
    const box = $("tp-chart");
    if (!t || !Array.isArray(t.checked) || t.checked.length !== 24) {
      fill(box, [el("p", "Throughput unavailable.", "muted")]);
      return;
    }
    const w = 720, h = 130, gap = 4, bw = (w - gap * 23) / 24;
    const top = Math.max(1, Math.max.apply(null, t.checked.map((c, i) => c + t.failed[i])));
    const chart = svg("svg", {viewBox: "0 -16 " + w + " " + (h + 36), "class": "rv-tp", role: "img",
      "aria-label": "Verified receipts per hour, last 24 hours"});
    chart.appendChild(svg("text", {x: 0, y: -4}, num(top) + "/h peak"));
    chart.appendChild(svg("line", {x1: 0, x2: w, y1: h, y2: h, "class": "base"}));
    t.checked.forEach((c, k) => {
      const f = t.failed[k], x = k * (bw + gap);
      const ch = h * c / top, fh = f ? Math.max(h * f / top, 2) : 0;
      const hour = new Date((t.hour - (23 - k) * 3600) * 1000);
      const g = svg("g", {});
      g.appendChild(svg("title", {}, two(hour.getUTCHours()) + ":00 UTC \u00B7 " + num(c) + " verified \u00B7 " + num(f) + " failed or lost"));
      if (ch > 0) g.appendChild(svg("rect", {x: x.toFixed(1), y: (h - fh - ch).toFixed(1), width: bw.toFixed(1), height: ch.toFixed(1), rx: 2, "class": "ok"}));
      if (fh > 0) g.appendChild(svg("rect", {x: x.toFixed(1), y: (h - fh).toFixed(1), width: bw.toFixed(1), height: fh.toFixed(1), "class": "bad"}));
      chart.appendChild(g);
      if (k % 3 === 0) chart.appendChild(svg("text", {x: (x + bw / 2).toFixed(1), y: h + 16, "text-anchor": "middle"}, two(hour.getUTCHours())));
    });
    fill(box, [chart]);
  }
  function mib(v) { return finite(v) ? (v > 0 && v < 1 ? (Math.round(v * 100) / 100) : num(v)) + " MiB" : "\u2014"; }
  function renderHardware(st) {
    const f = st.fleet, list = $("hw-facts");
    fill(list, []);
    fact(list, "Pi boards", num(f.ready) + " ready \u00B7 " + num(f.held) + " held \u00B7 " + num(f.offline) + " offline \u00B7 " +
      num(f.enrolled) + " enrolled");
    fact(list, "Peak temperature", finite(f.peak_c) ? f.peak_c.toFixed(1) + " \u00B0C" : "\u2014");
    fact(list, "Lowest available RAM", mib(f.min_available_mib));
    fact(list, "Swap in use", mib(f.swap_mib));
    fact(list, "Historical warnings", f.history_warnings == null ? "\u2014" : plural(f.history_warnings, "board"));
    if (finite(f.oldest_sample_s)) fact(list, "Oldest online sample", span(f.oldest_sample_s).replace(/^0 m$/, "under 1 m"));
    const x = st.x86;
    if (x && x.available === true) {
      x.hosts.forEach(h => fact(list, hostName(h), h.state === "disabled" ? "disabled (designated, not in service)" :
        h.state + " \u00B7 " + h.slots_ready + " of " + h.slots + " slots" +
        (finite(h.probe_age_s) ? " \u00B7 probe " + span(h.probe_age_s).replace(/^0 m$/, "under 1 m") + " ago" : "")));
    }
  }

  // ---- polling -----------------------------------------------------------------------------------------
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
  function valid(st, rv) {
    return st && st.version === 1 && st.fleet && st.queue && rv && rv.version === 1 && Array.isArray(rv.runs) &&
      rv.lanes && rv.run_counts && rv.soak_queue;
  }
  function render() {
    const st = state.status_data, rv = state.runs;
    const held = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.prio : null;
    const parts = [
      () => renderTiles(st, rv), () => renderAttention(st, rv),
      () => fill($("lanes"), ["arm64", "x86_64"].filter(n => rv.lanes[n]).map(n => laneCard(n, st, rv))),
      () => renderSoak(rv), renderRuns, () => renderThroughput(st), () => renderHardware(st)];
    parts.forEach(part => { try { part(); } catch (e) { /* one panel never stops the others */ } });
    if (held) {
      Array.prototype.forEach.call(main.querySelectorAll("[data-prio]"), node => {
        if (node.dataset.prio === held) node.focus();
      });
    }
  }
  function poll() {
    clearTimeout(state.timer);
    // Everything this draws is on Cluster watch, but hardware: on Host health, until health.js replaces it.
    // No data-view (no app.js) shows both.
    if (main.dataset.view === "dispatch" || main.dataset.view === "workloads") {
      state.timer = setTimeout(poll, 5000);
      return;
    }
    // /api/intake is optional: if it does not answer, the strip shows the rest as before.
    Promise.all([get("api/status"), get("api/runs"), get("api/intake").catch(() => null)]).then(pair => {
      if (!valid(pair[0], pair[1])) throw new Error("shape");
      state.status_data = pair[0];
      state.runs = pair[1];
      state.intake = pair[2];
      main.classList.add("runs-on");
      render();
    }).catch(() => {
      // Keep the last good view while the page retries; with none yet, the page stays as app.js draws it.
    }).then(() => {
      clearTimeout(state.timer);      // a poll asked for while this one was out leaves one timer, not two
      state.timer = setTimeout(poll, 5000);
    });
  }

  $("run-kind").addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    state.kind = button.dataset.kind;
    renderRuns();
  });
  $("run-lane").addEventListener("change", event => { state.lane = event.target.value; renderRuns(); });
  $("run-status").addEventListener("change", event => { state.status = event.target.value; renderRuns(); });
  $("run-rows").addEventListener("click", event => {
    if (event.target.closest(".prio")) return;      // the control does not open its row
    const row = event.target.closest("tr.expandable");
    if (!row) return;
    const button = row.querySelector("button[data-key]");
    const key = button.dataset.key;
    if (state.open.has(key)) state.open.delete(key); else state.open.add(key);
    renderRuns();
    const again = $("run-rows").querySelector("button[data-key='" + key + "']");
    if (again && event.target.closest("button")) again.focus();
  });
  $("refresh").addEventListener("click", poll);
  Array.prototype.forEach.call($("views").children, b => b.addEventListener("click", () => setTimeout(poll, 0)));
  poll();
})();
