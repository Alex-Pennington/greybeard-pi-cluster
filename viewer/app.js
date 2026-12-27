"use strict";

const byId = id => document.getElementById(id);
const show = (id, value) => { byId(id).textContent = value; };
const number = n => Number.isFinite(n) ? n.toLocaleString("en-US") : "—";
const temp = c => Number.isFinite(c) ? c.toFixed(1) + " °C" : "—";
function memory(mib) {
  if (!Number.isFinite(mib)) return "—";
  if (mib > 0 && mib < 0.01) return "<0.01 MiB";
  return number(mib < 1 ? Math.round(mib * 100) / 100 : Math.round(mib)) + " MiB";
}
const statuses = ["running", "queued", "completed", "failed", "interrupted"];
const label = key => key.charAt(0).toUpperCase() + key.slice(1);
const state = job => statuses.includes(job.status) ? job.status : "unknown";
const units = job => ({bases: "base cases", cases: "cases", tasks: "tasks"})[job.unit] || "";
const shortDate = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"
});

let snapshot, receivedAt, pollTimer, online = false;
let metric = "accepted", selectedWave = null;
// What a running request is doing now (server.py activity()). runs.js and workloads.js use this too.
// Returns {text, css}; css is the status class it is drawn with.
// Verified results, with those a restart is still checking again: they were verified before it.
function verifiedCount(job) {
  const waiting = Number.isInteger(job.rechecking) && job.rechecking > 0 ? job.rechecking : 0;
  return Number.isFinite(job.total) ? Math.min(job.total, job.completed + waiting) : job.completed;
}

function activityText(activity, lane) {
  const n = value => value.toLocaleString("en-US");
  if (activity && activity.state === "waiting") {
    return {text: "Waiting for a free " + (lane === "x86_64" ? "slot" : "board"), css: "waiting"};
  }
  if (activity && activity.state === "rechecking") {
    const known = Number.isFinite(activity.completed) && Number.isFinite(activity.total);
    return {text: "Re-checking saved results" +
      (known ? ", " + n(activity.completed) + " of " + n(activity.total) + " so far" : ""), css: "rechecking"};
  }
  const tasks = activity && activity.tasks;
  return {text: "Running" + (tasks > 0 ? ", " + n(tasks) + (tasks === 1 ? " task" : " tasks") : ""), css: "running"};
}
const narrow = matchMedia("(max-width: 575px)");

function element(tag, text, css) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (css) node.className = css;
  return node;
}

function duration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  return [seconds / 3600, seconds / 60 % 60, seconds % 60]
    .map(n => String(Math.floor(n)).padStart(2, "0")).join(":");
}

function elapsed(job, now) {
  const end = job.status === "running" ? now : job.finished;
  return Number.isFinite(job.started) && Number.isFinite(end) ? duration(end - job.started) : "—";
}

function updateClock() {
  if (!snapshot?.job) return;
  const delta = online && !snapshot.stale ? (performance.now() - receivedAt) / 1000 : 0;
  show("elapsed", elapsed(snapshot.job, snapshot.generated_at + delta));
}

function count(value, suffix, css) {
  const item = element("span", null, css);
  item.append(element("strong", number(value)), " " + suffix);
  return item;
}

function renderWork(job) {
  byId("job-state").hidden = byId("progress-info").hidden = !job;
  byId("work-empty").hidden = Boolean(job);
  show("issue", Number.isInteger(job?.issue) ? "Issue #" + job.issue : "");
  show("title", job ? (job.soak === true ? job.title + " (soak)" : job.title) : "No active job");
  if (!job) {
    show("elapsed", "—");
    show("work-empty", "The controller has no work to display.");
    return;
  }

  const status = state(job);
  const doing = status === "running" ? activityText(job.activity, job.lane) : null;
  byId("job-state").className = "badge " + (doing ? doing.css : status);
  show("job-state", doing ? doing.text : label(status));
  show("time-label", status === "running" ? "Elapsed" : "Duration");
  updateClock();

  const bar = byId("completion");
  const known = job.total > 0 && Number.isFinite(job.completed);
  if (known) {
    bar.max = job.total;
    const verified = verifiedCount(job);
    bar.value = verified;
    const percent = Math.floor(verified * 1000 / job.total) / 10;
    show("percent", percent === 0 && verified > 0 ? "<0.1%" : number(percent) + "%");
  } else {
    bar.removeAttribute("value");
    show("percent", "—");
  }
  show("verified", number(known ? verifiedCount(job) : job.completed) + " of " + number(job.total) + " " + units(job) + " verified" +
    (known && job.rechecking > 0 ? ", " + number(job.rechecking) + (status === "queued" ? " of them to be checked again" : " of them being checked again") : ""));
  const outputs = byId("outputs");
  outputs.replaceChildren();
  if (job.waveforms != null) outputs.append(count(job.waveforms, "waveforms"));
  if (job.records != null) outputs.append(count(job.records, "receiver records"));
  const finishedMatrix = job.issue === 6 && status === "completed";
  byId("current-wave").hidden = job.issue !== 6 || finishedMatrix;
  for (const key of ["wave", "assigned", "received", "rejected"]) show(key, number(job[key]));
  byId("outcome").hidden = !finishedMatrix || !job.outcome;
  if (!byId("outcome").hidden) renderOutcome(job.outcome, job.waveforms);
}

