"""The GitHub side of a submission: which jobs a push asks to build, and what one bundle does under its limits.

    job_ci.py plan [--job PROJECT/JOB]                  the build matrix, for .github/workflows/cluster-job.yml
    job_ci.py measure PROJECT/JOB BUNDLE.zip OUT COMMIT run its smoke task, one task per group and its verifier cases
    job_ci.py say result|smoke PROJECT/JOB OUT          print what `measure` left as annotations
    job_ci.py explain                                   say why a build failed, from the run's own logs
    job_ci.py task SPEC                                 (inside the sandbox) one task under the worker's limits
    job_ci.py slot SPEC                                 (inside `task`, x86_64) the task itself under an x86 slot's file rules

It runs on throwaway GitHub-hosted runners, so it treats the job as untrusted but guards nothing there. The task
sees what a worker gives it: the bundle as working directory, the same environment, one CPU, the same limits and
no network. On top of that nothing but attempt_dir and work_dir can be written, because a review refuses a task
that writes elsewhere. On x86_64 the slot's own Landlock rules apply, and an arm64 loopback task gets the worker's
socket filter. The verifier runs in the controller's own sandbox (setup-verify-sandbox).

Results leave as annotations, which anyone can read for a public repository without a login (submission.notes).
They help the submitter. The controller verifies the attested bundle by itself.

`task` and `slot` run with a bare Python, so everything outside the standard library is imported where it is used.
"""
import argparse
import ctypes
import importlib
import json
import math
import os
from pathlib import Path
import re
import resource
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MIB = 1 << 20
POLL = .15
API = "https://api.github.com/"
MOST_TASKS = 6
IMAGE = "greybeard-pi-task"     # python:3.13-slim-trixie with python3 where Raspberry Pi OS has it
IMAGE_FROM = "FROM python:3.13-slim-trixie\nRUN ln -s /usr/local/bin/python3 /usr/bin/python3\n"
MEMORY = re.compile(rb"MemoryError|bad_alloc|[Cc]annot allocate memory|[Oo]ut of memory")
SLOT = (" On x86_64 it can start only programs of the bundle, no shell and nothing of /usr/bin, and it cannot use /dev/shm or "
        "multiprocessing locks, or read most of /proc.")
MOST_ERRORS = 10                # GitHub keeps 10 annotations of a kind per step


# ---- inside the sandbox -------------------------------------------------------------------------------
def rss(pid):
    """KiB of a process and its descendants, as general_worker.rss counts them."""
    root = Path("/proc") / str(pid)
    try:
        kb = int((root / "statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
        return kb + sum(rss(child) for child in children(pid))
    except (FileNotFoundError, ProcessLookupError):
        return 0


def children(pid):
    out = set()
    try:
        for task in (Path("/proc") / str(pid) / "task").iterdir():
            try:
                out.update(map(int, (task / "children").read_text().split()))
            except (FileNotFoundError, ProcessLookupError):
                pass
    except (FileNotFoundError, ProcessLookupError):
        pass
    return out


def used(path):
    return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file() and not f.is_symlink())


def task(spec):
    """Run one task as general_worker.execute does and write what happened to spec["result"]."""
    limits, scratch, attempt = spec["limits"], spec["scratch"], spec["attempt"]
    os.chdir(spec["bundle"])
    env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=scratch, TMPDIR=scratch, OPENBLAS_NUM_THREADS="1",
               OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", MALLOC_ARENA_MAX="2")
    argv, network = list(spec["argv"]), None
    if spec["slot"]:
        argv = ["/usr/bin/python3", "-I", str(Path(__file__).resolve()), "slot", str(Path(spec["result"]).with_name("spec.json"))]
    else:
        if argv[0] != "/usr/bin/python3":
            argv[0] = str(Path(argv[0]).resolve())
        if spec["loopback"]:
            network = provision("general_worker")
    ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)         # PR_SET_CHILD_SUBREAPER: what the task leaves behind comes here
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    space, seconds = (limits["peak_ram_mib"] + 256) * MIB, limits["timeout_seconds"]

    def bound():
        resource.setrlimit(resource.RLIMIT_AS, (space, space))
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 20))
        resource.setrlimit(resource.RLIMIT_FSIZE, (limits["scratch_mib"] * MIB,) * 2)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if network:
            network.install_filter(os.uname().machine)
    peak, stop, polls, start = 0, None, 0, time.monotonic()
    with open(spec["log"], "wb") as log:
        proc = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True, preexec_fn=bound)
        while proc.poll() is None:
            peak = max(peak, rss(proc.pid))
            polls += 1
            if peak > limits["peak_ram_mib"] * 1024:
                stop = "memory"
            elif time.monotonic() - start >= seconds:
                stop = "time"
            elif polls % 30 == 0 and used(scratch) + used(attempt) > limits["scratch_mib"] * MIB:
                stop = "scratch"
            if stop:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                break
            time.sleep(POLL)
    wall = time.monotonic() - start
    left = children(os.getpid())
    for pid in left:
        os.kill(pid, signal.SIGKILL)
    # A task shorter than one poll is only seen here. It counts the largest single process.
    peak = max(peak, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
    Path(spec["result"]).write_text(json.dumps(dict(
        exit=proc.returncode, seconds=round(wall, 1), peak_mib=math.ceil(peak / 102.4) / 10, stop=stop, left=len(left))))


def provision(name):
    """A module of this folder, for a Python that was started with -I."""
    sys.path.insert(0, str(HERE))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(HERE))


