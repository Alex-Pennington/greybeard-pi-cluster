#!/usr/bin/env python3
"""The workload owner ledger: who owns each workload, on which host, and what blocks it.

An operator-maintained private file, local/controller/workloads.json (git-ignored with the rest of
local/). The viewer's Workloads tab shows it on each row; nothing else reads it. It is not a pin input:
no request fingerprint, CODE, PIN_FILES or WORKER_FILES reads this module or the file, so a note never
moves a pin or restarts anything.

    ./fleet workload note NAME [--owner-agent X] [--owner-host Y] [--kind claude|codex|human]
                               [--blocker TEXT [--blocker-date YYYY-MM-DD]] [--clear-blocker]
                               [--notes TEXT] [--issue N] [--pr N] [--retired TEXT] [--unretire]
    ./fleet workload forget NAME
    ./fleet workload list [--json]

Each write takes an exclusive lock, reads the file again, changes one entry and replaces the file
atomically (a temporary file in the same folder, flushed, then renamed), mode 0600.
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from inventory import POOL  # noqa: E402

FILE = "workloads.json"
VERSION = 1
MAX_BYTES = 256 * 1024     # a larger file is refused, not truncated
MAX_ENTRIES = 1000
KINDS = ("claude", "codex", "human")
# A workload name as general_job.NAME has it, or a special request kind such as the synthetic control.
NAME = re.compile(r"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*|[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._@:+-]{0,79}")   # an agent session or host name
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
TEXT_MAX = 300
FIELDS = ("owner_agent", "owner_host", "owner_kind", "blocker", "blocker_date", "notes", "issue", "pr",
          "retired", "retired_date", "updated")


class LedgerError(ValueError):
    """The ledger file or an argument is not valid. Nothing is written."""


def path(pool=None):
    return Path(pool or POOL) / FILE


def text(value, what):
    if not isinstance(value, str) or not 0 < len(value) <= TEXT_MAX or any(ord(c) < 32 for c in value):
        raise LedgerError("%s must be 1 to %d printable characters on one line" % (what, TEXT_MAX))
    return value


def label(value, what):
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        raise LedgerError("%s must be a name of 1 to 80 letters, digits, spaces or . _ @ : + -" % what)
    return value


def date(value, what):
    if not isinstance(value, str) or not DATE.fullmatch(value):
        raise LedgerError("%s must be YYYY-MM-DD" % what)
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise LedgerError("%s must be a real date" % what) from None
    return value


def number(value, what):
    if type(value) is not int or not 1 <= value <= 100000:
        raise LedgerError("%s must be an issue or pull request number" % what)
    return value


def kind(value, what):
    if value not in KINDS:
        raise LedgerError("%s must be one of %s" % (what, ", ".join(KINDS)))
    return value


def stamp(value, what):
    if type(value) is not int or not 0 < value < 4102444800:
        raise LedgerError("%s must be a UNIX time" % what)
    return value


CHECKS = dict(owner_agent=label, owner_host=label, owner_kind=kind, blocker=text, blocker_date=date, notes=text,
              issue=number, pr=number, retired=text, retired_date=date, updated=stamp)


def check_entry(name, entry):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise LedgerError("Not a workload name: %r" % (name,))
    if not isinstance(entry, dict) or not set(entry) <= set(FIELDS):
        raise LedgerError("Entry %s has unknown fields" % name)
    out = {key: CHECKS[key](entry[key], key) for key in FIELDS if key in entry}
    if "blocker_date" in out and "blocker" not in out:
        raise LedgerError("Entry %s has a blocker date and no blocker" % name)
    return out


def parse(raw):
    """{name: entry} from the file's bytes, or LedgerError. Strict: an unknown field is refused."""
    if len(raw) > MAX_BYTES:
        raise LedgerError("Ledger file is over %d bytes" % MAX_BYTES)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise LedgerError("Ledger file is not JSON") from None
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("workloads"), dict):
        raise LedgerError("Ledger file is not version %d with a workloads object" % VERSION)
    if len(data["workloads"]) > MAX_ENTRIES:
        raise LedgerError("Ledger has over %d entries" % MAX_ENTRIES)
    return {name: check_entry(name, entry) for name, entry in data["workloads"].items()}


def load(pool=None):
    """(entries, problem). No file is an empty ledger; a bad file is an empty ledger with its reason."""
    source = path(pool)
    try:
        if source.is_symlink():
            return {}, "workloads.json is a symlink"
        raw = source.read_bytes()
    except FileNotFoundError:
        return {}, None
    except OSError as error:
        return {}, "workloads.json cannot be read: " + type(error).__name__
    try:
        return parse(raw), None
    except LedgerError as error:
        return {}, str(error)


def dump(entries):
    return json.dumps(dict(version=VERSION, workloads=entries), indent=2, sort_keys=True) + "\n"


