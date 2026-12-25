"""One task: render the study's master for one input, then one receiver process per observation.

Exit 0 covers every scientific result, a failed or timed-out receiver included: it is recorded as
that observation's outcome and the others still run. The task ends with a non-zero status only
when the bundle, the host, the input or the qualification is wrong.
"""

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

import candidate
import upgrade
from up_score import brief, outcome
from upgrade import KAT, PINS, encode, require, sha

BUDGET_S = 2400     # no receiver starts later than this into a task; one receiver has at most 900 s


def environment(lock):
    target = lock["arch"]
    cpu, minor, elf = {"x86_64": ("x86_64", 12, 62), "arm64": ("aarch64", 13, 183)}[target]
    require(sys.platform == "linux" and platform.machine() == cpu and sys.byteorder == "little"
            and sys.implementation.name == "cpython" and sys.version_info[:2] == (3, minor),
            "OS, machine or Python ABI")
    require(lock["design"] == PINS["design"] and lock["candidate"] == PINS["candidate"]["commit"]
            and lock["lane"] in upgrade.LANES, "upgrade pin")
    for name, digest in (lock["files"] | lock["runtime"]).items():
        data = (HERE / name).read_bytes()
        require(sha(data) == digest, "bundle member " + name)
        if name.startswith("bin/"):
            require(data[:6] == b"\x7fELF\x02\x01" and int.from_bytes(data[18:20], "little") == elf, "ELF")
    return dict(machine=cpu, os="linux", cpu=cpu_model(), board=board(), python=platform.python_version(),
                kernel=platform.release(), numpy=numpy_version(), libc=os.confstr("CS_GNU_LIBC_VERSION"))


def numpy_version():
    """Called only in a child. The task's own process never imports NumPy: it stays small while
    the receivers run, and the cluster's ceiling is the summed resident memory of the process tree."""
    import numpy as np

    require(np.__version__ == "2.2.6" and Path(np.__file__).resolve().is_relative_to(HERE / "pylib"),
            "unbundled NumPy")
    return np.__version__


def child(job, work, name):
    """Run job() in a forked child and return what it wrote, as JSON. A failure is the child's."""
    path = work / name
    if path.exists():
        path.unlink()
    pid = os.fork()
    if not pid:
        try:
            path.write_bytes(encode(job()))
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    _, status = os.waitpid(pid, 0)
    require(status == 0 and path.is_file(), "the " + name.partition(".")[0] + " step failed")
    return json.loads(path.read_bytes())


def rendered(row, msg, work, profiles, reference_fixture):
    """The master and the receiver inputs, made in a child. The PCM goes through a file."""
    import render

    file, pcm, meta = render.master(row, msg, work)
    inputs = render.adapters(file, pcm, profiles, work)
    if reference_fixture:
        tx = work / "emit"
        tx.mkdir()
        _, _, check = render.master(dict(row, tx="brain"), msg, tx)
        require(check.get("native_tx_sha256") == reference_fixture, "reference transmitter fixture")
        meta["tx_control"] = {k: check.get(k) for k in ("native_tx_sha256", "native_tx_frames", "native_tx_hz")}
    (work / "master.pcm").write_bytes(pcm)
    return dict(file=file.name, meta=meta, inputs=inputs)


def cpu_model():
    model = {}
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            k, _, val = line.partition(":")
            if k.strip() in ("model name", "CPU part", "CPU implementer", "Model"):
                model[k.strip()] = val.strip()
    except OSError:
        pass
    return model


def board():
    """The board model a Pi reports, for the per-board cost tables. None elsewhere."""
    try:
        text = Path("/proc/device-tree/model").read_bytes().rstrip(b"\0").decode("ascii", "replace")
        return brief(text)[:64]
    except OSError:
        return None


