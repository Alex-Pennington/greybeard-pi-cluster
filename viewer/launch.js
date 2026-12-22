"use strict";
// Dispatch tab: the form that starts a job. It works only on the signed-in page (SIGNED_IN in app.js), where
// the spawn service of greybeard-dispatch answers under ../api/ on this origin. That service checks every
// field again and is the only thing that starts a job; the viewer's own process takes no part. If it is
// down, only this form is lost. Everything shown is set as text.
(function () {
  if (!SIGNED_IN) return;
  const API = "../api/";
  const form = byId("launch-form");
  const picked = name => form.querySelector("input[name=" + name + "]:checked").value;
  const words = value => typeof value === "string" ? value : "";
  let options = null, loading = false;

  byId("launch-link").hidden = true;

  // {status, body}. 0: no answer. 401: signed out, whether nginx says so or sends the sign-in page.
  async function api(path, request) {
    let response;
    try {
      response = await fetch(API + path, Object.assign({credentials: "same-origin", cache: "no-store", redirect: "manual"}, request));
    } catch {
      return {status: 0, body: {}};
    }
    if (response.type === "opaqueredirect") return {status: 401, body: {}};
    let body = null;
    try { body = await response.json(); } catch { /* nginx's own error page */ }
    return {status: response.status, body: body && typeof body === "object" ? body : {}};
  }

  function why(answer, otherwise) {
    if (answer.status === 401) return "You are signed out.";
    return words(answer.body.error) || otherwise + (answer.status ? " (" + answer.status + ")" : "") + ".";
  }

  function result(text, css, signIn) {
    byId("launch-result").hidden = !text;
    byId("launch-result").className = css || "";
    byId("launch-result").replaceChildren(text, ...(signIn ? [" ", signInLink()] : []));
  }

  function sync() {
    const local = picked("where") === "local";
    byId("launch-codex").disabled = local;
    if (local && picked("provider") === "codex") form.querySelector("input[value=claude]").checked = true;
    const codex = picked("provider") === "codex";
    byId("launch-local").disabled = codex;
    byId("launch-keep-row").hidden = byId("launch-agent-row").hidden = codex;
    show("launch-base-hint", "empty: " + (codex ? words(options?.default_codex_base) || "main" :
      local ? "what the repository on Saga has checked out" : "the default branch"));
    show("launch-go", local ? "Launch on Saga" : "Launch on the pool");
    const stamp = words(options?.name_preview).split("-").slice(-2, -1)[0] || "0000";
    show("launch-name", (byId("launch-role").value.trim() || "web") + "-" + stamp + "-xxxx");
  }

  // A path under the home directory shows without it, any other in full, so two repositories named src read apart.
  function fillRepos() {
    const select = byId("launch-repo"), keep = select.value, home = words(options.home);
    const search = byId("launch-repo-filter").value.trim().toLowerCase();
    const rows = options.repos.map(path => ({path, text: home && path.startsWith(home + "/") ? path.slice(home.length + 1) : path}))
      .filter(row => row.text.toLowerCase().includes(search));
    select.replaceChildren(...rows.map(row => {
      const option = element("option", row.text);
      option.value = option.title = row.path;
      return option;
    }));
    select.value = rows.some(row => row.path === keep) ? keep : rows.length === 1 ? rows[0].path : "";
  }

  async function load() {
    if (options || loading) return;
    loading = true;
    byId("launch-retry").hidden = true;
    byId("launch-notice").hidden = false;
    show("launch-notice", "Loading the repositories…");
    const answer = await api("options");
    loading = false;
    if (answer.status !== 200 || !Array.isArray(answer.body.repos) || !Array.isArray(answer.body.agents)) {
      byId("launch-notice").replaceChildren("Jobs cannot be started right now. " +
        why(answer, "The spawn service did not answer") + " ", ...(answer.status === 401 ? [signInLink()] : []));
      byId("launch-retry").hidden = false;
      return;
    }
    options = answer.body;
    options.repos = options.repos.filter(path => typeof path === "string");
    show("launch-who", "Signed in as " + words(options.user));
    byId("launch-agent").replaceChildren(...options.agents.filter(words).map(name => {
      const option = element("option", name);
      option.value = name;
      return option;
    }));
    byId("launch-agent").value = words(options.default_agent);
    byId("launch-role").value = words(options.default_role);
    fillRepos();
    const notice = words(options.repos_notice) || (options.repos.length ? "" : "No repository is listed, so nothing can be started.");
    show("launch-repos-notice", notice);
    byId("launch-repos-notice").hidden = !notice;
    byId("launch-go").disabled = !options.repos.length;
    byId("launch-notice").hidden = true;
    form.hidden = byId("launch-recent").hidden = false;
    sync();
  }

  // What became of a pool job's work, and what is stuck.
  function outcomeWords(o) {
    if (!o || typeof o !== "object") return [];
    const detail = words(o.detail), lines = [];
    const said = {open: "Open, waiting for you.", pr: "PR open.", ready: "Ready to merge: " + detail,
      merged: "Merged: " + detail, closed: "Closed without merging: " + detail, "no-changes": "No changes."};
    if (Object.hasOwn(said, o.state)) lines.push(said[o.state]);
    else if (o.state && o.state !== "running" && o.state !== "pending") lines.push("Unfinished: " + detail);
    if (o.warning) lines.push("Note: " + words(o.warning));
    if (o.problem) lines.push("Stuck: " + words(o.problem));
    return lines;
  }

  function describe(job) {
    const name = words(job.name), host = words(job.host) || "its host";
    switch (job.state) {
      case "starting": return name + ": starting.";
      case "queued": return name + ": in the queue on Saga, waiting for room.";
      case "placing": return name + ": finding a host and starting there. This can take a few minutes.";
      case "spawned": return ["Launched " + name + " on " + host + ".", words(job.where_to_look),
        job.warning ? "Note: " + words(job.warning) : "", ...outcomeWords(job.outcome),
        job.session_id ? "Session id: " + words(job.session_id) : ""].filter(Boolean).join("\n");
      case "pending": return [name + ": not confirmed yet. It may be running on " + host +
        ". Do not start it again; look under your recent launches in a few minutes.", ...outcomeWords(job.outcome)].join("\n");
      default: return name + ": " + (words(job.error) || "failed.");
    }
  }

  async function follow(name) {
    let missed = 0;
    for (;;) {
      const answer = await api("jobs/" + encodeURIComponent(name));
      if (answer.status === 200) {
        missed = 0;
        const state = answer.body.state, done = !["starting", "queued", "placing"].includes(state);
        result(describe(answer.body), state === "spawned" ? "ok" : done && state !== "pending" ? "bad" : "");
        if (done) return state;
      } else if (answer.status === 401 || answer.status === 404 || ++missed === 5) {
        result(name + " was accepted, but this page cannot see how it went. " + why(answer, "The spawn service did not answer") +
          " Do not start it again; look under your recent launches first.", "bad", answer.status === 401);
        return null;
      }
      await new Promise(next => setTimeout(next, 2000));
    }
  }

  async function launch() {
    const codex = picked("provider") === "codex", task = byId("launch-task").value;
    if (!task.trim()) return result("Write the task first.", "bad");
    if (!byId("launch-repo").value) return result("Choose a repository first.", "bad");
    const request = {where: picked("where"), provider: picked("provider"), repo: byId("launch-repo").value,
      model: byId("launch-model").value.trim(), base: byId("launch-base").value.trim(),
      role: byId("launch-role").value.trim(), task};
    if (!codex) {
      request.agent = byId("launch-agent").value;
      request.keep_open = byId("launch-keep").checked;
    }
    byId("launch-go").disabled = true;
    result("Sending…");
    try {
      const answer = await api("launch", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(request)});
      if (answer.status === 0 || answer.status >= 502 && !words(answer.body.error)) {
        return result("The spawn service did not answer, so it is not known whether the job started. " +
          "Look under your recent launches before you try again.", "bad");
      }
      if (answer.status !== 202) return result(why(answer, "The job was refused") +
        (answer.status === 401 ? " Nothing was started." : ""), "bad", answer.status === 401);
      const state = await follow(words(answer.body.name));
      if (state === "spawned" && byId("launch-task").value === task) byId("launch-task").value = "";
    } finally {
      byId("launch-go").disabled = false;
      recent();
    }
  }

  async function recent() {
    if (!byId("launch-recent").open) return;
    const answer = await api("jobs");
    const jobs = answer.status === 200 ? objects(answer.body.jobs) : [];
    fillTable("launch-recent-rows", "launch-recent-empty", jobs.map(job => {
      const what = element("span", job.state === "spawned" ? "Launched" + (job.keep_open === true ? ", kept running for you" : "") :
        ({starting: "Starting", queued: "In the queue", placing: "Finding a host", pending: "Not confirmed yet"})[job.state] ||
        "Failed: " + (words(job.error) || "no reason given"));
      const link = prLink(job.outcome?.url), more = outcomeWords(job.outcome);
      if (more.length) what.append(element("span", more.join(" "), "job-sub"));
      if (link) what.append(" · ", link);
      return tableRow([plain(job.name), plain(words(job.repo).split("/").pop()), plain(job.host), what], ["", "Repo", "Host", ""]);
    }), answer.status === 200 ? "You have not launched anything yet." : why(answer, "The spawn service did not answer"));
  }

  form.addEventListener("change", sync);
  form.addEventListener("submit", event => { event.preventDefault(); launch(); });
  byId("launch-role").addEventListener("input", sync);
  byId("launch-repo-filter").addEventListener("input", fillRepos);
  byId("launch-retry").addEventListener("click", load);
  byId("launch-recent").addEventListener("toggle", recent);
  byId("views").addEventListener("click", () => { if (view === "dispatch") load(); });
  if (view === "dispatch") load();
})();
