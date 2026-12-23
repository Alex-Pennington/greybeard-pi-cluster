"use strict";
// Host health: which host is wrong, why and since when, every host in two tables, and the details of any host. Reads /api/boards,
// and /api/boards/NAME for the open host's last 24 h, only while the tab is shown. Read-only. Uses getJson, element,
// temp, memory, hostUsage and snapshot of app.js. Every value from the server is set as text, and the page's content policy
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
  const SERIES_MS = 60000, WAIT_MS = 8000;      // a request not answered in 8 s is given up, as in app.js
  const TABLES = ["hh-summary", "hh-rows", "hh-quiet", "hh-x86-rows", "hh-pi-rows"];  // where a host can be opened from
  const SHOWN = 10, NEAR_C = 70, NEAR_MIB = 256;     // warn close to the limits, 75 C and 128 MiB
  const state = {sort: "temp_c", up: false, all: false, data: null, open: "", back: null, series: null, asked: 0, charts: [], expanded: false, timer: null};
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
  function spell([name, from, to], h) {
    const now = state.data.generated_at;
    if (from === null) return title(name) + " now, since when is not known";
    if (to === null && !finite(h.since)) return title(name) + " for at least " + ago(now - from) + ", still so";
    return title(name) + " for " + ago((to === null ? now : to) - from) + (to === null ? ", still so" : ", ended " + ago(now - to) + " ago");
  }
  function strip(h) {
    const now = state.data.generated_at, box = element("span", null, "hh-strip");
    const text = h.spells.length ? h.spells.map(s => spell(s, h)).join("; ") : "Ready all day";
    box.setAttribute("role", "img");
    box.setAttribute("aria-label", "Last 24 hours: " + text);
    box.title = text;
    h.spells.forEach(([name, from, to]) => {
      const part = element("i", null, name), end = to === null ? now : to, start = from === null ? now : from;
      part.style.right = (Math.max(0, now - end) / DAY * 100).toFixed(2) + "%";
      part.style.width = (Math.max(0, end - Math.max(start, now - DAY)) / DAY * 100).toFixed(2) + "%";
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

  // Three or more hosts with one state and reason that began within ten minutes of each other share a row. A board's
  // own figures (how long its power has been good) are left out of the reason they share (why_group).
  const common = h => h.why_group || h.why;
  function groups(rows) {
    const found = [];
    rows.forEach(h => {
      const near = finite(h.since) && found.find(g => g[0].kind === h.kind && g[0].state === h.state && common(g[0]) === common(h) &&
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
    const rows = [row(button, group[0], common(group[0]) + ", all within " + ago(Math.max(...starts) - first), first)];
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
    const aside = (name, list, text) => {
      if (!list.length) return;
      const p = element("p", name + ": ");
      list.forEach((h, i) => p.append(i ? ", " : "", link(h), " " + text(h)));
      quiet.push(p);
    };
    const now = state.data.generated_at;
    aside("Recovered in the last hour", all.filter(h => h.recovered), h => h.recovered[0] + " for " + ago(h.recovered[2] - h.recovered[1]) +
      ", back " + ago(now - h.recovered[2]) + " ago");
    aside("Out on purpose", all.filter(h => h.state === "drained"), h => finite(h.since) ? "for " + since(h.since) : "");
    aside("Not ready yet", all.filter(h => h.state === "pending"), h => h.why.charAt(0).toLowerCase() + h.why.slice(1));
    $("hh-quiet").hidden = !quiet.length;
    $("hh-quiet").replaceChildren(...quiet);
    // Never "all well" on old or partial data.
    const well = !bad.length && !problems.length && all.length > 0;
    $("hh-fine").hidden = !well;
    const ready = state.data.boards.filter(b => b.state === "ready").length;
    $("hh-fine").replaceChildren(badge("ready"), quiet.length && ready < state.data.boards.length ?
      "No faults. " + ready + " of " + state.data.boards.length + " boards ready." : "No faults. Every host in service is ready.");
  }

  // ---- the tables --------------------------------------------------------------------------------------
  // cells: [value, class, label on a phone]
  function line(h, cells) {
    const tr = element("tr", null, h.name === state.open ? "hh-picked" : "");
    [[link(h)], [badge(h.state)]].concat(cells).forEach(([value, css, label]) => {
      const td = element("td", null, css || "");
      td.append(value);
      if (label) td.dataset.label = label;
      if (cells.length === 1 && css) td.colSpan = 7;     // a host out of service: its reason in place of readings
      tr.append(td);
    });
    return tr;
  }
  const gib = v => finite(v) ? (v / 1024).toFixed(1) : "\u2014";
  const usageOf = h => typeof hostUsage === "object" && hostUsage && hostUsage.hosts && hostUsage.hosts[h.name] || null;
  // Slots and bookings are in /api/status, which app.js holds.
  const recordOf = h => typeof snapshot === "object" && snapshot && snapshot.x86 && Array.isArray(snapshot.x86.hosts) &&
    snapshot.x86.hosts.find(x => x.name === h.name) || {};
  function trace(values) {
    let d = "", pen = false;
    values.forEach((v, i) => {
      if (finite(v)) d += (pen ? "L" : "M") + (i / (values.length - 1) * 120).toFixed(1) + " " + (25 - Math.min(v, 150) / 150 * 24).toFixed(1);
      pen = finite(v);
    });
    return svg("svg", {viewBox: "0 0 120 26", "class": "hh-spark", role: "img", "aria-label": "Load per core over 24 hours"}, [svg("path", {d})]);
  }
  function renderX86Table() {
    $("hh-x86-rows").replaceChildren(...(state.data.x86 || []).map(h => {
      if (h.state === "disabled") return line(h, [[h.why, "hh-why hh-off"]]);
      const u = usageOf(h) || {}, n = u.now || {}, booked = recordOf(h).booked_mib;
      return line(h, [[finite(u.tasks) ? u.tasks + " of " + (finite(u.max_tasks) ? u.max_tasks : "\u2014") : "\u2014", "hh-n", "Tasks"],
        [finite(n.load_pct) ? Math.round(n.load_pct) + "%" : "\u2014", "hh-n", "Load per core"], [temp(n.temp_c), "hh-n", "Temp"],
        [gib(n.used_mib) + " of " + gib(n.total_mib) + " GiB", "hh-n", "Memory used"],
        [finite(booked) ? booked ? gib(booked) + " GiB" : "none" : "\u2014", "hh-n hh-extra", "Memory booked"],
        [gib(n.scratch_free_mib) + " GiB", "hh-n hh-extra", "Disk free"], [trace(h.load_day || []), "hh-extra", "Load, 24 h"]]);
    }));
  }
  function sortValue(b) {
    if (state.sort === "name") return b.name;
    if (state.sort === "state") return RANK[b.state];
    if (state.sort === "power") return ["now", "earlier", "unknown", "ok"].indexOf(b.power);
    if (state.sort === "seen") return finite(b.seen) ? -b.seen : Infinity;     // an age: never seen is the oldest
    return b[state.sort];
  }
  function renderBoards() {
    const find = $("hh-find").value.trim().toLowerCase(), want = $("hh-filter").value, boards = state.data.boards;
    // A search looks at every board, whatever the filter says. A board without the reading comes last.
    const rows = boards.filter(b => find ? b.name.includes(find) : !want || b.state === want).map(b => [sortValue(b), b]).sort(([x, a], [y, b]) =>
      (x == null) - (y == null) || (x < y ? -1 : x > y ? 1 : 0) * (state.up ? 1 : -1) || (a.name < b.name ? -1 : 1)).map(pair => pair[1]);
    Array.from($("hh-filter").children).forEach(o => {
      const n = boards.filter(b => !o.value || b.state === o.value).length;
      o.textContent = (o.value ? title(o.value) : "All") + " (" + n + ")";
    });
    Array.from($("hh-pi-head").children).forEach(th => {
      const button = th.children[0], mine = button && button.dataset && button.dataset.sort === state.sort;
      if (button && button.dataset) th.setAttribute("aria-sort", mine ? state.up ? "ascending" : "descending" : "none");
    });
    $("hh-pi-rows").replaceChildren(...(state.all ? rows : rows.slice(0, SHOWN)).map(b => {
      const off = b.state === "offline", old = text => off && text !== "\u2014" ? text + ", last known" : text;
      return line(b, [[old(temp(b.temp_c)), "hh-n" + (off ? " hh-off" : b.temp_c >= NEAR_C ? " hh-warn" : ""), "Temp"],
        [old(memory(b.free_mib)), "hh-n" + (off ? " hh-off" : finite(b.free_mib) && b.free_mib <= NEAR_MIB ? " hh-warn" : ""), "Available memory"],
        [POWER[b.power] || "no reading", b.power === "ok" ? "hh-off" : "hh-warn", "Power"],
        [finite(b.seen) ? since(b.seen) + " ago" : "never", "hh-n", "Last seen"], [strip(b), "hh-extra", "State, 24 h"]]);
    }));
    $("hh-none").hidden = rows.length > 0;
    $("hh-more").hidden = rows.length <= SHOWN;
    $("hh-more").textContent = state.all ? "Show the first " + SHOWN : "Show all " + rows.length;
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
    const u = usageOf(h), rec = recordOf(h);
    if (!u) return null;
    const n = u.now || {};
    if (finite(u.tasks)) fact("Cluster tasks", u.tasks + " of " + (finite(u.max_tasks) ? u.max_tasks : "\u2014"));
    fact("Cores", finite(n.cpus) ? n.cpus : "\u2014");
    fact("Temperature", temp(n.temp_c));
    fact("Memory used", gib(n.used_mib) + " of " + gib(n.total_mib) + " GiB");
    if (finite(rec.booked_mib)) {
      const owners = Array.isArray(rec.booking_owners) ? rec.booking_owners.map(String).join(", ") : "";
      fact("Memory booked", rec.booked_mib ? gib(rec.booked_mib) + " GiB" + (owners ? ", " + owners : "") : "none");
    }
    if (finite(rec.mem_budget_mib)) fact("Memory budget for tasks", gib(rec.mem_budget_mib) + " GiB");
    if (finite(rec.slots)) fact("Slots ready", rec.slots_ready + " of " + rec.slots);
    fact("Load 1 / 5 / 15 min", Array.isArray(n.load) ? n.load.map(v => v.toFixed(2)).join(" / ") : "\u2014");
    fact("Scratch disk free", gib(n.scratch_free_mib) + " of " + gib(n.scratch_total_mib) + " GiB");
    fact("Swap in use", n.swap_mib === 0 ? "none" : memory(n.swap_mib));
    fact("Clock", clock(u.clock_synced));
    fact("Link", wire(u.link_mbps, u.duplex));
    return list;
  }
  // What is usual for an x86 host: of five-minute averages, but max is the highest sample (host_usage.py).
  function usual(h) {
    const day = h.kind === "x86" && (usageOf(h) || {}).day;
    if (!day) return null;
    const box = element("div", null, "hh-chart"), table = element("table", null, "hh-usual");
    const add = (cells, tag) => { const tr = element("tr"); cells.forEach(c => tr.append(element(tag, c))); table.append(tr); };
    add(["Last 24 h", "Median", "p90", "p95", "Max"], "th");
    [["Load per core, %", day.load_pct, v => v.toFixed(0)], ["Temperature, \u00B0C", day.temp_c, v => v.toFixed(0)], ["Memory, GiB", day.used_mib, gib]]
      .forEach(([name, m, show]) => add([name].concat(["p50", "p90", "p95", "max"].map(k => m && finite(m[k]) ? show(m[k]) : "\u2014")), "td"));
    box.append(table);
    return box;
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
      h.spells.slice().reverse().slice(0, 8).forEach(s => past.append(element("li", spell(s, h))));
      if (!h.spells.length) past.append(element("li", "Ready all day"));
      if (h.spells.length > 8) past.append(element("li", h.spells.length - 8 + " earlier"));
      day.append(past);
      parts.push(day);
      const table = usual(h);
      if (table) parts.push(table);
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
    const whole = unit => v => Math.round(v).toLocaleString("en-US") + unit, gb = v => v.toFixed(1) + " GiB";
    $("hh-charts").replaceChildren(...(h.kind === "pi" ? [
      chart("Temperature, \u00B0C", s.temp_c, 30, 85, temp, 75, "Held at 75 \u00B0C"),
      chart("Available memory, MiB", s.free_mib, 0, 1000, whole(" MiB"), 128, "Held at 128 MiB")] : [
      chart("Load average per core, %", s.load_pct, 0, 120, whole("%"), 100, "All cores busy at 100%"),
      chart("Temperature, \u00B0C", s.temp_c, 30, 90, temp),
      chart("Memory used, GiB", s.used_mib.map(v => finite(v) ? v / 1024 : v), 0, 0, gb)]), element("p", "Each point is the worst reading of its five minutes.", "hint"));
  }
  // getJson, given up after WAIT_MS.
  function ask(path) {
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), WAIT_MS);
    const done = () => clearTimeout(timer);
    return getJson(path, controller.signal).then(found => { done(); return found; }, error => { done(); throw error; });
  }
  function loadSeries() {
    const name = state.open, host = hosts().find(h => h.name === name);
    if (!name || !host || host.state === "disabled" || Date.now() - state.asked < SERIES_MS) return;
    state.asked = Date.now();
    ask("api/boards/" + name).then(found => {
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
    const from = TABLES.reduce((found, id) => found || Array.from($(id).querySelectorAll("[data-host]")).find(b => b.dataset.host === name), null);
    (from || $("hh-find")).focus();
  }

  // ---- polling -----------------------------------------------------------------------------------------
  function render() {
    if (!state.data) return;
    // A refresh replaces the buttons: the one in use gets the focus back.
    const active = document.activeElement, key = active && active.dataset && active.dataset.host;
    const place = key ? TABLES.find(id => $(id).contains(active)) : null;
    $("hh").hidden = false;
    main.classList.add("hh-on");      // the older panels go
    renderSummary();
    renderAttention();
    renderX86Table();
    renderBoards();
    if (state.open) renderDetail();
    const again = place && Array.from($(place).querySelectorAll("[data-host]")).find(b => b.dataset.host === key);
    if (again) again.focus({preventScroll: true});
  }
  function poll() {
    clearTimeout(state.timer);
    const next = () => { clearTimeout(state.timer); state.timer = setTimeout(poll, 5000); };
    if (main.dataset.view !== "host") return next();
    ask("api/boards").then(data => {
      if (data.version !== 1 || !Array.isArray(data.boards)) throw new Error("shape");
      state.data = data;
      state.failed = false;
    }).catch(() => { state.failed = true; }).then(() => { render(); if (state.open) loadSeries(); }).catch(() => {}).then(next);
  }
  $("hh-close").addEventListener("click", shut);
  const redraw = () => { if (state.data) renderBoards(); };
  $("hh-find").addEventListener("input", redraw);
  $("hh-filter").addEventListener("change", redraw);
  $("hh-more").addEventListener("click", () => { state.all = !state.all; redraw(); });
  $("hh-order").addEventListener("change", () => { state.sort = $("hh-order").value; state.up = state.sort !== "temp_c" && state.sort !== "seen"; redraw(); });
  $("hh-pi-head").addEventListener("click", event => {
    const key = event.target.dataset.sort;
    if (!key) return;
    state.up = key === state.sort ? !state.up : key !== "temp_c" && key !== "seen";   // hottest and longest unseen first
    state.sort = key;
    redraw();
  });
  document.addEventListener("keydown", event => { if (event.key === "Escape" && state.open && main.dataset.view === "host") shut(); });
  $("refresh").addEventListener("click", poll);
  Array.from($("views").children).forEach(b => b.addEventListener("click", () => setTimeout(poll, 0)));
  poll();
})();