def slot(spec):
    """The task as an x86 slot runs it: no file may be started but those of the bundle, so a script runs in this process."""
    rules = provision(spec["slot"])
    rules.NETWORK[0] = spec["loopback"]
    argv, bundle = spec["argv"], spec["bundle"]
    target = os.path.join(bundle, argv[2] if argv[0] == "/usr/bin/python3" else argv[0])
    rules.landlock(os.path.dirname(spec["attempt"]), bundle=bundle, interpreter=not spec["static_only"])
    sys.modules.pop(spec["slot"])
    if argv[0] != "/usr/bin/python3":
        os.execv(target, [target] + argv[1:])
    sys.argv = [target] + argv[3:]
    sys.path[:] = [p for p in sys.path if p.startswith("/usr/")]
    runpy.run_path(target, run_name="__main__")


# ---- on the runner ------------------------------------------------------------------------------------
class Failed(Exception):
    """One finding about the job, in words its author can act on."""


def command(kind, message, title=None):
    def escape(text, more=""):
        for char in "%\r\n" + more:
            text = text.replace(char, "%%%02X" % ord(char))
        return text
    print("::%s%s::%s" % (kind, " title=" + escape(title, ":,") if title else "", escape(message)), flush=True)


def tail(raw, most=1200):
    text = raw.decode(errors="replace") if isinstance(raw, bytes) else raw
    return re.sub(r"[^\t\n\x20-\x7e]", "?", text).strip()[-most:] or "(nothing)"


def layout(work, arm):
    """The folders of one attempt, as the worker lays them out around the bundle (general_job.PATHS)."""
    base = work if arm else work / "work"
    return dict(bundle=work / "bundle", attempt=base / "attempt", scratch=base / "scratch", out=work / "out")


def image():
    done = subprocess.run(["docker", "build", "-q", "-t", IMAGE, "-"], input=IMAGE_FROM.encode(), capture_output=True)
    if done.returncode:
        raise OSError("docker build: " + tail(done.stderr, 400))


def sandbox_argv(places, limits, arm, loopback):
    """The command that runs `task` where only the attempt's own folders can be written."""
    if arm:
        mounts = []
        for key, inside, mode in (("bundle", "/w/bundle", ":ro"), ("attempt", "/w/attempt", ""),
                                  ("scratch", "/w/scratch", ""), ("out", "/w/out", "")):
            mounts += ["-v", "%s:%s%s" % (places[key], inside, mode)]
        return ["docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt",
                "no-new-privileges", "--user", "%d:%d" % (os.getuid(), os.getgid()), *mounts, "-v",
                "%s:/ci:ro" % HERE, "-w", "/w/bundle", IMAGE, "/usr/bin/python3", "-I",
                "/ci/job_ci.py", "task", "/w/out/spec.json"]
    import general_job
    slot = general_job.x86_class().x86      # the limits an x86 slot sets
    writable = " ".join(str(places[k]) for k in ("attempt", "scratch", "out"))
    argv = ["sudo", "systemd-run", "--system", "--wait", "--pipe", "--collect", "--quiet", "--service-type=exec"]
    for prop in (*slot.confinement(limits, loopback=loopback), "PrivateNetwork=yes", "ProtectSystem=strict",
                 "ReadWritePaths=" + writable, "User=%d" % os.getuid(), "Group=%d" % os.getgid(),
                 "WorkingDirectory=%s" % places["bundle"]):
        argv += ["-p", prop]
    return argv + ["--", "/usr/bin/python3", "-I", str(Path(__file__).resolve()), "task", str(places["out"] / "spec.json")]