function renderOutcome(result, waveforms) {
  show("wav-count", number(waveforms));
  for (const key of ["kg7hf", "whole", "stream"]) show(key, number(result[key]));

  const stat = (label, value) => {
    const span = element("span", label + " ");
    span.append(element("strong", value));
    return span;
  };
  const pair = key => number(result["rx_" + key]) + " / " + number(result["tx_" + key]);
  byId("network").replaceChildren(
    count(result.stable_workers, result.stable_workers === 1 ? "stable worker" : "stable workers"),
    stat("RX/TX drops", pair("dropped")), stat("RX/TX errors", pair("errors"))
  );
  byId("peaks").replaceChildren(stat("Run peak", temp(result.peak_c)),
    stat("Peak RSS", memory(result.peak_mib)), stat("CPU time", duration(result.cpu_seconds)));
}

function sampleAge(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  if (seconds < 60) return Math.floor(seconds) + " s";
  if (seconds < 3600) return Math.floor(seconds / 60) + " m " + Math.floor(seconds % 60) + " s";
  return Math.floor(seconds / 3600) + " h " + Math.floor(seconds / 60 % 60) + " m";
}

const gib = mib => Number.isFinite(mib) ? (mib / 1024).toFixed(1) : "\u2014";
const fixed = (value, digits) => Number.isFinite(value) ? value.toFixed(digits) : "\u2014";
let hostUsage = null;  // /api/hosts, optional: without it the tiles show no usage

function usageSpan(seconds) {
  return seconds >= 86400 ? "24 h" : seconds >= 3600 ? (seconds / 3600).toFixed(1) + " h" :
    Math.floor(seconds / 60) + " min";
}

function renderUsage(usage) {
  const box = element("div", null, "x86-usage");
  if (usage.state === "disabled") {
    box.append(element("p", "Disabled: no usage shown.", "muted"));
    return box;
  }
  if (usage.error) {
    box.append(element("p", "Usage unreadable: " + usage.error, "muted"));
    return box;
  }
  const facts = element("dl");
  const fact = (term, value) => {
    const row = element("div");
    row.append(element("dt", term), element("dd", value));
    facts.append(row);
  };
  const n = usage.now || {};
  box.append(element("h4", usage.now ? "At last probe, " + sampleAge(usage.age_s) + " ago" :
    "No current reading" + (Number.isFinite(usage.age_s) ? ", last probe " + sampleAge(usage.age_s) + " ago" : "")));
  if (usage.reason) fact("Why " + usage.state, usage.reason);
  fact("Cores", number(n.cpus));
  fact("Load 1 / 5 / 15 min", Array.isArray(n.load) ? n.load.map(v => v.toFixed(2)).join(" / ") : "\u2014");
  fact("1 min load per core", Number.isFinite(n.load_pct) ? Math.round(n.load_pct) + "%" : "\u2014");
  fact("Temperature", temp(n.temp_c));
  fact("Memory used", gib(n.used_mib) + " of " + gib(n.total_mib) + " GiB");
  fact("Scratch disk free", gib(n.scratch_free_mib) + " of " + gib(n.scratch_total_mib) + " GiB");
  fact("Swap in use", memory(n.swap_mib));
  fact("Cluster tasks now", number(usage.tasks) + " of " + number(usage.max_tasks));
  fact("Clock", usage.clock_synced === true ? "synced" : usage.clock_synced === false ? "NOT synced" : "\u2014");
  fact("Network link", Number.isFinite(usage.link_mbps) ? number(usage.link_mbps) + " Mb/s" +
    (usage.duplex ? " " + usage.duplex + " duplex" : "") : "\u2014");
  box.append(facts);
  const day = usage.day;
  if (!day) {
    box.append(element("p", "No samples in the last 24 h.", "muted"));
    return box;
  }
  box.append(element("h4", "Last " + usageSpan(day.span_s) + ", " + number(day.samples) + " samples"));
  const table = element("table");
  const line = (cells, tag) => {
    const row = element("tr");
    cells.forEach(text => row.append(element(tag, text)));
    table.append(row);
  };
  line(["", "median", "p90", "p95", "max"], "th");
  const measure = (name, values, show) =>
    line([name].concat(["p50", "p90", "p95", "max"].map(k => values ? show(values[k]) : "\u2014")), "td");
  measure("Load per core %", day.load_pct, v => fixed(v, 0));
  measure("Temp \u00B0C", day.temp_c, v => fixed(v, 0));
  measure("Memory GiB", day.used_mib, gib);
  box.append(table);
  box.append(element("p", "Median, p90 and p95 are of 5-minute averages (" + number(day.bins) +
    " with samples); max is the highest sample. Load average, not CPU use.", "hint"));
  return box;
}

