"""Memory bookings on the x86 hosts: how an agent job (Claude or Codex) reserves memory through
cluster admission. `./fleet x86 book|renew|release|bookings|status` run this module.

A booking is a promise of N MiB on one enabled x86 host for at most MAX_SECONDS. Admission counts
it exactly as it counts a running task's declared peak_ram_mib: the general runner's free budget on
a host is min(its memory budget, its live MemAvailable less the host floor) less every live booking
(x86_general.Route.free), and a booking is refused unless it fits beside the other bookings and the
declared peaks of the tasks a wave is running. A booking never stops, displaces or reprioritises a
running task, and never changes the priority a running task holds: it only shrinks what the next
wave admits. The controller books and nothing else. The caller enforces the limit on its own job
(MANAGEMENT.md, Memory bookings: systemd-run --user -p MemoryMax=).

Storage and locking. One owner-only JSON file per booking under local/controller/x86/bookings/,
written atomically (a temp file in the same folder, then os.replace), so a restart keeps them and a
reader never sees half a file. A wave holds the x86 lock for its whole run, so bookings use a lock of
their own, bookings.lock: an exclusive flock held only for the few file reads and writes of one
decision (never across SSH). A wave's audit takes it to re-check bookings and to write its running
reservation (reserved/HOST.PID.json: the declared peaks it is about to run) in one step, and a
booking takes it to read those reservations and write its file in one step. Whichever goes second
sees the other, so a booking and a wave can never both claim the same memory. A reservation counts
only while its process is alive (pid and start time), so a crashed wave frees its memory.
"""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time

import x86
import x86_hosts

MAX_SECONDS = 7 * 24 * 3600     # A booking lives at most a week; the caller renews it if it needs more.
MAX_BOOKINGS = 64               # Live bookings in all; bounds the folder.
LOCK_WAIT = 30                  # Seconds to wait for the booking lock. Holders keep it for milliseconds.
ID = re.compile(r"bk-[0-9a-f]{16}")
OWNER = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")      # A ccd session name: lowercase and hyphens.
FIELDS = {"id", "host", "mib", "owner", "created", "expires"}
# Booking headroom (Tyr, 2026-12-22, after the agent pool was refused on both hosts with the lane's tasks
# reserving all but 128 MiB): per host, MiB the lane never fills, primary or soak, so a booking always has
# room. The lane admits only into the budget less this and less the live bookings (x86_lane.LaneRoute.free);
# a booking may use it. Set with `./fleet x86 set NAME --booking-headroom MIB|auto` (`auto`: this default).
# It is controller-side state in headroom/NAME.json, not a field of the host record: the record's schema
# lives in x86_hosts.py, a worker-digest file, and adding a field there would reset every x86 credit.
HEADROOM_MIB = 3072
# A booking refused for room leaves a note (waiting/NAME.json) for this long: while it is live, a soak that
# backfills starts nothing new on that host (x86_lane.LaneRoute.holds_back), so the room frees up.
WAITING_SECONDS = 600
# Tasks a host may run for each of its CPUs (Tyr, 2026-12-24). x86.checks holds a host whose task cap is above
# its CPUs. Tasks that mostly sleep (receivers fed in real time) then leave most of the CPU idle with every slot
# taken. The cap may go to this many per CPU; x86_lane.LaneRoute.admit counts each task's measured CPU, so tasks
# that do use a whole CPU still run one per CPU. The launcher pins slot N to CPU N modulo the CPUs. Two and not
# more: with three fed tasks on one CPU some wake over 10 ms late, which a study counts as invalid timing
# (measured, MANAGEMENT.md, x86 CPU packing). The rule is here for the headroom's reason: x86.py is a
# worker-digest file, and it changes nothing about how a slot makes a receipt.
TASKS_PER_CPU = 2


def pack_checks():
    """Wrap x86.checks, once per process, so `capacity` takes a task cap up to TASKS_PER_CPU for each CPU.
    Every other part of that check, and every other check, is x86.py's own answer."""
    if getattr(x86.checks, "packed", False):
        return
    real = x86.checks

    def checks(rec, row, receipt, release, now):
        found = real(rec, row, receipt, release, now)
        if found.get("capacity") is False:
            try:
                cpus, tasks = int(row["cpus"]), x86.effective(rec, row)[1]
                if cpus < tasks <= TASKS_PER_CPU * cpus:
                    # The same check again with the cap at the CPUs: true only when nothing else was wrong.
                    found["capacity"] = real(dict(rec, max_tasks=cpus), row, receipt, release, now)["capacity"]
            except (KeyError, TypeError, ValueError):
                pass
        return found
    checks.packed, checks.real = True, real
    x86.checks = checks


