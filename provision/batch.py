"""Internal helpers for the bounded GNU Parallel campaign."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from inventory import POOL, ROOT

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "cluster"))
import rehearse  # noqa: E402
import pilot  # noqa: E402


def spec_for(version):
    spec = rehearse.manifest()
    spec["python"] = version
    spec["batch"] = hashlib.sha256((HERE / "batch_worker.py").read_bytes()).hexdigest()
    spec["guard"] = hashlib.sha256(
        (HERE / "pilot_worker.py").read_bytes() + (HERE / "power_window.py").read_bytes()).hexdigest()
    return spec


def dispatch(work, folder, names, digest, starts, size, interrupt=False):
    """Run explicit task slices, never a command from a workload definition."""
    if (not names or not starts or len(names) != len(set(names)) or not 1 <= size <= 16
            or any(type(n) is not int or not 0 <= n <= 1024-size for n in starts)):
        raise ValueError("Invalid batch shape")
    folder.mkdir(mode=0o700)
    logins = folder / "workers"
    logins.write_text("".join("1/" + name + "\n" for name in names))
    executable = POOL / "parallel/usr/bin/parallel"
    run = [str(executable), "--plain", "--jobs", "1", "--joblog", str(folder / "joblog"),
           "--ssh", str(HERE / "transport.py"), "--sshloginfile", str(logins),
           "--tagstring", "{#}", "--timeout", "75", "--no-run-if-empty",
           "/usr/bin/python3", "-I", "-B", ".config/greybeard/batch_worker.py",
           digest, "{}", str(size)]
    if interrupt:
        run.append("--interrupt-test")
    run.extend([":::", *map(str, starts)])
    (folder / "request").write_text(json.dumps(dict(starts=starts, size=size, interrupt=interrupt)))
    with (folder / "out").open("wb") as out, (folder / "err").open("wb") as err:
        proc = subprocess.run(run, stdout=out, stderr=err, cwd=ROOT,
                              env=dict(os.environ, GREYBEARD_RUN=str(work)))
    (folder / "exit").write_text(str(proc.returncode))
    return proc.returncode
