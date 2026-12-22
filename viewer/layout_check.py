#!/usr/bin/env python3
"""Look at the Dispatch tab with sample data: python3 -B viewer/layout_check.py [--port 8790]

It prints two loopback addresses, the open page and the signed-in look with the launch form, and runs until
Ctrl+C. The data is made up and lives in a temporary folder. No controller file, status file or booking is
read or written, and the stand-in for the spawn service starts nothing: it answers every launch the same way.
For a phone, use the browser's device view. This is not the signed-in route: no sign-in, no TLS, no nginx."""
import argparse
import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
import x86_hosts

PR = "https://github.com/Alex-Pennington/pc-ale-2/pull/7"
HOUR, DAY = 3600, 86400
OWNER = "tyr-cc-dispatch-work-orchestrator-1222-0025"


def iso(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def status(now):
    """A schema 1 status file with every kind of row the tab draws, and names as long as the real ones."""
    def job(name, **more):
        return dict(dict(id="4d15ebc9", name=name, host="munin", provider="claude", mode="session", owner=OWNER,
                         booking="bk-358047c24db03357", started=iso(now - 4000), keep=False, repo="pc-ale-2",
                         where="pool", waiting_since=None), **more)

    def done(name, age, state, **more):
        return dict(dict(name=name, host="gangleri", provider="claude", repo="greybeard-pi-cluster", owner=OWNER,
                         finished=iso(now - age), state=state, url=None, problem=False), **more)
    ok = dict.fromkeys(("allowlist", "budget", "facts", "guards", "hostkey", "reach", "runtime"), "ok")
    both = {name: dict(present=True, logged_in=True) for name in ("claude", "codex")}
    return dict(
        schema=1, generated=iso(now - 10), truncated=False, notes=[],
        hosts=[dict(name="gangleri", enabled=True, eligible=True, held=False, cluster_record="x86-gangleri", probe_age_s=12,
                    checks=ok, providers=both, caps=["claude", "cluster-x86", "codex"]),
               dict(name="munin", enabled=True, eligible=False, held=False, cluster_record="x86-munin", probe_age_s=15,
                    checks=dict(ok, budget="fail"), providers=both, caps=["claude", "cluster-x86", "codex"])],
        jobs=[job("one-window-viewer-1222-ffb9", host="gangleri", repo="greybeard-pi-cluster"),
              job("web-idle-1222-0a0a", keep=True, waiting_since=iso(now - 2 * HOUR)),
              job("web-talk-1222-1b1b", keep=True),
              job(OWNER, host="saga", where="saga", booking=None, repo="cc-dispatch-work", owner="web-alex"),
              job("codex-fuzz-1222-77aa", provider="codex", mode="review")],
        finished=[done("web-pc-ale-2-main-1219-2389", 3 * DAY, "pr", url=PR, repo="pc-ale-2"),
                  done("bug-hunt-1222-1111", HOUR, "unfinished", problem=True),
                  done("docs-tidy-1221-5e5e", 2 * DAY, "ready"), done("docs-1222-2222", 9000, "merged", url=PR),
                  done("new-1222-4c4c", 1800, "pr", url=PR), done("lint-1222-3333", 5 * HOUR, "no-changes"),
                  done("codex-1221-9d9d", DAY, None, provider="codex")],
        queue=dict(host="saga", runner="up", heartbeat_age_s=4, waiting=1,
                   tickets=[dict(ticket="q221", name="worker-1222-ab12", state="waiting", age_s=40)]))


def bookings(now):
    row = dict(id="bk-1c5f0e8b7a6d4c3b", host="x86-munin", mib=3072, owner="lost-job-1221-9999", created=int(now - 9000),
               expires=int(now + DAY), remaining_s=DAY)
    return dict(available=True, reason=None, unreadable=0, max_seconds=7 * DAY, bookings=[row], hosts=[
        dict(name="x86-munin", booked_mib=3072, bookings=1, owners=[row["owner"]], tasks_mib=7000)])


LAUNCH = dict(name="web-1222-ab12", where="pool", provider="claude", repo="/home/op/pc-ale-2", host="munin", state="spawned",
              session_id="4d15ebc9", keep_open=True, outcome=None, warning=None, error=None,
              where_to_look="Sample answer: nothing was started. The session would appear in the Claude app as web-1222-ab12.")
SPAWN = {
    "options": dict(user="alex", owner="web-alex", home="/home/op", repos_notice="", agents=["claude", "scoped-worker", "survey-reader"],
                    repos=["/home/op/" + name for name in ("cc-dispatch-work", "greybeard-dispatch", "greybeard-pi-cluster",
                                                           "a/much/deeper/folder/with-a-long-repository-name", "pc-ale-2", "vali")],
                    default_agent="claude", default_role="web", default_codex_base="main", name_preview="web-1222-xxxx"),
    "launch": dict(LAUNCH, state="placing"), "jobs/" + LAUNCH["name"]: LAUNCH,
    "jobs": dict(jobs=[dict(LAUNCH, outcome=dict(state="pr", url=PR, detail="", problem="", warning="")),
                       dict(LAUNCH, name="web-1222-cd34", state="no_host", host=None,
                            error="No pool host can take this job right now. Nothing was started.")])}


def signed_in(port, local):
    """The signed-in look: the page under /dispatch/watch/, sample answers under /dispatch/api/."""
    class Look(BaseHTTPRequestHandler):
        reply = server.Handler.reply
        log_message = server.Handler.log_message

        def do_GET(self):
            if self.headers.get("Host") not in ("127.0.0.1:%d" % port, "localhost:%d" % port):
                return self.reply(403, b"{}")
            self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 17))
            if self.path.startswith("/dispatch/api/"):
                found = SPAWN.get(self.path[len("/dispatch/api/"):])
                return self.reply(404 if found is None else 202 if self.command == "POST" else 200, json.dumps(found).encode())
            path = self.path[len("/dispatch/watch"):] if self.path.startswith("/dispatch/watch/") else ""
            caches = {"/api/status": local.cache, "/api/dispatch": local.dispatch, "/api/runs": local.runs, "/api/hosts": local.hosts_usage,
                      "/api/workloads": local.workloads, "/api/intake": local.intake}
            if path in caches:
                return self.reply(*caches[path].status())
            if path not in server.ASSETS:
                return self.reply(404, b"{}")
            name, mime = server.ASSETS[path]
            self.reply(200, (server.HERE / name).read_bytes(), mime)
        do_POST = do_GET
    return ThreadingHTTPServer(("127.0.0.1", port), Look)