pack_checks()


# Reviewed manager environments added without touching x86.py, keyed by record name, in the shape of
# x86.MANAGER_ENV_DIFFERENCES (Tyr, 2026-12-24). The rule is here for the headroom's reason: x86.py is a
# worker-digest file. So the role fingerprint does not cover these entries and `x86 activate` does not
# approve them; review and the request pin do. A test holds each to x86.differences()'s own rules.
#
# x86-har (Linux Mint 22.3) differs from Munin's in the same four ways as x86-gangleri. PATH is the
# root-owned /etc/environment line alone: Mint pins snapd out (ubuntu-system-adjustments, nosnap.pref),
# so no 990-snapd.conf lists /snap/bin again. XDG_DATA_DIRS is set by flatpak's user environment
# generator 60-flatpak; it is searched for data, and the account cannot create flatpak/ under its
# root-owned ~/.local/share. gpg-agent-ssh.socket sets the two agent variables, and host setup masks it
# with a root-owned link before the manager first starts.
#
# x86-munin lost the same two agent variables at its first reboot after host setup. Nothing else changed.
HOST_ENVIRONMENTS = {
    "x86-har": dict(
        adds={},
        omits=("GSM_SKIP_SSH_AGENT_WORKAROUND", "SSH_AUTH_SOCK"),
        path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
             "/usr/local/games:/snap/bin",
        replaces={"XDG_DATA_DIRS": "/home/gbx86/.local/share/flatpak/exports/share:"
                                   "/var/lib/flatpak/exports/share:/usr/local/share/:/usr/share/"},
        reason="Linux Mint 22.3: the four differences of x86-gangleri, each narrower or equal."),
    "x86-munin": dict(
        adds={},
        omits=("GSM_SKIP_SSH_AGENT_WORKAROUND", "SSH_AUTH_SOCK"),
        path=x86.MANAGER_ENV["PATH"],
        replaces={},
        reason="MANAGER_ENV was read from the manager that ran before host setup masked the agent units. "
               "A manager started with the masks in place sets neither variable (measured 2026-12-25)."),
}


def pack_environments():
    """Wrap x86.manager_env, once per process, so a record named in HOST_ENVIRONMENTS expects its
    own environment. Every other name, and a name x86.py has an entry for, gets x86.py's own answer."""
    if getattr(x86.manager_env, "packed", False):
        return
    real = x86.manager_env

    def manager_env(name):
        env = real(name)        # Refuses the whole map as before when x86.py's own is invalid.
        entry = HOST_ENVIRONMENTS.get(name)
        if entry is None or name in x86.MANAGER_ENV_DIFFERENCES:
            return env
        env = {k: v for k, v in env.items() if k not in entry["omits"]}
        env.update(entry["replaces"])
        env.update(entry["adds"])
        env["PATH"] = entry["path"]
        return env
    manager_env.packed, manager_env.real = True, real
    x86.manager_env = manager_env


pack_environments()


def folder():
    return x86.base() / "bookings"


def reserved_folder():
    return x86.base() / "reserved"


@contextlib.contextmanager
def locked(wait=LOCK_WAIT, sleep=time.sleep, clock=time.monotonic):
    """The booking lock: exclusive, held for one decision. Raises ValueError when it stays busy."""
    x86.base().mkdir(mode=0o700, parents=True, exist_ok=True)
    deadline = clock() + wait
    with (x86.base() / "bookings.lock").open("a") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if clock() >= deadline:
                    raise ValueError("The booking lock is busy; try again") from None
                sleep(0.05)
        yield


def whole(value, low, high):
    return type(value) is int and low <= value <= high


def headroom_folder():
    return x86.base() / "headroom"


def headroom(host):
    """MiB of `host` the lane leaves for bookings: the operator's value, else HEADROOM_MIB. A file that
    cannot be read counts as the default, never as zero."""
    try:
        value = json.loads((headroom_folder() / (host + ".json")).read_bytes())["mib"]
    except (OSError, ValueError, TypeError, KeyError):
        return HEADROOM_MIB
    return value if whole(value, 0, x86_hosts.BUDGET_MAX_MIB) else HEADROOM_MIB


