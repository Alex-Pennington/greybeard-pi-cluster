"""The top of Host health: board_health.py, /api/boards, /api/boards/NAME and health.js.

Scratch folders and made-up boards only. The page script runs under node with a stub DOM. No probe, no SSH."""
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import board_health
import host_usage
import server

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")
NOW = 1797900000
A, B, C = ("gb-%012x" % n for n in (1, 2, 3))
BAD = dict(flags="throttled=0x50005", power=dict(uptime=9000, lost=8900))


def row(back, **more):
    out = dict(received=NOW - back, now=NOW - back, boot="b", flags="throttled=0x0", power=dict(uptime=9000), temp="50000",
               available=600 << 10, swap=0, synced="yes", speed="100", duplex="full", carrier="1", free=20 << 30)
    out.update(more)
    return out


def day(*marked, step=90, until=0, since=86400 - 30):
    """Rows every `step` s; marked is (from, to, changes) in seconds ago."""
    rows = []
    for back in range(since, until, -step):
        extra = next((m for a, b, m in marked if a >= back > b), {})
        rows.append(row(back, **extra))
    return rows


class Pool(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        for name in ("enrolled", "seen", "history", "snapshots", "drain", "power-hold"):
            (self.pool / name).mkdir()
        self.members = {}
        host_usage._seen.clear()
        self.addCleanup(host_usage._seen.clear)
        for target, name, value in ((server.spool, "POOL", self.pool), (server.manage, "state", lambda: self.members),
                                    (board_health, "x86_part", lambda now: ([], None))):
            active = patch.object(target, name, value)
            active.start()
            self.addCleanup(active.stop)
        import tolerance
        active = patch.object(tolerance, "POOL", self.pool)
        active.start()
        self.addCleanup(active.stop)

    def put(self, name, state, rows, seen=20, snapshot=None):
        (self.pool / "history" / (name + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in rows))
        (self.pool / "enrolled" / (name + ".json")).write_text("{}")
        (self.pool / "seen" / (name + ".json")).write_text(json.dumps(dict(checked_in=NOW - seen, boot="b")))
        self.members[name] = (state, snapshot or (rows[-1] if rows else {}))

    def mark(self, folder, name, back):
        path = self.pool / folder / name
        path.write_text("Private words\n")
        os.utime(path, (NOW - back,) * 2)

    def get(self, name=A):
        data = board_health.snapshot(server, NOW)
        json.dumps(data, allow_nan=False)
        return next(b for b in data["boards"] if b["name"] == name)


class Spells(Pool):
    def test_a_good_day_has_no_spells(self):
        self.put(A, "ready", day())
        got = self.get()
        self.assertEqual((got["spells"], got["why"], got["recovered"], got["times"]), ([], None, None, 0))
        self.assertEqual((got["temp_c"], got["free_mib"], got["power"], got["clock_synced"]), (50, 600, "ok", True))

    def test_each_limit_counts_as_held_until_the_next_good_row(self):
        for change in (BAD, dict(temp="75000"), dict(swap=4), dict(available=128 << 10), dict(flags=None)):
            host_usage._seen.clear()
            self.put(A, "ready", day((20000, 19000, change)))
            (state, start, end), = self.get()["spells"]
            self.assertEqual(state, "held", change)
            self.assertTrue(abs(NOW - 20000 - start) <= 90 and abs(NOW - 19000 - end) <= 90, change)

    def test_a_silent_board_is_offline_but_a_silent_controller_is_no_data(self):
        gap = [r for r in day() if not NOW - 9000 < r["received"] < NOW - 7000]
        self.put(A, "ready", gap)
        self.put(B, "ready", day())
        (state, start, end), = self.get()["spells"]
        self.assertEqual(state, "offline")
        self.assertTrue(2000 <= end - start <= 2200)
        host_usage._seen.clear()
        self.put(B, "ready", gap)
        self.assertEqual([s[0] for s in self.get()["spells"]], ["unknown"])

    def test_a_gap_at_the_450_s_limit(self):
        for wide, want in ((450, []), (451, ["offline"])):
            host_usage._seen.clear()
            rows = day(until=3000)
            self.put(A, "ready", rows + [row(b) for b in range(NOW - int(rows[-1]["received"]) - wide, 0, -90)])
            self.put(B, "ready", day())
            self.assertEqual([s[0] for s in self.get()["spells"]], want)

    def test_a_history_that_starts_today_says_no_data_before_it(self):
        self.put(A, "ready", day(since=3600))
        self.put(B, "ready", day())
        (state, start, end), = self.get()["spells"]
        self.assertEqual((state, start, end), ("unknown", NOW - 86400, NOW - 3600))

    def test_a_recovery_shows_for_an_hour(self):
        self.put(A, "ready", day((3000, 1320, BAD)))
        self.put(B, "ready", day((9000, 7000, BAD)))
        self.assertEqual(self.get()["recovered"][0], "held")
        self.assertIsNone(self.get(B)["recovered"])

    def test_a_missing_history_and_bad_lines_do_not_stop_the_page(self):
        self.put(A, "ready", day(), snapshot={})
        (self.pool / "history" / (A + ".jsonl")).write_text('[]\n{"received": "x"}\nnot json\n{"received": true}\n')
        self.put(B, "ready", day())
        (self.pool / "history" / (B + ".jsonl")).unlink()
        for name in (A, B):
            self.assertEqual([s[0] for s in self.get(name)["spells"]], ["unknown"])


class Current(Pool):
    def test_a_power_hold_dates_from_its_first_bad_reading_and_counts_the_day(self):
        self.put(A, "held", day((50000, 49000, BAD), (22000, 21000, BAD), (1260, 0, BAD)))
        self.mark("power-hold", A, 1000)
        got = self.get()
        self.assertEqual((got["state"], got["why"], got["times"], got["power"]), ("held", "Under-voltage now", 3, "now"))
        self.assertTrue(1170 <= NOW - got["since"] <= 1260)
        self.assertEqual(got["spells"][-1], ["held", got["since"], None])

    def test_a_hold_older_than_the_bad_readings_keeps_its_own_time(self):
        self.put(A, "held", day())
        self.mark("power-hold", A, 5000)
        self.assertEqual(self.get()["since"], NOW - 5000)

    def test_power_that_is_good_again_says_for_how_long(self):
        after = dict(flags="throttled=0x50000", power=dict(uptime=9000, lost=8000, restored=8820))
        self.put(A, "held", day((500, 0, after)))
        self.mark("power-hold", A, 500)
        self.assertEqual(self.get()["why"], "Under-voltage earlier; power good for 3 min at its last reading")
        self.assertEqual(self.get()["next"], board_health.POWER_NEXT)

    def test_the_other_limits_and_faults_name_themselves(self):
        for change, want in ((dict(temp="78000"), "Too hot: 78 \u00b0C, limit 75 \u00b0C"), (dict(swap=4), "Swap in use"),
                             (dict(available=100 << 10), "Low memory: 100 MiB available"), (dict(synced="no"), "Clock not synced"),
                             (dict(speed="10"), "Network link is not 100 or 1000 Mb/s full duplex"),
                             (dict(speed="1000", duplex="half"), "Network link is not 100 or 1000 Mb/s full duplex"),
                             (dict(speed="1000"), "Failed an admission check"),
                             (dict(free=1), "Less than 1 GiB free on its SD card"), ({}, "Failed an admission check")):
            host_usage._seen.clear()
            self.put(A, "held", day((900, 0, change)))
            got = self.get()
            self.assertEqual(got["why"], want)
            self.assertEqual(got["since"] is not None, bool({"temp", "swap", "available"} & set(change)), change)

    def test_offline_dates_from_the_last_check_in(self):
        self.put(A, "offline", day(until=5000), seen=4990)
        got = self.get()
        self.assertEqual((got["why"], got["since"], got["spells"]), ("No check-in", NOW - 4990, [["offline", NOW - 4990, None]]))

    def test_a_board_that_checks_in_unverified_is_not_called_silent(self):
        self.put(A, "offline", day(), seen=20)
        got = self.get()
        self.assertEqual((got["why"], got["since"]), ("Checked in, but its readings are not verified", None))

    def test_a_drain_shows_its_time_and_never_its_text(self):
        self.put(A, "drained", day((9000, 8000, BAD)))
        self.mark("drain", A, 200000)
        got = self.get()
        self.assertEqual((got["since"], got["spells"]), (NOW - 200000, [["drained", NOW - 200000, None]]))
        self.assertNotIn("Private", json.dumps(got))

    def test_waiting_for_admin_reads_as_pending(self):
        self.put(A, "awaiting_admin", day())
        self.assertEqual((self.get()["state"], self.get()["since"]), ("pending", None))

    def test_a_tolerated_board_is_not_held_for_old_under_voltage(self):
        old = dict(flags="throttled=0x50000", power=dict(uptime=100, lost=10, restored=20))
        self.put(A, "ready", day((9000, 8000, old)))
        self.assertEqual(len(self.get()["spells"]), 1)
        host_usage._seen.clear()
        (self.pool / "power-tolerate").mkdir()
        (self.pool / "power-tolerate" / A).touch()
        self.assertEqual(self.get()["spells"], [])


    def test_a_tolerated_board_is_held_for_swap_or_heat_not_power(self):
        (self.pool / "power-tolerate").mkdir()
        (self.pool / "power-tolerate" / A).touch()
        old = dict(flags="throttled=0x50000", power=dict(uptime=9000))
        for change, want in ((dict(old, swap=13440), "Swap in use"), (dict(old, temp="80000"), "Too hot: 80 \u00b0C, limit 75 \u00b0C")):
            host_usage._seen.clear()
            self.put(A, "held", day((900, 0, change)))
            self.mark("power-hold", A, 500)      # ignored while the board is tolerated, as in manage.state()
            self.assertEqual(self.get()["why"], want)

    def test_power_evidence_that_cannot_qualify_says_it_will_not_return(self):
        stuck = dict(flags="throttled=0x50000", power=dict(uptime=90000))     # the flag, but no voltage event this boot
        self.put(A, "held", day((900, 0, stuck)))
        self.mark("power-hold", A, 900)
        self.restartable()
        got = self.get()
        self.assertIn("power evidence is incomplete", got["why"] + " " + got["next"])
        self.assertEqual(got["next"], board_health.STUCK_NEXT["due"])

    def restartable(self):
        """The controller's own checks pass: the protected copy is current and power_stuck accepts."""
        import maintenance_cli
        self.installed, self.stuck_check = (patch.object(maintenance_cli, name).start()
                                            for name in ("power_restart_installed", "power_stuck"))
        patch.object(server.manage, "roster", return_value={A: {}}).start()
        self.addCleanup(patch.stopall)

    def test_the_stuck_board_says_what_the_automatic_restart_will_do(self):
        import power_restart
        stuck = dict(flags="throttled=0x50000", power=dict(uptime=90000))
        self.put(A, "held", day((900, 0, stuck)))
        self.mark("power-hold", A, 900)
        self.restartable()

        def state(**data):
            (self.pool / "power-restart.json").write_text(json.dumps(data))
            return self.get()["next"]
        words = board_health.STUCK_NEXT
        self.assertEqual(state(pending=dict(board=A, boot="b", utc=NOW - 60)), words["restarting"])
        self.assertEqual(state(boards={A: [NOW - 100, NOW - 50]}), words["limit"])
        self.assertEqual(state(boards={A: [NOW - 90000] * 2}), words["due"])
        lost = [dict(board=n, utc=NOW - 10) for n in (A, B, C)]
        self.assertEqual(state(given_up=lost), words["stopped"])
        self.assertEqual(state(given_up=[lost[0]] * power_restart.BREAKER), words["due"])
        self.stuck_check.side_effect = SystemExit("Fails another admission field, not only the power history.")
        self.assertEqual(state(), words["refused"])
        self.stuck_check.side_effect = None
        self.installed.side_effect = SystemExit("The protected copy differs.")
        self.assertEqual(state(), words["uninstalled"])
        self.installed.side_effect = None
        (self.pool / "power-restart-off").touch()
        self.assertEqual(state(), words["off"])
        self.mark("drain", A, 100)
        self.assertEqual(self.get()["next"], words["drained"])
        (self.pool / "drain" / A).unlink()
        with patch.object(power_restart, "standing", side_effect=ValueError):
            self.assertEqual(self.get()["next"], words["unknown"])

    def test_a_hold_that_began_before_the_window_is_not_dated(self):
        for change in (dict(temp="78000"), dict(swap=4), dict(available=100 << 10), dict(synced="no"), BAD):
            host_usage._seen.clear()
            self.put(A, "held", day((90000, 0, change)))
            self.assertIsNone(self.get()["since"], change)
            start, end = self.get()["spells"][-1][1:]
            self.assertIsNone(end, change)
            if "synced" in change:      # no reading of the day shows this one
                self.assertIsNone(start)
            else:                       # held all day: the strip is full, not a sliver
                self.assertLess(start, NOW - 86000, change)

    def test_an_automatic_drain_says_so_and_never_its_text(self):
        import maintenance_cli
        for text in (maintenance_cli.SWAP, maintenance_cli.SWAPOFF):
            host_usage._seen.clear()
            self.put(A, "drained", day())
            (self.pool / "drain" / A).write_text(text)
            got = self.get()
            self.assertIn("automatically", got["why"])
            self.assertNotIn("operator", got["why"])
            self.assertNotIn(text.strip(), json.dumps(got))
        (self.pool / "drain" / A).write_text("Private words\n")
        self.assertEqual(self.get()["why"], "Drained by the operator")

    def test_power_holds_of_one_kind_share_a_group_reason(self):
        for name, back in ((A, 8820), (B, 8700)):
            self.put(name, "held", day((500, 0, dict(flags="throttled=0x50000", power=dict(uptime=9000, lost=8000, restored=back)))))
            self.mark("power-hold", name, 500)
        a, b = self.get(A), self.get(B)
        self.assertNotEqual(a["why"], b["why"])
        self.assertEqual(a["why_group"], b["why_group"])


class X86(unittest.TestCase):
    def host(self, state, failed=(), bins=None):
        bins = {NOW // 300 - n: {} for n in range(289)} if bins is None else bins
        return board_health.x86_host("x86-a", dict(state=state, failed=list(failed)), dict(now=NOW - 30), bins, NOW)

    def test_states_and_reasons(self):
        self.assertEqual((self.host("ready")["why"], self.host("ready")["spells"]), (None, []))
        got = self.host("held", ["memory", "clock"])
        self.assertEqual((got["why"], got["since"]), ("Not enough free memory, clock not synced", None))
        self.assertEqual(self.host("disabled")["spells"], [])
        self.assertEqual(self.host("stale")["since"], NOW - 30)

    def test_the_load_line_has_a_place_for_every_five_minutes(self):
        got = self.host("ready", bins={NOW // 300: dict(load_pct=[90, 2, 60.4]), NOW // 300 - 1: {}})["load_day"]
        self.assertEqual((len(got), got[-1], got[-2]), (288, 60, None))

    def test_a_gap_between_probes_is_stale(self):
        bins = {NOW // 300 - n: {} for n in range(289) if not 20 < n < 30}
        self.assertEqual([s[0] for s in self.host("ready", bins=bins)["spells"]], ["stale"])

    def test_an_unreadable_record_leaves_the_boards_whole(self):
        import x86
        with patch.object(x86, "status", side_effect=ValueError("Private")):
            self.assertEqual(board_health.x86_part(NOW), (None, "ValueError"))


class Endpoint(Pool):
    def test_the_series_holds_the_worst_reading_and_gaps(self):
        self.put(A, "ready", [row(400, temp="50000", available=700 << 10), row(390, temp="60000", available=500 << 10), row(10)])
        got = board_health.series(server, A, NOW - 1)
        self.assertEqual((len(got["temp_c"]), len(got["free_mib"]), got["bin_s"]), (288, 288, 300))
        self.assertEqual((got["temp_c"][-2], got["free_mib"][-2], got["temp_c"][-1]), (60, 500, 50))
        self.assertEqual(set(got["temp_c"][:-2]), {None})

    def test_the_series_of_an_x86_host(self):
        import x86
        (self.pool / "x86" / "history").mkdir(parents=True)
        rows = [dict(boot="b", now=NOW - back, probed=NOW - back, cpus=4, load=[load, 1, 1], temp="50000", kib=8 << 20, available=6 << 20)
                for back, load in ((20, 2), (10, 4))]
        (self.pool / "x86" / "history" / "x86-a.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        with patch.object(x86, "base", lambda: self.pool / "x86"), \
                patch.object(x86, "records", lambda: [dict(name="x86-a", enabled=True), dict(name="x86-off", enabled=False)]):
            got = board_health.series(server, "x86-a", NOW - 1)
            self.assertIsNone(board_health.series(server, "x86-off", NOW))
        self.assertEqual((got["load_pct"][-1], got["used_mib"][-1], got["load_pct"][0]), (100, 2048, None))

    def test_http(self):
        self.put(A, "ready", day())
        with patch.object(server.time, "time", return_value=NOW), server.Viewer(port=0) as httpd:
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.shutdown)

            def fetch(path, want, method="GET", **headers):
                client = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
                client.request(method, path, headers=headers)
                answer = client.getresponse()
                body = answer.read()
                client.close()
                self.assertEqual(answer.status, want, path)
                return body
            self.assertEqual(json.loads(fetch("/api/boards", 200))["boards"][0]["name"], A)
            self.assertEqual(json.loads(fetch("/api/boards/" + A, 200))["name"], A)
            for path in ("/api/boards/" + B, "/api/boards/x86-none", "/api/boards/../status", "/api/boards/", "/api/boards?x",
                         "/api/boards/" + A + "?x", "/api/boards/%2e%2e"):
                fetch(path, 404)
            for path in ("/api/boards", "/api/boards/" + A):
                fetch(path, 403, Host="PRIVATE")
                fetch(path, 405, "POST")
            self.assertNotIn(A, fetch("/api/status", 200).decode())
            fetch("/health.js", 200)

    def test_the_public_feed_does_not_read_it(self):
        for name in ("public_feed.py", "feed7_view.py", "publish_feed.py"):
            text = (HERE / name).read_text()
            self.assertNotIn("board_health", text)
            self.assertNotIn("api/boards", text)


PAGE = r"""
const vm = require("vm"), fs = require("fs");
const plan = JSON.parse(fs.readFileSync(0, "utf8"));
let active = null;
class Node {
  constructor(tag) { Object.assign(this, {tag, children: [], dataset: {}, style: {}, hidden: false, className: "", on: {}, attrs: {}});
    const names = this.names = new Set();
    this.classList = {add: n => names.add(n), remove: n => names.delete(n)}; }
  set textContent(v) { this.children = v === "" ? [] : [String(v)]; }
  get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); }
  append(...c) { this.children.push(...c.map(x => x instanceof Node ? x : String(x))); }
  replaceChildren(...c) { this.children = c.map(x => x instanceof Node ? x : String(x)); }
  all() { return this.children.filter(c => c instanceof Node).reduce((out, c) => out.concat(c, c.all()), []); }
  contains(n) { return n === this || this.all().includes(n); }
  querySelectorAll() { return this.all().filter(n => n.dataset.host); }
  addEventListener(type, run) { (this.on[type] ||= []).push(run); }
  setAttribute(k, v) { if (k === "style") throw Error("the content policy refuses style attributes"); this.attrs[k] = String(v); }
  focus() { active = this; }
  fire(type, event) { for (const run of this.on[type] || []) run(event || {}); }
}
const ids = {}, asked = [], timers = [], delays = [], fired = new Set();
const at = id => ids[id] ||= new Node("div");
const parts = ["hh-summary", "hh-rows", "hh-quiet", "hh-x86-rows", "hh-pi-rows"];
at("hh").hidden = at("hh-detail").hidden = true;   // as index.html has them
const buttons = () => parts.reduce((o, i) => o.concat(at(i).querySelectorAll()), []);
at("hh-find").value = ""; at("hh-filter").value = "ready";
for (const v of ["ready", "", "offline", "held", "pending", "drained"]) { const o = new Node("option"); o.value = v; at("hh-filter").append(o); }
for (const key of ["name", "state", "temp_c", "free_mib", "power", "seen", ""]) {
  const th = new Node("th"), b = new Node("button"); if (key) { b.dataset.sort = key; th.append(b); } else th.append("State, 24 h"); at("hh-pi-head").append(th);
}
const main = new Node("main"); main.dataset.view = plan.view || "host";
const document = {getElementById: at, querySelector: () => main, createElementNS: (ns, tag) => new Node(tag), get activeElement() { return active; },
  addEventListener(type, run) { at("document").addEventListener(type, run); }};
const element = (tag, text, css) => { const n = new Node(tag); if (text != null) n.textContent = text; if (css) n.className = css; return n; };
const context = {document, element, console, Date, setTimeout: (run, ms) => { timers.push(run); delays.push(ms); return timers.length; }, clearTimeout() {}, AbortController,
  temp: c => Number.isFinite(c) ? c.toFixed(1) + " C" : "\u2014", memory: m => Number.isFinite(m) ? Math.round(m) + " MiB" : "\u2014",
  hostUsage: plan.usage || null, snapshot: plan.snapshot || null,
  getJson: (path, signal) => { asked.push(path);
    // A request that never answers: only its abort ends it.
    if ((plan.hang || []).includes(path)) return new Promise((_, no) => signal && signal.addEventListener("abort", () => no(new Error("aborted"))));
    return path in plan.bodies ? Promise.resolve(plan.bodies[path]) : Promise.reject(new Error("down")); }};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
const settle = () => new Promise(done => setImmediate(() => setImmediate(done)));
(async () => {
  await settle();
  const out = [];
  const look = () => out.push({hidden: at("hh").hidden, summary: at("hh-summary").textContent, count: at("hh-count").textContent,
    table: !at("hh-table").hidden, rows: at("hh-rows").children.map(r => r.children.map(c => c.textContent)),
    quiet: at("hh-quiet").children.map(c => c.textContent), fine: at("hh-fine").hidden ? null : at("hh-fine").textContent,
    problem: at("hh-problem").hidden ? null : at("hh-problem").textContent, detail: at("hh-detail").hidden ? null : at("hh-facts").textContent,
    name: at("hh-name").textContent, charts: at("hh-charts").textContent, focus: active && (active.dataset.host || active.tag), shown: parts.some(i => at(i).contains(active)),
    strips: at("hh-rows").all().filter(n => n.className === "hh-strip").map(n => n.attrs["aria-label"]), asked: asked.splice(0), on: main.names.has("hh-on"),
    boards: at("hh-pi-rows").children.map(r => r.children.map(c => c.textContent)), boardCss: at("hh-pi-rows").children.map(r => r.children.map(c => c.className)),
    x86: at("hh-x86-rows").children.map(r => r.children.map(c => c.textContent)), spans: at("hh-x86-rows").children.map(r => r.children[2].colSpan || 1), more: at("hh-more").hidden ? null : at("hh-more").textContent,
    none: !at("hh-none").hidden, next: delays[delays.length - 1], filter: at("hh-filter").children.map(c => c.textContent), sorted: at("hh-pi-head").children.map(c => c.attrs["aria-sort"] || null)});
  look();
  for (const step of plan.steps || []) {
    if (step.click) { const b = buttons().find(n => n.dataset.host === step.click); b.focus(); b.fire("click"); }
    if (step.sort) at("hh-pi-head").fire("click", {target: {dataset: {sort: step.sort}}});
    if ("find" in step) { at("hh-find").value = step.find; at("hh-find").fire("input"); }
    if ("filter" in step) { at("hh-filter").value = step.filter; at("hh-filter").fire("change"); }
    if (step.more) at("hh-more").fire("click");
    if (step.key) at("document").fire("keydown", {key: step.key});
    if (step.chart) { const p = at("hh-charts").all().find(n => n.className === "hh-plot"); p.focus(); p.fire("keydown", {key: step.chart, preventDefault() {}}); }
    if ("hang" in step) plan.hang = step.hang;
    if (step.bodies) { plan.bodies = step.bodies; timers[timers.length - 1](); }
    if (step.abort) delays.forEach((ms, i) => { if (ms === 8000 && !fired.has(i)) { fired.add(i); timers[i](); } });
    await settle();
    look();
  }
  console.log(JSON.stringify(out));
})().catch(error => { console.error(error); process.exit(1); });
"""


def pi(name, state="ready", back=None, spells=(), **more):
    since = None if back is None else NOW - back
    return dict(dict(name=name, kind="pi", state=state, why=None, next=None, since=since, seen=NOW - 20, read=NOW - 20, temp_c=50, free_mib=600,
                     swap_mib=0, power="ok", clock_synced=True, link_mbps=100, duplex="full", spells=list(spells), times=1, recovered=None), **more)


def body(*boards, **more):
    return {"api/boards": dict(dict(version=1, generated_at=NOW, stale=False, boards=list(boards), x86=[], x86_error=None), **more)}


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    def go(self, bodies, steps=(), **more):
        done = subprocess.run([NODE, "-e", PAGE, str(HERE / "health.js")], input=json.dumps(dict(bodies=bodies, steps=list(steps), **more)),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_faults_come_worst_first_and_expected_states_stay_apart(self):
        out, = self.go(body(pi(A), pi(B, "held", 60, why="Under-voltage now", times=3, spells=[["held", NOW - 60, None]]),
                            pi(C, "offline", 7200, why="No check-in"), pi("gb-d", "drained", 90000, why="Drained by the operator"),
                            pi("gb-e", "pending", why="Waiting for the controller's checks"),
                            pi("gb-f", recovered=["held", NOW - 900, NOW - 300])))
        self.assertEqual([r[0] for r in out["rows"]], [C, B])
        self.assertEqual(out["rows"][0][1:4], ["Offline", "No check-in", "2 h 0 min"])
        self.assertEqual(out["rows"][1][1:4], ["Held", "Under-voltage now, 3rd time in 24 h", "1 min"])
        self.assertEqual(out["strips"][1], "Last 24 hours: Held for 1 min, still so")
        self.assertEqual(out["count"], "2 hosts, worst first, then newest")
        self.assertEqual(out["quiet"], ["Recovered in the last hour: gb-f held for 10 min, back 5 min ago",
                                        "Out on purpose: gb-d for 1 d 1 h", "Not ready yet: gb-e waiting for the controller's checks"])
        self.assertIsNone(out["fine"])

    def test_three_that_fail_together_share_a_row_that_opens(self):
        same = [pi("gb-%d" % n, "offline", 300 + 30 * n, why="No check-in") for n in range(3)]
        apart = pi(A, "offline", 5000, why="No check-in")
        shut, opened = self.go(body(*same, apart), [dict(click="group")])
        self.assertEqual([r[0] for r in shut["rows"]], ["3 boards \u25b8", A])
        self.assertEqual(shut["rows"][0][2:4], ["No check-in, all within 1 min", "6 min"])
        self.assertEqual([r[0] for r in opened["rows"]], ["3 boards \u25be", "gb-0", "gb-1", "gb-2", A])
        self.assertEqual((opened["focus"], opened["shown"]), ("group", True))     # on the new button, not the replaced one
        two, = self.go(body(*same[:2]))
        self.assertEqual(len(two["rows"]), 2)
        undated, = self.go(body(*[dict(b, since=None) for b in same]))
        self.assertEqual([len(undated["rows"]), undated["rows"][0][3]], [3, "not known"])

    def test_all_well_is_one_line_and_never_on_old_or_partial_data(self):
        self.assertEqual(self.go(body(pi(A)))[0]["fine"], "ReadyNo faults. Every host in service is ready.")
        self.assertFalse(self.go(body(pi(A)))[0]["table"])
        self.assertEqual(self.go(body(pi(A), pi(B, "drained", 60)))[0]["fine"], "ReadyNo faults. 1 of 2 boards ready.")
        for more, words in ((dict(stale=True), "No new host data"), (dict(x86=None, x86_error="ValueError"), "x86 hosts cannot be read (ValueError)")):
            out, = self.go(body(pi(A), **more))
            self.assertIsNone(out["fine"])
            self.assertIn(words, out["problem"])
        lost = self.go(body(pi(A)), [dict(bodies={})])[1]
        self.assertIsNone(lost["fine"])
        self.assertIn("No new host data", lost["problem"])

    def test_a_hung_request_is_given_up_after_8_s_and_says_the_data_is_old(self):
        first = body(pi(A))
        start, hung, given = self.go(first, [dict(bodies=first, hang=["api/boards"]), dict(abort=1)])
        self.assertIsNone(hung["problem"])
        self.assertIn("No new host data", given["problem"])
        self.assertIsNone(given["fine"])
        self.assertEqual(given["next"], 5000)      # and it keeps polling

    def test_a_hung_details_request_is_given_up_too(self):
        out = self.go(body(pi(A)), [dict(click=A)], hang=["api/boards/" + A])
        self.assertEqual(out[1]["charts"], "")
        out = self.go(body(pi(A)), [dict(click=A), dict(abort=1)], hang=["api/boards/" + A])
        self.assertEqual(out[2]["charts"], "The last 24 h cannot be read. Trying again.")

    def test_power_holds_of_one_kind_group_though_each_has_its_own_time(self):
        same = [pi("gb-%d" % n, "held", 300 + 30 * n, why="Under-voltage earlier; power good for %d min at its last reading" % n,
                   why_group="Under-voltage earlier; power good again") for n in range(3)]
        out, = self.go(body(*same))
        self.assertEqual(out["rows"][0][:3], ["3 boards \u25b8", "Held", "Under-voltage earlier; power good again, all within 1 min"])

    def test_nothing_shows_before_the_first_answer(self):
        before, after = self.go({})[0], self.go(body(pi(A)))[0]
        self.assertEqual((before["hidden"], before["on"]), (True, False))     # the older panels stay
        self.assertEqual((after["hidden"], after["on"]), (False, True))

    def test_it_asks_only_on_host_health(self):
        self.assertEqual(self.go(body(pi(A)), view="cluster")[0]["asked"], [])

    def test_the_summary_skips_offline_readings(self):
        out, = self.go(body(pi(A, temp_c=51), pi(B, "offline", 900, temp_c=70, free_mib=1)))
        self.assertIn("Hottest Pi51.0 C " + A, out["summary"])
        self.assertIn("600 MiB " + A, out["summary"])

    def test_details_open_read_and_close(self):
        series = dict(version=1, name=A, bin_s=300, temp_c=[None, 50, 61, 52], free_mib=[None, 600, 610, 590])
        bodies = dict(body(pi(A, "held", 60, why="Under-voltage now", next="It is retested.", spells=[["held", NOW - 60, None]])),
                      **{"api/boards/" + A: series})
        first, opened, read, closed = self.go(bodies, [dict(click=A), dict(chart="ArrowLeft"), dict(key="Escape")])
        self.assertIsNone(first["detail"])
        self.assertEqual((opened["name"], opened["asked"]), (A, ["api/boards/" + A]))
        for words in ("Under-voltage now", "It is retested.", "Temperature50.0 C", "Clocksynced", "Link100 Mb/s full", "Held for 1 min, still so"):
            self.assertIn(words, opened["detail"])
        self.assertIn("now 52.0 C, 50.0 C to 61.0 C", opened["charts"])
        self.assertIn("61.0 C, 5 min ago", read["charts"])
        self.assertIsNone(closed["detail"])
        self.assertEqual(closed["focus"], A)

    def test_an_unreadable_day_says_so(self):
        out = self.go(body(pi(A)), [dict(click=A)])[1]
        self.assertEqual(out["charts"], "The last 24 h cannot be read. Trying again.")
        self.assertIn("Ready all day", out["detail"])

    def test_an_unknown_start_is_never_shown_as_0_s(self):
        out, = self.go(body(pi(A, "held", why="Swap in use", spells=[["held", NOW - 86000, None]]),
                            pi(B, "held", why="Clock not synced", spells=[["held", None, None]])))
        strips = " ".join(out["strips"])
        self.assertIn("Held for at least 23 h", strips)
        self.assertIn("Held now, since when is not known", strips)
        self.assertNotIn("for 0 s", strips)

    def test_an_x86_host_shows_its_usage(self):
        host = dict(name="x86-munin", kind="x86", state="held", why="Too hot", next=None, since=None, seen=NOW, read=NOW - 30, spells=[], times=0, recovered=None)
        usage = dict(hosts={"x86-munin": dict(tasks=4, max_tasks=8, clock_synced=False, link_mbps=1000, duplex="full",
                                              now=dict(cpus=16, temp_c=80, used_mib=2048, total_mib=4096, swap_mib=0))})
        usage["hosts"]["x86-munin"]["day"] = dict(load_pct=dict(p50=10, p90=20, p95=30, max=44), temp_c=None, used_mib=None)
        record = dict(x86=dict(hosts=[dict(name="x86-munin", booked_mib=3072, booking_owners=["job-1"], slots=8, slots_ready=0)]))
        off = dict(host, name="x86-saga", state="disabled", why="Not in service", load_day=[])
        out = self.go(body(pi(A), x86=[dict(host, load_day=[1, None, 50]), off]), [dict(click="x86-munin")], usage=usage, snapshot=record)[1]
        self.assertEqual(out["x86"], [["munin", "Held", "4 of 8", "\u2014", "80.0 C", "2.0 of 4.0 GiB", "3.0 GiB", "\u2014 GiB", ""],
                                      ["saga", "Disabled", "Not in service"]])
        self.assertEqual(out["spans"], [1, 7])
        for words in ("Memory booked3.0 GiB, job-1", "Slots ready0 of 8", "Load per core, %10203044"):
            self.assertIn(words, out["detail"])
        self.assertEqual(out["rows"][0][:4], ["munin", "Held", "Too hot", "not known"])
        for words in ("Cluster tasks4 of 8", "Memory used2.0 of 4.0 GiB", "ClockNOT synced", "Link1,000 Mb/s full"):
            self.assertIn(words, out["detail"])

    def test_the_boards_table_sorts_filters_and_searches(self):
        boards = [pi("gb-%02d" % n, temp_c=50 + n, free_mib=600 - n, seen=NOW - n) for n in range(12)]
        boards += [pi("gb-hot", temp_c=71), pi("gb-none", temp_c=None, free_mib=200, power="earlier"), pi("gb-off", "offline", 900, seen=None, why="No check-in")]
        names = lambda look: [r[0] for r in look["boards"]]
        out = self.go(body(*boards), [dict(more=1), dict(sort="temp_c"), dict(sort="free_mib"), dict(filter=""), dict(sort="seen"), dict(find="OFF"), dict(find="zzz")])
        first, every, cool, memory, whole, seen, found, none = out
        self.assertEqual((names(first)[:2], len(names(first)), first["more"]), (["gb-hot", "gb-11"], 10, "Show all 14"))
        self.assertEqual((names(every)[-1], len(names(every)), every["more"]), ("gb-none", 14, "Show the first 10"))
        self.assertEqual((names(cool)[0], names(cool)[-1]), ("gb-00", "gb-none"))     # no reading: last either way
        self.assertEqual(names(memory)[0], "gb-none")
        self.assertEqual((len(names(whole)), names(seen)[0]), (15, "gb-off"))
        self.assertEqual(names(found), ["gb-off"])
        self.assertEqual(found["boards"][0][1:6], ["Offline", "50.0 C, last known", "600 MiB, last known", "OK", "never"])
        self.assertEqual((names(none), none["none"], none["more"]), ([], True, None))
        self.assertEqual(first["filter"][:3], ["Ready (14)", "All (15)", "Offline (1)"])
        self.assertEqual((first["sorted"][2], memory["sorted"][3], memory["sorted"][2]), ("descending", "ascending", "none"))
        self.assertIn("hh-warn", first["boardCss"][0][2])
        self.assertNotIn("hh-warn", first["boardCss"][1][2])

    def test_a_board_opened_from_the_table_gets_the_focus_back(self):
        out = self.go(body(pi(A)), [dict(click=A), dict(key="Escape")])
        self.assertEqual((out[2]["detail"], out[2]["focus"], out[2]["shown"]), (None, A, True))


if __name__ == "__main__":
    unittest.main()