def observe(row, work, pcm, p, arm):
    """Raw evidence of one receiver, or {"failed": why}. Each runs under a short-lived child that
    holds the receiver's state and the resource counters of its children."""
    path = work / "reading.json"
    if path.exists():
        path.unlink()
    started = time.monotonic()
    child = os.fork()
    if not child:
        try:
            if p in candidate.PROFILES:
                data = candidate.receive(p, arm, work, pcm)
                usage = resource.getrusage(resource.RUSAGE_CHILDREN)
                data["cost"] = dict(child_cpu_s=usage.ru_utime + usage.ru_stime,
                                    child_peak_kib=usage.ru_maxrss, wall_s=time.monotonic() - started)
            else:
                import worker as study     # the bundle's own harness: KG7HF, and Brain in its lane

                data = study.one(row, work, pcm, p, "stock")
            path.write_bytes(encode(data))
        except BaseException as error:
            traceback.print_exc()
            try:
                path.write_bytes(encode(dict(failed=brief(f"{type(error).__name__}: {error}"),
                                             wall_s=round(time.monotonic() - started, 3))))
            except BaseException:
                pass
            os._exit(0)
        os._exit(0)
    _, status = os.waitpid(child, 0)
    if status != 0 or not path.is_file():
        return dict(failed=f"harness status {status}", wall_s=round(time.monotonic() - started, 3))
    return json.loads(path.read_bytes())


def task(task_id, seed, attempt, scratch):
    began = time.monotonic()
    lock_bytes = (HERE / "lock.json").read_bytes()
    lock = json.loads(lock_bytes)
    lane = lock["lane"]
    row, pairs = upgrade.task(task_id, seed, lane, HERE, lock["arch"])
    msg = upgrade.payload(row, HERE)
    work = Path(scratch).resolve() / "case"
    work.mkdir()
    os.environ["TMPDIR"] = os.environ["HOME"] = str(work)
    env = child(lambda: environment(lock), work, "runtime.json")
    fixture = None
    if task_id == KAT and lane == "reference":
        fixture = json.loads((HERE / "pins.json").read_text())["brain_reference"]["fixture_native_tx"]
    made = child(lambda: rendered(row, msg, work, {p for p, _ in pairs}, fixture), work, "render.json")
    file, meta, inputs = work / made["file"], made["meta"], made["inputs"]
    pcm = (work / "master.pcm").read_bytes()
    require(sha(pcm) == meta["pcm"], "master PCM")
    identity = dict(schema=1, design=PINS["design"], task=task_id, seed=row["seed"], replay_id=row["replay_id"],
                    panel=row["panel"], groups=upgrade.groups(row), arch=lock["arch"], lane=lane,
                    candidate=lock["candidate"], lock=sha(lock_bytes), case=sha(encode(row)), runtime=env,
                    master=meta, inputs=inputs)
    evidence = Path(attempt).resolve()
    head = encode(identity)
    (evidence / "input.json").write_bytes(head)
    rows, produced = [], False
    for p, arm in pairs:
        if time.monotonic() - began > BUDGET_S:
            data = dict(skipped=f"task time budget of {BUDGET_S} s")
        else:
            data = observe(row, work, pcm, p, arm)
        record = dict(profile=p, arm=arm, binary=lock["files"]["bin/" + candidate.executable(p, arm)],
                      input=inputs[p], header=sha(head), data=data)
        record["outcome"] = outcome(p, arm, data, msg, row, meta["frames"])
        produced = produced or record["outcome"]["status"] in ("scored", "unscored")
        rows.append(encode(record))
    require(produced, "no receiver produced evidence")
    require(sha(file.read_bytes()) == meta["wav"], "receiver changed master")
    if "MF" in inputs:
        require(sha((work / "iq.cf32").read_bytes()) == inputs["MF"], "receiver changed IQ")
    data = b"".join(rows)
    require(len(data) + len(head) < 7 << 20, "oversized observations")
    (evidence / "observations.jsonl").write_bytes(data)
    (evidence / "receipt.sha256").write_text(sha(head + data) + "\n")


if __name__ == "__main__":
    task(*sys.argv[1:])
