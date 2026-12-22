"""The source of public feed version 7 (/api/feed7): counts, lanes, soaks, runs and workloads.

server.py calls snapshot(server) from feed7_snapshot(). Local files only, read-only. public_feed.project_v7
rebuilds every public object from an explicit key list and validates it; the rows made here hold only the
fields it reads, with times as Unix seconds. Each block is built on its own: a block that cannot be read is
None, never zero or empty.

A run is one primary or one soak pass with every restart or resubmission that continued it (server.group_runs).
The synthetic control is in no count, run, lane or soak row.
"""
import os
import sys
import time

RUN_ROWS, SOAK_ROWS, HISTORY_ROWS, WORKLOAD_ROWS = 20, 20, 20, 40  # the contract's list limits
LANE_PRIMARIES = 6
GROUPS = ("pi", "x86")
RUN_WORDS = ("running", "queued", "completed", "failed", "interrupted")
OPEN = ("running", "queued")
# The workload view's dispositions that are public. Not submitted, under review and retired are not.
WORKLOAD_STATUS = {"running": "running", "queued": "queued", "failed-awaiting-fix": "failed",
                   "blocked": "blocked", "completed": "completed"}
WORKLOAD_ORDER = ("running", "queued", "failed", "blocked", "completed")
UNIT = {"bases": "base_cases", "cases": "fixed_cases", "tasks": "tasks"}
AWAITING = "awaiting a completed primary"  # spool.soak_decision's reason


def attempt(name, build):
    """build(), or None with the block and the error class logged. Never the message: it may hold data."""
    try:
        return build()
    except Exception as error:  # noqa: BLE001  one block's failure never takes the others
        print("cluster-viewer: feed7 %s unavailable: %s" % (name, type(error).__name__), file=sys.stderr, flush=True)
        return None


class Source:
    """The request records and their runs, read once for every block."""

    def __init__(self, server):
        self.server = server
        self.group = {server.spool.ARM64: "pi", server.spool.X86: "x86"}

    def records(self):
        spool, out = self.server.spool, []
        for identifier in spool.ids():
            try:
                out.append(spool.get(identifier))
            except Exception:  # noqa: BLE001  one unreadable record leaves its run, never the feed
                pass
        return out

    def runs(self, records):
        """[{run fields}] for every run on record with a known status, controls included (kind "control")."""
        server = self.server
        names = {item.get("id"): item.get("workload") for item in records}
        links = []
        with server._link_lock:
            for item in records:
                try:
                    links.append(server.link_facts(item))
                except Exception as error:  # noqa: BLE001
                    links.append(server.unreadable_link(item.get("id"), type(error).__name__))
        out = []
        for run in server.group_runs(links):
            row, last = server.safe_row(run), run["links"][-1]
            if row["status"] not in RUN_WORDS or last["workload"] is None:
                continue
            kind = "control" if last["synthetic"] else run["kind"]
            # A completed general request may have completed with failed tasks: its result's accepted count
            # is what was checked, not the whole total that run_row shows.
            checked = last["completed"] if row["status"] == "completed" else row["cumulative"]
            workload = str(names.get(last["id"], last["workload"]))
            out.append(dict(
                kind=kind, link=last, workload=workload,
                pass_=row.get("soak_pass") if kind == "soak" else None, on=self.group.get(row["lane"]),
                issue=server.listed_issue(row["issue"]), title=self.title(workload),
                status=row["status"], checked=checked, total=row["total"] or None,
                unit=UNIT.get(row["unit"]), started=row["started"], finished=row["finished"],
                readable=last["error"] is None and "error" not in row))
        return out

    def title(self, workload):
        """A title the contract takes, for any workload name (public_feed.feed_title)."""
        import public_feed
        job = self.server.JOBS.get(workload)
        return public_feed.feed_title(workload, job[1] if job else None)


def run_fields(run):
    return dict(kind=run["kind"], pass_=run["pass_"], status=run["status"], checked=run["checked"],
                total=run["total"], unit=run["unit"], started=run["started"], finished=run["finished"])


def public_run(fields):
    out = dict(fields)
    out["pass"] = out.pop("pass_")
    return out


def counts_block(runs):
    out = {kind: dict.fromkeys(RUN_WORDS, 0) for kind in ("primary", "soak")}
    for run in runs:
        if run["kind"] in out:
            out[run["kind"]][run["status"]] += 1
    return out


def newest_first(run):
    if run["status"] in OPEN:
        return 0, OPEN.index(run["status"]), -(run["link"]["started"] or 0)
    return 1, 0, -(run["finished"] or run["started"] or 0)


