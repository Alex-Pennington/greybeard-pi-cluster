#!/usr/bin/env python3
"""Run tasks of recording-decode-x86 as an x86 slot runs them, and judge them as the controller does. CI only.

    python3 -B slot_check.py BUNDLE.zip OUT MODE[,MODE]      (needs PyYAML, sudo, systemd, Landlock ABI 6)

Nothing about the slot is written down here. Each task gets a systemd unit with the properties of provision/x86.py; in
it x86_slot.run_bundle() applies the slot's Landlock rules, checks that they are in force and hands the assignment of
general_job.py to x86_task.run(). A serial task also gets x86_slot.netns(). general_job.metrics() judges the receipt,
then the job's own verifier the attempt. The smoke task runs first. A kernel without Landlock fails the check.

Not as on a host: a system unit in place of a user unit, so no gate and no self-check of the unit, and Ubuntu's python3
in place of its copy with an AppArmor profile, which needs kernel.apparmor_restrict_unprivileged_userns=0.
"""
import io, json, os, shutil, subprocess, sys, tempfile, zipfile
sys.dont_write_bytecode = True
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROVISION = HERE.parents[2] / "provision"
sys.path.insert(0, str(PROVISION))


def inside(scratch, assignment):
    """In the unit: the launcher's part of a bundle run. The receipt goes to stdout."""
    import x86_slot as slot
    slot.STAGE = os.path.join(scratch, "stage")           # its Landlock check must find a directory it may not write
    if assignment.get("network") == "loopback":
        slot.netns()
    with open(os.devnull) as lock:
        code = slot.supervise(lambda: slot.run_bundle(scratch, assignment, 0), lock)
    return code if code >= 0 else 128 - code


def unpack(archive, spec, scratch):
    """The bundle, the runner and the empty folders, with the modes the launcher gives them."""
    import x86_general
    raw, _, blobs = x86_general.manifest(archive, spec["build"]["binaries"])
    for name in ("bundle", "code", "stage", "work"):
        (scratch / name).mkdir(mode=0o700)
    shutil.copy(PROVISION / "x86_task.py", scratch / "code")
    for entry in json.loads(raw)["files"]:
        path = scratch / "bundle" / entry["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blobs[entry["path"]])
        path.chmod(entry["mode"])
    for d in [scratch / "bundle", *(scratch / "bundle").rglob("*")]:
        if d.is_dir():
            d.chmod(0o500)


def run(archive, spec, task, out):
    """One task. Returns the lines of its report; raises ValueError when the slot, its receipt or the verifier refuse."""
    import general_job, x86
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    row = general_job.assignment(spec["job_name"], task, spec, dict(boot=boot))
    scratch = Path(tempfile.mkdtemp(prefix="slot-"))
    unpack(archive, spec, scratch)
    conf = x86.confinement(row["limits"], loopback=row.get("network") == "loopback")
    unit = ["sudo", "systemd-run", "--wait", "--pipe", "--quiet", "--collect", f"--uid={os.getuid()}", f"--gid={os.getgid()}",
            *("-p" + p for p in conf), "--", "/usr/bin/python3", "-I", "-B", str(HERE / "slot_check.py"), "--inside", str(scratch), json.dumps(row)]
    r = subprocess.run(unit, stdin=subprocess.DEVNULL, capture_output=True)
    if not zipfile.is_zipfile(io.BytesIO(r.stdout)):
        raise ValueError(f"no receipt, unit exit {r.returncode}: {(r.stdout + r.stderr).decode(errors='replace')[-3000:]}")
    folder = out / task["params"]["mode"]
    with zipfile.ZipFile(io.BytesIO(r.stdout)) as z:
        z.extractall(folder)
    seen, attempt = json.loads((folder / "metrics.json").read_text()), folder / "attempt"
    print((attempt / "runner.log").read_text(errors="replace").strip(), flush=True)
    print("SLOT", task["id"], *(f"{k}={seen.get(k)}" for k in ("exit", "failure", "reason", "wall", "rss_kib", "landlock_abi", "scope", "network")),
          *(f"{f.stem}:{line}" for f in sorted(attempt.glob("*.txt")) for line in f.read_text().splitlines() if line.startswith("peak_mib")))
    general_job.metrics(seen, row, spec)
    words = general_job.expand(spec["verifier"]["argv"], general_job.values(task, attempt_dir=str(attempt.resolve()), exit=seen["exit"]))
    v = subprocess.run(words, cwd=scratch / "bundle", capture_output=True, text=True)
    print((v.stdout + v.stderr).strip(), flush=True)
    if v.returncode not in spec["verifier"]["accept_exit"]:
        raise ValueError("the verifier rejected the attempt")


def main(argv):
    if argv[:1] == ["--inside"]:
        return inside(argv[1], json.loads(argv[2]))
    archive, out, chosen = Path(argv[0]), Path(argv[1]), argv[2].split(",")
    import general_job, x86_slot
    print(f"kernel {os.uname().release}, Landlock ABI {x86_slot.abi()}, a slot needs {x86_slot.MIN_ABI}", flush=True)
    if x86_slot.abi() < x86_slot.MIN_ABI:
        print("::error::this kernel cannot apply the slot's Landlock rules, so nothing was checked")
        return 1
    spec = general_job.load((HERE.parent / "recording-decode-x86" / "job.yaml").read_bytes())
    tasks, failed = {t["id"]: t for t in spec["tasks"]}, 0
    by_mode = {t["params"]["mode"]: t["id"] for t in spec["tasks"]}
    for name in [spec["smoke"]["task"], *(by_mode[m] for m in chosen)]:
        try:
            run(archive, spec, tasks[name], out)
            print(f"ok {name}", flush=True)
        except ValueError as e:
            failed = 1
            print(f"::error title=x86 slot, {name}::" + str(e).replace("\n", "|"), flush=True)
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