def attempt(spec, row, limits, work):
    """Run one task once. Returns (what `task` wrote or None, its output, the folders)."""
    import general_job
    arm = general_job.arch(spec) == general_job.ARM64
    places = layout(work, arm)
    for key in ("attempt", "scratch", "out"):
        shutil.rmtree(places[key], ignore_errors=True)
        places[key].mkdir(parents=True)
    seen = {k: "/w/" + k if arm else str(places[k]) for k in places}
    loopback = general_job.network(spec, row) == "loopback"
    (places["out"] / "spec.json").write_text(json.dumps(dict(
        argv=general_job.expand(spec["commands"][row["group"]]["argv"],
                                general_job.values(row, **general_job.PATHS[general_job.arch(spec)])),
        slot=None if arm else general_job.x86_class().WORKER_FILES[0].removesuffix(".py"), loopback=loopback,
        static_only=spec["build"].get("static_only") is True, limits=limits, bundle=seen["bundle"], attempt=seen["attempt"], scratch=seen["scratch"], log=seen["out"] + "/runner.log",
        result=seen["out"] + "/result.json")))
    done = subprocess.run(sandbox_argv(places, limits, arm, loopback),
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=limits["timeout_seconds"] + 300)
    log, result = places["out"] / "runner.log", places["out"] / "result.json"
    try:
        found = json.loads(result.read_bytes())
    except (OSError, ValueError):
        found = None
    return found, (log.read_bytes() if log.is_file() else b"") or done.stdout + done.stderr, places


def free_mib():
    line = next(l for l in Path("/proc/meminfo").read_text().splitlines() if l.startswith("MemAvailable:"))
    return int(line.split()[1]) // 1024


def run(spec, row, work):
    """One accepted-as-a-receipt attempt of a task: (measurement, {path: bytes}). Failed says what is wrong."""
    import general_job
    limits, name = general_job.task_limits(spec, row), row["id"]
    room = free_mib() - 512
    if limits["peak_ram_mib"] > room:
        raise Failed("Task %s declares %d MiB. GitHub's runner has %d MiB for it, so it cannot be measured here. Make the "
                     "task smaller." % (name, limits["peak_ram_mib"], room))
    found, log, places = attempt(spec, row, limits, work)
    codes = spec["commands"][row["group"]]["exit_codes"]
    short = found is None or found["stop"] == "memory" or (found["exit"] not in codes and MEMORY.search(log))
    if short:
        # Run it again with the most memory a job may have, to say what it needs instead of only that it failed.
        most = general_job.X86_LIMITS if general_job.arch(spec) == general_job.X86 else general_job.LIMITS
        top = min(most["peak_ram_mib"][1], room)
        again, _, _ = attempt(spec, row, dict(limits, peak_ram_mib=top), work)
        if again and not again["stop"] and again["exit"] in codes:
            raise Failed("Task %s needs %d MiB; peak_ram_mib is %d. Raise it to about %d, or make the task smaller." % (
                name, math.ceil(again["peak_mib"]), limits["peak_ram_mib"], min(math.ceil(again["peak_mib"] * 1.25) + 8, top)))
        if again and again["stop"] == "memory":
            raise Failed("Task %s needs more than %d MiB, the most it can have. Make the task smaller." % (name, top))
    if found is None:
        raise Failed("Task %s was ended by the sandbox. Its last output: %s" % (name, tail(log)))
    if found["stop"]:
        raise Failed({"memory": "Task %s used more than its peak_ram_mib of %d." % (name, limits["peak_ram_mib"]),
                      "time": "Task %s ran longer than its timeout_seconds of %d." % (name, limits["timeout_seconds"]),
                      "scratch": "Task %s wrote more than its scratch_mib of %d." % (name, limits["scratch_mib"])}[found["stop"]]
                     + " Its last output: " + tail(log))
    if found["exit"] not in codes:
        raise Failed("Task %s ended with status %d, which exit_codes does not list. It may write only to {attempt_dir} and "
                     "{work_dir}, and has no network.%s Its last output: %s" % (name, found["exit"], SLOT if general_job.arch(spec) == general_job.X86
                                                                                 else "", tail(log)))
    if found["left"]:
        raise Failed("Task %s left %d process(es) running. Wait for every process you start." % (name, found["left"]))
    if name == spec["smoke"]["task"] and found["exit"] != spec["smoke"]["expect_exit"]:
        raise Failed("The smoke task ended with status %d; smoke.expect_exit is %d." % (
            found["exit"], spec["smoke"]["expect_exit"]))
    files = {}
    for path in sorted(places["attempt"].rglob("*")):
        rel = path.relative_to(places["attempt"]).as_posix()
        if path.is_symlink() or not path.is_file():
            continue            # a worker returns regular files only
        if not general_job.relative("attempt/" + rel) or rel == "exit":
            raise Failed("Task %s wrote a file whose name the runner does not take: %s" % (name, tail(rel, 100)))
        files[rel] = path.read_bytes()
    if sum(map(len, files.values())) + len(log) > limits["output_mib"] * MIB:
        raise Failed("Task %s returned more than its output_mib of %d." % (name, limits["output_mib"]))
    files.setdefault("runner.log", log)
    return found, files


