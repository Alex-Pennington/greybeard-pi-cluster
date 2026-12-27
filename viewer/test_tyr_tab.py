"""The Tyr tab: its button and section, the loader (tyr.js) under node with a stub DOM, and layout_check.py's
forward to a chat service. No browser; loopback only. The panel itself is tested where its code is."""
import http.client
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import unittest

import server

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")

HARNESS = r"""
const vm = require("vm"), fs = require("fs");
const plan = JSON.parse(fs.readFileSync(0, "utf8"));
class Node {
  constructor(tag) { Object.assign(this, {tag, children: [], dataset: {}, hidden: false, className: "", on: {}}); }
  set textContent(v) { this.children = [String(v)]; }
  get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); }
  set innerHTML(v) { throw new Error("innerHTML"); }
  append(...c) { this.children.push(...c); }
  replaceChildren(...c) { this.children = c; }
  remove() { head.children = head.children.filter(c => c !== this); }
  addEventListener(type, run) { (this.on[type] ||= []).push(run); }
  setAttribute() {}
  removeAttribute() {}
}
const ids = {}, head = new Node("head"), views = new Node("div"), mounts = [], added = [], delays = [];
const at = id => ids[id] ||= new Node("div");
ids.views = views;
for (const name of ["cluster", "tyr", "dispatch"]) { const b = new Node("button"); b.dataset.view = name; views.append(b); }
let timers = [];
const context = {SIGNED_IN: plan.signedIn, view: "cluster", byId: at,
  element: (tag, text) => { const n = new Node(tag); if (text != null) n.textContent = text; return n; },
  signInLink: () => { const a = new Node("a"); a.textContent = "Sign in again"; return a; },
  document: {createElement: tag => new Node(tag), head},
  setTimeout: (run, ms) => { delays.push(ms); timers.push(run); return 0; }};
context.window = context;
head.append = node => {
  head.children.push(node);
  const address = node.src || node.href, answers = plan.answers[address] || [];
  const answer = answers.length > 1 ? answers.shift() : answers[0];
  added.push(address);
  setImmediate(() => {
    if (answer === "error") return node.onerror();
    if (answer === "panel") context.tyrPanel = host => { mounts.push(host); host.root.replaceChildren("panel"); };
    node.onload();  // "page": a sign-in page where the script should be loads and defines nothing
  });
};
vm.createContext(context);
const settle = async () => { for (let i = 0; i < 30; i++) await new Promise(setImmediate); };
at("tyr-tab").replaceChildren("link to the signed-in page");
(async () => {
  vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
  await settle();
  const seen = [];
  for (let i = 0; i <= plan.passes; i++) {
    seen.push(at("tyr-tab").textContent);
    const run = timers; timers = []; run.forEach(t => t()); await settle();
  }
  let host = null;
  if (mounts.length) {
    const h = mounts[0];
    context.view = "tyr"; const shown = h.shown(); context.view = "cluster";
    let changed = 0; h.onViewChange(() => changed++); views.on.click.forEach(run => run());
    const icons = () => [at("icon-svg").href, at("icon-png").href];
    h.asking(true); const asked = icons(); h.asking(false);
    host = [h.root === at("tyr-tab"), h.tab.dataset.view, shown, h.shown(), changed, h.signInLink().textContent, asked, icons()];
  }
  console.log(JSON.stringify({seen, added, delays, mounts: mounts.length, host, text: at("tyr-tab").textContent,
    scripts: head.children.filter(c => c.tag === "script").length}));
})();
"""

JS, CSS = "../chat/panel.js", "../chat/panel.css"


@unittest.skipUnless(NODE, "node is not installed")
class Loader(unittest.TestCase):
    def go(self, js=("panel",), css=("ok",), signed_in=True, passes=0):
        done = subprocess.run([NODE, "-e", HARNESS, str(HERE / "tyr.js")], capture_output=True, text=True, timeout=30,
                              input=json.dumps(dict(signedIn=signed_in, answers={JS: js, CSS: css}, passes=passes)))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_the_open_page_keeps_its_link_and_loads_nothing(self):
        out = self.go(signed_in=False)
        self.assertEqual((out["added"], out["mounts"], out["text"]), ([], 0, "link to the signed-in page"))

    def test_the_signed_in_page_loads_the_panel_and_mounts_it_once(self):
        out = self.go(passes=3)
        self.assertEqual((out["added"], out["mounts"], out["text"], out["delays"]), ([JS, CSS], 1, "panel", []))
        self.assertEqual(out["host"], [True, "tyr", True, False, 1, "Sign in again",
                                       ["icon-ask.svg", "icon-ask-32.png"], ["icon.svg", "icon-32.png"]])

    def test_it_says_so_and_tries_again_with_a_growing_delay(self):
        out = self.go(js=("error",), passes=6)
        self.assertEqual(out["delays"], [2000, 4000, 8000, 16000, 32000, 60000, 60000, 60000])
        self.assertIn("cannot be loaded", out["seen"][0])
        self.assertIn("Sign in again", out["seen"][0])
        self.assertEqual((out["mounts"], out["scripts"]), (0, 0))

    def test_a_sign_in_page_in_place_of_the_script_is_a_failure_and_later_it_mounts(self):
        out = self.go(js=("error", "page", "panel"), passes=3)
        self.assertEqual((out["added"], out["mounts"], out["text"]), ([JS, JS, JS, CSS], 1, "panel"))

    def test_a_stylesheet_that_fails_is_tried_again_without_the_script(self):
        out = self.go(css=("error", "ok"), passes=2)
        self.assertEqual((out["added"], out["mounts"]), ([JS, CSS, CSS], 1))