def write(entries, pool=None):
    target = path(pool)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".workloads-", suffix=".part", dir=target.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(dump(entries))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def locked(pool=None):
    lock = path(pool).with_name(FILE + ".lock")
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(lock, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def read_strict(pool=None):
    source = path(pool)
    if source.is_symlink():
        raise LedgerError("workloads.json is a symlink")
    try:
        return parse(source.read_bytes())
    except FileNotFoundError:
        return {}


def note(name, changes, clear=(), pool=None, now=None):
    """Set the given fields of one entry and drop the fields in clear. Returns the new entry."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise LedgerError("Not a workload name: %r" % (name,))
    with locked(pool):
        entries = read_strict(pool)
        entry = dict(entries.get(name, {}))
        for key in clear:
            entry.pop(key, None)
        entry.update(changes)
        entry["updated"] = int(now if now is not None else time.time())
        entries[name] = check_entry(name, entry)
        if len(entries) > MAX_ENTRIES:
            raise LedgerError("Ledger would have over %d entries" % MAX_ENTRIES)
        write(entries, pool)
        return entries[name]


def forget(name, pool=None):
    with locked(pool):
        entries = read_strict(pool)
        if name not in entries:
            raise LedgerError("No ledger entry for %s" % name)
        del entries[name]
        write(entries, pool)


def today():
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def owner_text(entry):
    agent, host = entry.get("owner_agent"), entry.get("owner_host")
    if agent and host:
        return agent + "@" + host
    return agent or ("@" + host if host else "")


def main(argv=None, out=sys.stdout, pool=None):
    parser = argparse.ArgumentParser(prog="fleet workload", description="The workload owner ledger.")
    sub = parser.add_subparsers(dest="command", required=True)
    n = sub.add_parser("note", help="set the owner, host, blocker or notes of one workload")
    n.add_argument("name")
    n.add_argument("--owner-agent")
    n.add_argument("--owner-host")
    n.add_argument("--kind", choices=KINDS)
    n.add_argument("--blocker")
    n.add_argument("--blocker-date", help="YYYY-MM-DD; default today (UTC) when --blocker is given")
    n.add_argument("--clear-blocker", action="store_true")
    n.add_argument("--notes")
    n.add_argument("--clear-notes", action="store_true")
    n.add_argument("--issue", type=int)
    n.add_argument("--pr", type=int)
    n.add_argument("--retired", metavar="REASON")
    n.add_argument("--unretire", action="store_true")
    f = sub.add_parser("forget", help="remove one workload's entry")
    f.add_argument("name")
    ls = sub.add_parser("list", help="show the ledger")
    ls.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            entries, problem = load(pool)
            if problem:
                raise LedgerError(problem)
            if args.json:
                out.write(dump(entries))
                return 0
            for name in sorted(entries):
                e = entries[name]
                line = [name, owner_text(e) or "-", e.get("owner_kind", "-")]
                if e.get("retired"):
                    line.append("retired " + e.get("retired_date", "") + ": " + e["retired"])
                if e.get("blocker"):
                    line.append("blocker " + e.get("blocker_date", "") + ": " + e["blocker"])
                if e.get("notes"):
                    line.append("notes: " + e["notes"])
                out.write("  ".join(line) + "\n")
            if not entries:
                out.write("No ledger entries.\n")
            return 0
        if args.command == "forget":
            forget(args.name, pool)
            out.write("Removed %s\n" % args.name)
            return 0
        if args.clear_blocker and (args.blocker or args.blocker_date):
            raise LedgerError("--clear-blocker cannot be given with --blocker or --blocker-date")
        if args.unretire and args.retired:
            raise LedgerError("--unretire cannot be given with --retired")
        if args.clear_notes and args.notes:
            raise LedgerError("--clear-notes cannot be given with --notes")
        changes, clear = {}, []
        for key, value in (("owner_agent", args.owner_agent), ("owner_host", args.owner_host),
                           ("owner_kind", args.kind), ("notes", args.notes), ("issue", args.issue),
                           ("pr", args.pr)):
            if value is not None:
                changes[key] = value
        if args.blocker is not None:
            changes.update(blocker=args.blocker, blocker_date=args.blocker_date or today())
        elif args.blocker_date is not None:
            changes["blocker_date"] = args.blocker_date
        if args.retired is not None:
            changes.update(retired=args.retired, retired_date=today())
        if args.clear_blocker:
            clear += ["blocker", "blocker_date"]
        if args.unretire:
            clear += ["retired", "retired_date"]
        if args.clear_notes:
            clear.append("notes")
        if not changes and not clear:
            raise LedgerError("Nothing to change: give at least one option")
        entry = note(args.name, changes, clear, pool)
        out.write(json.dumps({args.name: entry}, indent=2, sort_keys=True) + "\n")
        return 0
    except LedgerError as error:
        print("fleet workload: " + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