const x86States = ["ready", "pending", "held", "stale", "offline", "disabled"];
const x86Checks = {power: "Power", gpio: "GPIO", led: "LED", sd_card: "SD card"};

function renderX86(group) {
  // Absent on an older controller: show nothing. Never let this group stop the Pi page.
  byId("x86").hidden = !group || typeof group !== "object";
  if (byId("x86").hidden) return;
  const unavailable = group.available !== true || !Array.isArray(group.hosts);
  byId("x86-reason").hidden = !unavailable;
  show("x86-reason", unavailable ? "x86 status unavailable" +
    (typeof group.reason === "string" ? ": " + group.reason : "") : "");
  show("x86-summary", unavailable ? "unavailable" :
    number(group.ready) + " ready · " + number(group.slots_ready) + " slots ready");
  const tiles = unavailable ? [] : group.hosts.map(host => {
    const state = x86States.includes(host.state) ? host.state : "unknown";
    const tile = element("div", null, "x86-host " + state);
    const head = element("div", null, "x86-name");
    head.append(element("strong", String(host.name)), element("span", label(state), "x86-state"));
    const facts = element("dl");
    const fact = (term, value) => {
      const row = element("div");
      row.append(element("dt", term), element("dd", value));
      facts.append(row);
    };
    fact("Slots ready", number(host.slots_ready) + " of " + number(host.slots));
    fact("Arch", typeof host.arch === "string" ? host.arch : "—");
    fact("Last probe", Number.isFinite(host.probe_age_s) ? sampleAge(host.probe_age_s) : "—");
    if (Number.isFinite(host.mem_budget_mib)) {
      fact("Memory budget", number(host.mem_budget_mib) + " MiB" +
        (Number.isFinite(host.max_tasks) ? " · up to " + number(host.max_tasks) + " tasks" : ""));
    }
    if (Number.isFinite(host.tasks_mib)) {
      fact("Memory in use by cluster tasks", number(host.tasks_mib) + " MiB declared");
    }
    if (Number.isFinite(host.available_mib)) {
      fact("Host free memory", number(host.available_mib) + " MiB at last probe");
    }
    if (Number.isFinite(host.booked_mib)) {
      const owners = Array.isArray(host.booking_owners) ? host.booking_owners.map(String).join(", ") : "";
      fact("Memory booked", number(host.booked_mib) + " MiB" + (owners ? " · " + owners : ""));
    }
    fact("Not applicable", (host.not_applicable || []).map(key => x86Checks[key] || key).join(", ") || "—");
    tile.append(head, facts);
    const usage = hostUsage?.hosts?.[host.name];
    if (usage) tile.append(renderUsage(usage));
    return tile;
  });
  byId("x86-hosts").replaceChildren(...tiles);
}

function renderFleet(fleet) {
  show("ready", number(fleet.ready));
  show("capacity", "of " + number(fleet.expected) + " boards ready");
  show("enrolled", number(fleet.enrolled) + " enrolled");

  const groups = ["ready", "held", "offline", "pending", "drained"];
  const unenrolled = fleet.expected - fleet.enrolled;
  if (unenrolled > 0) groups.push("unenrolled");
  const legend = [], tiles = [];
  for (const group of groups) {
    const n = group === "unenrolled" ? unenrolled : fleet[group];
    const row = element("div", null, group);
    row.append(element("dt", label(group)), element("dd", number(n)));
    legend.push(row);
    for (let i = 0; i < n && tiles.length < 512; i++) tiles.push(element("b", null, group));
  }
  byId("legend").replaceChildren(...legend);
  byId("tiles").replaceChildren(...tiles);

  const causes = ["power", "swap", "temperature", "memory", "other"]
    .filter(key => fleet.holds?.[key] > 0)
    .map(key => element("span", label(key) + " " + number(fleet.holds[key])));
  byId("holds").hidden = !fleet.held || !causes.length;
  byId("holds").replaceChildren(element("strong", "Held by cause"), ...causes);
  byId("age-row").hidden = !("oldest_sample_s" in fleet);
  show("age", sampleAge(fleet.oldest_sample_s));
  show("temp", temp(fleet.peak_c));
  show("ram", memory(fleet.min_available_mib));
  show("swap", memory(fleet.swap_mib));
  show("warnings", fleet.history_warnings == null ? "—" :
    number(fleet.history_warnings) + (fleet.history_warnings === 1 ? " board" : " boards"));
}

