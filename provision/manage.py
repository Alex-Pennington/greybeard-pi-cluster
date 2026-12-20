"""Operator interface and first-contact Ansible reconciliation."""
import argparse
import collections
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from inventory import POOL, ROOT, atomic, records
from native import native_check
from verify_batch import pilot

HERE = Path(__file__).resolve().parent
POLICY = ("apply.yml", "ansible.cfg", "inventory.py", "greybeard-checkin.service",
          "checkin.py", "batch_worker.py", "pilot_worker.py", "../cluster/rehearse.py")
PACKAGES = {
    "bluez": "5.82-1.1+rpt3",
    "libbluetooth3": "5.82-1.1+rpt3",
    "libtalloc2": "2:2.6.0+samba4.22.11+dfsg-0+deb13u3",
    "libwbclient0": "2:4.22.11+dfsg-0+deb13u3",
}


def policy():
    h = hashlib.sha256()
    for path in [HERE / p for p in POLICY] + [POOL / "known.json"]:
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def valid(rec, row, now):
    try:
        return (
            row["name"] == rec["name"] and row["mac"] == rec["mac"] and row["boot"]
            and row["model"].startswith("Raspberry Pi 4 Model B") and row["arch"] == "aarch64"
            and row["cpus"] == 4 and row["kib"] >= 800000 and row["available"] > 131072
            and row["swap"] == 0 and row["flags"] == "throttled=0x0"
            and 0 < int(row["temp"]) < 75000 and row["synced"] == "yes"
            and row["speed"] == "100" and row["duplex"] == "full" and row["carrier"] == "1"
            and row["worker"] == "inactive" and row["checkin"] == "active"
            and row["linger"] == "yes" and row["ready"] == "verified" and row["gpio"]
            and row["free"] > 2**30 and row["root"] > 20 * 2**30
            and row["cloud"] in ("done", "degraded-netplan-module")
            and row["code"] == pilot.build() and -30 <= now - row["now"] < 1000
            and all(row["versions"][pkg] == "install ok installed|arm64|" + ver
                    for pkg, ver in PACKAGES.items()))
    except (ValueError, KeyError, TypeError):
        return False


def roster():
    return {row["name"]: row for row in records(POOL / "enrolled")}


def state():
    now = time.time()
    desired = policy()
    result = {}
    for name, rec in roster().items():
        file = name + ".json"
        seen = read(POOL / "seen" / file)
        facts = read(POOL / "snapshots" / file)
        applied = read(POOL / "managed" / file)
        if not seen or now - seen["checked_in"] > 450 or seen["boot"] != facts.get("boot"):
            status = "offline"
        elif (POOL / "drain" / name).exists():
            status = "drained"
        elif applied.get("boot") != facts["boot"] or applied.get("policy") != desired:
            status = "pending"
        elif not valid(rec, facts, now):
            status = "held"
        else:
            status = "ready"
        result[name] = (status, facts)
    return result


def status():
    members = state()
    counts = collections.Counter(v[0] for v in members.values())
    cfg = read(POOL / "listener.json")
    return dict(expected=80, enrolled=len(members), missing=80-len(members),
                checked_in=len(members)-counts["offline"],
                **{k: counts[k] for k in ("ready", "pending", "held", "offline", "drained")},
                known_boot_warnings=sum(v.get("cloud") == "degraded-netplan-module"
                                        for _, v in members.values()),
                enrollment_window_open=bool(cfg.get("invitation") and time.time() < cfg["expires"]),
                released_policy=(read(POOL / "release").get("policy") == policy()))


