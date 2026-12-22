"use strict";
// Dispatch tab: the panel where Alex talks to Tyr. It works only on the signed-in page (SIGNED_IN in app.js),
// where the chat service of greybeard-dispatch (window_chat.py) answers under ../chat/ on this origin. The
// viewer's own process takes no part. Everything shown is set as text or built with DOM calls, never as HTML.
(function () {
  if (!SIGNED_IN) return;
  const API = "../chat/", LONG = 25, KEPT_ENTRIES = 2000;
  const log = byId("chat-log"), box = byId("chat-text"), ask = byId("chat-question");
  const words = value => typeof value === "string" ? value : "";
  const plainTitle = document.title;
  const tab = Array.from(byId("views").children).find(button => button.dataset.view === "dispatch");
  const mark = element("span", "?", "chat-mark");
  const UNDELIVERED = {waiting: "Not delivered yet", sent: "Not delivered yet: sent, not confirmed",
    unconfirmed: "Not delivered yet: the connection dropped, it is checked when Tyr is back"};

  // What he typed, kept in this browser tab only, so that a reload or a sign-in does not lose it.
  function keep(key, value) {
    try {
      if (value) sessionStorage.setItem("chat-" + key, JSON.stringify(value)); else sessionStorage.removeItem("chat-" + key);
    } catch { /* storage refused: the page still works, a reload forgets */ }
  }
  function kept(key) {
    try { return JSON.parse(sessionStorage.getItem("chat-" + key)); } catch { return null; }
  }

  // ---- the service. {status, body}; 0: no answer. 401: signed out, whether nginx says so or sends the sign-in page.
  let cutter = null, peeker = null;
  async function call(path, body, seconds) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), seconds * 1000);
    const request = {credentials: "same-origin", cache: "no-store", redirect: "manual", signal: controller.signal};
    if (body) Object.assign(request, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    else if (path === "state") peeker = controller;
    else cutter = controller;
    try {
      const response = await fetch(API + path, request);
      if (response.type === "opaqueredirect") return {status: 401, body: {}};
      let found = null;
      try { found = await response.json(); } catch { /* nginx's own error page */ }
      return {status: response.status, body: found && typeof found === "object" ? found : {}, cut: controller.cut === true};
    } catch {
      return {status: 0, body: {}, cut: controller.cut === true};
    } finally {
      clearTimeout(timer);
    }
  }
  const post = (path, body) => call(path, body, 20);

  let noteSignedOut = false;
  function note(text, css, signIn) {
    noteSignedOut = Boolean(signIn);
    byId("chat-note").hidden = !text;
    byId("chat-note").className = css || "";
    byId("chat-note").replaceChildren(text, ...(signIn ? [" ", signInLink()] : []));
  }
  function refused(answer, more) {
    const signedOff = answer.status === 401;
    note((signedOff ? "You are signed out." : words(answer.body.error) ||
      "The chat service did not answer" + (answer.status ? " (" + answer.status + ")" : "") + ".") + more, "bad", signedOff);
  }

  // ---- Tyr's words: paragraphs, lists, bold, code, and links to https. Anything else stays as typed.
  function httpsLink(text, address) {
    let url;
    try { url = new URL(address); } catch { return null; }
    if (url.protocol !== "https:" || url.username || url.password) return null;
    const link = element("a", text);
    link.href = link.title = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  }

  function inline(node, text) {
    const parts = /`([^`]+)`|\*\*([^\n]+?)\*\*|\[([^\[\]\n]{1,500})\]\((https:\/\/[^\s()]+)\)|https:\/\/[^\s<>"'`*|]+/g;
    let from = 0;
    for (const m of text.matchAll(parts)) {
      if (m.index > from) node.append(text.slice(from, m.index));
      from = m.index + m[0].length;
      if (m[1] !== undefined) node.append(element("code", m[1]));
      else if (m[2] !== undefined) node.append(inline(element("strong"), m[2]));
      else if (m[3] !== undefined) node.append(httpsLink(m[3], m[4]) || m[0]);
      else {
        let end = m[0].length;
        while (".,;:!?)]".includes(m[0][end - 1])) end--;  // the end of the sentence, not of the address
        const address = m[0].slice(0, end);
        node.append(httpsLink(address, address) || address, m[0].slice(end));
      }
    }
    if (from < text.length) node.append(text.slice(from));
    return node;
  }

  function markdown(node, text) {
    const lines = text.replace(/\r\n?/g, "\n").split("\n");
    let paragraph = [], lists = [];
    const flush = () => {
      if (paragraph.length) node.append(inline(element("p"), paragraph.join("\n")));
      paragraph = [];
    };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const fence = /^\s*(`{3,})[^`]*$/.exec(line);
      const item = /^(\s*)([-*+]|\d{1,9}[.)])\s+(\S.*)$/.exec(line);
      const heading = /^#{1,6}\s+(\S.*)$/.exec(line);
      if (fence) {
        flush(); lists = [];
        const code = [];
        while (++i < lines.length && lines[i].trim() !== fence[1]) code.push(lines[i]);
        const pre = element("pre");
        pre.append(element("code", code.join("\n")));
        node.append(pre);
      } else if (item) {
        flush();
        const indent = item[1].length, tag = /\d/.test(item[2]) ? "ol" : "ul";
        while (lists.length > 1 && lists.at(-1).indent > indent) lists.pop();
        let top = lists.at(-1);
        if (!top || indent > top.indent + 1 || top.tag !== tag) {
          const inside = top && indent > top.indent + 1;
          if (top && !inside) lists.pop();
          const list = element(tag), parent = inside ? top.li : lists.length ? lists.at(-1).li : node;
          if (tag === "ol") list.start = parseInt(item[2], 10);
          parent.append(list);
          lists.push(top = {tag, indent, list, li: null});
        }
        top.li = inline(element("li"), item[3]);
        top.list.append(top.li);
      } else if (!line.trim()) {
        flush(); lists = [];
      } else if (heading) {
        flush(); lists = [];
        const p = element("p");
        p.append(inline(element("strong"), heading[1]));
        node.append(p);
      } else if (lists.length && /^\s/.test(line)) {
        inline(lists.at(-1).li, "\n" + line.trim());
      } else {
        lists = [];
        paragraph.push(line);
      }
    }
    flush();
    return node;
  }

  // ---- the conversation
  let sent = new Map();   // uuid → {node, note, seen}; seen: the service has shown it to us
  let steps = null;       // the run of activity lines being added to
  let activity = "", ended = false, stick = true, added = false;

  function add(node, ts, inOrder) {
    node.sentAt = Number.isFinite(ts) ? ts : 0;
    let before = null;
    if (inOrder) {
      const entries = Array.from(log.children);
      while (entries.length && entries.at(-1).sentAt > node.sentAt) before = entries.pop();
    }
    log.insertBefore(node, before);
    steps = null;
    added = true;
  }

  function mine(uuid, text, ts, seen) {
    let item = sent.get(uuid);
    if (!item) {
      const node = element("div", null, "chat-mine"), status = element("span", "", "chat-undelivered");
      node.append(element("p", text), status);
      sent.set(uuid, item = {node, status, seen: false});
      add(node, ts, true);
    }
    if (seen) item.seen = true;
  }

  // A run of activity is one entry: the newest line, and the earlier ones folded away.
  function step(text, ts) {
    if (steps) {
      if (!steps.fold) {
        steps.fold = element("details");
        steps.fold.append(steps.count = element("summary"));
        steps.node.prepend(steps.fold);
      }
      steps.fold.append(steps.last);
      steps.earlier++;
      steps.count.textContent = number(steps.earlier) + (steps.earlier === 1 ? " earlier step" : " earlier steps");
      steps.last = element("p", text);
      steps.node.append(steps.last);
      added = true;
      return;
    }
    const node = element("div", null, "chat-steps"), last = element("p", text);
    node.append(last);
    add(node, ts);
    if (!text.startsWith("A message from another session:")) steps = {node, last, fold: null, count: null, earlier: 0};
  }

  function draw(event) {
    const text = words(event.text);
    ended = event.kind === "turn_end";
    switch (event.kind) {
      case "alex":
        mine(words(event.uuid), text, event.ts, true);
        taken(event.uuid);
        break;
      case "tyr":
        if (text) add(markdown(element("div", null, "chat-tyr"), text), event.ts);
        break;
      case "activity":
        if (text) step(activity = text, event.ts);
        break;
      case "question": {
        const asked = objects(event.questions).map(q => words(q.question)).filter(Boolean);
        if (asked.length) add(element("div", asked.join("\n"), "chat-tyr chat-asked"), event.ts);
        break;
      }
      case "answered": {
        const pairs = Object.entries(event.answers || {});
        if (pairs.length) add(element("div", pairs.map(([q, a]) => (pairs.length > 1 ? q + " " : "") + String(a)).join("\n"), "chat-mine"), event.ts);
        const said = pairs.map(pair => String(pair[1])).join("\n");
        if (reply && reply.id === event.question_id && reply.own.every(own => said.includes(own.trim()))) {
          setReply(null);
          note("");
        }
        break;
      }
      case "error":
        if (text) add(element("div", text, "chat-error"), event.ts);
        break;
      case "turn_end":
        activity = "";
        steps = null;
        if (event.how === "interrupted") add(element("div", "Tyr stopped.", "chat-steps"), event.ts);
    }
  }

  function follow() {
    if (stick) {
      while (log.children.length > KEPT_ENTRIES) log.firstElementChild.remove();
      log.scrollTop = log.scrollHeight;
    }
    byId("chat-newer").hidden = stick || !added && byId("chat-newer").hidden;
    added = false;
  }

  // ---- the question. It is what state.question says, and stays until the service closes it.
  let shown = "", closed = "", answering = false;
  let reply = null;       // his answer in the making: {id, picked: [[option index]], own: [text]}

  function setReply(next) { keep("reply", reply = next); }

  function drawQuestion(question) {
    const id = question && question.question_id !== closed ? words(question.question_id) : "";
    if (reply && reply.id !== id) {
      // Closed without this answer: his own words go to the message box, not away.
      const own = reply.own.filter(text => text.trim()).join("\n\n");
      setReply(null);
      if (own) {
        box.value = box.value.trim() ? box.value + "\n\n" + own : own;
        keep("draft", box.value);
        note("The question closed before your answer was sent. Your words are in the message box.", "bad");
      }
    }
    if (id === shown) return;
    shown = id;
    ask.hidden = !id;
    mark.remove();
    document.title = plainTitle;
    if (tab) tab.removeAttribute("aria-label");
    ask.replaceChildren();
    if (!id) return;
    document.title = "Tyr asks · " + plainTitle;
    if (tab) {
      tab.append(mark);
      tab.setAttribute("aria-label", "Dispatch, Tyr asks a question");
    }
    buildQuestion(id, objects(question.questions).filter(q => words(q.question)));
  }

  function buildQuestion(id, questions) {
    if (!questions.length) return ask.append(element("p", "Tyr asked something this page cannot show."));
    const mineSoFar = reply || {id, picked: [], own: []};
    questions.forEach((q, i) => {
      const picked = mineSoFar.picked[i] ||= [], several = q.multiSelect === true;
      mineSoFar.own[i] ||= "";
      const group = element("div", null, "chat-ask"), text = element("p", q.question, "chat-ask-text");
      text.id = "chat-ask-" + i;
      group.setAttribute("role", "group");
      group.setAttribute("aria-labelledby", text.id);
      if (words(q.header)) group.append(element("span", q.header, "hint"));
      group.append(text);
      if (several) group.append(element("span", "You can choose more than one.", "hint"));
      const buttons = objects(q.options).map((option, n) => {
        const button = element("button", null, "chat-option");
        button.type = "button";
        button.append(element("strong", words(option.label)));
        if (words(option.description)) button.append(element("span", option.description));
        button.addEventListener("click", () => {
          const at = picked.indexOf(n);
          if (at >= 0) picked.splice(at, 1);
          else picked.splice(several ? picked.length : 0, several ? 0 : picked.length, n);
          press();
          setReply(mineSoFar);
        });
        return button;
      });
      const press = () => buttons.forEach((button, n) => button.setAttribute("aria-pressed", String(picked.includes(n))));
      press();
      const own = element("textarea");
      own.rows = 1;
      own.value = mineSoFar.own[i];
      own.addEventListener("input", () => {
        mineSoFar.own[i] = own.value;
        setReply(mineSoFar);
      });
      const field = element("label", buttons.length ? "Your own words, alone or added to a choice" : "Your answer", "chat-own");
      field.append(own);
      group.append(...buttons, field);
      ask.append(group);
    });
    const go = element("button", "Answer", "go");
    go.type = "submit";
    ask.append(go);
    ask.scrollTop = 0;
    submitAnswer = () => answer(id, questions, mineSoFar, go);
  }

  let submitAnswer = () => {};
  async function answer(id, questions, given, go) {
    if (answering) return;
    const answers = questions.map((q, i) => {
      const options = objects(q.options);
      return given.picked[i].slice().sort((a, b) => a - b).map(n => words(options[n]?.label)).concat(given.own[i].trim()).filter(Boolean).join(", ");
    });
    const missing = answers.indexOf("");
    if (missing >= 0) return note("Not answered yet: " + questions[missing].question, "bad");
    if (answers.some(text => text.length > 4000)) return note("An answer can have at most 4,000 characters.", "bad");
    answering = go.disabled = true;
    note("Sending your answer…");
    const got = await post("answer", {question_id: id, answers: Object.fromEntries(questions.map((q, i) => [q.question, answers[i]]))});
    answering = go.disabled = false;
    if (got.status === 200) {
      closed = id;
      if (reply && reply.id === id) setReply(null);
      drawQuestion(shown === id ? null : {question_id: shown});
      note("");
      follow();
    } else if (shown === id) {
      refused(got, " Your answer is kept.");
    }
    wake();
  }

  // ---- the state line
  // Down says why in words only. These two reasons are the ones where a message is all it takes; any other is shown.
  const asleep = state => state.state === "down" && /message starts Tyr( again)?\.$/.test(words(state.reason));

  function stateText(state) {
    switch (state.state) {
      case "starting": return "Waking Tyr";
      case "ready": return "Tyr is listening";
      case "working": return "Tyr is working" + (activity ? ": " + activity : "");
      case "waiting_for_answer": return "Tyr is waiting for your answer";
      case "down":
        if (asleep(state)) return objects(state.pending).length ? "Waking Tyr" : "Tyr is asleep, your message will wake it";
    }
    return words(state.reason) || "Tyr is not running";
  }

  function render(body) {
    if (body.reset) {
      log.replaceChildren();
      sent = new Map();
      steps = null;
      activity = "";
      add(element("div", "The chat service started again. Earlier messages are not shown here.", "chat-steps"), 0);
    }
    for (const event of objects(body.events)) {
      try { draw(event); } catch { /* one odd event is skipped */ }
    }
    const state = body.state, pending = new Map(objects(state.pending).map(m => [m.uuid, m]));
    for (const m of pending.values()) {
      mine(words(m.uuid), words(m.text), m.ts, true);
      taken(m.uuid);
    }
    for (const [uuid, item] of sent) {
      const waits = pending.get(uuid);
      item.status.textContent = waits ? UNDELIVERED[waits.status] || UNDELIVERED.waiting : item.seen ? "" : UNDELIVERED.waiting;
    }
    drawQuestion(state.question);
    byId("chat-state").className = state.state === "down" && !asleep(state) ? "bad" : "";
    show("chat-state", stateText(state));
    byId("chat-stop").hidden = !["working", "waiting_for_answer"].includes(state.state);
    if (noteSignedOut) note("");
    follow();
  }

  function trouble(answer) {
    byId("chat-state").className = "bad";
    if (answer.status === 401) byId("chat-state").replaceChildren("You are signed out. What you typed stays here. ", signInLink());
    else show("chat-state", words(answer.body.error) || "The chat service does not answer. Trying again.");
  }

  // ---- the long poll, only while the panel can be seen (the question check below covers the rest of the time)
  const visible = () => view === "dispatch" && !document.hidden;
  let after = 0, epoch = "", patience = 0, looping = false, rouse = null;

  const sleep = ms => new Promise(done => {
    const timer = setTimeout(done, ms);
    rouse = () => { clearTimeout(timer); done(); };
  });

  // The service ends a long poll for an event, not for a change of state alone. Ask sooner while one is due.
  function nextWait(state) {
    if (state.state === "starting" || state.state === "working" && ended) return 2;
    if (state.state === "down") return !asleep(state) ? 5 : objects(state.pending).length ? 2 : LONG;
    return LONG;
  }

  async function loop() {
    if (looping) return;
    looping = true;
    let failures = 0;
    patience = 0;
    while (visible()) {
      const wait = patience, began = Date.now();
      const got = await call("events?after=" + after + "&epoch=" + encodeURIComponent(epoch) + "&wait=" + wait, null, wait + 10);
      if (got.cut) {
        patience = 0;
        continue;
      }
      if (got.status === 200 && got.body.state && Number.isInteger(got.body.last)) {
        failures = 0;
        lastKnown = Date.now();
        after = got.body.last;
        epoch = words(got.body.epoch);
        try { render(got.body); } catch { trouble({status: 0, body: {error: "The page could not show the last answer."}}); }
        patience = nextWait(got.body.state);
        if (wait && !objects(got.body.events).length && Date.now() - began < 1000) await sleep(1000);
      } else {
        patience = 0;
        trouble(got);
        await sleep(Math.min(60, 2 ** ++failures) * 1000);
      }
    }
    looping = false;
  }

  // ---- the question check, while the panel cannot be seen: on another tab, or with the browser tab in the
  // background. GET state once a minute, longer after a 401 or an error (2, 4, 8, then 10 minutes), never sooner.
  // Only the question is taken from it, for the mark on the Dispatch button and the title; the long poll draws the rest.
  const MINUTE = 60000;
  let lastKnown = -Infinity, misses = 0, peekTimer = 0, peeking = false;

  function schedulePeek() {
    clearTimeout(peekTimer);
    if (visible()) return;
    const gap = MINUTE * Math.min(10, 2 ** misses);
    const due = lastKnown + gap - Date.now();
    if (due <= 0) peek(); else peekTimer = setTimeout(peek, due);
  }

  async function peek() {
    if (visible() || peeking) return;
    peeking = true;
    const got = await call("state", null, 20);
    peeking = false;
    peeker = null;
    if (got.cut) return;              // the panel opened meanwhile; the long poll takes over
    lastKnown = Date.now();
    if (got.status === 200 && got.body.state) {
      misses = 0;
      try { drawQuestion(got.body.question); } catch { /* an odd answer leaves the mark as it was */ }
    } else {
      misses++;
    }
    schedulePeek();
  }

  function wake() {
    if (visible()) {
      clearTimeout(peekTimer);
      if (peeker) {
        peeker.cut = true;
        peeker.abort();
      }
      if (stick) log.scrollTop = log.scrollHeight;
      if (rouse) rouse();
      loop();
    } else {
      if (cutter) {
        cutter.cut = true;
        cutter.abort();
      }
      if (rouse) rouse();
      if (!peeking) schedulePeek();
    }
  }

  // ---- sending. The uuid is made once per message and kept with its text, so a second try cannot deliver it twice.
  let tried = kept("tried"), sending = false;

  function taken(uuid) {
    if (!tried || tried.uuid !== uuid) return;
    const {text} = tried;
    keep("tried", tried = null);
    if (box.value === text) box.value = "";
    else if (box.value.startsWith(text + "\n\n")) box.value = box.value.slice(text.length + 2);  // words of an answer were added
    keep("draft", box.value);
    note("");
  }

  async function send() {
    const text = box.value;
    if (sending || !text.trim()) return;
    if (!tried || tried.text !== text) tried = {uuid: crypto.randomUUID(), text};
    keep("tried", tried);
    const {uuid} = tried;
    sending = box.readOnly = byId("chat-send").disabled = true;
    note("Sending…");
    const got = await post("messages", {uuid, text});
    sending = box.readOnly = byId("chat-send").disabled = false;
    if (got.status === 202 || got.status === 200) {
      mine(uuid, text, Date.now() / 1000, got.status === 200);
      const item = sent.get(uuid);
      if (!item.seen) item.status.textContent = UNDELIVERED.waiting;
      taken(uuid);
      stick = true;
      follow();
    } else if (!sent.has(uuid)) {
      refused(got, " Your message is still in the box. Sending it again cannot deliver it twice.");
    }
    wake();
  }

  const saved = kept("draft"), begun = kept("reply");
  if (typeof saved === "string") box.value = saved;
  if (begun && typeof begun.id === "string" && Array.isArray(begun.picked) && Array.isArray(begun.own)) reply = begun;
  byId("chat-link").hidden = true;
  byId("chat-panel").hidden = false;
  box.addEventListener("input", () => keep("draft", box.value));
  box.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || matchMedia("(pointer: coarse)").matches) return;
    event.preventDefault();
    send();
  });
  byId("chat-form").addEventListener("submit", event => { event.preventDefault(); send(); });
  ask.addEventListener("submit", event => { event.preventDefault(); submitAnswer(); });
  byId("chat-stop").addEventListener("click", async () => {
    byId("chat-stop").disabled = true;
    const got = await post("interrupt", {});
    byId("chat-stop").disabled = false;
    if (got.status === 200) note(""); else refused(got, "");
    wake();
  });
  log.addEventListener("scroll", () => {
    if (!log.clientHeight) return;  // the tab is not shown
    stick = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    if (stick) byId("chat-newer").hidden = true;
  });
  byId("chat-newer").addEventListener("click", () => { stick = true; follow(); });
  window.addEventListener("resize", () => { if (stick) log.scrollTop = log.scrollHeight; });
  document.addEventListener("visibilitychange", wake);
  byId("views").addEventListener("click", wake);
  wake();
})();
