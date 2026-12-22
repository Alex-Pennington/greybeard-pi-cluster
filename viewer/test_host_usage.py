"""x86 host usage (host_usage.py, /api/hosts): binning, percentiles, incremental history reads and the page.

Scratch folders only. No probe, no SSH."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import host_usage
import server

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")
NOW = 1797900000  # on a bin boundary
NAME = "x86-test"


def row(at, load="2.00", temp="50000", used_mib=1024, **more):
    out = dict(boot="b", now=at, probed=at, cpus=4, load=[load, "1.00", "0.50"], temp=temp, kib=8 << 20,
               available=(8 << 20) - (used_mib << 10), swap=2048, scratch_kib=50 << 20,
               scratch_total_kib=100 << 20, synced="yes", speed="1000", duplex="full")
    out.update(more)
    return out


class Folder(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        (self.folder / "history").mkdir()
        (self.folder / "snapshots").mkdir()
        self.path = self.folder / "history" / (NAME + ".jsonl")
        host_usage._seen.clear()
        self.addCleanup(host_usage._seen.clear)

    def write(self, *rows, partial="", mode="a"):
        with self.path.open(mode) as stream:
            stream.write("".join(json.dumps(r) + "\n" for r in rows) + partial)

    def day(self, now=NOW):
        return host_usage.summary(host_usage.history(self.path, now), now)


class Math(Folder):
    def test_percentile_interpolates(self):
        values = [10, 20, 30, 40]
        self.assertEqual(host_usage.percentile(values, 50), 25)
        self.assertAlmostEqual(host_usage.percentile(values, 90), 37)
        self.assertEqual(host_usage.percentile([7], 95), 7)
        self.assertEqual(host_usage.percentile(list(range(101)), 95), 95)

    def test_a_busy_bin_counts_once_and_max_is_the_highest_sample(self):
        # One bin probed 100 times at load 4 (100%), nine quiet bins probed once at load 0.
        busy = [row(NOW - 3000 + i, load="4.00") for i in range(99)] + [row(NOW - 2901, load="8.00")]
        quiet = [row(NOW - 3000 + 300 * i, load="0.00") for i in range(1, 10)]
        self.write(*busy, *quiet)
        day = self.day()
        self.assertEqual((day["samples"], day["bins"], day["span_s"]), (109, 10, 3000))
        self.assertEqual(day["load_pct"]["p50"], 0)
        self.assertAlmostEqual(day["load_pct"]["p90"], 101 * 0.1)  # between the quiet bins and the 101 % mean
        self.assertEqual(day["load_pct"]["max"], 200)
        self.assertEqual(day["temp_c"], dict(p50=50, p90=50, p95=50, max=50))
        self.assertEqual(day["used_mib"]["p50"], 1024)

    def test_missing_values_are_none_and_never_zero(self):
        got = host_usage.sample(dict(boot="b", temp="", kib=0, available=0, scratch_kib=0,
                                     scratch_total_kib=0, load=["x"]))
        self.assertEqual(set(got.values()), {None})
        self.assertEqual(set(host_usage.sample(dict(now=1, error="probe failed")).values()), {None})
        self.write(row(NOW - 10, temp=""))
        self.assertIsNone(self.day()["temp_c"])


class History(Folder):
    def test_a_short_history_says_its_span_and_an_old_sample_is_left_out(self):
        self.write(row(NOW - 90000, load="4.00"), row(NOW - 600), row(NOW - 30))
        day = self.day()
        self.assertEqual((day["span_s"], day["samples"], day["load_pct"]["max"]), (600, 2, 50))
        self.assertIsNone(self.day(NOW + 2 * host_usage.WINDOW_S))

    def test_a_partly_written_last_line_waits_for_the_next_read(self):
        later = json.dumps(row(NOW - 10, load="4.00"))
        self.write(row(NOW - 100), partial="not json\n" + later[:40])
        self.assertEqual((self.day()["samples"], self.day()["load_pct"]["max"]), (1, 50))
        self.write(partial=later[40:] + "\n")
        self.assertEqual((self.day()["samples"], self.day()["load_pct"]["max"]), (2, 100))

    def test_only_what_was_appended_is_read_and_a_new_file_starts_over(self):
        self.write(row(NOW - 100))
        self.day()
        with patch.object(host_usage, "_add", wraps=host_usage._add) as add:
            self.write(row(NOW - 50))
            self.assertEqual(self.day()["samples"], 2)
            self.assertEqual(add.call_count, 1)
        self.write(row(NOW - 20), mode="w")  # truncated
        self.assertEqual(self.day()["samples"], 1)

    def test_the_first_read_takes_only_a_tail_that_covers_the_window(self):
        self.write(*[row(NOW - 200000 + i) for i in range(500)])
        self.write(*[row(NOW - 3000 + i) for i in range(20)])
        size = self.path.stat().st_size
        with patch.object(host_usage, "TAIL_BYTES", 1024):
            self.assertEqual(self.day()["samples"], 20)
        host_usage._seen.clear()
        with patch.object(host_usage, "TAIL_BYTES", size // 10), \
                patch.object(host_usage, "_add", wraps=host_usage._add) as add:
            self.assertEqual(self.day()["samples"], 20)
            self.assertLess(add.call_count, 100)


class Host(Folder):
    def host(self, state, failed=()):
        return host_usage.host(self.folder, NAME, state, list(failed), 6, 3, NOW)

    def put(self, **more):
        (self.folder / "snapshots" / (NAME + ".json")).write_text(json.dumps(row(NOW - 40, **more)))
        self.write(row(NOW - 40))

    def test_a_ready_host(self):
        self.put()
        got = self.host("ready")
        self.assertEqual((got["age_s"], got["tasks"], got["max_tasks"], got["reason"]), (40, 3, 6, None))
        self.assertEqual((got["clock_synced"], got["link_mbps"], got["duplex"]), (True, 1000, "full"))
        self.assertEqual((got["now"]["cpus"], got["now"]["load_pct"], got["now"]["temp_c"],
                          got["now"]["swap_mib"], got["now"]["used_mib"], got["now"]["total_mib"]),
                         (4, 50, 50, 2, 1024, 8192))

    def test_a_disabled_host_has_no_numbers_at_all(self):
        self.put()
        self.assertEqual(self.host("disabled"), dict(state="disabled"))

    def test_stale_and_offline_hosts_show_no_current_numbers_and_say_why(self):
        self.put()
        for state in ("stale", "offline"):
            got = self.host(state)
            self.assertEqual((got["now"], got["clock_synced"], got["link_mbps"]), (None, None, None))
            self.assertTrue(got["reason"])
            self.assertEqual(got["day"]["samples"], 1)  # history, labelled with its span
        self.assertEqual(self.host("held", ["clock", "network"])["reason"], "failed checks: clock, network")

    def test_no_files(self):
        self.path.unlink(missing_ok=True)
        got = self.host("offline")
        self.assertEqual((got["now"], got["day"], got["age_s"]), (None, None, None))


# app.js with a stub DOM: draws the x86 tiles from one /api/status x86 group and one /api/hosts body.
HARNESS = r"""
const vm = require("vm"), fs = require("fs");
class Node {
  constructor(tag) { Object.assign(this, {tag, children: [], dataset: {}, style: {}, hidden: false, className: ""});
    this.classList = {add() {}, remove() {}, toggle() {}, contains: () => false}; }
  set textContent(v) { this.children = [String(v)]; }
  get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); }
  append(...c) { this.children.push(...c); }
  replaceChildren(...c) { this.children = c; }
  addEventListener() {}
  setAttribute() {}
  removeAttribute() {}
}
const ids = {};
const document = {getElementById: id => ids[id] ||= new Node("div"), createElement: tag => new Node(tag),
  createElementNS: (ns, tag) => new Node(tag), querySelector: () => new Node("x"), querySelectorAll: () => [],
  addEventListener() {}, body: new Node("body"), documentElement: new Node("html"), hidden: false};
