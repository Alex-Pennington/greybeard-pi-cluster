#!/usr/bin/env python3
"""Time one live MIL-STD-188-110 receiver on one synthetic signal. Standard library only (NumPy is in pylib/).

    /usr/bin/python3 -I timing_task.py --task-id ID --row ROW --channel clean|poor --seconds S --seed N
                                       --guard-mib M --attempt-dir DIR --work-dir DIR

It runs the unmodified conformance/run_line.py with `--rx-path stream` in this process: known data, the modem's
transmitter, the channel simulator, then the receiver the stations use, fed 48 kHz PCM as fast as it reads
(m110_lan --rx-fast, appc_rx --stream-48k, m110d_rx --stream). `clean` is the runner's zero-impairment pre-check,
`poor` the row's own table channel and SNR.

Only the receiver process is measured. Every child of the runner is started through subprocess.Popen, so this script
notes the start of each receiver and reaps it with wait4, whose resource usage is that process's alone:
  cpu_s       user + system processor seconds of the receiver
  wall_s      from its start to its end. The program that feeds it shares the one CPU of a slot, so wall_s holds
              the feeding too; cpu_s does not.
  peak_mib    its peak resident memory. ru_maxrss of a new process starts at the resident size of the process that
              started it (`floor_mib`), so it is exact only above that floor. Where /proc shows the receiver (a Pi
              board, CI) VmHWM is sampled too and is used instead; it has no such floor.
Written to the attempt directory: timing.json (the measurement), records/ (the runner's own record) and console.log.
Exit 0: a completed measurement, whatever the receiver decoded, also when it ran out of memory. Exit 2: no
measurement (the signal could not be made, or the receiver never started).
"""
import argparse, contextlib, hashlib, json, os, platform, resource, subprocess, sys, threading, time
sys.dont_write_bytecode = True                        # the bundle can be mounted read-only
from pathlib import Path

try:
    ROOT = Path(__file__).resolve().parent
except NameError:                                     # a runner that execs the source without __file__
    ROOT = Path(sys.argv[0]).resolve().parent
SCHEMA = "receiver-timing/1"
# receiver program -> (the flag that marks its live mode, its path in the bundle)
RECEIVERS = {"m110_lan": ("--rx-fast", "build/bM/bin/m110_lan"), "appc_rx": ("--stream-48k", "build/dsp/appc_rx"),
             "m110d_rx": ("--stream", "build/bM/bin/m110d_rx")}
RUNS, REAPED = [], {}
_wait4, _Popen = os.wait4, subprocess.Popen


def _waitpid(pid, options):
    pid, status, usage = _wait4(pid, options)
    if pid:
        REAPED[pid] = (time.monotonic(), status, usage)
    return pid, status


def receiver_of(args):
    """The receiver program this argv starts in its live mode, or None."""
    if isinstance(args, (str, bytes, os.PathLike)):
        return None
    words = [os.fsdecode(a) for a in args]
    name = os.path.basename(words[0])
    return name if name in RECEIVERS and RECEIVERS[name][0] in words else None


def sample(pid, run, stop):
    """Follow VmHWM and VmPeak of the receiver while /proc shows it (it does not in a confined x86 slot)."""
    while not stop.wait(0.05):
        try:
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith(("VmHWM:", "VmPeak:")):
                    key = "vmhwm_kib" if line.startswith("VmHWM") else "vmpeak_kib"
                    run[key] = max(run[key] or 0, int(line.split()[1]))
        except (OSError, ValueError):
            return


class Popen(_Popen):
    def __init__(self, args, *rest, **kw):
        name = receiver_of(args)
        floor, start = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, time.monotonic()
        super().__init__(args, *rest, **kw)
        if name:
            run = dict(tool=name, args=[os.fsdecode(a) for a in args][1:], pid=self.pid, start=start, floor_kib=floor,
                       vmhwm_kib=None, vmpeak_kib=None, stop=threading.Event())
            RUNS.append(run)
            threading.Thread(target=sample, args=(self.pid, run, run["stop"]), daemon=True).start()

    def _internal_poll(self, _deadstate=None):
        """subprocess's own poll() step, through _waitpid. Python 3.12 binds the original call at import."""
        if self.returncode is None and self._waitpid_lock.acquire(False):
            try:
                if self.returncode is None:
                    pid, status = _waitpid(self.pid, os.WNOHANG)
                    if pid == self.pid:
                        self._handle_exitstatus(status)
            except ChildProcessError:
                self.returncode = 0 if _deadstate is None else _deadstate
            finally:
                self._waitpid_lock.release()
        return self.returncode