def judge(spec, stage, row, code, files):
    """Run the verifier as the controller does (general_job.verify). Returns (accepted, what it printed)."""
    import general_job
    folder = Path(tempfile.mkdtemp(prefix="aci_", dir=general_job.STAGE))
    try:
        def argv(where):
            return general_job.expand(spec["verifier"]["argv"], general_job.values(row, attempt_dir=where, exit=code))
        (folder / "argv.json").write_text(json.dumps(argv("/verify/attempt")))
        for rel, raw in {"runner.log": b"", **files, "exit": b"%d\n" % code}.items():
            dest = folder / "attempt" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
        for path in folder.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        folder.chmod(0o755)
        accepted = general_job.sandbox(dict(bundle=stage, attempt=folder), spec) in spec["verifier"]["accept_exit"]
        # The sandbox keeps the verifier's output to itself. Say it here, from a second run without the sandbox.
        try:
            shown = subprocess.run(argv(str(folder / "attempt")), cwd=stage, stdin=subprocess.DEVNULL, timeout=120,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout
        except (OSError, subprocess.SubprocessError):
            shown = b""
        return accepted, tail(shown, 600)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def chosen(spec):
    """The smoke task, then the first task of every other group. Returns (tasks, groups left out)."""
    tasks = {t["id"]: t for t in spec["tasks"]}
    out = [tasks[spec["smoke"]["task"]]]
    for row in spec["tasks"]:
        if row["group"] not in {t["group"] for t in out}:
            out.append(row)
    return out[:MOST_TASKS], sorted(t["group"] for t in out[MOST_TASKS:])


def unpack(name, spec, archive, dest, sent):
    """The bundle's files on disk. Failed names what the job file expects and the bundle lacks. sent is {path: bytes} of what was submitted. Returns the bytes that
    the bundle takes, as the ZIP and unpacked."""
    import general_job
    import submission
    try:
        with zipfile.ZipFile(archive) as z:
            general_job.check_zip(z, submission.BUNDLE_BYTES)
            z.extractall(dest)
    except (ValueError, zipfile.BadZipFile) as error:
        raise Failed("The runner does not take the bundle ZIP (%s). It holds at most %d MiB in %d files, no folder "
                     "entries, and names of letters, digits and . _ + / -" % (tail(str(error), 200), submission.BUNDLE_BYTES >> 20,
                                                                               submission.BUNDLE_FILES)) from None
    files = {p.relative_to(dest).as_posix(): p.read_bytes() for p in dest.rglob("*") if p.is_file()}
    hard = submission.readable(files, spec) + submission.extra_text(name, files, submission.to_read([name], sent))
    if hard:
        raise Failed("In the bundle: " + " ".join("%s: %s %s" % fault for fault in hard[:5]))
    for path in dest.rglob("*"):
        path.chmod(0o755)
    scripts = [e["argv"] for e in spec["commands"].values()] + [spec["verifier"]["argv"]]
    wanted = {a[2] if a[0] == "/usr/bin/python3" else a[0] for a in scripts} | set(spec["build"]["binaries"])
    missing = sorted(p for p in wanted if not (dest / p).is_file())
    if missing:
        raise Failed("The bundle does not hold %s, which job.yaml names." % ", ".join(missing))
    return archive.stat().st_size + sum(map(len, files.values()))


def measure(name, archive, out, commit, root=ROOT):
    """Everything about one bundle. Writes OUT/result.json and OUT/smoke.txt. Returns the list of faults."""
    import general_job
    import submission
    out.mkdir(parents=True, exist_ok=True)
    base = root / "workloads" / name
    spec, faults = general_job.load((base / "job.yaml").read_bytes()), []
    work = Path(tempfile.mkdtemp(prefix="measure-", dir=out))
    stage = Path(tempfile.mkdtemp(prefix="bci_", dir=general_job.STAGE))
    try:
        folders = submission.sources(name, {"workloads/%s/job.yaml" % name: (base / "job.yaml").read_bytes()})
        sent = {p.relative_to(root).as_posix(): p.read_bytes() for f in folders for p in (root / f).rglob("*") if p.is_file()}
        size = unpack(name, spec, archive, work / "bundle", sent)
    except Failed as error:
        return [str(error)]
    faults += ["%s %s" % f[1:] for f in submission.room(name, spec, size)]
    shutil.copytree(work / "bundle", stage, dirs_exist_ok=True)
    stage.chmod(0o755)
    general_job.preflight()
    if general_job.arch(spec) == general_job.ARM64:
        image()
    tasks, unmeasured = chosen(spec)
    rows, verdicts = [], {}
    for row in tasks:
        print("task %s" % row["id"], flush=True)
        try:
            found, files = run(spec, row, work)
        except Failed as error:
            faults.append(str(error))
            continue
        accepted, shown = judge(spec, stage, row, found["exit"], files)
        rows.append(dict(task=row["id"], group=row["group"], peak_mib=found["peak_mib"], seconds=found["seconds"],
                         verdict="accept" if accepted else "reject"))
        print("  %(peak_mib)s MiB, %(seconds)s s, %(verdict)s" % rows[-1], flush=True)
        if not accepted:
            faults.append("The verifier rejected the attempt of task %s. It printed: %s" % (row["id"], shown))
        if row is tasks[0]:
            (out / "smoke.txt").write_text(submission.pack({k: v for k, v in files.items() if k != "runner.log"}))
    ids = {t["id"]: t for t in spec["tasks"]}
    for case in json.loads((base / "qualify" / "cases.json").read_bytes()):
        folder = base / "qualify" / case["name"]
        files = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        accepted, shown = judge(spec, stage, ids[case["task"]], case["exit"], files)
        verdicts[case["name"]] = "accept" if accepted else "reject"
        print("case %s: %s" % (case["name"], verdicts[case["name"]]), flush=True)
        if verdicts[case["name"]] != case["expect"]:
            faults.append("The verifier gave %s for case %s; cases.json expects %s. It printed: %s" % (
                verdicts[case["name"]], case["name"], case["expect"], shown))
    if rows:
        result = dict(bundle=general_job.digest(archive), size=size, source=commit, tasks=rows, unmeasured=unmeasured, cases=verdicts,
                      binaries={p: general_job.digest(work / "bundle" / p) for p in sorted(spec["build"]["binaries"])})
        (out / "result.json").write_text(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return faults


def say(kind, name, out):
    """The kept result as notices. Each step may print ten."""
    import submission
    file = out / {"result": "result.json", "smoke": "smoke.txt"}[kind]
    if not file.is_file():
        return
    notes = submission.note(name, kind, file.read_text())
    if len(notes) > MOST_ERRORS:
        command("warning", "The %s of this job is too large to show here. It is in the run's artifact measure-%s." % (
            {"smoke": "smoke task's output"}.get(kind, kind), name.split("/")[1]), submission.TITLE + " " + name)
        return
    for title, text in notes:
        command("notice", text, title)


def tree(root, folders):
    """{path: bytes} of the committed files of some folders."""
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", *folders], capture_output=True, check=True)
    return {p: (root / p).read_bytes() for p in map(os.fsdecode, listed.stdout.split(b"\0")[:-1])
            if (root / p).is_file() and not (root / p).is_symlink()}


def plan(changed, job=None, root=ROOT):
    """(the matrix, [(job, fault)]). Without `job`: the changed jobs that are unpinned and built from here."""
    import general_job
    import submission
    names, matrix, faults = [job] if job else submission.jobs_in(changed), [], []
    for name in names:
        files = tree(root, ["workloads/" + name])
        spec, broken = submission.parse(name, files)
        if broken and not job and "workloads/%s/job.yaml" % name not in files:
            continue                                # only on main, or deleted here
        if not broken and not job and not (submission.unpinned(spec) and submission.at_home(spec)):
            continue
        files = tree(root, submission.sources(name, files))
        found = submission.check(name, files, pinned=False)
        faults += [(name, f) for f in found]
        if not found:
            matrix.append(dict(name=name, job=name.split("/")[1], architecture=general_job.arch(spec),
                               command=spec["build"]["command"]))
    twice = {r["job"] for r in matrix if sum(r["job"] == o["job"] for o in matrix) > 1}
    faults += [(r["name"], submission.Fault("workloads/" + r["name"], "Two jobs of this push have the same last name.",
                                            "Submit them in two pull requests, or rename one.")) for r in matrix if r["job"] in twice]
    return matrix, faults


STAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?")
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


def reason(log):
    """The end of what a failed build step printed, from a job's log."""
    lines = [COLOUR.sub("", STAMP.sub("", line)) for line in log.splitlines()]
    last = next((i for i, line in enumerate(lines) if line.startswith("##[error]")), len(lines))
    first = max((i for i, line in enumerate(lines[:last]) if line.startswith("##[endgroup]")), default=-1) + 1
    said = lines[last][len("##[error]"):] if last < len(lines) else ""
    return tail("\n".join(lines[first:last][-40:] + [said]), 3000)


class Stay(urllib.request.HTTPRedirectHandler):
    """A log is a redirect to storage that refuses GitHub's token, so the second request goes without it."""

    def redirect_request(self, *_):
        return None


def api(path, tries=5):
    """One answer of GitHub's API as text. (gh refuses to print a log that holds colour codes.)"""
    request = urllib.request.Request(API + path, headers={
        "Authorization": "Bearer " + os.environ["GH_TOKEN"], "User-Agent": "job_ci.py"})
    for left in reversed(range(tries)):
        try:
            try:
                answer = urllib.request.build_opener(Stay).open(request, timeout=60)
            except urllib.error.HTTPError as error:
                if error.code not in (301, 302, 307, 308):
                    raise
                answer = urllib.request.urlopen(error.headers["Location"], timeout=60)
            with answer:
                return answer.read().decode(errors="replace")
        except OSError:                 # a log can take a few seconds to appear
            if not left:
                raise
            time.sleep(5)


def explain():
    """An annotation with the reason for each failed build: the logs themselves need a login."""
    import submission
    base = "repos/%s/actions" % os.environ["GITHUB_REPOSITORY"]
    rows = json.loads(api("%s/runs/%s/attempts/%s/jobs?per_page=100" % (
        base, os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])))["jobs"]
    told = set()
    for row in rows:
        match = re.search(r"bundle (\S+/\S+) / (.+)", row["name"])
        if row["conclusion"] != "failure" or not match or match[1] in told:
            continue
        told.add(match[1])
        command("error", "The build failed in \"%s\". The end of its output:\n%s" % (
            match[2], reason(api("%s/jobs/%d/logs" % (base, row["id"])))), submission.TITLE + " " + match[1])


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("plan").add_argument("--job", default="")
    for name, words in (("measure", ("name", "bundle", "out", "commit")), ("say", ("kind", "name", "out")),
                        ("task", ("spec",)), ("slot", ("spec",)), ("explain", ())):
        one = sub.add_parser(name)
        for word in words:
            one.add_argument(word)
    a = parser.parse_args(args)
    if a.action in ("task", "slot"):
        {"task": task, "slot": slot}[a.action](json.loads(Path(a.spec).read_bytes()))
        return 0
    import submission
    if a.action == "explain":
        explain()
        return 0
    if a.action == "say":
        say(a.kind, a.name, Path(a.out))
        return 0
    if a.action == "measure":
        faults = [(a.name, text) for text in measure(a.name, Path(a.bundle).resolve(), Path(a.out).resolve(), a.commit)]
    else:
        changed = [] if a.job else subprocess.run(
            ["git", "-C", str(ROOT), "diff", "--name-only", "--no-renames", "FETCH_HEAD", "HEAD", "--", "workloads"],
            capture_output=True, text=True, check=True).stdout.splitlines()
        matrix, found = plan(changed, a.job or None)
        faults = [(name, "%s: %s %s" % f) for name, f in found]
        print("jobs to build: %s" % (", ".join(r["name"] for r in matrix) or "none"))
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write("jobs=%s\n" % json.dumps(matrix))
    for name, text in faults[:MOST_ERRORS]:
        command("error", text, "%s %s" % (submission.TITLE, submission.plain(name)))
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