def main():
    parser = argparse.ArgumentParser(description="The Dispatch tab with sample data, for a look at the layout.")
    parser.add_argument("--port", default=8790, type=int, help="the open page; the signed-in look takes the next port")
    port = parser.parse_args().port
    with tempfile.TemporaryDirectory() as folder:
        pool, path = Path(folder) / "pool", Path(folder) / "status.json"
        (pool / "enrolled").mkdir(parents=True)

        def sindri(now, real=server.sindri_status):
            path.write_text(json.dumps(status(now)))
            return real(now, path)
        for name, value in (("sindri_status", sindri), ("dispatch_bookings", bookings)):
            patch.object(server, name, value).start()
        patch.object(server, "INTAKE_STATE", Path(folder) / "intake.json").start()
        patch.object(server.spool, "POOL", pool).start()
        patch.object(x86_hosts, "POOL", pool).start()
        patch.object(server.manage, "state", return_value={}).start()
        with server.Viewer(port) as local, signed_in(port + 1, local) as look:
            threading.Thread(target=local.serve_forever, daemon=True).start()
            print("Open page:      http://127.0.0.1:%d/#dispatch\nSigned-in look: http://127.0.0.1:%d/dispatch/watch/#dispatch\n"
                  "Sample data only. Ctrl+C stops it." % (port, port + 1), flush=True)
            try:
                look.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
