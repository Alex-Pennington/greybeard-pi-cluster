"""One stable recipe per task. Exit 0 includes valid scientific misses."""

import json
import os
import platform
import resource
import sys
import time
import traceback
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "pylib"), str(HERE / "conformance")]
for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[name] = "1"

from plan import KAT, PINS, encode, payload, require, sha
from parts import public_task
from score import evaluate, executable


def environment(lock):
    target = lock["arch"]
    cpu, minor, elf = {"x86_64": ("x86_64", 12, 62), "arm64": ("aarch64", 13, 183)}[target]
    require(
        sys.platform == "linux"
        and platform.machine() == cpu
        and sys.byteorder == "little"
        and sys.implementation.name == "cpython"
        and sys.version_info[:2] == (3, minor),
        "OS, machine or Python ABI",
    )
    require(
        lock["pin"] == PINS["modem"]["commit"] and lock["numpy"] == PINS["numpy"][target], "source pin"
    )
    require(
        lock["observer"] == PINS["modem"]["observer"]
        and lock["experiment"] == PINS["modem"]["experiment"],
        "experiment pin",
    )
    require(lock["lane"] == "public" and "provider" not in lock, "public package")
    for name, digest in (lock["files"] | lock["runtime"]).items():
        data = (HERE / name).read_bytes()
        require(sha(data) == digest, "bundle member " + name)
        if name.startswith("bin/"):
            require(
                data[:6] == b"\x7fELF\x02\x01" and int.from_bytes(data[18:20], "little") == elf, "ELF"
            )
    import numpy as np

    require(
        np.__version__ == "2.2.6" and Path(np.__file__).resolve().is_relative_to(HERE / "pylib"),
        "unbundled NumPy",
    )
    model = {}
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            k, _, val = line.partition(":")
            if k.strip() in ("model name", "CPU part", "CPU implementer", "flags", "Features"):
                model[k.strip()] = val.strip()
    except OSError:
        pass
    return dict(
        machine=cpu,
        os="linux",
        cpu=model,
        python=platform.python_version(),
        kernel=platform.release(),
        numpy=np.__version__,
        libc=os.confstr("CS_GNU_LIBC_VERSION"),
    )


def one(r, work, pcm, p, v):
    """A short-lived harness process isolates receiver state and child RSS counters."""
    path = work / "reading.json"
    if path.exists():
        path.unlink()
    started = time.monotonic()
    child = os.fork()
    if not child:
        try:
            import receivers

            with receivers.technique(v):
                if p == "MF":
                    data = receivers.mf(work, v == "stock")
                elif p == "ML":
                    data = receivers.ml(work, pcm, v == "stock")
                elif p in ("KF", "KL"):
                    data = receivers.kg(work, r["mode"].startswith("75"), r["panel"] == "L", p == "KL")
                else:
                    raise ValueError("unknown public profile")
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            data["cost"] = dict(
                child_cpu_s=usage.ru_utime + usage.ru_stime,
                child_peak_kib=usage.ru_maxrss,
                wall_s=time.monotonic() - started,
            )
            path.write_bytes(encode(data))
        except BaseException:
            traceback.print_exc()
            os._exit(2)
        os._exit(0)
    _, status = os.waitpid(child, 0)
    require(status == 0 and path.is_file(), f"{p}/{v} receiver or harness failed")
    return json.loads(path.read_bytes())


def task(task_id, seed, attempt, scratch):
    lock_bytes = (HERE / "lock.json").read_bytes()
    lock = json.loads(lock_bytes)
    env = environment(lock)
    r, pairs = public_task(task_id, seed, HERE)
    if "frozen" in lock and task_id != KAT:
        require(r["id"] in lock["frozen"], "undeclared fixed input")
    msg = payload(r)
    lane = lock["lane"]
    require(lane == "public" and "provider" not in lock, "wrong lane")
    work = Path(scratch).resolve() / "case"
    work.mkdir()
    # Keep the runner's isolated environment intact. All case paths are explicit.
    import render

    file, pcm, meta = render.master(r, msg, work, lock.get("frozen", {}).get(r["id"]))
    inputs = render.adapters(file, pcm, {p for p, _ in pairs}, work)
    # Commit the case input digests before launching a receiver. The controller
    # compares independent receipts across architectures and reference lanes.
    identity = dict(
        schema=1,
        task=task_id,
        seed=r["seed"],
        replay_id=r["replay_id"],
        panel=r["panel"],
        arch=lock["arch"],
        lane=lane,
        source=lock["pin"],
        lock=sha(lock_bytes),
        case=sha(encode(r)),
        runtime=env,
        master=meta,
        inputs=inputs,
    )
    evidence = Path(attempt).resolve()
    head = encode(identity)
    (evidence / "input.json").write_bytes(head)
    rows = []
    for p, v in pairs:
        obs = one(r, work, pcm, p, v)
        record = dict(
            profile=p,
            variant=v,
            binary=lock["files"]["bin/" + executable(p, v)],
            input=inputs[p],
            header=sha(head),
            data=obs,
        )
        record["score"] = evaluate(p, v, obs, msg, r, meta["frames"])
        rows.append(encode(record))
    require(sha(file.read_bytes()) == meta["wav"], "receiver changed master")
    if "MF" in inputs:
        require(sha((work / "iq.cf32").read_bytes()) == inputs["MF"], "receiver changed IQ")
    data = b"".join(rows)
    require(len(data) + len(head) < 7 << 20, "oversized observations")
    (evidence / "observations.jsonl").write_bytes(data)
    (evidence / "receipt.sha256").write_text(sha(head + data) + "\n")


if __name__ == "__main__":
    task(*sys.argv[1:])
