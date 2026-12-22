"""Operator priorities (Alex, 2026-12-22): which primary runs first, and the soak priorities.

A lower number runs first, as with soak priorities. A general primary's priority is keyed by workload
name in priorities.json, so it follows the workload through a controller requeue (a new request ID,
the same workload) and a resubmission. Requests of equal priority keep the FIFO order, so with no file
the order is the FIFO. Priority only orders what starts next: it never stops a task, charges an attempt
or ends a request.

Soak priorities stay in soaks.json. A soak entry's pass history is keyed by a hash of the entry
(spool.nomination), so the first change of its priority records the value it was approved with in
`nomination_priority`: the hash stays the same, and a change neither restarts the entry's turn in the
round robin nor approves a halted entry again.

The manager reads; `./fleet priority` and the viewer's one POST route write. A file that is missing,
a link, oversized or malformed means every default. It never stops a lane.
"""
import argparse
import contextlib
import fcntl
import json
import os
import sys
import time

import general_job
from inventory import atomic

DEFAULT, LOWEST, HIGHEST = 100, 0, 999
FILE, SOAKS, LOG, LOCK = "priorities.json", "soaks.json", "priority-log.jsonl", "priority.lock"
MAX_BYTES = 1 << 16


class Refused(ValueError):
    """A change that is not made, with the reason in plain words."""


def valid(value):
    return type(value) is int and LOWEST <= value <= HIGHEST


def read(path):
    """The file's JSON object, {} when it does not exist, or None when it cannot be used."""
    if not path.exists() and not path.is_symlink():
        return {}
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def table(pool):
    """{workload: priority} as set. An entry that is not a valid priority is left out."""
    data = read(pool / FILE)
    rows = data.get("priorities") if data else None
    if not isinstance(rows, dict):
        return {}
    return {name: value for name, value in rows.items() if valid(value)}


def effective(rows, item):
    """The priority in force for a request record. Only a general primary can have one set."""
    if item.get("soak") or item.get("runner") != "general":
        return DEFAULT
    return rows.get(item.get("workload"), DEFAULT)


def order(pool, items):
    """The requests in the order they run: priority, then the order given (FIFO)."""
    rows = table(pool)
    return sorted(items, key=lambda item: effective(rows, item))


def registered(workload):
    try:
        names = dict(general_job.REGISTRY.items())
    except general_job.RegistryError:
        raise Refused("The workload registry cannot be read") from None
    if not isinstance(workload, str) or workload not in names:
        raise Refused("That workload is not registered")


def check(workload, value):
    registered(workload)
    if not valid(value):
        raise Refused("Priority must be a whole number from %d to %d" % (LOWEST, HIGHEST))


@contextlib.contextmanager
def locked(pool):
    """One writer at a time: the CLI and the viewer are separate processes."""
    with (pool / LOCK).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def log(pool, kind, workload, old, new, via):
    line = dict(utc=time.time(), kind=kind, workload=workload, old=old, new=new, via=via)
    with (pool / LOG).open("a") as out:
        out.write(json.dumps(line, sort_keys=True) + "\n")


def set_primary(pool, workload, value, via):
    check(workload, value)
    with locked(pool):
        data = read(pool / FILE)
        if data is None or not isinstance(data.get("priorities", {}), dict):
            raise Refused("priorities.json is malformed, so every primary is at the default. "
                          "Fix or remove the file, then set the priority again")
        rows = data.get("priorities", {})
        old = rows.get(workload) if valid(rows.get(workload)) else DEFAULT
        if value == DEFAULT:
            rows.pop(workload, None)
        else:
            rows[workload] = value
        atomic(pool / FILE, json.dumps(dict(data, priorities=rows), indent=2, sort_keys=True))
        if old != value:
            log(pool, "primary", workload, old, value, via)
    return dict(kind="primary", workload=workload, priority=value, previous=old)


def set_soak(pool, workload, value, via):
    """Change the priority of every soaks.json entry of a workload, and nothing else in them."""
    check(workload, value)
    with locked(pool):
        data = read(pool / SOAKS)
        if not data or not isinstance(data.get("soaks"), list):
            raise Refused("soaks.json is missing or is not a valid approval file")
        mine = [e for e in data["soaks"] if isinstance(e, dict) and e.get("workload") == workload]
        if not mine:
            raise Refused("That workload has no soak entry")
        if any(type(e.get("priority")) is not int for e in mine):
            raise Refused("The soak entry has no whole-number priority; fix soaks.json by hand")
        old = mine[0]["priority"]
        if all(e["priority"] == value for e in mine):
            return dict(kind="soak", workload=workload, priority=value, previous=old)
        for entry in mine:
            approved = entry.get("nomination_priority", entry["priority"])
            entry["priority"] = value
            if value == approved:
                entry.pop("nomination_priority", None)
            else:
                entry["nomination_priority"] = approved
        atomic(pool / SOAKS, json.dumps(data, indent=2))
        log(pool, "soak", workload, old, value, via)
    return dict(kind="soak", workload=workload, priority=value, previous=old)


def listing(pool):
    """What `./fleet priority` shows: unfinished general primaries in running order, then soak entries."""
    import spool
    rows = table(pool)
    queue = [i for i in spool.unfinished() if i.get("runner") == "general" and not i.get("soak")]
    entries, problem = spool.soak_entries()
    out = dict(default=DEFAULT,
               primaries=[dict(workload=i["workload"], request=i["id"], status=i["status"],
                               priority=effective(rows, i)) for i in order(pool, queue)],
               soaks=[dict(workload=e.get("workload"), priority=e.get("priority")) for e in entries],
               set=rows)
    if read(pool / FILE) is None:
        out["problem"] = "priorities.json is malformed: every primary is at the default"
    if problem:
        out["soak_problem"] = problem
    return out


def main(argv=None):
    import spool
    parser = argparse.ArgumentParser(prog="fleet priority",
                                     description="List or set priorities. A lower number runs first.")
    parser.add_argument("workload", nargs="?", help="Registered workload (project/job-name)")
    parser.add_argument("value", nargs="?", type=int, help="%d to %d; primaries default to %d"
                        % (LOWEST, HIGHEST, DEFAULT))
    parser.add_argument("--soak", action="store_true", help="Set the workload's soak priority in soaks.json")
    args = parser.parse_args(argv)
    if args.workload is None:
        if args.soak:
            parser.error("--soak takes a workload and a value")
        result = listing(spool.POOL)
    else:
        if args.value is None:
            parser.error("Give the priority to set")
        try:
            result = (set_soak if args.soak else set_primary)(spool.POOL, args.workload, args.value, "cli")
        except Refused as error:
            raise SystemExit(str(error)) from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