def runs_block(runs):
    listed = sorted((r for r in runs if r["kind"] != "control"), key=newest_first)
    rows = [public_run(dict(run_fields(r), on=r["on"], issue=r["issue"], title=r["title"]))
            for r in listed if r["readable"]][:RUN_ROWS]
    if listed and not rows:
        raise ValueError("no run row can be read")
    return dict(total=len(listed), rows=rows)


def lane_block(server, group, runs, records, queue, now):
    """What runs now on one group of machines and what starts next."""
    mine = [r for r in runs if r["on"] == group and r["kind"] != "control"]

    def running(kind):
        """The running runs of one kind there, the one that started first ahead."""
        return sorted((r for r in mine if r["kind"] == kind and r["status"] == "running"),
                      key=lambda r: (r["started"] or now, str(r["link"]["id"])))

    def shown(run):
        # A running run that has to be sent and cannot be read fails the lane: leaving it out would
        # show less work than is running, or none.
        if not run["readable"]:
            raise ValueError("a running request cannot be read")
        out = dict(issue=run["issue"], title=run["title"], checked=run["checked"], total=run["total"],
                   unit=run["unit"], started=run["started"], per_hour=server.rate(run["link"], records, now)[2])
        if run["kind"] == "soak":
            out["pass"] = run["pass_"]
        return out

    table = server.priorities.table(server.spool.POOL)      # the order only; no priority leaves

    def turn(run):
        priority = table.get(run["workload"], server.priorities.DEFAULT) if run["link"]["general"] \
            else server.priorities.DEFAULT
        return priority, str(run["link"]["id"])
    waiting = sorted((r for r in mine if r["kind"] == "primary" and r["status"] == "queued"), key=turn)
    if waiting:
        upcoming = dict(kind="primary", issue=waiting[0]["issue"], title=waiting[0]["title"])
    else:
        if queue is None:
            raise ValueError("the soak queue cannot be read")
        row = next((r for r in queue[group] if r["turn"] == 1), None)
        upcoming = None if row is None else dict(kind="soak", issue=row["issue"], title=row["title"])
    primaries, soaks = running("primary"), running("soak")
    return dict(primaries=dict(total=len(primaries), rows=[shown(r) for r in primaries[:LANE_PRIMARIES]]),
                soak=shown(soaks[0]) if soaks else None, next=upcoming)


def soak_queue(source, records, runs):
    """{group: every public soak row, in queue order}. Uncut: the lanes and workloads read it too."""
    server, spool = source.server, source.server.spool
    queue = server.soak_queue(records, detail=True, entry_limit=None)
    if not queue["available"]:
        raise ValueError("soak queue unreadable")
    entries, problem = spool.soak_entries()
    if problem:
        # A bad approval file means no soak runs and none is listed; the queue is unknown, not empty.
        raise ValueError("soak approval file unreadable")
    registered = dict(server.general_job.REGISTRY.items())
    import workload_ledger
    ledger, problem = workload_ledger.load()
    if problem:
        raise ValueError("owner ledger unreadable")  # it says which workloads are retired
    submitted = {item.get("workload") for item in records}
    by_link = {r["link"]["id"]: r for r in runs if r["kind"] == "soak"}
    # soak_queue cuts a workload name to 80; match it back to the full name.
    full = {str(e.get("workload"))[:80]: str(e.get("workload")) for e in entries}
    out = {group: [] for group in GROUPS}
    for lane in queue["lanes"]:
        for row in lane["rows"]:
            name = full.get(row["workload"], row["workload"])
            passes = sorted((j for j in records if j.get("soak") and j.get("workload") == name),
                            key=lambda j: (j.get("created") or 0, j["id"]))
            if name not in registered or name not in submitted or ledger.get(name, {}).get("retired"):
                continue  # never submitted, or retired: not public
            words = [w for w in map(server.run_status, passes) if w in RUN_WORDS]
            live = next((j for j in passes if j.get("status") == "running" and j.get("paused") is not True), None)
            position = row["position"]
            turn = (0 if live is not None or position == "running" else 1 if position == "next"
                    else int(position) if position is not None else None)
            run = None if live is None else by_link.get(live["id"])
            progress = (None if run is None or not run["readable"] else
                        {key: run[key] for key in ("checked", "total", "unit")})
            out[source.group[lane["lane"]]].append(dict(
                workload=name, issue=row["issue"], title=source.title(name), turn=turn,
                needs_primary=turn is None and str(row["state"]).startswith(AWAITING),
                completed=words.count("completed"), history=words[-HISTORY_ROWS:], history_total=len(words),
                progress=progress))
    for rows in out.values():
        rows.sort(key=lambda r: (r["turn"] is None, r["turn"] or 0))  # stable: the queue's own order
    return out


