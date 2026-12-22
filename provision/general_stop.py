"""Stop one general request's task on this board, for a first pass that interrupts a soak.

Closing the controller's ssh session does not stop a task: general.yml runs over pipelined ssh with no
tty, so the worker gets no hangup and runs on, holding the board's worker lock, to its own timeout. This
is streamed to the board as its own play (general_stop.yml) and signals the worker itself.

The worker of the request is found by its argv (general.yml: python3 -I -B - run TICKET ...). SIGINT
raises KeyboardInterrupt in it, which its `except Exception` does not catch: its `finally` kills the
task's process group, its temporary folder is removed, the board lock is freed and no receipt is written.
A worker that finished first has left its receipt, and nothing here touches it. A worker that ignores
SIGINT or outlives GRACE is killed. Then everything left of the task is killed: the worker's descendants
as they were before the signal, and any process whose folder, program or HOME/TMPDIR is in the request's
slot folder. Prints the counts as JSON; exits 1 when something is left. Safe to repeat.
"""
import json
import os
import re
import signal
import sys
import time

GRACE = 10          # Seconds a worker has to unwind after SIGINT.
SWEEP = 5           # Seconds the killed processes have to disappear.


def table():
    """{pid: (parent pid, start time)} of this user's live processes; a zombie is not live."""
    out = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % entry) as fp:
                stat = fp.read().rsplit(")", 1)[1].split()
            with open("/proc/%s/status" % entry) as fp:
                uid = int(re.search(r"^Uid:\s+(\d+)", fp.read(), re.M)[1])
        except (OSError, IndexError, TypeError):
            continue
        if uid == os.getuid() and stat[0] not in "ZX":
            out[int(entry)] = (int(stat[1]), int(stat[19]))
    return out


def raw(pid, name):
    try:
        with open("/proc/%d/%s" % (pid, name), "rb") as fp:
            return fp.read()
    except OSError:
        return b""


def is_worker(pid, token):
    args = raw(pid, "cmdline").split(b"\0")
    return args[1:4] == [b"-I", b"-B", b"-"] and args[4:6] == [b"run", token.encode()]


def in_slot(pid, token):
    part = ("/gb-general-" + token).encode() + b"/"
    for name in ("cwd", "exe"):
        try:
            if part in os.readlink("/proc/%d/%s" % (pid, name)).encode() + b"/":
                return True
        except OSError:
            pass
    return any(part in value + b"/" for value in raw(pid, "environ").split(b"\0")
               if value.startswith((b"HOME=", b"TMPDIR=")))


def descendants(roots, now):
    found, grew = set(roots), True
    while grew:
        more = {pid for pid, (parent, _) in now.items() if parent in found} - found
        found |= more
        grew = bool(more)
    return found - set(roots)


def send(pid, start, number):
    """Signal exactly the process seen: the descriptor is held while its start time is read again."""
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return
    try:
        if table().get(pid, (0, None))[1] == start:
            signal.pidfd_send_signal(fd, number)
    except OSError:
        pass
    finally:
        os.close(fd)


def ignores_sigint(pid):
    found = re.search(rb"^SigIgn:\s+([0-9a-f]+)", raw(pid, "status"), re.M)
    return bool(found) and bool(int(found[1], 16) >> (signal.SIGINT - 1) & 1)


def alive(seen):
    now = table()
    return {pid: start for pid, start in seen.items() if now.get(pid, (0, None))[1] == start}


def stop(token, grace=GRACE, sweep=SWEEP):
    now = table()
    workers = {pid: now[pid][1] for pid in now if is_worker(pid, token)}
    task = {pid: now[pid][1] for pid in descendants(workers, now)}
    for pid, start in workers.items():
        send(pid, start, signal.SIGKILL if ignores_sigint(pid) else signal.SIGINT)
    deadline = time.monotonic() + grace
    while alive(workers) and time.monotonic() < deadline:
        time.sleep(.05)
    # The worker before its task: a worker that saw its task killed would write a failed receipt.
    for pid, start in alive(workers).items():
        send(pid, start, signal.SIGKILL)
    stopped, deadline = len(workers), time.monotonic() + sweep
    while True:
        now = table()
        left = alive({**workers, **task})
        left.update({pid: now[pid][1] for pid in now if pid != os.getpid() and in_slot(pid, token)})
        if not left or time.monotonic() >= deadline:
            return dict(stopped=stopped, left=len(left))
        for pid, start in left.items():
            send(pid, start, signal.SIGKILL)
        stopped = max(stopped, 1)
        time.sleep(.05)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch("[0-9a-f]{32}", sys.argv[1]) or os.getuid() == 0:
        sys.exit("Invalid request")
    result = stop(sys.argv[1])
    print(json.dumps(result))
    sys.exit(1 if result["left"] else 0)
