"""Online builder phase. Stage only the public pinned inputs and apply reviewed overlays."""

import hashlib
import json
from pathlib import Path
import runpy
import io
import tarfile
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / "pins.json").read_text())
KIT = HERE.parent / "kg7hf-110a-matrix"
SRC = Path.cwd() / "sources"
WG = SRC / "waveform-generator"


def run(*args, cwd=None):
    subprocess.run(list(map(str, args)), cwd=cwd, check=True)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def patch(path, diff):
    run("git", "apply", "--check", diff, cwd=path)
    run("git", "apply", diff, cwd=path)


def prepare(archive):
    stage = Path.cwd() / "archive"
    upstream = PINS["paul"]
    kit = runpy.run_path(str(KIT / "packet.py"))
    kit["stage"](archive, stage)
    root = stage / upstream["root"]
    for name, digest in upstream["member_sha256"].items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError(name)
    builder = root / "reproduce/build.py"
    if (
        hashlib.sha256(builder.read_bytes()).hexdigest()
        != "57957b08242b858881ad68606a24ae274e5151b17d6e867602a937112cf8c155"
    ):
        raise ValueError("unexpected checkout helper")
    checkout = runpy.run_path(str(builder))["checkout"]
    if upstream["source_commits"] != kit["PINS"]:
        raise ValueError("historical source lock")
    for repo, rev in upstream["source_commits"].items():
        checkout(SRC, None, repo, rev)
    checkout(SRC, None, PINS["modem"]["repo"], PINS["modem"]["commit"])
    for dep in ("pathsim", "Catch2", "tinyusb", "fatfs", "sdmmc"):
        name = "third_party/" + dep
        if dep != "pathsim":
            run(
                "git",
                "submodule",
                "update",
                "--init",
                "--depth",
                "1",
                "--",
                name,
                cwd=WG,
            )
        if git(WG / name, "rev-parse", "HEAD") != git(WG, "rev-parse", "HEAD:" + name):
            raise ValueError("dependency " + dep)
    app = SRC / "mARScom-modem"
    pin = PINS["modem"]
    url = "https://github.com/" + pin["repo"] + ".git"
    run("git", "fetch", "--no-tags", "--depth=2", url, pin["experiment"], cwd=app)
    if git(app, "rev-parse", pin["experiment"] + "^") != pin["observer"]:
        raise ValueError("observer parent")
    parent = git(app, "cat-file", "commit", pin["observer"]).splitlines()[1]
    if parent != "parent " + pin["commit"]:
        raise ValueError("stock parent")
    for version, path in [("observer", "observed"), ("experiment", "candidate")]:
        raw = subprocess.check_output(
            ["git", "-C", app, "archive", pin[version] + ":third_party/m110-modem"]
        )
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tree:
            tree.extractall(SRC / path, filter="data")
    geometry = pin["experiment"] + ":experiments/m110a-study/geometry.cpp"
    (SRC / "geometry.cpp").write_bytes(
        subprocess.check_output(["git", "-C", app, "show", geometry])
    )
    primer = PINS["primer"]
    run("git", "fetch", "--no-tags", "--depth=1", url, primer["commit"], cwd=app)
    trial = subprocess.check_output(
        ["git", "-C", app, "show", primer["commit"] + ":" + primer["fixture"]]
    )
    if hashlib.sha256(trial).hexdigest() != primer["fixture_sha256"]:
        raise ValueError("primer control")
    patch(WG, HERE.parent / "kg7hf-110a-x86/signal-lab-spool.patch")
    patch(WG, HERE / "kg-clock.patch")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