def finished(run):
    """One receiver run as plain numbers, or None when it was never reaped."""
    run["stop"].set()
    if run["pid"] not in REAPED:
        return None
    end, status, usage = REAPED[run["pid"]]
    if run["vmhwm_kib"] and usage.ru_maxrss <= run["floor_kib"]:
        peak, source = run["vmhwm_kib"], "vmhwm"
    elif usage.ru_maxrss > run["floor_kib"]:
        peak, source = usage.ru_maxrss, "maxrss"
    else:
        peak, source = usage.ru_maxrss, "upper-bound"
    return dict(tool=run["tool"], exit=os.waitstatus_to_exitcode(status), cpu_s=round(usage.ru_utime + usage.ru_stime, 3),
                wall_s=round(end - run["start"], 3), peak_mib=round(peak / 1024, 1), peak_source=source,
                floor_mib=round(run["floor_kib"] / 1024, 1),
                vmpeak_mib=round(run["vmpeak_kib"] / 1024, 1) if run["vmpeak_kib"] else None)


def text(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def host():
    cpu = [l.split(":", 1)[1].strip() for l in text("/proc/cpuinfo").splitlines() if l.startswith(("model name", "Model"))]
    model = text("/proc/device-tree/model").strip("\0\n ") or (cpu[0] if cpu else "")
    return dict(machine=platform.machine(), model=model[:80], cores=os.cpu_count(), python=platform.python_version())


def load():
    words = text("/proc/loadavg").split()
    return float(words[0]) if words else None


def main(argv):
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--row", "--attempt-dir", "--work-dir"):
        p.add_argument(name, required=True)
    p.add_argument("--channel", required=True, choices=("clean", "poor"))
    for name in ("--seconds", "--seed", "--guard-mib"):
        p.add_argument(name, required=True, type=int)
    a = p.parse_args(argv)
    attempt, work = Path(a.attempt_dir).resolve(), Path(a.work_dir).resolve()
    for d in (attempt / "records", work / "work", work / "scratch"):
        d.mkdir(parents=True, exist_ok=True)
    commit = text(ROOT / "modem_commit.txt").strip()
    os.waitpid, subprocess.Popen = _waitpid, Popen              # before the runner is imported
    sys.path[:0] = [str(ROOT / "conformance"), str(ROOT / "pylib")]
    import run_line
    args = [a.row, "--build", str(ROOT / "build"), "--out", str(attempt / "records"), "--work", str(work / "work"),
            "--scratch", str(work / "scratch"), "--max-rss-mb", str(a.guard_mib), "--data-seed", str(a.seed),
            "--chan-seed", str(a.seed), "--modem-commit", commit, "--no-git-metadata", "--rx-path", "stream",
            "--seconds", str(a.seconds)] + (["--precheck", "zero"] if a.channel == "clean" else [])
    before, began = load(), time.monotonic()
    with open(attempt / "console.log", "w") as log, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        try:
            code = run_line.main(args)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 2
    runs = [r for r in map(finished, RUNS) if r]
    records = sorted((attempt / "records").glob("*.json"))
    record = json.loads(records[0].read_text()) if len(records) == 1 else None
    if not runs or (record is None and all(r["exit"] == 0 for r in runs)):
        print(f"no measurement: runner exit {code}, {len(runs)} receiver runs, {len(records)} records", file=sys.stderr)
        print(text(attempt / "console.log")[-4000:], file=sys.stderr)
        return 2
    tool = runs[-1]["tool"]
    result = dict(schema=SCHEMA, task_id=a.task_id, row=a.row, channel=a.channel, seconds=a.seconds, seed=a.seed,
                  modem_commit=commit, receiver=tool,
                  receiver_sha256=hashlib.sha256((ROOT / RECEIVERS[tool][1]).read_bytes()).hexdigest(),
                  outcome="decoded" if record else "receiver-failed", runner_exit=code, guard_mib=a.guard_mib,
                  receiver_runs=runs, cpu_s=round(sum(r["cpu_s"] for r in runs), 3),
                  wall_s=round(sum(r["wall_s"] for r in runs), 3), peak_mib=max(r["peak_mib"] for r in runs),
                  task_wall_s=round(time.monotonic() - began, 1), host=host(), load_before=before, load_after=load())
    if record:
        al, rx = record["alignment"], record["receiver"]
        exact = bool(rx["acquired"]) and record["bit_errors"] == 0 and al["missing_bits"] == 0 and al["extra_bits"] == 0
        result.update(signal_s=record["duration"]["signal_s"], bits=record["bits_sent"], bit_errors=record["bit_errors"],
                      acquired=rx["acquired"], bit_exact=exact, received_sha256=record["received_sha256"],
                      runner_peak_mib=record["run_time"]["memory"]["peak_mb"])       # all processes of the task together
    else:
        result.update(signal_s=None, bits=None, bit_errors=None, acquired=False, bit_exact=False, received_sha256=None,
                      runner_peak_mib=None)
    (attempt / "timing.json").write_text(json.dumps(result, indent=1, allow_nan=False) + "\n")
    print(json.dumps({k: result[k] for k in ("task_id", "outcome", "signal_s", "cpu_s", "wall_s", "peak_mib", "bit_exact")}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