@contextlib.contextmanager
def exclusive(name):
    with (POOL / (name + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def new_dir(label):
    return Path(tempfile.mkdtemp(prefix=label + "-", dir=POOL))


def play(what, names, folder, extra=()):
    if not names or not set(names) <= roster().keys() or len(names) != len(set(names)):
        raise ValueError("Require distinct enrolled workers")
    selected = folder / "selected"
    selected.write_text("\n".join(sorted(names)) + "\n")
    env = dict(os.environ, ANSIBLE_CONFIG=str(HERE / "ansible.cfg"),
               ANSIBLE_HOME=str(POOL / "ansible-home"),
               ANSIBLE_LOCAL_TEMP=str(POOL / "ansible-home/tmp"),
               ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0")
    env["PATH"] = str(POOL / "venv/bin") + os.pathsep + env["PATH"]
    cmd = [str(POOL / "venv/bin/ansible-playbook"), str(HERE / (what + ".yml")),
           "--limit", "@" + str(selected), "--forks", str(min(16, len(names))),
           "-e", "evidence_dir=" + str(folder), *extra]
    start = time.time()
    (folder / "start").write_text(str(start))
    with (folder / "log").open("wb") as log:
        child = subprocess.run(cmd, cwd=ROOT, env=env, stdout=log, stderr=log,
                               timeout=360 + 20 * len(names))
    (folder / "finish").write_text(str(time.time()))
    result = {}
    for line in (folder / "log").read_text(errors="replace").splitlines():
        m = re.match(r"^(gb-[a-f0-9]{12})\s+:\s+ok=", line)
        if m and m[1] in names:
            fields = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}
            if (fields.get("ok", 0) and fields.get("unreachable") == fields.get("failed") == 0
                    and not fields.get("ignored") and not fields.get("rescued")):
                result[m[1]] = fields["changed"]
    if child.returncode and len(result) == len(names):
        raise RuntimeError("Ansible returned inconsistent results")
    return result


def apply(names):
    if not names:
        return dict(configured=0, changed=0, failed=0)
    with exclusive("configure"):
        folder = new_dir("apply")
        before = {n: read(POOL / "seen" / (n + ".json")).get("boot") for n in names}
        version = policy()
        ok = play("apply", names, folder)
        if version != policy():
            raise ValueError("Policy changed during deployment")
        managed = POOL / "managed"
        managed.mkdir(mode=0o700, exist_ok=True)
        confirmed = {}
        for name, changes in ok.items():
            seen = read(POOL / "seen" / (name + ".json"))
            if seen and (not before[name] or seen["boot"] == before[name]):
                atomic(managed / (name + ".json"), json.dumps(
                    dict(boot=seen["boot"], policy=version, utc=time.time(), changed=changes)))
                confirmed[name] = changes
        result = dict(configured=len(confirmed), changed=sum(confirmed.values()),
                      failed=len(names) - len(confirmed))
        atomic(folder / "summary", json.dumps(result))
        atomic(POOL / "latest-apply", str(folder))
        return result


def audit(names):
    folder = new_dir("health")
    ok = play("verify", names, folder)
    current = roster()
    rows = {n: read(folder / (n + ".json")) for n in ok}
    for key in ("machine", "serial", "boot", "name", "card", "mac"):
        if len({row.get(key) for row in rows.values() if row.get(key)}) != len(rows):
            raise ValueError("Incomplete or repeated " + key)
    qualified = []
    for name, row in rows.items():
        anchor = read(POOL / "snapshots" / (name + ".json"))
        if valid(current[name], row, time.time()) and all(
                anchor.get(k) == row[k] for k in ("boot", "serial", "card", "machine")):
            qualified.append(name)
            # A verified fresh preflight can promote a just-booted worker immediately.
            if row["now"] >= anchor.get("now", 0):
                atomic(POOL / "snapshots" / (name + ".json"), json.dumps(row))
    atomic(POOL / "latest-health", str(folder))
    return folder, sorted(qualified)


def distributed_pilot(count):
    names = sorted(k for k, (s, _) in state().items() if s == "ready")[:count]
    if len(names) != count or not 1 <= count <= 64:
        raise ValueError("Insufficient healthy workers or more than 64 workers requested")
    with exclusive("workload"):
        evidence, admitted = audit(names)
        if admitted != names:
            raise ValueError("Preflight health or membership differs")
        folder = new_dir("pilot")
        (folder / "health").write_text(str(evidence))
        ok = play("pilot", names, folder, ("-e", "code_sha=" + pilot.build()))
        if sorted(ok) != names:
            raise ValueError("Incomplete run, see the private pilot directory")
        result = native_check(folder)
        atomic(POOL / f"latest-pilot-{count}", str(folder))
        return result


def reconcile():
    if read(POOL / "release").get("policy") != policy():
        return {"policy_update_required": True}
    pending = [n for n, (s, _) in state().items() if s == "pending"]
    # Give joining groups a turn even when an earlier board needs manual hardware repair.
    def priority(name):
        marker = POOL / "last-attempt" / name
        return marker.stat().st_mtime if marker.exists() else 0
    batch = sorted(pending, key=priority)[:16]
    if not batch:
        return apply([])
    (POOL / "last-attempt").mkdir(mode=0o700, exist_ok=True)
    for name in batch:
        (POOL / "last-attempt" / name).touch()
    result = apply(batch)
    if result["configured"]:
        _, qualified = audit(batch)
        result["qualified"] = len(qualified)
    return result


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "activate", "apply", "verify", "pilot",
                                           "watch", "reconcile", "submit", "recovery"))
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.action == "watch":
        while True:
            try:
                result = reconcile()
                if result.get("configured") or result.get("failed"):
                    print(json.dumps(result), flush=True)
                time.sleep(90 if result.get("failed") else 15)
            except (BlockingIOError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                print("Reconciliation deferred", type(exc).__name__, flush=True)
                time.sleep(60)
    if args.action == "status":
        result = status()
    elif args.action == "activate":
        atomic(POOL / "release", json.dumps(dict(policy=policy(), utc=time.time())))
        result = reconcile()
    elif args.action == "reconcile":
        result = reconcile()
    elif args.action == "apply":
        result = apply([n for n in roster() if not (POOL / "drain" / n).exists()])
    elif args.action == "verify":
        names = list(roster())
        _, qualified = audit(names)
        result = dict(qualified=len(qualified), failed=len(names)-len(qualified))
    elif args.action == "pilot":
        result = distributed_pilot(args.workers)
    else:
        from campaign import submit
        with exclusive("workload"):
            result = submit(state(), audit, recovery=args.action == "recovery")
    print(json.dumps(result, sort_keys=True))
    if result.get("failed") or result.get("policy_update_required"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