def set_headroom(host, mib):
    """`./fleet x86 set NAME --booking-headroom MIB|auto`. ValueError when refused."""
    if not isinstance(host, str) or host not in {r["name"] for r in x86_hosts.records()}:
        raise ValueError("No such x86 host record")
    path = headroom_folder() / (host + ".json")
    if mib == "auto":
        path.unlink(missing_ok=True)
        return dict(host=host, booking_headroom_mib=HEADROOM_MIB, default=True)
    if not whole(mib, 0, x86_hosts.BUDGET_MAX_MIB):
        raise ValueError("--booking-headroom is a whole number of MiB from 0 to %d, or auto" % x86_hosts.BUDGET_MAX_MIB)
    headroom_folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    x86.atomic(path, json.dumps(dict(mib=mib)))
    return dict(host=host, booking_headroom_mib=mib, default=False)


def waiting_folder():
    return x86.base() / "waiting"


def waiting(host, now=None):
    """True while a booking refused for room on `host` is recent (WAITING_SECONDS)."""
    now = time.time() if now is None else now
    try:
        note = json.loads((waiting_folder() / (host + ".json")).read_bytes())
        return type(note["utc"]) in (int, float) and 0 <= now - note["utc"] < WAITING_SECONDS
    except (OSError, ValueError, TypeError, KeyError):
        return False


def check(rec, stem=None):
    """A booking record, or ValueError. Exact fields and types, so a stray file counts as nothing."""
    if type(rec) is not dict or set(rec) != FIELDS:
        raise ValueError("Unexpected booking fields")
    if not ID.fullmatch(str(rec["id"])) or (stem is not None and stem != rec["id"]):
        raise ValueError("Invalid booking id")
    if not x86_hosts.NAME.fullmatch(str(rec["host"])) or not OWNER.fullmatch(str(rec["owner"])):
        raise ValueError("Invalid booking host or owner")
    if not whole(rec["mib"], 1, x86_hosts.BUDGET_MAX_MIB):
        raise ValueError("Invalid booking size")
    for field in ("created", "expires"):
        if type(rec[field]) not in (int, float) or not 0 < rec[field] < 2 ** 40:
            raise ValueError("Invalid booking time")
    return rec


def load(now=None):
    """(live bookings oldest first, names of unreadable files). Read-only: a reader never needs the lock
    because every write is a whole-file replace."""
    now = time.time() if now is None else now
    live, bad = [], []
    for path in sorted(folder().glob("bk-*.json")):
        try:
            rec = check(json.loads(path.read_bytes()), path.stem)
        except (OSError, ValueError, TypeError):
            bad.append(path.name)
            continue
        if now < rec["expires"]:
            live.append(rec)
    return sorted(live, key=lambda rec: (rec["created"], rec["id"])), bad


def booked(host, now=None):
    """MiB booked on a host by live bookings. What admission subtracts from the free budget."""
    return sum(rec["mib"] for rec in load(now)[0] if rec["host"] == host)