function renderJobs() {
  if (!snapshot) return;
  const filter = byId("filter").value;
  byId("totals").replaceChildren(...statuses.map(s => count(snapshot.queue[s], s, s)));
  const rows = snapshot.recent.filter(job => !filter || state(job) === filter).map(job => {
    const row = element("tr");
    const title = element("td");
    if (Number.isInteger(job.issue)) title.append(element("span", "#" + job.issue, "mono"));
    title.append(job.soak === true ? job.title + " (soak)" : job.title);
    const badge = element("td");
    const doing = state(job) === "running" ? activityText(job.activity, job.lane) : null;
    badge.append(element("span", doing ? doing.text : label(state(job)), "badge " + (doing ? doing.css : state(job))));
    const progress = number(verifiedCount(job)) + " / " + number(job.total) + " " + units(job);
    const started = Number.isFinite(job.started) ? shortDate.format(job.started * 1000) : "—";
    row.append(title, badge, element("td", progress), element("td", started),
      element("td", elapsed(job, snapshot.generated_at)));
    return row;
  });
  byId("recent").replaceChildren(...rows);
  byId("table-empty").hidden = Boolean(rows.length);
  show("table-empty", filter ? "No recent jobs match this status." : "No jobs recorded yet.");
}

const soakLanes = {arm64: "arm64 Pis", x86_64: "x86_64"};

function soakProgress(row) {
  return row.progress ? number(row.progress.completed) + " / " + number(row.progress.total) : "—";
}

function renderSoak(queue) {
  const panel = byId("soak");
  panel.hidden = !queue;
  if (!queue) return;
  byId("soak-problem").hidden = queue.available && !queue.problem;
  show("soak-problem", queue.available ? (queue.problem || "") : (queue.problem || "Soak queue unavailable."));
  const sections = (Array.isArray(queue.lanes) ? queue.lanes : []).map(lane => {
    const box = element("div", null, "soak-lane");
    box.append(element("h3", soakLanes[lane.lane] || String(lane.lane)));
    if (!lane.rows.length) {
      box.append(element("p", "No soak entries in this lane.", "muted"));
      return box;
    }
    const table = element("table");
    const head = element("tr");
    for (const name of ["Position", "Workload", "Priority", "Passes", "Progress", "Last pass (UTC)", "State"]) {
      head.append(element("th", name));
    }
    table.append(element("thead")).firstChild.append(head);
    const body = element("tbody");
    for (const row of lane.rows) {
      const tr = element("tr", null, row.position === "running" ? "running" : "");
      const last = Number.isFinite(row.last_started) ? shortDate.format(row.last_started * 1000) : "never";
      const cells = [row.position || "—", row.workload, Number.isFinite(row.priority) ? number(row.priority) : "—",
        row.stop, soakProgress(row), last + (row.last_outcome ? " · " + row.last_outcome : ""), row.state];
      cells.forEach((text, i) => {
        const td = element("td", text);
        td.dataset.label = ["", "", "Priority", "Passes", "Progress", "Last pass", ""][i];
        tr.append(td);
      });
      body.append(tr);
    }
    table.append(body);
    box.append(table);
    return box;
  });
  byId("soak-lanes").replaceChildren(...sections);
}

const axisLabels = {
  accepted: "Verified base cases per checked wave",
  seconds: "Duration per checked wave (seconds)",
  peak_c: "Peak temperature per checked wave (°C)"
};

function details(wave) {
  return ["Wave " + number(wave.wave),
    number(wave.accepted) + " of " + number(wave.assigned) + " verified",
    number(wave.failed) + " failed", duration(wave.seconds), temp(wave.peak_c)];
}

function inspectWave(wave, button) {
  for (const bar of byId("bars").children) bar.setAttribute("aria-pressed", bar === button);
  byId("detail").replaceChildren(...details(wave).map((t, i) => element(i ? "span" : "strong", t)));
}

function makeBar(wave, maximum) {
  const button = element("button");
  button.type = "button";
  button.title = details(wave).join(" · ");
  button.setAttribute("aria-label", button.title);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("aria-hidden", "true");
  const rect = document.createElementNS(svg.namespaceURI, "rect");
  const height = Number.isFinite(wave[metric]) ? 100 * wave[metric] / maximum : 0;
  rect.setAttribute("width", "100%");
  rect.setAttribute("height", height + "%");
  rect.setAttribute("y", (100 - height) + "%");
  rect.setAttribute("rx", "3");
  svg.append(rect);
  button.append(svg, element("span", number(wave.wave)));
  button.addEventListener("click", () => {
    selectedWave = wave.wave;
    inspectWave(wave, button);
  });
  return button;
}

