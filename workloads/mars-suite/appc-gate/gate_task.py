#!/usr/bin/env python3
"""One task of an Appendix C gate job: simulation points, or receiver timings. Standard library only.

    /usr/bin/python3 -I gate_task.py --task-id ID --seed N --attempt-dir DIR --work-dir DIR

A simulation item is one `appc_sim --records` run; its point line (stdout) and every record line (stderr) are kept as
printed. A timing item writes one signal with `appc_tx --channel` and decodes it with the `appc_rx` command line;
only appc_rx is measured, with wait4: user + system CPU, wall time and peak resident memory. Items run one after
another, and at most one program runs at a time.
Written to the attempt directory: result.json and receipt.sha256.
Exit 0: every item ran, whatever was decoded. Any other exit: no result.
"""
import argparse, json, os, platform, resource, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))
import appc_gate_lib as G

BIN = {name: f"build/{name}" for name in ("appc_sim", "appc_tx", "appc_rx")}


def need(ok, what):
    if not ok:
        raise RuntimeError(what)


def run(name, args, work):
    """(stdout, stderr, cost) of one program; cost is that process's own, from wait4."""
    floor = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    with open(work / "out", "w+b") as out, open(work / "err", "w+b") as err:
        began = time.monotonic()
        p = subprocess.Popen([str(ROOT / BIN[name]), *args], cwd=work, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        _, status, use = os.wait4(p.pid, 0)
        wall = time.monotonic() - began
        p.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0), err.seek(0)
        text, diag = out.read().decode(), err.read().decode()
    need(p.returncode == 0, f"{name} exit {p.returncode}: {diag[-300:]} {text[-300:]}")
    return text, diag, dict(cpu_s=round(use.ru_utime + use.ru_stime, 3), wall_s=round(wall, 3),
                            peak_kib=int(use.ru_maxrss), floor_kib=int(floor))


def sim(item, work):
    text, diag, cost = run("appc_sim", G.sim_argv(item), work)
    lines = text.splitlines()
    need(len(lines) == 1 and lines[0].startswith('{"mode"'), "appc_sim printed no point line")
    need(all(line.startswith('{"rec":1,') for line in diag.splitlines()), f"appc_sim said: {diag[-300:]}")
    return dict(item=item, point=lines[0], records=diag, **cost)


def timing(item, work):
    wav = work / "signal.wav"
    wav.unlink(missing_ok=True)
    tx, _, _ = run("appc_tx", ["--mode", item["mode"], "--out", str(wav), "--random", str(G.payload_bytes(item)),
                               "--seed", str(item["seed"]), "--chseed", str(item["seed"]), "--channel",
                               item["channel"], "--snr", str(item["snr"]), "--out-rate", str(G.OUT_RATE)], work)
    audio = G.sha(wav.read_bytes())
    text, _, cost = run("appc_rx", ["signal.wav"], work)
    wav.unlink()
    return dict(item=item, tx=tx.strip(), audio_sha256=audio, rx=text, **cost)


def host():
    def text(p):
        try:
            return Path(p).read_text()
        except OSError:
            return ""
    cpu = [l.split(":", 1)[1].strip() for l in text("/proc/cpuinfo").splitlines() if l.startswith(("model name", "Model"))]
    model = text("/proc/device-tree/model").strip("\0\n ") or (cpu[0] if cpu else "")
    return dict(machine=platform.machine(), model=model[:80], python=platform.python_version())


def main(argv):
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--attempt-dir", "--work-dir"):
        p.add_argument(name, required=True)
    p.add_argument("--seed", required=True, type=int)
    a = p.parse_args(argv)
    raw = (ROOT / "plan.json").read_bytes()
    plan = json.loads(raw)
    need(a.task_id in plan, "unknown task")
    task = plan[a.task_id]
    need(G.task_seed(task) == a.seed, "task seed")
    attempt, work = Path(a.attempt_dir).resolve(), Path(a.work_dir).resolve() / "case"
    work.mkdir(parents=True)
    began = time.monotonic()
    rows = [(timing if "seconds" in item else sim)(item, work) for item in task["items"]]
    result = dict(schema=G.SCHEMA, task_id=a.task_id, seed=a.seed, modem_commit=(ROOT / "modem_commit.txt").read_text().strip(),
                  plan_sha256=G.sha(raw), binaries={k: G.sha((ROOT / v).read_bytes()) for k, v in BIN.items()},
                  items=rows, host=host(),
                  # this process's peak plus the largest program's: never both at once more than that
                  peak_bound_kib=int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss + max(r["peak_kib"] for r in rows)),
                  task_wall_s=round(time.monotonic() - began, 1))
    data = G.encode(result)
    (attempt / "result.json").write_bytes(data)
    (attempt / "receipt.sha256").write_text(G.sha(data) + "\n")
    print(json.dumps(dict(task_id=a.task_id, items=len(rows), wall_s=result["task_wall_s"])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