class Page(unittest.TestCase):
    def test_the_section_holds_only_the_link_and_the_loader_comes_after_app_js(self):
        page = (HERE / "index.html").read_text()
        section = re.search(r'<section id="tyr-tab" data-view="tyr".*?</section>', page, re.S).group()
        self.assertIn('href="https://saga.internal:8444/dispatch/"', section)
        self.assertEqual(len(re.findall("<p>", section)), 1)
        self.assertLess(page.index('src="app.js"'), page.index('src="tyr.js"'))
        self.assertEqual(server.ASSETS["/tyr.js"], ("tyr.js", "text/javascript"))
        self.assertNotIn("/chat.js", server.ASSETS)

    def test_the_loader_uses_no_address_from_the_root_and_no_inline_style(self):
        self.assertNotRegex((HERE / "tyr.js").read_text(), r"""["'`]/(?:api|dispatch)|\.style\b|cssText|innerHTML""")


class Icons(unittest.TestCase):
    TYPES = {"icon.svg": "image/svg+xml; charset=utf-8", "icon-ask.svg": "image/svg+xml; charset=utf-8",
             "icon-32.png": "image/png", "icon-180.png": "image/png", "icon-ask-32.png": "image/png"}

    def test_the_server_serves_them_whole_with_their_type(self):
        with server.Viewer(port=0) as viewer:
            threading.Thread(target=viewer.serve_forever, daemon=True).start()
            for name, mime in self.TYPES.items():
                link = http.client.HTTPConnection("127.0.0.1", viewer.server_port, timeout=10)
                link.request("GET", "/" + name)
                answer = link.getresponse()
                body = (HERE / name).read_bytes()
                self.assertEqual((answer.status, answer.getheader("Content-Type"), answer.getheader("Content-Length"),
                                  answer.read()), (200, mime, str(len(body)), body), name)
                link.close()
                if name.endswith(".png"):
                    self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")
            viewer.shutdown()

    def test_the_page_links_them_by_relative_address(self):
        page = (HERE / "index.html").read_text()
        for link in ('<link rel="icon" id="icon-svg" href="icon.svg" type="image/svg+xml">',
                     '<link rel="icon" id="icon-png" href="icon-32.png" type="image/png" sizes="32x32">',
                     '<link rel="apple-touch-icon" href="icon-180.png">'):
            self.assertIn(link, page)


class Look(unittest.TestCase):
    """layout_check.py: /dispatch/chat/ goes to the chat service on the given loopback port, else 502."""
    def ask(self, chat, path):
        import layout_check
        look = layout_check.signed_in(0, None, chat)
        threading.Thread(target=look.serve_forever, daemon=True).start()
        self.addCleanup(look.server_close)
        self.addCleanup(look.shutdown)
        link = http.client.HTTPConnection("127.0.0.1", look.server_address[1], timeout=10)
        link.request("POST", "/dispatch/chat/" + path, b'{"a": 1}')
        answer = link.getresponse()
        found = answer.status, answer.read()
        link.close()
        return found

    def test_without_a_port_it_is_502(self):
        self.assertEqual(self.ask(None, "state")[0], 502)

    def test_with_a_port_the_call_is_forwarded(self):
        import layout_check
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Echo(BaseHTTPRequestHandler):
            log_message = lambda *args: None

            def do_POST(self):
                body = self.path.encode() + self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        service = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        self.addCleanup(service.server_close)
        self.addCleanup(service.shutdown)
        self.assertEqual(self.ask(service.server_address[1], "messages"), (202, b'/dispatch/chat/messages{"a": 1}'))


if __name__ == "__main__":
    unittest.main()