function renderChart() {
  for (const button of byId("metrics").children) {
    button.setAttribute("aria-pressed", button.dataset.key === metric);
  }
  show("axis-label", axisLabels[metric]);
  if (!snapshot) return;
  const waves = snapshot.waves.slice(narrow.matches ? -9 : -18);
  const values = waves.map(w => w[metric]).filter(Number.isFinite);
  byId("history").hidden = !values.length;
  byId("chart-empty").hidden = Boolean(values.length);
  if (!values.length) {
    show("chart-empty", waves.length ? "No readings for this metric." : "No checked waves yet.");
    return;
  }
  const maximum = 4 * Math.ceil(Math.max(1, ...values) / 4);
  byId("axis").replaceChildren(...[4, 3, 2, 1, 0].map(i => element("span", number(i * maximum / 4))));
  const bars = byId("bars");
  const focused = Array.from(bars.children).indexOf(document.activeElement);
  bars.replaceChildren(...waves.map(wave => makeBar(wave, maximum)));
  const index = waves.findIndex(w => w.wave === selectedWave);
  const active = index < 0 ? waves.length - 1 : index;
  inspectWave(waves[active], bars.children[active]);
  if (focused >= 0) bars.children[focused]?.focus({preventScroll: true});
}

// The signed-in page: nginx serves this same page under /dispatch/watch/ behind the sign-in, on the spawn
// service's origin. Only the address decides, so nothing on the open page ever calls that service.
const SIGNED_IN = /\/dispatch\/watch\/$/.test(String(location.pathname));
let signedOut = false;

// Dispatch tab: /api/dispatch, fetched only while the tab is shown. Never part of /api/status. Likewise /api/hosts and Host health.
// Cluster watch keeps the old tab's name, "cluster" (the bare address and #cluster); Host health is #host.
const VIEWS = ["cluster", "host", "tyr", "dispatch", "workloads"];  // tyr: tyr.js. Workloads: workloads.js, /api/workloads
// A tab by name, or the tab that holds the section an anchor names (#x86 opens Host health); else Cluster watch.
function viewOf(hash) {
  const name = String(hash || "").slice(1);
  if (VIEWS.includes(name)) return name;
  const part = name ? byId(name)?.closest?.("[data-view]") : null;
  return VIEWS.includes(part?.dataset.view) ? part.dataset.view : "cluster";
}
let view = viewOf(location.hash);
const plain = value => typeof value === "string" && value ? value : "—";
const ageText = seconds => Number.isFinite(seconds) ? sampleAge(seconds) : "—";
const objects = list => Array.isArray(list) ? list.filter(item => item && typeof item === "object") : [];

function tableRow(cells, labels, css) {
  const tr = element("tr", null, css || "");
  cells.forEach((value, i) => {
    const td = element("td");
    if (value instanceof Node) td.append(value); else td.textContent = value;
    td.dataset.label = labels[i] || "";
    tr.append(td);
  });
  return tr;
}

function fillTable(bodyId, emptyId, rows, emptyText) {
  byId(bodyId).replaceChildren(...rows);
  byId(bodyId).closest("table").hidden = !rows.length;
  if (emptyId) {
    byId(emptyId).hidden = Boolean(rows.length);
    show(emptyId, emptyText);
  }
}

function hostState(host) {
  if (host.enabled === false) return ["unenrolled", "Disabled"];
  if (host.held === true) return ["held", "Held"];
  if (host.eligible === true) return ["ready", "Eligible"];
  if (host.eligible === false) return ["failed", "Not eligible"];
  return ["unenrolled", "Unknown"];
}

function providerText(list) {
  return objects(list).map(p => String(p.name) +
    (p.present !== true ? " (absent)" : p.logged_in !== true ? " (signed out)" : "")).join(", ") || "—";
}

// Finished pool jobs. The link pattern repeats PR_URL in server.py.
const PR_URL = /^https:\/\/github\.com\/[A-Za-z0-9][A-Za-z0-9-]{0,38}\/(?!\.{1,2}\/)[A-Za-z0-9._-]{1,100}\/pull\/[1-9][0-9]{0,9}$/;
const OUTCOMES = new Map([["pr", "PR open, waiting for you"], ["ready", "ready to merge"], ["merged", "merged"],
  ["closed", "closed, not merged"], ["no-changes", "no changes"], ["unfinished", "did not finish"]]);

function outcome(job) {
  const link = prLink(job.url);
  const cell = element("span");
  if (job.problem === true) cell.append(element("span", "Problem", "badge failed"), " ");
  const words = job.state === "unfinished" && job.closed === true ? "did not finish, closed" : OUTCOMES.get(job.state);
  cell.append(words || (link ? "ended, see the PR" : "ended, outcome not recorded"));
  if (link) cell.append(" · ", link);
  return cell;
}

