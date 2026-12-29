#!/usr/bin/env python3
"""Look at the tabs with sample data: python3 -B viewer/layout_check.py [--port 8790] [--chat PORT]

It prints two loopback addresses, the open page and the signed-in look with the chat and the launch form, and runs
until Ctrl+C, with the address of each tab. --chat is the loopback port of a chat service or its stand-in; the
signed-in look forwards /dispatch/chat/ to it, and without it answers 502. Cluster watch and Host health show a few
made-up runs, boards, waves and x86 hosts, and Workloads shows made-up jobs in every stage.
The data is made up and lives in a temporary folder. No controller file, status file or booking is read or
written, and the stand-in for the spawn service starts nothing: it answers every launch the same way.
The chat panel and its stand-in are in the private repository tyr-cluster-window (panel/sample_service.py).
For a phone, use the browser's device view. This is not the signed-in route: no sign-in, no TLS, no nginx."""
import argparse
import datetime
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_health
import server       # puts provision/ on the path
import general_job
import workload_ledger
import workload_view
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


CLUSTER_RUNS = (  # (workload, lane, status, accepted, total, started hours ago)
    ("mars-suite/modem-110-full-x86", "x86_64", "running", 412, 1200, 5),
    ("mars-suite/modem-110-short", "arm64", "completed", 960, 960, 30),
    ("mars-suite/modem-110-short", "arm64", "interrupted", 140, 960, 50),
    ("rhizomatica/mercury-rung-sweep", "arm64", "failed", 12, 400, 20))


def cluster_pool(pool, now):
    """A few request records in the scratch pool, in the controller's own layout, so /api/runs is the real build."""
    for n, (workload, lane, state, accepted, total, ago) in enumerate(CLUSTER_RUNS, 1):
        key = "%019d-%012x" % (n, n)
        record = dict(id=key, workload=workload, runner="general", lane=lane, attempts=1, status=state,
                      created=now - ago * HOUR - 60, started=now - ago * HOUR, build="sample")
        if state != "running":
            record["finished"] = now - (ago - 4) * HOUR
        if state == "failed":
            record["failure"] = "worker refused the bundle"
        folder = pool / "requests" / key
        folder.mkdir(parents=True)
        (folder / "job").write_text(json.dumps(record))
        if state == "completed":
            (folder / "result").write_text(json.dumps(dict(workload=workload, tasks=total, accepted=accepted, missing=0)))
        root = pool / "jobs" / (key + "-1")
        (root / "accepted").mkdir(parents=True)
        (root / "context").write_text(json.dumps(dict(workload=workload, manifest="m" * 64, bundle="b" * 64, worker="w1")))
        for task in range(accepted):
            (root / "accepted" / ("%032x.zip" % task)).write_bytes(b"z")
        os.utime(root / "accepted", (now - HOUR,) * 2)      # no task came back lately
        if state != "completed":
            (root / "progress").write_text(json.dumps(dict(total=total)))


JOBS = (  # (workload, submitter, status or None, accepted, total, finished hours ago, failure)
    ("marscom-modem/sindri-i23-global-arm64", None, "running", 20, 34, 0, None),
    ("marscom-modem/tyr-85-main99-arm64", None, "queued", 0, 151, 0, None),
    ("marscom-modem/sindri-150s-gain-arm64", None, "completed", 29, 29, 2, None),
    ("marscom-modem/candidate-1228-arm64", "tyr-marscom-modem-1228-2201", "completed", 41, 41, 12, None),
    ("marscom-modem/candidate-1228-lan-arm64", "tyr-marscom-modem-1228-2201", "completed", 2, 2, 12, None),
    ("rhizomatica/mercury-rung-peak", None, "completed", 3, 3, 20 * 24, None),
    ("mars-suite/hf-phase2-arm64", "codex-hf-phases-1222-1022", "completed", 510, 512, 15 * 24, None),
    ("mars-suite/hf-phase3-arm64", "codex-hf-phases-1222-1022", "completed", 121, 121, 14 * 24, None),
    ("marscom-modem/p1-ring84-hour99-arm64", None, "interrupted", 131, 5940, 30, "operator stop"),
    ("marscom-modem/ymir-new-name-arm64", None, None, 0, 0, 0, None),       # approved, its ticket waits
    ("cluster/never-queued-with-quite-a-long-name-for-a-narrow-window-arm64", "web-1222-ab12", None, 0, 0, 0, None))
