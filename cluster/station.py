"""Single-node FIFO for the fixed pilot workload. Runs on the Pi."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import pilot
from station_check import sample

BASE = Path(__file__).resolve().parent
JOBS = BASE / "jobs"


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def read(path):
    return json.loads(path.read_bytes())


def job(name):
    if not re.fullmatch(r"[0-9]{19}-[a-f0-9]{12}", name):
        raise ValueError("invalid job id")
    return JOBS / name


def submit(workers):
    if type(workers) is not int or workers not in range(1, 5):
        raise ValueError("workers must be 1..4")
    if shutil.disk_usage(JOBS).free < 1024**3:
        raise RuntimeError("less than 1 GiB free")
    folder = job(f"{time.time_ns()}-{uuid.uuid4().hex[:12]}")
    with tempfile.TemporaryDirectory(dir=BASE) as stage:
        tmp = Path(stage) / "new"
        pilot.main(["init", str(tmp)])
        save(tmp / "state", dict(id=folder.name, workers=workers, state="queued"))
        tmp.rename(folder)
    return folder.name


def info(folder):
    state = read(folder / "state")
    state["completed"] = len(list(folder.glob("[0-9]*.json")))
    return state


def execute(folder):
    state = read(folder / "state")
    state.update(state="running", started=time.time())
    save(folder / "state", state)
    active = []
    try:
        pending = [i for i in reversed(range(64)) if not (folder/f"{i}.json").exists()]
        start = time.monotonic()
        next_check = start
        while pending or active:
            now = time.monotonic()
            if now - start > 300:
                raise RuntimeError("timeout")
            if now >= next_check:
                temp, mem = sample()
                state["peak_C"] = max(state.get("peak_C", 0), temp)
                state["min_KiB"] = min(state.get("min_KiB", mem), mem)
                next_check = now + 1
            for p in active[:]:
                if p.poll() is not None:
                    if p.returncode:
                        raise RuntimeError("worker failed")
                    active.remove(p)
            while pending and len(active) < state["workers"]:
                active.append(subprocess.Popen([sys.executable, "-B", str(BASE/"pilot.py"),
                                                "run", str(folder), str(pending.pop())]))
            time.sleep(.04)
        sample()
        with contextlib.redirect_stdout(io.StringIO()):
            pilot.main(["check", str(folder)])
        if any(read(folder/f"{i}.json")["flags"] != ["throttled=0x0"]*2 for i in range(64)):
            raise RuntimeError("worker telemetry")
        state.update(state="done")
    except Exception as exc:
        state.update(state="failed", reason=str(exc)[:180])
    finally:
        for p in active:
            if p.poll() is None:
                p.kill()
            p.wait()
    state.update(finished=time.time())
    save(folder / "state", state)


def queue():
    return sorted(p for p in JOBS.iterdir() if (p/"state").is_file())


def serve():
    with open(BASE/"lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            for folder in queue():
                if read(folder/"state")["state"] in ("queued", "running"):
                    execute(folder)
                    break
            else:
                time.sleep(2)


def command(action, *args):
    if action == "serve":
        serve()
    elif action == "submit":
        return submit(int(args[0]))
    elif action == "status":
        temp, mem = sample()
        return dict(temp_C=temp, available_KiB=mem,
                    jobs=[info(job(args[0]))] if args else [info(p) for p in queue()])
    elif action == "fetch":
        folder = job(args[0])
        if info(folder)["state"] != "done":
            raise ValueError("incomplete")
        return dict(state=info(folder), manifest=read(folder/"manifest.json"),
                    rows=[read(folder/f"{i}.json") for i in range(64)])
    else:
        raise ValueError("unsupported action")


if __name__ == "__main__":
    os.umask(0o077)
    JOBS.mkdir(exist_ok=True)
    print(json.dumps(command(*sys.argv[1:])))