// A link only to one GitHub pull request, else null.
function prLink(url) {
  if (typeof url !== "string" || !PR_URL.test(url)) return null;
  const link = element("a", "PR #" + url.slice(url.lastIndexOf("/") + 1));
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function longAge(seconds) {
  if (!Number.isFinite(seconds) || seconds < 172800) return ageText(seconds);
  return Math.floor(seconds / 86400) + " days";
}

function sinceText(seconds) {
  if (!Number.isFinite(seconds)) return "an unknown time";
  const at = new Date(seconds * 1000), today = at.toDateString() === new Date().toDateString();
  return at.toLocaleString("en-GB", Object.assign({hour: "2-digit", minute: "2-digit"},
    today ? {} : {day: "numeric", month: "short"}));
}

// What a person must do about each hanging row. The kinds are server.py hanging().
const HANGING = new Map([
  ["stuck", () => "reported stuck, look at it"],
  ["unfinished", () => "ended without landing its work, see its report"],
  ["waiting", row => "waiting for your reply since " + sinceText(row.since)],
  ["pr", row => "PR open " + longAge(row.age_s) + ", not merged"],
  ["ready", row => "ready to merge for " + longAge(row.age_s) + ", not merged"],
  ["booking", row => "memory booked" + (Number.isFinite(row.mib) ? " (" + memory(row.mib) + ")" : "") + ", no matching job"]
]);
const jobKey = job => JSON.stringify([job.name, job.host]);

function renderHanging(rows, sindri) {
  const list = sindri?.available === true ? objects(rows).filter(row => HANGING.has(row.kind)) : [];
  byId("dispatch-hanging").hidden = !list.length;
  fillTable("dispatch-hanging-rows", null, list.map(row => {
    const what = element("span", HANGING.get(row.kind)(row)), link = prLink(row.url);
    if (link) what.append(" · ", link);
    return tableRow([plain(row.name), plain(row.repo), plain(row.host), longAge(row.age_s), what],
      ["", "Repo", "Host", "For", ""], "hanging");
  }), "");
  return list;
}

// A finished job whose booking is still held stays in the pool's live rows: it shows once, as finished.
function renderRunning(sindri, hung) {
  const ok = sindri?.available === true;
  const jobs = ok ? objects(sindri.jobs).filter(job => job.ended !== true && !hung.has(jobKey(job))) : [];
  fillTable("dispatch-job-rows", "dispatch-jobs-empty", jobs.map(job => {
    const what = element("span", {claude: "Claude", codex: "Codex"}[job.provider] || "Unknown provider");
    if (job.mode === "review") what.append(", a review");
    if (job.keep === true) what.append(", kept running for you to talk to");
    what.append(element("span", "for " + plain(job.owner) + (job.booking ? " · " + plain(job.booking) : ""), "job-sub"));
    return tableRow([plain(job.name), plain(job.repo), plain(job.host || job.where), longAge(job.age_s), what],
      ["", "Repo", "Host", "For", ""], "running");
  }), ok ? "Nothing is running." : "The job list is unavailable.");
  return jobs.length;
}

function renderJobList(data) {
  const sindri = data?.sindri, ok = sindri?.available === true;
  const hanging = renderHanging(data?.hanging, sindri);
  const running = renderRunning(sindri, new Set(hanging.map(jobKey)));
  renderFinished(sindri, new Set(hanging.map(jobKey)));
  show("dispatch-jobs-count", ok ? number(hanging.length) + " hanging · " + number(running) + " running · " +
    number(sindri.finished_total) + " finished in the last week" : "");
  const notes = [];
  if (!ok) notes.push("Job list unavailable" + (typeof sindri?.reason === "string" ? ": " + sindri.reason : "") + ".");
  else if (sindri.stale) notes.push("This list is " + ageText(sindri.age_s) + " old.");
  if (ok && !Array.isArray(data.hanging)) notes.push("What hangs could not be worked out.");
  byId("dispatch-jobs-note").hidden = !notes.length;
  show("dispatch-jobs-note", notes.join(" "));
}

function renderFinished(sindri, hung = new Set()) {
  const all = sindri?.available === true ? objects(sindri.finished) : [];
  const jobs = all.filter(job => !hung.has(jobKey(job)));
  byId("dispatch-finished").hidden = !jobs.length;
  show("dispatch-finished-count", sindri?.finished_total > all.length ?
    "Newest " + number(jobs.length) + " of " + number(sindri.finished_total) : "");
  fillTable("dispatch-finished-rows", null, jobs.map(job => tableRow(
    [plain(job.name), plain(job.repo), plain(job.host),
      Number.isFinite(job.age_s) ? sampleAge(job.age_s) + " ago" : "—", outcome(job)],
    ["", "Repo", "Host", "Finished", ""])), "");
}

function renderSindri(sindri) {
  const ok = sindri?.available === true;
  const stale = !ok || sindri.stale === true;
  show("dispatch-age", ok ? "Snapshot " + ageText(sindri.age_s) + " old" + (sindri.stale ? " · stale" : "") : "Unavailable");
  byId("dispatch-age").className = stale ? "hint lag" : "hint";
  if (Number.isFinite(sindri?.stale_after_s)) show("dispatch-stale-after", sindri.stale_after_s + " s");
  const notes = [];
  if (!ok) notes.push("Pool status unavailable" + (typeof sindri?.reason === "string" ? ": " + sindri.reason : "") + ".");
  else if (sindri.stale) notes.push("Pool status is stale: the file is " + ageText(sindri.age_s) + " old.");
  if (ok && sindri.truncated === true) notes.push("The pool truncated this snapshot.");
  if (ok && sindri.dropped > 0) notes.push(number(sindri.dropped) + " malformed or excess rows not shown.");
  byId("dispatch-reason").hidden = !notes.length;
  show("dispatch-reason", notes.join(" "));
  const hosts = ok ? objects(sindri.hosts) : [];
  fillTable("dispatch-host-rows", "dispatch-hosts-empty", hosts.map(host => {
    const [css, text] = hostState(host);
    const badge = element("span", text, "badge " + css);
    const failing = Array.isArray(host.failing) && host.failing.length ? host.failing.join(", ") : "none";
    const name = plain(host.name) + (host.cluster_record ? " · " + host.cluster_record : "");
    return tableRow([name, badge, failing, providerText(host.providers),
      (Array.isArray(host.caps) ? host.caps.join(", ") : "") || "—", ageText(host.probe_age_s)],
      ["", "", "Failing", "Providers", "Caps", "Probe"]);
  }), ok ? "No pool hosts in the status file." : "Pool hosts unavailable.");
  const queue = ok && sindri.queue && typeof sindri.queue === "object" ? sindri.queue : null;
  show("dispatch-queue-host", queue?.host ? "On " + queue.host : "");
  const summary = [];
  if (queue) {
    const runner = queue.runner === "up" || queue.runner === "down" ? queue.runner : null;
    summary.push(element("span", runner ? "Runner " + runner : "Runner unknown", "badge " + (runner === "up" ? "running" : "failed")),
      element("span", "Heartbeat " + ageText(queue.heartbeat_age_s) + " ago"),
      count(queue.waiting, "waiting"));
  }
  byId("dispatch-queue-summary").replaceChildren(...summary);
  const tickets = queue ? objects(queue.tickets) : [];
  fillTable("dispatch-ticket-rows", "dispatch-queue-empty", tickets.map(t => tableRow(
    [plain(t.ticket), plain(t.name), plain(t.state), ageText(t.age_s)], ["", "", "State", "Waiting"])),
  queue ? "No tickets waiting." : "Spawn queue unavailable.");
}

function renderBookings(book) {
  const ok = book?.available === true;
  byId("dispatch-bookings-reason").hidden = ok && !(book.unreadable > 0);
  show("dispatch-bookings-reason", ok ? number(book.unreadable) + " booking files unreadable." :
    "Bookings unavailable" + (typeof book?.reason === "string" ? ": " + book.reason : "") + ".");
  const hosts = ok ? objects(book.hosts) : [];
  const live = ok ? objects(book.bookings) : [];
  show("dispatch-bookings-count", ok ? number(live.length) + (live.length === 1 ? " booking" : " bookings") : "");
  fillTable("dispatch-booking-hosts", null, hosts.map(h => tableRow(
    [plain(h.name), memory(h.booked_mib), Number.isFinite(h.tasks_mib) ? memory(h.tasks_mib) + " declared" : "—",
      number(h.bookings), (Array.isArray(h.owners) ? h.owners.join(", ") : "") || "—"],
    ["", "Booked", "Cluster tasks", "Bookings", "Owners"])), "");
  fillTable("dispatch-booking-rows", "dispatch-bookings-empty", live.map(b => tableRow(
    [plain(b.id), plain(b.host), memory(b.mib), plain(b.owner), ageText(b.remaining_s)],
    ["", "Host", "Memory", "Owner", "Expires in"])), ok ? "No live bookings." : "Bookings unavailable.");
  document.querySelector("#dispatch-bookings .dispatch-sub").hidden = !live.length;
}

function renderDispatch(data) {
  try { renderSindri(data?.sindri); } catch { renderSindri(null); }
  try { renderJobList(data); } catch { renderJobList(null); }
  try { renderBookings(data?.bookings); } catch { renderBookings(null); }
}

async function getJson(path, signal) {
  // Signed in, the gate needs its cookie, and a redirect or a 401 is the gate asking for a new sign-in.
  const response = await fetch(path, {cache: "no-store", signal, credentials: SIGNED_IN ? "same-origin" : "omit",
    redirect: SIGNED_IN ? "manual" : "error"});
  if (SIGNED_IN) signedOut = response.type === "opaqueredirect" || response.status === 401;
  if (!response.ok) throw new Error();
  return response.json();
}

function setView(next) {
  view = VIEWS.includes(next) ? next : "cluster";
  document.querySelector("main").dataset.view = view;
  for (const button of byId("views").children) {
    button.setAttribute("aria-pressed", String(button.dataset.view === view));
  }
  history.replaceState(null, "", view === "cluster" ? location.pathname : "#" + view);
}

// In a new tab, so a task being written here is not lost.
function signInLink() {
  const link = element("a", "Sign in again");
  link.href = "../";
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function connection(ok) {
  online = ok;
  const live = online && !snapshot.stale;
  const state = live ? "Live" : online ? "Stale" : "Offline";
  if (byId("connection").textContent !== state) show("connection", state);
  byId("connection").className = live ? "live" : "lag";
  byId("notice").hidden = live;
  if (!live && signedOut) {
    if (!byId("notice").querySelector("a")) byId("notice").replaceChildren("You are signed out. ", signInLink());
  } else if (!live) {
    const reason = online ? "Telemetry is stale." : "Controller unavailable.";
    const message = reason + (snapshot ? " Showing the last snapshot." : "") + " Retrying automatically.";
    if (byId("notice").textContent !== message) show("notice", message);
  }
}

async function refresh() {
  const button = byId("refresh");
  if (button.disabled) return;
  clearTimeout(pollTimer);
  button.disabled = true;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const pending = view === "dispatch" ? getJson("api/dispatch", controller.signal).catch(() => null) : null;
    const hosts = view === "host" ? getJson("api/hosts", controller.signal).catch(() => null) : null;
    const data = await getJson("api/status", controller.signal);
    if (data.version !== 1 || !Number.isFinite(data.generated_at) || typeof data.stale !== "boolean" ||
        !data.fleet || !data.queue || !Array.isArray(data.recent) || !Array.isArray(data.waves)) {
      throw new Error();
    }
    const timestamp = new Date(data.generated_at * 1000).toISOString();
    const newJob = snapshot?.job?.started !== data.job?.started || snapshot?.job?.issue !== data.job?.issue;
    const newWaves = newJob || JSON.stringify(snapshot?.waves) !== JSON.stringify(data.waves);
    if (newJob) selectedWave = null;
    snapshot = data;
    receivedAt = performance.now();
    connection(true);
    byId("updated").dateTime = byId("updated").title = timestamp;
    show("updated", timestamp.slice(11, 19) + " UTC");
    renderWork(data.job);
    renderFleet(data.fleet);
    byId("pi-hold").hidden = !data.pi_hold;
    if (data.pi_hold) {
      show("pi-hold", `Pi dispatch is held for ${((data.generated_at - data.pi_hold.since) / 3600).toFixed(1)} h: ` +
        "no Pi job starts until ./fleet resume-pi.");
    }
    if (hosts) hostUsage = await hosts;
    try { renderX86(data.x86); } catch { byId("x86").hidden = true; }
    renderJobs();
    try { renderSoak(data.soak_queue); } catch { byId("soak").hidden = true; }
    if (newWaves) renderChart();
    if (pending) renderDispatch(await pending);
  } catch {
    connection(false);
  } finally {
    clearTimeout(timeout);
    button.disabled = false;
    pollTimer = setTimeout(refresh, 5000);
  }
}

byId("refresh").addEventListener("click", refresh);
byId("filter").addEventListener("change", renderJobs);
for (const button of byId("metrics").children) {
  button.addEventListener("click", () => {
    metric = button.dataset.key;
    renderChart();
  });
}
narrow.addEventListener("change", renderChart);
function openView(next) {
  if (next === view) return;
  setView(next);
  if (view === "dispatch" || view === "host") refresh();
}
for (const button of byId("views").children) {
  button.addEventListener("click", () => openView(button.dataset.view));
}
// A link on the page (a "Needs a look" item) changes the address; open its tab and show the section it names.
window.addEventListener?.("hashchange", () => {
  const name = location.hash.slice(1), next = viewOf(location.hash);
  // A click on its button, so every script that follows the tabs (tyr, runs, workloads) hears of it.
  const button = Array.from(byId("views").children).find(b => b.dataset.view === next);
  if (next !== view && button?.click) button.click(); else openView(next);
  if (name && name !== next) byId(name)?.scrollIntoView?.();
});
setView(view);
if (SIGNED_IN) show("footnote", "Refreshes every 5 s");
setInterval(updateClock, 1000);
refresh();
