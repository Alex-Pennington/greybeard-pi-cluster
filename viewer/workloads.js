"use strict";
// Workloads tab: one row per workload with its computed disposition, its owner from the operator ledger and
// a "needs a poke" highlight. Reads /api/workloads only, and only while the tab is shown. Read-only.
// Plain ES2015 with XMLHttpRequest, like runs.js, so older engines (and the wkhtmltoimage renderer) run it.
(function () {
  const $ = id => document.getElementById(id);
  const main = document.querySelector("main");
  const REPO = "https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/";
  const LABEL = {"running": "Running", "queued": "Queued", "completed": "Completed",
    "failed-awaiting-fix": "Failed, awaiting fix", "blocked": "Blocked", "not-submitted": "Not submitted",
    "under-review": "Under review", "retired": "Retired"};
  const ORDER = ["running", "queued", "failed-awaiting-fix", "blocked", "not-submitted", "under-review", "completed",
    "retired"];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const state = {data: null, filter: "", timer: null};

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
  function add(node, children) { children.forEach(child => { if (child) node.appendChild(child); }); return node; }
  const finite = Number.isFinite;
  const two = n => (n < 10 ? "0" : "") + n;
  function when(t) {
    if (!finite(t)) return "\u2014";
    const d = new Date(t * 1000);
    return d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + two(d.getUTCHours()) + ":" + two(d.getUTCMinutes());
  }
  function span(s) {
    if (!finite(s) || s < 0) return "\u2014";
    s = Math.floor(s);
    if (s < 3600) return Math.floor(s / 60) + " m";
    if (s < 86400) return Math.floor(s / 3600) + " h";
    return Math.floor(s / 86400) + " d " + Math.floor(s / 3600) % 24 + " h";
  }
  function now() { return state.data ? state.data.generated_at : Date.now() / 1000; }
  function link(n, prefix) {
    if (!Number.isInteger(n)) return null;
    const a = el("a", prefix + n);
    a.href = REPO + n;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }
  function badge(d) { return el("span", LABEL[d] || d, "dsp " + (LABEL[d] ? d : "blocked")); }
  function status(s, activity, lane) {
    const doing = s === "running" && activity && typeof activityText === "function" ? activityText(activity, lane) : null;
    if (doing) return el("span", doing.text, "st " + doing.css);
    return el("span", s ? s.charAt(0).toUpperCase() + s.slice(1) : "\u2014", "st " + (s || "unreadable"));
  }
  function count(r) {
    if (!r) return "";
    if (finite(r.completed) && finite(r.total) && r.total > 0) return r.completed + " of " + r.total;
    return finite(r.completed) ? r.completed + " " + (r.unit || "tasks") : "";
  }

  // ---- cells ----------------------------------------------------------------------------------------
  function nameCell(w) {
    const td = el("td");
    td.appendChild(el("div", w.workload, "wl"));
    const meta = el("div", null, "wl-meta");
    const parts = [];
    parts.push(el("span", (w.lanes.length ? w.lanes.join(" + ") : "lane unknown") + (w.kind !== "general" ? " \u00B7 " + w.kind : "")));
    const issue = link(w.issue, "#"), pr = link(w.pr, "PR #");
    if (issue) parts.push(issue);
    if (pr && w.pr !== w.issue) parts.push(pr);
    parts.forEach((p, i) => { if (i) meta.appendChild(document.createTextNode(" \u00B7 ")); meta.appendChild(p); });
    td.appendChild(meta);
    const owner = w.owner || {};
    const who = el("div", null, "wl-meta");
    if (owner.text) {
      who.appendChild(document.createTextNode("Owner "));
      who.appendChild(el("b", owner.text));
      if (owner.kind) who.appendChild(document.createTextNode(" (" + owner.kind + ")"));
      if (owner.live === true || owner.live === false) {
        who.appendChild(el("i", null, "live-dot " + (owner.live ? "on" : "off")));
        who.appendChild(document.createTextNode(owner.live ? "live" + (owner.state ? ", " + owner.state : "") : "not live"));
      }
    } else {
      who.appendChild(document.createTextNode("No owner in the ledger"));
    }
    td.appendChild(who);
    if (w.blocker) td.appendChild(el("div", "Blocker" + (w.blocker.date ? " (" + w.blocker.date + ")" : "") + ": " +
      w.blocker.text, "wl-meta note"));
    if (w.retired) td.appendChild(el("div", "Retired: " + w.retired, "wl-meta"));
    if (w.notes) td.appendChild(el("div", "Notes: " + w.notes, "wl-meta"));
    return td;
  }
  function dispositionCell(w) {
    const td = el("td");
    td.appendChild(badge(w.disposition));
    if (finite(w.since)) td.appendChild(el("span", " " + span(now() - w.since), "sub"));
    td.appendChild(el("div", w.reason, "wl-why"));
    if (w.checks && w.checks.length && w.checks.join("; ") !== w.reason) {
      td.appendChild(el("div", "Detected: " + w.checks.join("; "), "wl-meta"));
    }
    if (w.poke) td.appendChild(el("div", "Needs a poke: " + w.poke_reason, "wl-pokewhy"));
    return td;
  }
  function pinCell(w) {
    const td = el("td", null, "small");
    const p = w.pin || {};
    if (!p.registered) {
      td.appendChild(el("div", "not registered", "sub"));
      if (p.file_short) td.appendChild(el("div", "job.yaml " + p.file_short, "sub mono"));
      return td;
    }
    td.appendChild(el("div", p.short, "mono"));
    if (p.matches === true) td.appendChild(el("div", "\u2713 matches job.yaml", "sub yes"));
    else if (p.matches === false) td.appendChild(el("div", "\u2715 job.yaml is " + p.file_short, "sub no"));
    else td.appendChild(el("div", "no job.yaml", "sub no"));
    return td;
  }
  function bundleCell(w) {
    const td = el("td", null, "small");
    const b = w.bundle || {};
    if (b.staged === null || b.staged === undefined) { td.appendChild(el("span", "\u2014", "sub")); return td; }
    td.appendChild(el("div", b.staged ? "\u2713 staged" : "\u2715 not staged", b.staged ? "yes" : "no"));
    if (b.hosts) {
      const box = el("div");
      Object.keys(b.hosts).sort().forEach(h => box.appendChild(el("span", h, "host-tag " + (b.hosts[h] ? "yes" : "no"))));
      td.appendChild(box);
    } else if (b.pending) {
      td.appendChild(el("div", "x86 hosts: checking", "sub"));
    }
    return td;
  }
  function latestCell(w) {
    const td = el("td", null, "small");
    const r = w.latest;
    if (!r) { td.appendChild(el("span", "never requested", "sub")); return td; }
    const top = el("div");
    top.appendChild(status(r.status, r.activity, r.lane));
    top.appendChild(el("span", " " + (r.soak ? "soak pass" + (finite(r.soak_pass) ? " " + r.soak_pass : "") : "primary") +
      (count(r) ? " \u00B7 " + count(r) : ""), "sub"));
    td.appendChild(top);
    if (r.failure) td.appendChild(el("div", r.failure, "wl-meta"));
    const f = w.last_finished;
    if (f && (f !== r) && !(f.finished === r.finished && f.status === r.status)) {
      td.appendChild(el("div", "Last finished: " + f.status + (f.soak ? " (soak)" : "") + " " + when(f.finished) +
        (count(f) ? ", " + count(f) : "") + (f.failure ? ", " + f.failure : ""), "wl-meta"));
    } else if (f) {
      td.appendChild(el("div", "Finished " + when(f.finished), "wl-meta"));
    }
    return td;
  }
  function soakCell(w) {
    const td = el("td", null, "small");
    if (!w.soaks || !w.soaks.length) { td.appendChild(el("span", "none", "sub")); return td; }
    w.soaks.forEach(s => {
      const line = el("div");
      line.appendChild(el("span", "P" + (s.priority == null ? "?" : s.priority) + " \u00B7 " + s.passes, s.running ? "yes" : ""));
      line.appendChild(el("div", s.state, "wl-meta"));
      td.appendChild(line);
    });
    return td;
  }

  // ---- the table ------------------------------------------------------------------------------------
  function shown(w) {
    if (state.filter === "poke") return w.poke;
    return !state.filter || w.disposition === state.filter;
  }
  function summary(data) {
    const chips = [];
    if (data.poke) {
      const chip = el("span", null, "wl-chip poke");
      add(chip, [el("b", String(data.poke)), document.createTextNode("need a poke")]);
      chip.setAttribute("data-filter", "poke");
      chips.push(chip);
    }
    ORDER.forEach(d => {
      const n = data.counts[d] || 0;
      if (!n) return;
      const chip = el("span", null, "wl-chip");
      add(chip, [el("b", String(n)), document.createTextNode(LABEL[d].toLowerCase())]);
      chip.setAttribute("data-filter", d);
      chips.push(chip);
    });
    fill($("wl-summary"), chips);
    const notes = [];
    const p = data.problems || {};
    ["registry", "soaks", "ledger"].forEach(k => { if (p[k]) notes.push(k + ": " + p[k]); });
    if (data.liveness && data.liveness.available === false && data.liveness.reason &&
        data.liveness.reason !== "no claude owner on this host") notes.push("Session liveness: " + data.liveness.reason);
    $("wl-problems").hidden = !notes.length;
    $("wl-problems").textContent = notes.join(" \u00B7 ");
    const r = data.rules || {};
    $("wl-rules").textContent = "A row needs a poke when it has been " + (r.poke || []).join(", ") + " for " +
      span(r.poke_after_s) + ", or when its owner has gone quiet: a claude session on this host that is not live, " +
      "or no ledger update and no request activity for " + span(r.quiet_after_s) + ". Owners and blocker notes " +
      "come from the operator ledger (./fleet workload note). Liveness: " +
      (data.liveness && data.liveness.available ? "claude agents --json on " + data.liveness.host : "not shown") + ".";
  }
  function render() {
    const data = state.data;
    if (!data) return;
    $("wl-age").textContent = "As of " + when(data.generated_at) + " UTC" + (data.stale ? " \u00B7 stale" : "");
    try { summary(data); } catch (e) { /* the table still renders */ }
    const rows = data.rows.filter(shown).map(w => {
      const tr = el("tr", null, w.poke ? "poke" : "");
      [nameCell, dispositionCell, pinCell, bundleCell, latestCell, soakCell].forEach(cell => {
        try { tr.appendChild(cell(w)); } catch (e) { tr.appendChild(el("td", "\u2014", "sub")); }
      });
      return tr;
    });
    fill($("wl-rows"), rows);
    $("wl-empty").hidden = rows.length > 0;
    $("wl-empty").textContent = data.rows.length ? "No workload matches this filter." : "No workloads found.";
    if (data.rows_total > data.rows.length) {
      $("wl-empty").hidden = false;
      $("wl-empty").textContent = "Showing " + data.rows.length + " of " + data.rows_total + " workloads.";
    }
  }

  // ---- polling --------------------------------------------------------------------------------------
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
  function valid(d) { return d && d.version === 1 && Array.isArray(d.rows) && d.counts && finite(d.generated_at); }
  function poll() {
    clearTimeout(state.timer);
    if (main.dataset.view !== "workloads") {
      state.timer = setTimeout(poll, 5000);
      return;
    }
    get("/api/workloads").then(data => {
      if (!valid(data)) throw new Error("shape");
      state.data = data;
      render();
    }).catch(() => {
      $("wl-age").textContent = state.data ? "Retrying \u00B7 showing the last snapshot" : "Workloads unavailable";
    }).then(() => { state.timer = setTimeout(poll, 5000); });
  }

  // An engine that cannot run app.js (wkhtmltoimage) still opens this tab from #workloads.
  if (!main.dataset.view && location.hash === "#workloads") main.dataset.view = "workloads";
  $("wl-filter").addEventListener("change", event => { state.filter = event.target.value; render(); });
  $("wl-summary").addEventListener("click", event => {
    const chip = event.target.closest ? event.target.closest("[data-filter]") : null;
    if (!chip) return;
    state.filter = state.filter === chip.getAttribute("data-filter") ? "" : chip.getAttribute("data-filter");
    $("wl-filter").value = state.filter;
    render();
  });
  $("refresh").addEventListener("click", poll);
  Array.prototype.forEach.call($("views").children, b => b.addEventListener("click", () => setTimeout(poll, 0)));
  poll();
})();