HOSTILE = "<img src=x onerror=alert(1)> task.py writes outside its own folder. Write to the attempt folder."


def workload_pool(folder, pool, now):
    """Made-up jobs, requests, pull requests and ledger notes, so /api/workloads is the real build. Returns the registry."""
    registry, folders = {}, folder / "workloads"
    for name in dict.fromkeys([run[0] for run in CLUSTER_RUNS] + [job[0] for job in JOBS]):
        project, job = name.split("/")
        raw = ("project: %s\njob_name: %s\nbundle:\n  sha256: %s\ntarget:\n  architecture: %s\n" % (
            project, job, "b" * 64, "x86_64" if name.endswith("x86") else "arm64")).encode()
        (folders / name).mkdir(parents=True)
        (folders / name / "job.yaml").write_bytes(raw)
        (pool / "workloads" / "general" / name).mkdir(parents=True)
        (pool / "workloads" / "general" / name / ("b" * 64 + ".zip")).write_bytes(b"")
        registry[name] = hashlib.sha256(raw).hexdigest()
    for n, (name, by, state, accepted, total, ago, failure) in enumerate(JOBS, 101):
        if by:
            (folders / name / "submission.json").write_text(json.dumps(dict(run="sample", submitted_by=by)))
        if state is None:
            continue
        key, end = "%019d-%012x" % (n, n), now - ago * HOUR
        record = dict(id=key, workload=name, runner="general", lane="arm64", attempts=1, status=state, build="sample",
                      created=end - 3 * HOUR, started=None if state == "queued" else end - 2 * HOUR)
        if ago:
            record["finished"] = end
        if failure:
            record["failure"] = failure
        root = pool / "jobs" / (key + "-1")
        for path in (pool / "requests" / key, root / "accepted"):
            path.mkdir(parents=True)
        (pool / "requests" / key / "job").write_text(json.dumps(record))
        if state == "completed":
            (pool / "requests" / key / "result").write_text(json.dumps(dict(
                workload=name, tasks=total, accepted=accepted, missing=0, failed_tasks={"t%d" % t: "x" for t in range(total - accepted)})))
        elif state != "queued":
            (root / "progress").write_text(json.dumps(dict(total=total)))
            for task in range(accepted):
                (root / "accepted" / ("%032x.zip" % task)).write_bytes(b"z")

    def entry(pr, phase, jobs, ago, **more):
        return dict(dict(pr=pr, head="%040x" % pr, phase=phase, jobs=jobs, since=int(now - ago), created=int(now - ago - 60), said=[],
                         checked=True, reviewing=False, faults=0, again=0, next_try=0, merge=None, served=int(now - 60)), **more)
    entries = [entry(97, "done", [JOBS[3][0], JOBS[4][0]], 15 * HOUR, merge="0" * 40), entry(100, "done", [JOBS[2][0]], 5 * HOUR, merge="0" * 40),
               entry(98, "done", [JOBS[0][0]], 4 * HOUR, merge="0" * 40), entry(99, "done", [JOBS[1][0]], 3 * HOUR, merge="0" * 40),
               entry(101, "new", ["marscom-modem/sindri-300s-gain-arm64"], HOUR, reviewing=True),
               entry(102, "new", ["cluster/collatz-blocks-2", "cluster/collatz-blocks-3"], 1500), entry(103, "seen", None, 60),
               entry(104, "refused", ["cluster/tyr-disk-probe-arm64"], 7 * HOUR, why=HOSTILE), entry(105, "done", [JOBS[9][0]], 900, merge="0" * 40)]
    tickets = [dict(workload=name, pr=e["pr"], status="new" if e["pr"] == 105 else "ended", request=None if e["pr"] == 105 else "1")
               for e in entries if e["phase"] == "done" for name in e["jobs"]]
    notes = {"rhizomatica/mercury-rung-sweep": dict(owner_agent="sindri-pool", owner_host="munin", owner_kind="claude", notes=HOSTILE,
                                                    updated=int(now - DAY)),
             CLUSTER_RUNS[0][0]: dict(owner_agent="tyr-lead-ale-public-orchestrator-1222-1119", owner_host="saga", owner_kind="claude", pr=40)}
    notes.update({name: dict(retired="replaced by a later job", retired_date="2026-12-01") for name in server.JOBS})
    for path, data in ((pool / "submissions" / "state.json", dict(open=[101, 102, 103, 104], open_at=int(now), entries={
            "%d@%s" % (e["pr"], e["head"]): e for e in entries})),
                       (pool / "autoqueue" / "state.json", dict(held=None, tickets=dict(enumerate(tickets)))),
                       (pool / "workloads.json", dict(version=1, workloads=notes))):
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data))
    return registry