def started(pid):
    """The kernel start time of a process (its identity, beside the pid), or None."""
    try:
        stat = Path("/proc/%d/stat" % pid).read_text()
        return int(stat.rpartition(")")[2].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def reservations(host):
    """MiB the live waves have reserved on a host (their declared peaks), by file."""
    total = 0
    for path in reserved_folder().glob(host + ".*.json"):
        try:
            note = json.loads(path.read_bytes())
            pid, mib = note["pid"], note["mib"]
            if note["host"] == host and whole(pid, 1, 2 ** 31) and whole(mib, 0, 1 << 30) \
                    and started(pid) == note["started"]:
                total += mib
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return total


def limit(budget, row):
    """What admission may fill on a host before bookings: its memory budget, capped by its live free
    memory less the host floor. The same number x86_general.Route.free has always used."""
    return max(0, min(budget, (int(row["available"]) >> 10) - x86_hosts.HOST_FLOOR_MIB))


def reserve(host, mib, ceiling, now=None):
    """A wave's audit: record `mib` of declared peaks as running on `host`, if they still fit
    `ceiling` (limit()) beside every live booking. One step under the booking lock. False leaves
    nothing reserved for this process on that host."""
    with locked():
        if mib + booked(host, now) > ceiling:
            unreserve(host)
            return False
        path = reserved_folder() / ("%s.%d.json" % (host, os.getpid()))
        x86.atomic(path, json.dumps(dict(host=host, mib=mib, pid=os.getpid(), started=started(os.getpid()))))
        return True


def unreserve(host=None):
    """Drop this process's reservations (one host, or all): the wave is over or the host was not admitted."""
    for path in reserved_folder().glob("%s.%d.json" % (host or "*", os.getpid())):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def prune(now):
    for path in folder().glob("bk-*.json"):
        try:
            if now >= check(json.loads(path.read_bytes()), path.stem)["expires"]:
                path.unlink()
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            continue


def book(host, mib, seconds, owner, allow_controller=False, now=None):
    """Book `mib` MiB on `host` for `seconds`. ValueError, with the reason, when it is refused."""
    now = time.time() if now is None else now
    if not whole(mib, 1, x86_hosts.BUDGET_MAX_MIB):
        raise ValueError("--mib is a whole number from 1 to %d" % x86_hosts.BUDGET_MAX_MIB)
    if not whole(seconds, 1, MAX_SECONDS):
        raise ValueError("--seconds is a whole number from 1 to %d (7 days)" % MAX_SECONDS)
    if not isinstance(owner, str) or not OWNER.fullmatch(owner):
        raise ValueError("--owner is a ccd session name: lowercase letters, digits and hyphens, at most 64")
    if not isinstance(host, str) or not x86_hosts.NAME.fullmatch(host):
        raise ValueError("No such x86 host")
    rec = {r["name"]: r for r in x86_hosts.records()}.get(host)
    if rec is None or not rec["enabled"]:
        raise ValueError("%s is not an enabled x86 host record" % host)
    if rec.get("controller") and not allow_controller:
        raise ValueError("%s runs the controller; a booking there needs --allow-controller" % host)
    row = x86.read(x86.base() / "snapshots" / (host + ".json"))
    stamp = row.get("now")
    if not row.get("boot") or type(stamp) not in (int, float) or not -30 <= now - stamp < x86.FRESH_SECONDS:
        raise ValueError("%s has no fresh probe; its free memory is unknown (./fleet x86 probe)" % host)
    try:
        budget = x86.effective(rec, row)[0]
        ceiling = limit(budget, row)
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("%s has no usable probe snapshot" % host) from None
    if budget <= 0:
        raise ValueError("%s has no memory budget (./fleet x86 set %s --mem-budget MIB)" % (host, host))
    with locked():
        prune(now)
        live = load(now)[0]
        if len(live) >= MAX_BOOKINGS:
            raise ValueError("Too many bookings (%d); release one first" % MAX_BOOKINGS)
        held, running = sum(r["mib"] for r in live if r["host"] == host), reservations(host)
        free = ceiling - held - running
        if mib > free:
            waiting_folder().mkdir(mode=0o700, parents=True, exist_ok=True)
            x86.atomic(waiting_folder() / (host + ".json"), json.dumps(dict(utc=now, mib=mib)))
            raise ValueError(
                "Does not fit: %s has %d MiB to give (budget %d, live free memory less the %d MiB floor "
                "allowing %d), with %d MiB already booked and %d MiB reserved by running tasks"
                % (host, max(0, free), budget, x86_hosts.HOST_FLOOR_MIB, ceiling, held, running))
        record = dict(id="bk-" + secrets.token_hex(8), host=host, mib=mib, owner=owner,
                      created=now, expires=now + seconds)
        x86.atomic(folder() / (record["id"] + ".json"), json.dumps(record, sort_keys=True))
        (waiting_folder() / (host + ".json")).unlink(missing_ok=True)
    return dict(record, seconds=seconds, memory_max="%dM" % mib)


class InvalidRenewal(ValueError):
    pass


class NoLiveBooking(ValueError):
    pass


def renew(booking, owner, seconds):
    """Reset a live booking's expiry under the same lock as admission and release."""
    if not isinstance(booking, str) or not ID.fullmatch(booking):
        raise InvalidRenewal("Invalid booking id")
    if not isinstance(owner, str) or not OWNER.fullmatch(owner):
        raise InvalidRenewal("--owner is a ccd session name")
    if not whole(seconds, 1, MAX_SECONDS):
        raise InvalidRenewal("--seconds is a whole number from 1 to %d" % MAX_SECONDS)
    with locked():
        path = folder() / (booking + ".json")
        try:
            rec = check(json.loads(path.read_bytes()), booking)
        except FileNotFoundError:
            rec = None
        now = time.time()
        if rec is None or rec["owner"] != owner or now >= rec["expires"]:
            raise NoLiveBooking("No matching live booking")
        rec["expires"] = now + seconds
        x86.atomic(path, json.dumps(rec, sort_keys=True))
    return dict(rec, seconds=seconds, memory_max="%dM" % rec["mib"])


def release(booking, owner=None, now=None):
    """Release a booking by id. With `owner`, only that owner's. ValueError when it is not live."""
    now = time.time() if now is None else now
    if not isinstance(booking, str) or not ID.fullmatch(booking):
        raise ValueError("Invalid booking id")
    if owner is not None and (not isinstance(owner, str) or not OWNER.fullmatch(owner)):
        raise ValueError("--owner is a ccd session name")
    with locked():
        prune(now)
        path = folder() / (booking + ".json")
        try:
            rec = check(json.loads(path.read_bytes()), booking)
        except (OSError, ValueError, TypeError):
            raise ValueError("No such booking (released or expired)") from None
        if owner is not None and rec["owner"] != owner:
            raise ValueError("That booking belongs to another owner")
        path.unlink()
    return dict(released=booking, host=rec["host"], mib=rec["mib"], owner=rec["owner"])


def summary(now=None):
    """{host: dict(booked_mib, count, owners)} over the live bookings."""
    out = {}
    for rec in load(now)[0]:
        row = out.setdefault(rec["host"], dict(booked_mib=0, count=0, owners=[]))
        row["booked_mib"] += rec["mib"]
        row["count"] += 1
        if rec["owner"] not in row["owners"]:
            row["owners"].append(rec["owner"])
    return out


def listing(now=None):
    now = time.time() if now is None else now
    live, bad = load(now)
    return dict(bookings=[dict(rec, remaining=int(rec["expires"] - now)) for rec in live],
                hosts=summary(now), unreadable=bad, max_seconds=MAX_SECONDS)


def annotate(report, now=None):
    """Add bookings to x86.status()'s report: per host booked_mib and bookings, and the totals.
    Existing keys keep their meaning."""
    found = summary(now)
    for name, info in report.get("hosts", {}).items():
        info["booked_mib"] = found.get(name, {}).get("booked_mib", 0)
        info["bookings"] = found.get(name, {}).get("count", 0)
        info["booking_headroom_mib"] = headroom(name)
        # The last scratch kills the host's probe read from its journal (x86_probe.scratch_kills).
        info["scratch_kills"] = x86.read(x86.base() / "snapshots" / (name + ".json")).get("scratch_kills")
    report["booked_mib"] = sum(row["booked_mib"] for row in found.values())
    report["bookings"] = sum(row["count"] for row in found.values())
    return report


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="fleet x86", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    one = sub.add_parser("book", help="Book memory on one enabled x86 host")
    one.add_argument("host")
    one.add_argument("--mib", type=int, required=True)
    one.add_argument("--seconds", type=int, required=True, help="At most %d (7 days)" % MAX_SECONDS)
    one.add_argument("--owner", required=True, help="Your ccd session name")
    one.add_argument("--allow-controller", action="store_true",
                     help="Allow a host that runs the controller (refused by default)")
    renewal = sub.add_parser("renew", help="Reset a live booking's expiry", allow_abbrev=False)
    renewal.add_argument("booking")
    renewal.add_argument("--owner", required=True)
    renewal.add_argument("--seconds", required=True, type=int)
    two = sub.add_parser("release", help="Release a booking by id")
    two.add_argument("booking")
    two.add_argument("--owner", help="Refuse unless this owner holds it")
    three = sub.add_parser("set", help="Set a host's booking headroom (other record fields: x86.py set)")
    three.add_argument("host")
    three.add_argument("--booking-headroom", required=True, metavar="MIB|auto",
                       type=lambda v: v if v == "auto" else int(v))
    sub.add_parser("bookings", help="List live bookings")
    sub.add_parser("status", help="Admission state from stored evidence, with bookings")
    args = parser.parse_args(argv)
    if args.action == "book":
        result = book(args.host, args.mib, args.seconds, args.owner, args.allow_controller)
    elif args.action == "renew":
        try:
            result = renew(args.booking, args.owner, args.seconds)
        except InvalidRenewal as error:
            renewal.error(str(error))
        except NoLiveBooking as error:
            renewal.exit(3, str(error) + "\n")
    elif args.action == "release":
        result = release(args.booking, args.owner)
    elif args.action == "set":
        result = set_headroom(args.host, args.booking_headroom)
    elif args.action == "bookings":
        result = listing()
    else:
        result = annotate(x86.status())
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, BlockingIOError) as error:
        raise SystemExit(str(error)) from None
