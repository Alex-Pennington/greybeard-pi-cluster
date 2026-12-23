"use strict";
// The top of Host health: which host is wrong, why and since when, and the details of any host. Reads /api/boards,
// and /api/boards/NAME for the open host's last 24 h, only while the tab is shown. Read-only. Uses getJson, element,
// temp, memory and hostUsage of app.js. Every value from the server is set as text, and the page's content policy
// refuses style attributes, so widths and places are set from here.
(function () {
  const $ = id => document.getElementById(id);
  const main = document.querySelector("main");
  const SVG = "http://www.w3.org/2000/svg", DAY = 86400;
  const PROBLEM = ["offline", "held", "stale"];
  const RANK = {offline: 0, held: 1, stale: 2, pending: 3, drained: 4, ready: 5, disabled: 6};
  const SHAPE = {ready: "M2.5 7l3 3 5-6.5", offline: "M3 3l7 7M10 3l-7 7", held: "M6.5 2L11.5 11H1.5Z", stale: "M6.5 2v5l3 2",
    pending: "M2 6.5a4.5 4.5 0 1 1 4.5 4.5", drained: "M2.5 2.5h8v8h-8z", disabled: "M2 6.5h9"};
  const POWER = {ok: "OK", now: "Under-voltage now", earlier: "Under-voltage earlier this boot", unknown: "no reading"};
  const SERIES_MS = 60000;
  const state = {data: null, open: "", back: null, series: null, asked: 0, charts: [], expanded: false, timer: null};
  const finite = Number.isFinite;

  function ago(s) {
    s = Math.max(0, Math.floor(s));
    if (s < 60) return s + " s";
    if (s < 3600) return Math.floor(s / 60) + " min";
    if (s < DAY) return Math.floor(s / 3600) + " h " + Math.floor(s / 60 % 60) + " min";
    return Math.floor(s / DAY) + " d " + Math.floor(s / 3600 % 24) + " h";
  }
  const since = t => finite(t) ? ago(state.data.generated_at - t) : "not known";
  const title = s => s === "unknown" ? "No data" : s.charAt(0).toUpperCase() + s.slice(1);
  const shown = h => h.kind === "x86" ? h.name.replace(/^x86-/, "") : h.name;
  const hosts = () => (state.data.x86 || []).concat(state.data.boards);
  function svg(tag, attrs, children = []) {
    const node = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach(k => node.setAttribute(k, attrs[k]));
    node.append(...children);
    return node;
  }
  function badge(name) {
    const box = element("span", null, "hh-state " + name);
    box.append(svg("svg", {viewBox: "0 0 13 13", "aria-hidden": "true"}, [svg("path", {d: SHAPE[name] || SHAPE.stale})]), title(name));
    return box;
  }
  function link(h) {
    const button = element("button", shown(h), "hh-host");
    button.type = "button";
    button.dataset.host = h.name;
    button.addEventListener("click", () => open(h.name));
    return button;
  }
  function spell([name, from, to]) {
    const now = state.data.generated_at;
    return title(name) + " for " + ago((to === null ? now : to) - from) + (to === null ? ", still so" : ", ended " + ago(now - to) + " ago");
  }
  function strip(h) {
    const now = state.data.generated_at, box = element("span", null, "hh-strip");
    const text = h.spells.length ? h.spells.map(spell).join("; ") : "Ready all day";
    box.setAttribute("role", "img");
    box.setAttribute("aria-label", "Last 24 hours: " + text);
    box.title = text;
    h.spells.forEach(([name, from, to]) => {
      const part = element("i", null, name), end = to === null ? now : to;
      part.style.right = (Math.max(0, now - end) / DAY * 100).toFixed(2) + "%";
      part.style.width = (Math.max(0, end - Math.max(from, now - DAY)) / DAY * 100).toFixed(2) + "%";
      box.append(part);
    });
    return box;
  }
  const reason = h => (h.why || "") + (h.times > 1 ? ", " + h.times + (h.times === 2 ? "nd" : h.times === 3 ? "rd" : "th") + " time in 24 h" : "");

  // ---- summary and Needs attention ---------------------------------------------------------------------
  function renderSummary() {
    const boards = state.data.boards, items = [];
    const item = (term, value, more) => {
      const row = element("div"), dd = element("dd", value + " "), small = element("small");
      small.append(more);
      dd.append(small);
      row.append(element("dt", term), dd);
      items.push(row);
    };
    const best = (key, better) => boards.filter(b => b.state !== "offline" && finite(b[key]))
      .reduce((a, b) => !a || better(b[key], a[key]) ? b : a, null);
    const inService = (state.data.x86 || []).filter(h => h.state !== "disabled");
    const hot = best("temp_c", (a, b) => a > b), low = best("free_mib", (a, b) => a < b);
    item("Pi boards ready", boards.filter(b => b.state === "ready").length, "of " + boards.length);
    if (state.data.x86) item("x86 hosts ready", inService.filter(h => h.state === "ready").length, "of " + inService.length + " in service");
    if (hot) item("Hottest Pi", temp(hot.temp_c), link(hot));
    if (low) item("Least available memory", memory(low.free_mib), link(low));
    $("hh-summary").replaceChildren(...items);
  }

  // Three or more hosts with one state and reason that began within ten minutes of each other share a row.
  function groups(rows) {
    const found = [];
    rows.forEach(h => {
      const near = finite(h.since) && found.find(g => g[0].kind === h.kind && g[0].state === h.state && g[0].why === h.why &&
        finite(g[0].since) && Math.abs(g[0].since - h.since) <= 600);
      if (near) near.push(h); else found.push([h]);
    });
    return found.reduce((out, g) => out.concat(g.length >= 3 ? [g] : g.map(h => [h])), []);
  }
  function row(first, h, why, start, css) {
    const tr = element("tr", null, css || "");
    [[first], [badge(h.state)], [why, "hh-why"], [since(start), "hh-n", "For"], [strip(h), "hh-extra", "Last 24 h"]].forEach(([value, name, label]) => {
      const td = element("td", null, name || "");
      td.append(value);
      if (label) td.dataset.label = label;
      tr.append(td);
    });
    return tr;
  }
  const one = (h, css) => row(link(h), h, reason(h), h.since, (css || "") + (h.name === state.open ? " hh-picked" : ""));
  function many(group) {
    const starts = group.map(h => h.since), first = Math.min(...starts);
    const button = element("button", group.length + (group[0].kind === "pi" ? " boards " : " hosts ") + (state.expanded ? "\u25BE" : "\u25B8"), "hh-host");
    button.type = "button";
    button.dataset.host = "group";
    button.setAttribute("aria-expanded", String(state.expanded));
    button.addEventListener("click", () => { state.expanded = !state.expanded; render(); });
    const rows = [row(button, group[0], group[0].why + ", all within " + ago(Math.max(...starts) - first), first)];
    return state.expanded ? rows.concat(group.map(h => one(h, "hh-member"))) : rows;
  }
  function renderAttention() {
    const all = hosts(), bad = all.filter(h => PROBLEM.includes(h.state))
      .sort((a, b) => RANK[a.state] - RANK[b.state] || (b.since || 0) - (a.since || 0) || (a.name < b.name ? -1 : 1));
    const stale = state.data.stale || state.failed;
    $("hh-count").textContent = bad.length ? bad.length + (bad.length === 1 ? " host" : " hosts") + ", worst first, then newest" : "";
    $("hh-table").hidden = !bad.length;
    $("hh-rows").replaceChildren(...groups(bad).reduce((out, g) => out.concat(g.length === 1 ? [one(g[0])] : many(g)), []));
    const problems = [];
    if (stale) problems.push("No new host data for " + ago(Date.now() / 1000 - state.data.generated_at) + ". This is how the hosts were then.");
    if (!state.data.x86) problems.push("The x86 hosts cannot be read" + (state.data.x86_error ? " (" + state.data.x86_error + ")" : "") + ".");
    $("hh-problem").hidden = !problems.length;
    $("hh-problem").textContent = problems.join(" ");
    const quiet = [];
    const line = (name, list, text) => {
      if (!list.length) return;
      const p = element("p", name + ": ");
      list.forEach((h, i) => p.append(i ? ", " : "", link(h), " " + text(h)));
      quiet.push(p);
    };
    const now = state.data.generated_at;
    line("Recovered in the last hour", all.filter(h => h.recovered), h => h.recovered[0] + " for " + ago(h.recovered[2] - h.recovered[1]) +
      ", back " + ago(now - h.recovered[2]) + " ago");
    line("Out on purpose", all.filter(h => h.state === "drained"), h => finite(h.since) ? "for " + since(h.since) : "");
    line("Not ready yet", all.filter(h => h.state === "pending"), h => h.why.charAt(0).toLowerCase() + h.why.slice(1));
    $("hh-quiet").hidden = !quiet.length;
    $("hh-quiet").replaceChildren(...quiet);
    // Never "all well" on old or partial data.
    const well = !bad.length && !problems.length && all.length > 0;
    $("hh-fine").hidden = !well;
    const ready = state.data.boards.filter(b => b.state === "ready").length;
    $("hh-fine").replaceChildren(badge("ready"), quiet.length && ready < state.data.boards.length ?
      "No faults. " + ready + " of " + state.data.boards.length + " boards ready." : "No faults. Every host in service is ready.");
  }
  function renderPicker() {
    const pick = $("hh-pick"), names = hosts().map(h => h.name).join();
    if (pick.dataset.names === names) return;
    pick.dataset.names = names;
    const first = element("option", "Choose a host");
    first.value = "";
    pick.replaceChildren(first, ...hosts().map(h => {
      const option = element("option", shown(h));
      option.value = h.name;
      return option;
    }));
  }

  // ---- details -----------------------------------------------------------------------------------------
  function facts(h) {
    const list = element("dl", null, "hh-facts");
    const fact = (term, value) => { const d = element("div"); d.append(element("dt", term), element("dd", value)); list.append(d); };
    const clock = v => v === true ? "synced" : v === false ? "NOT synced" : "no reading";
    const wire = (speed, duplex) => finite(speed) ? speed.toLocaleString("en-US") + " Mb/s" + (duplex ? " " + duplex : "") : "no reading";
    if (h.kind === "pi") {
      fact("Temperature", temp(h.temp_c));
      fact("Available memory", memory(h.free_mib));
      fact("Swap in use", h.swap_mib === 0 ? "none" : memory(h.swap_mib));
      fact("Power", POWER[h.power] || "no reading");
      fact("Clock", clock(h.clock_synced));
      fact("Link", wire(h.link_mbps, h.duplex));
      return list;
    }
    const u = typeof hostUsage === "object" && hostUsage && hostUsage.hosts ? hostUsage.hosts[h.name] : null;
    if (!u) return null;
    const n = u.now || {}, gb = v => finite(v) ? (v / 1024).toFixed(1) : "\u2014";
    if (finite(u.tasks)) fact("Cluster tasks", u.tasks + " of " + (finite(u.max_tasks) ? u.max_tasks : "\u2014"));
    fact("Cores", finite(n.cpus) ? n.cpus : "\u2014");
    fact("Temperature", temp(n.temp_c));
    fact("Memory used", gb(n.used_mib) + " of " + gb(n.total_mib) + " GiB");
    fact("Scratch disk free", gb(n.scratch_free_mib) + " of " + gb(n.scratch_total_mib) + " GiB");
    fact("Swap in use", n.swap_mib === 0 ? "none" : memory(n.swap_mib));
    fact("Clock", clock(u.clock_synced));
    fact("Link", wire(u.link_mbps, u.duplex));
    return list;
  }
  function renderDetail() {
    const h = hosts().find(x => x.name === state.open);
    if (!h) return;
    const parts = [], head = element("p");
    head.append(badge(h.state), finite(h.since) ? element("span", " for " + since(h.since), "hint") : "");
    parts.push(head);
    if (h.why) {
      const note = element("div", null, "hh-note");
      note.append(element("strong", reason(h)));
      if (h.next) note.append(element("p", h.next, "hint"));
      parts.push(note);
    }
    if (h.state !== "disabled") {
      const list = facts(h), old = h.state === "offline" || h.state === "stale";
      if (list) parts.push(element("p", (old ? "Last known readings, " : "Read ") + (finite(h.read) ? since(h.read) + " ago" : "at an unknown time"), "hint"), list);
      const day = element("div", null, "hh-chart"), track = element("div", null, "hh-track");
      track.append(strip(h));
      day.append(element("h3", "State, last 24 h"), track);
      const past = element("ul", null, "hh-events");
      h.spells.slice().reverse().slice(0, 8).forEach(s => past.append(element("li", spell(s))));
      if (!h.spells.length) past.append(element("li", "Ready all day"));
      if (h.spells.length > 8) past.append(element("li", h.spells.length - 8 + " earlier"));
      day.append(past);
      parts.push(day);
    }
    $("hh-name").textContent = shown(h);
    $("hh-facts").replaceChildren(...parts);
  }
  // One measure over the day. Every point is the worst reading of its five minutes. A gap has no samples.
  function chart(name, values, lo, hi, show, limit, text) {
    const box = element("div", null, "hh-chart"), top = element("div", null, "hh-top"), seen = values.filter(finite);
    top.append(element("h3", name));
    box.append(top);
    if (!seen.length) { box.append(element("p", "No samples in the last 24 h.", "hint")); return box; }
    lo = Math.min(lo, ...seen);
    hi = Math.max(hi, ...seen);
    const size = values.length - 1, y = v => 100 - (v - lo) / ((hi - lo) || 1) * 100;
    const latest = seen[seen.length - 1], range = show(Math.min(...seen)) + " to " + show(Math.max(...seen));
    const read = element("span", (finite(values[size]) || finite(values[size - 1]) ? "now " + show(latest) : "no current sample") + ", " + range, "hint");
    top.append(read);
    let d = "", pen = false;
    values.forEach((v, i) => {
      if (finite(v)) d += (pen ? "L" : "M") + (i / size * 500).toFixed(1) + " " + (y(v) * .9).toFixed(1) + (pen || finite(values[i + 1]) ? "" : "h1");
      pen = finite(v);
    });
    const plot = element("div", null, "hh-plot"), cross = element("i", null, "hh-cross");
    cross.hidden = true;
    if (finite(limit) && limit >= lo && limit <= hi) {
      const line = element("div", null, "hh-limit" + (y(limit) > 70 ? " above" : ""));
      line.style.top = y(limit) + "%";
      line.append(element("span", text));
      plot.append(line);
    }
    plot.append(svg("svg", {viewBox: "0 0 500 90", preserveAspectRatio: "none", "aria-hidden": "true"}, [svg("path", {d})]),
      element("span", Math.round(hi).toLocaleString("en-US"), "hh-y high"), element("span", Math.round(lo).toLocaleString("en-US"), "hh-y low"), cross);
    plot.tabIndex = 0;
    const attrs = {role: "slider", "aria-label": name + ", last 24 hours. Arrow keys read it.", "aria-valuemin": 0, "aria-valuemax": size,
      "aria-valuenow": size, "aria-valuetext": read.textContent};
    Object.keys(attrs).forEach(k => plot.setAttribute(k, attrs[k]));
    let at = size;
    const move = i => {
      at = Math.max(0, Math.min(size, i));
      const back = (size - at) * state.series.bin_s;
      read.textContent = (finite(values[at]) ? show(values[at]) : "no sample") + (back ? ", " + ago(back) + " ago" : ", now");
      cross.hidden = false;
      cross.style.left = at / size * 100 + "%";
      plot.setAttribute("aria-valuenow", at);
      plot.setAttribute("aria-valuetext", read.textContent);
    };
    plot.addEventListener("pointermove", event => {
      const area = plot.getBoundingClientRect();
      move(Math.round((event.clientX - area.left) / area.width * size));
    });
    plot.addEventListener("keydown", event => {
      const step = {ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -12, PageUp: 12}[event.key];
      if (step) { event.preventDefault(); move(at + step); }
    });
    const axis = element("div", null, "hh-x");
    axis.append(element("span", "24 h ago"), element("span", "12 h ago"), element("span", "now"));
    box.append(plot, axis);
    return box;
  }
  function renderCharts() {
    const s = state.series, h = hosts().find(x => x.name === state.open);
    if (!s || !h || h.state === "disabled") { $("hh-charts").replaceChildren(); return; }
    const whole = unit => v => Math.round(v).toLocaleString("en-US") + unit, gb = v => (v / 1024).toFixed(1) + " GiB";
    $("hh-charts").replaceChildren(...(h.kind === "pi" ? [
      chart("Temperature, \u00B0C", s.temp_c, 30, 85, temp, 75, "Held at 75 \u00B0C"),
      chart("Available memory, MiB", s.free_mib, 0, 1000, whole(" MiB"), 128, "Held at 128 MiB")] : [
      chart("Load average per core, %", s.load_pct, 0, 120, whole("%"), 100, "All cores busy at 100%"),
      chart("Temperature, \u00B0C", s.temp_c, 30, 90, temp),
      chart("Memory used, MiB", s.used_mib, 0, 0, gb)]), element("p", "Each point is the worst reading of its five minutes.", "hint"));
  }
  function loadSeries() {
    const name = state.open, host = hosts().find(h => h.name === name);
    if (!name || !host || host.state === "disabled" || Date.now() - state.asked < SERIES_MS) return;
    state.asked = Date.now();
    getJson("api/boards/" + name).then(found => {
      if (name !== state.open || found.version !== 1 || found.name !== name) return;
      // Someone reading a chart with the keyboard keeps it until they leave it.
      if (state.series && $("hh-charts").contains(document.activeElement)) return;
      state.series = found;
      renderCharts();
    }).catch(() => {
      if (name !== state.open) return;
      state.asked = Date.now() - SERIES_MS + 5000;     // again at the next poll
      if (!state.series) $("hh-charts").replaceChildren(element("p", "The last 24 h cannot be read. Trying again.", "hint"));
    });
  }
  function open(name) {
    if (name !== state.open) {
      state.open = name;
      state.series = null;
      state.asked = 0;
      $("hh-charts").replaceChildren();
    }
    state.back = name;
    $("hh-detail").hidden = false;
    $("hh-detail").scrollTop = 0;
    main.classList.add("hh-open");
    render();
    loadSeries();
    $("hh-name").focus({preventScroll: true});
  }
  function shut() {
    const name = state.back;
    state.open = "";
    state.series = null;
    $("hh-detail").hidden = true;
    main.classList.remove("hh-open");
    render();
    const from = Array.from($("hh").querySelectorAll("[data-host]")).find(b => b.dataset.host === name);
    (from || $("hh-pick")).focus();
  }

  // ---- polling -----------------------------------------------------------------------------------------
  function render() {
    if (!state.data) return;
    // A refresh replaces the buttons: the one in use gets the focus back.
    const active = document.activeElement, key = active && active.dataset && active.dataset.host;
    const place = key ? ["hh-summary", "hh-rows", "hh-quiet"].find(id => $(id).contains(active)) : null;
    $("hh").hidden = false;
    renderSummary();
    renderAttention();
    renderPicker();
    if (state.open) renderDetail();
    const again = place && Array.from($(place).querySelectorAll("[data-host]")).find(b => b.dataset.host === key);
    if (again) again.focus({preventScroll: true});
  }
  function poll() {
    clearTimeout(state.timer);
    const next = () => { clearTimeout(state.timer); state.timer = setTimeout(poll, 5000); };
    if (main.dataset.view !== "host") return next();
    getJson("api/boards").then(data => {
      if (data.version !== 1 || !Array.isArray(data.boards)) throw new Error("shape");
      state.data = data;
      state.failed = false;
    }).catch(() => { state.failed = true; }).then(() => { render(); if (state.open) loadSeries(); }).catch(() => {}).then(next);
  }
  $("hh-close").addEventListener("click", shut);
  $("hh-pick").addEventListener("change", () => { const name = $("hh-pick").value; $("hh-pick").value = ""; if (name) open(name); });
  document.addEventListener("keydown", event => { if (event.key === "Escape" && state.open && main.dataset.view === "host") shut(); });
  $("refresh").addEventListener("click", poll);
  Array.from($("views").children).forEach(b => b.addEventListener("click", () => setTimeout(poll, 0)));
  poll();
})();