def cluster_status(data):
    """Made-up boards, throughput, waves and x86 hosts over the real /api/status of the scratch pool."""
    data["fleet"].update(ready=73, held=2, offline=3, pending=1, drained=1, enrolled=80, peak_c=61.5, min_available_mib=612,
                         swap_mib=0, history_warnings=3, oldest_sample_s=42, holds=dict(power=2, swap=0, temperature=0, memory=0, other=0))
    data["throughput"]["checked"] = [40, 38, 44, 41, 0, 0, 12, 47, 52, 50, 49, 51, 48, 46, 50, 53, 49, 47, 51, 50, 52, 48, 50, 33]
    data["throughput"]["failed"] = [0, 1, 0, 0, 0, 0, 3, 0, 0, 1, 0, 0, 0, 2, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0]
    data["waves"] = [dict(wave=n, accepted=76 - n % 3, assigned=78, failed=n % 3 and 1, seconds=540 + 13 * (n % 5), peak_c=55 + n % 7)
                     for n in range(1, 19)]
    host = dict(state="ready", slots=8, slots_ready=6, arch="x86_64", probe_age_s=25)
    data["x86"].update(hosts=[dict(host, name="munin"), dict(host, name="gangleri", slots_ready=8, probe_age_s=31),
                              dict(host, name="saga", state="disabled", slots_ready=0, probe_age_s=None)],
                       designated=3, enabled=2, ready=2, slots_ready=14, disabled=1)
    return data


def board_name(number):
    return "gb-%012x" % number