const context = {document, Node, location: {hash: "", search: ""}, history: {replaceState() {}},
  localStorage: {getItem: () => null, setItem() {}}, fetch: () => new Promise(() => {}), URLSearchParams,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {}, AbortController, console,
  addEventListener() {}, matchMedia: () => ({matches: false, addEventListener() {}})};
context.window = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
const bodies = JSON.parse(fs.readFileSync(0, "utf8"));
context.bodies = bodies;
vm.runInContext("hostUsage = bodies.hosts; renderX86(bodies.x86)", context);
const lines = node => typeof node === "string" ? [] : ["h4", "p"].includes(node.tag) ? [node.textContent] :
  node.tag === "tr" ? [node.children.map(c => c.textContent).join(" | ")] :
  node.tag === "div" && node.children.length === 2 && node.children[0].tag === "dt" ?
    [node.children[0].textContent + ": " + node.children[1].textContent] : [].concat(...node.children.map(lines));
console.log(JSON.stringify(ids["x86-hosts"].children.map(lines)));
"""


def render(x86, hosts):
    done = subprocess.run([NODE, "-e", HARNESS, str(HERE / "app.js")], input=json.dumps(dict(x86=x86, hosts=hosts)),
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class Page(Folder):
    def test_a_row_with_dashes_for_what_is_missing_and_nothing_for_a_disabled_host(self):
        (self.folder / "snapshots" / (NAME + ".json")).write_text(json.dumps(row(NOW - 40, temp="", speed="")))
        self.write(row(NOW - 40, temp=""))
        hosts = dict(hosts={"x86-on": host_usage.host(self.folder, NAME, "ready", [], 6, 3, NOW),
                            "x86-off": dict(state="disabled")})
        x86 = dict(available=True, ready=1, slots_ready=6, hosts=[
            dict(name="x86-on", state="ready", slots=6, slots_ready=6),
            dict(name="x86-off", state="disabled", slots=6, slots_ready=0)])
        on, off = render(x86, hosts)
        for line in ("Temperature: —", "Network link: —", "Cluster tasks now: 3 of 6", "Temp °C | — | — | — | —",
                     "1 min load per core: 50%", "Swap in use: 2 MiB"):
            self.assertIn(line, on)
        self.assertIn("Disabled: no usage shown.", off)
        self.assertFalse([line for line in off if line.startswith(("Cores", "Load", "Temp"))])


class Endpoint(unittest.TestCase):
    def test_usage_has_its_own_endpoint_and_is_not_in_api_status(self):
        self.assertNotIn("x86-usage", (HERE / "public_feed.py").read_text())
        self.assertNotIn("host_usage", (HERE / "public_feed.py").read_text())
        source = (HERE / "server.py").read_text()
        self.assertIn('if self.path == "/api/hosts":', source)
        self.assertTrue(callable(server.hosts_snapshot))


if __name__ == "__main__":
    unittest.main()
