#!/usr/bin/env python3
"""Controller for one pinned station."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "local"
sys.path.insert(0, str(ROOT/"reference"))
import pilot


def rpc(action, arg=None):
    target, key, pins = (LOCAL/"station").read_text().splitlines()
    cmd = ["ssh", "-T", "-F", "/dev/null", "-i", key, "-oIdentitiesOnly=yes",
           "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oGlobalKnownHostsFile=/dev/null",
           "-oUserKnownHostsFile="+pins, "-oUpdateHostKeys=no", "-oConnectTimeout=10",
           target, "systemctl --user is-active --quiet greybeard.service &&",
           "python3 -B greybeard/station.py", action]
    if arg is not None:
        if not re.fullmatch(r"[1-4]|[0-9]{19}-[a-f0-9]{12}", str(arg)):
            raise ValueError("invalid argument")
        cmd.append(str(arg))
    return json.loads(subprocess.check_output(cmd, timeout=30))


def verify(data, name):
    manifest = data["manifest"]
    tasks = list(pilot.tasks())
    rows = data["rows"]
    if (data["state"]["id"] != name or data["state"]["state"] != "done" or
            manifest["tasks"] != tasks or manifest["code_sha256"] != pilot.build() or len(rows) != 64):
        raise ValueError("job or code mismatch")
    mid = pilot.digest(pilot.canonical(manifest))
    for task, row in zip(tasks, rows):
        if (row["manifest"] != mid or row["task"] != task or row["flags"] != ["throttled=0x0"]*2
                or type(row["errors"]) is not int or not 0 <= row["errors"] <= task["bits"]):
            raise ValueError("bad result")
    totals = []
    for i in range(0, 64, 16):
        p = pilot.expected(tasks[i])
        n = tasks[i]["bits"]*16
        e = sum(r["errors"] for r in rows[i:i+16])
        if abs(e-n*p) > 6*math.sqrt(n*p*(1-p)):
            raise ValueError("synthetic control failed")
        totals.append(e)
    return totals


def collect(name):
    data = rpc("fetch", name)
    totals = verify(data, name)
    path = LOCAL/(name+".json")
    with tempfile.NamedTemporaryFile(dir=LOCAL, mode="w", delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, path)
    print("Verified 64 tasks", totals, path)


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["submit","status","fetch","wait"])
    cli.add_argument("job", nargs="?")
    cli.add_argument("--workers", type=int, choices=range(1,5), default=4)
    cli.add_argument("--detach", action="store_true")
    args = cli.parse_args()
    name = args.job
    if args.action == "status":
        print(json.dumps(rpc("status", name), indent=2))
        return
    if args.action == "submit":
        name = rpc("submit", args.workers)
        print(name, flush=True)
        if args.detach:
            return
    if not name:
        cli.error("job id required")
    if args.action != "fetch":
        while True:
            state = rpc("status", name)["jobs"][0]
            print(state["state"], state["completed"], flush=True)
            if state["state"] == "done":
                break
            if state["state"] == "failed":
                raise SystemExit(state["reason"])
            time.sleep(3)
    collect(name)


if __name__ == "__main__":
    main()