def cluster_boards(pool, now):
    """80 made-up boards in the controller's own layout, so /api/boards is the real build. Returns manage.state()."""
    good, bad = dict(flags="throttled=0x0", power=dict(uptime=90000)), dict(flags="throttled=0x50005", power=dict(uptime=90000, lost=89000))
    for folder in ("history", "seen", "drain", "power-hold"):
        (pool / folder).mkdir(exist_ok=True)
    held = {5: [(1260, 0), (21900, 21600), (50940, 50400)], 27: [(3000, 1320)], 71: [(540, 0)]}
    silent, members = {18: 11520, 41: 1500, 52: 270000}, {}
    for n in range(1, 81):
        name, rows = board_name(n), []
        for back in range(DAY - 60, 0, -300):
            if back < silent.get(n, 0):
                break
            low = any(start >= back > end for start, end in held.get(n, ()))
            rows.append(dict(bad if low else good, now=now - back, received=now - back, boot="b%d" % n, swap=0, synced="yes", speed="100",
                             duplex="full", carrier="1", available=(620 + (n * 7 + back // 900) % 90) << 10, free=20 << 30,
                             temp=str(48000 + (n * 131) % 6000 + (back // 600 * 977 + n * 401) % 5000 + (16000 if n == 9 else 0))))
        (pool / "history" / (name + ".jsonl")).write_text("".join(json.dumps(row) + "\n" for row in rows))
        (pool / "enrolled" / (name + ".json")).write_text("{}")
        (pool / "seen" / (name + ".json")).write_text(json.dumps(dict(checked_in=now - silent.get(n, 20 + n % 60), boot="b%d" % n)))
        state = "offline" if n in silent else "held" if n in (5, 71) else "drained" if n == 33 else "pending" if n == 60 else "ready"
        members[name] = (state, rows[-1] if rows else {})
    (pool / "drain" / board_name(33)).write_text("maintenance\n")
    os.utime(pool / "drain" / board_name(33), (now - 187200,) * 2)
    return members


def cluster_x86(now):
    rows = [board_health.x86_host(name, dict(state=state, failed=failed), dict(now=now - 31), {int(now // 300) - n: dict(load_pct=[0, 1, 45 + n * 7 % 23 + (30 if 60 < n < 110 else 0)]) for n in range(288)}, now)
            for name, state, failed in (("x86-gangleri", "ready", []), ("x86-munin", "held", ["memory"]), ("x86-saga", "disabled", []))]
    return rows, None


def forward(port, method, address, body):
    """(status, body, type) from the chat service on 127.0.0.1:port; 502 when there is none."""
    none = 502, json.dumps(dict(error="No chat service.")).encode(), "application/json"
    if not port:
        return none
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=40)
    try:
        link.request(method, address, body or None, {"Content-Type": "application/json"})
        answer = link.getresponse()
        return answer.status, answer.read(), answer.getheader("Content-Type", "application/json").split(";")[0]
    except (OSError, http.client.HTTPException):
        return none
    finally:
        link.close()


def signed_in(port, local, chat=None):
    """The signed-in look: the page under /dispatch/watch/, sample answers under /dispatch/api/, and /dispatch/chat/
    forwarded to the chat service on the loopback port `chat`."""
    class Look(BaseHTTPRequestHandler):
        reply = server.Handler.reply
        log_message = server.Handler.log_message

        def do_GET(self):
            here = self.server.server_address[1]
            if self.headers.get("Host") not in ("127.0.0.1:%d" % here, "localhost:%d" % here):
                return self.reply(403, b"{}")
            sent = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 17))
            if self.path.startswith("/dispatch/api/"):
                found = SPAWN.get(self.path[len("/dispatch/api/"):])
                return self.reply(404 if found is None else 202 if self.command == "POST" else 200, json.dumps(found).encode())
            if self.path.startswith("/dispatch/chat/"):
                return self.reply(*forward(chat, self.command, self.path, sent))
            path = self.path[len("/dispatch/watch"):] if self.path.startswith("/dispatch/watch/") else ""
            caches = {"/api/status": local.cache, "/api/dispatch": local.dispatch, "/api/runs": local.runs, "/api/hosts": local.hosts_usage,
                      "/api/workloads": local.workloads, "/api/intake": local.intake, "/api/boards": local.boards}
            if path in caches:
                return self.reply(*caches[path].status())
            if server.BOARD_PATH.fullmatch(path):
                return self.reply(*server.board_series(server.BOARD_PATH.fullmatch(path).group(1)))
            if path not in server.ASSETS:
                return self.reply(404, b"{}")
            name, mime = server.ASSETS[path]
            self.reply(200, (server.HERE / name).read_bytes(), mime)
        do_POST = do_GET
    return ThreadingHTTPServer(("127.0.0.1", port), Look)


def main():
    parser = argparse.ArgumentParser(description="The tabs with sample data, for a look at the layout.")
    parser.add_argument("--port", default=8790, type=int, help="the open page; the signed-in look takes the next port")
    parser.add_argument("--chat", type=int, metavar="PORT", help="the loopback port of the chat service or its stand-in")
    options = parser.parse_args()
    port = options.port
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
        patch.object(server.manage, "state", return_value=cluster_boards(pool, time.time())).start()
        patch.object(board_health, "x86_part", cluster_x86).start()
        cluster_pool(pool, time.time())
        for target, name, value in ((general_job, "REGISTRY", workload_pool(Path(folder), pool, time.time())),
                                    (general_job, "WORKLOADS", Path(folder) / "workloads"), (workload_ledger, "POOL", pool),
                                    (general_job, "STORE", pool / "workloads" / "general"),
                                    (workload_view, "x86_power", lambda: ("off", None)),
                                    (workload_view.sources, "history", lambda *args: ({}, {}, None))):
            patch.object(target, name, value).start()
        patch.object(server, "snapshot", lambda real=server.snapshot: cluster_status(real())).start()
        with server.Viewer(port) as local, signed_in(port + 1, local, options.chat) as look:
            threading.Thread(target=local.serve_forever, daemon=True).start()
            for tab in ("cluster", "host", "tyr", "dispatch", "workloads"):
                print("%-10s open page http://127.0.0.1:%d/#%s   signed-in look http://127.0.0.1:%d/dispatch/watch/#%s"
                      % (tab, port, tab, port + 1, tab))
            print("Sample data only. Ctrl+C stops it.", flush=True)
            try:
                look.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