def soaks_block(queue):
    if queue is None:
        raise ValueError("the soak queue cannot be read")
    return {group: dict(total=len(rows), rows=[{k: v for k, v in r.items() if k != "workload"}
                                               for r in rows[:SOAK_ROWS]]) for group, rows in queue.items()}


def workloads_block(source, view, records, runs, queue):
    """The public workloads. view is the Workloads tab's body; only the fields named here are read."""
    if queue is None:
        raise ValueError("the soak queue cannot be read")
    if any(view["problems"].values()):
        # A bad registry or owner ledger would hide work or show a retired workload again.
        raise ValueError("a workload source cannot be read")
    submitted = {item.get("workload") for item in records}
    newest, lanes = {}, {}
    for run in sorted(runs, key=lambda r: str(r["link"]["id"])):
        newest[run["workload"]] = run
        lanes.setdefault(run["workload"], set()).add(run["on"])
    soaks = {r["workload"]: {k: r[k] for k in ("completed", "turn", "needs_primary")}
             for rows in queue.values() for r in rows}
    counts = dict.fromkeys(WORKLOAD_ORDER, 0)
    rows = []
    for item in view["rows"]:
        name, status = item["workload"], WORKLOAD_STATUS.get(item["disposition"])
        if status is None or name not in submitted or item["kind"] == "unknown":
            continue
        on = lanes.get(name, set()) | {source.group.get(lane) for lane in item["lanes"]}
        on = [group for group in GROUPS if group in on]
        title = source.title(name)
        if not on:
            continue
        run = newest.get(name)
        if run is not None and not run["readable"]:
            continue
        latest = None
        if run is not None:
            fields = run_fields(run)
            if fields["kind"] == "control":
                fields["kind"] = "primary"  # the contract shows the control only here, as a primary
            latest = public_run(fields)
        counts[status] += 1
        rows.append(dict(issue=source.server.listed_issue(item["issue"]), pr=source.server.listed_issue(item["pr"]),
                         title=title, on=on, status=status, latest=latest, soak=soaks.get(name)))
    rows.sort(key=lambda r: (WORKLOAD_ORDER.index(r["status"]), r["title"]))
    return dict(total=len(rows), counts=counts, rows=rows[:WORKLOAD_ROWS])


def x86_source(server):
    """The viewer's x86 group, unavailable when an empty host list cannot be trusted.

    x86_hosts.records reads a missing folder, a file in its place and a folder it may not list as no
    hosts at all. Version 7 sends zeros only when the folder can be listed and holds no record."""
    group = server.x86_group()
    if group.get("available") is True and not group.get("hosts"):
        try:
            import x86
            names = os.listdir(x86.base() / "hosts")
        except OSError:
            return dict(available=False)
        if any(name.endswith(".json") for name in names):
            return dict(available=False)
    return group


def snapshot(server, now=None):
    """The /api/feed7 body. fleet and the open-request count are required; every other block may be None."""
    now = time.time() if now is None else now
    source = Source(server)
    records = source.records()
    runs = attempt("runs ledger", lambda: source.runs(records))
    queue = None if runs is None else attempt("soak queue", lambda: soak_queue(source, records, runs))

    def need_runs():
        if runs is None:
            raise ValueError("the runs cannot be read")
        return runs

    def view():
        import workload_view
        return workload_view.snapshot(server, now)

    upcoming = queue
    if queue is None and server.spool.soak_entries()[1]:
        upcoming = {group: [] for group in GROUPS}  # a bad approval file starts no soak: none is waiting
    lanes = {group: attempt("lanes." + group, lambda: lane_block(server, group, need_runs(), records, upcoming, now))
             for group in GROUPS}
    return dict(
        version=1, generated_at=int(now), stale=False, fleet=server.fleet(),
        open=sum(item.get("status") in OPEN for item in records),
        x86=x86_source(server),
        throughput=attempt("throughput", lambda: server.hourly_throughput(int(now))),
        counts=attempt("counts", lambda: counts_block(need_runs())),
        lanes=lanes,
        soaks=attempt("soaks", lambda: soaks_block(queue)),
        runs=attempt("runs", lambda: runs_block(need_runs())),
        workloads=attempt("workloads", lambda: workloads_block(source, view(), records, need_runs(), queue)))
