#!/usr/bin/env python3
"""Build the worker bundle ZIP and print the pins gen_job.py needs. Standard library only.

Usage: python3 -I make_compare_bundle.py NEW_SRC OLD_SRC NEW_BUILD OLD_BUILD NUMPY_WHEEL OUT.zip
NEW_SRC, OLD_SRC      git checkouts of the modem at the two commits of builds.tsv
NEW_BUILD, OLD_BUILD  their static x86_64 builds (README "Build the bundle"), each with the four files of plan.BINARIES
NUMPY_WHEEL           the pinned wheel (../modem-110-full-x86/make_bundle.py)
It also writes binaries.tsv beside this file, which the bundle carries.
The bundle holds conformance/ (without the committed records and findings) and the sweep's one.py from NEW_SRC, the
eight binaries under build/old/ and build/new/, the wheel under pylib/ and ROOT_FILES. one.py is at
scratch-62/sweep/, because the runner refuses a member name that begins with a dot; its content is unchanged and it
finds conformance/ two directories up, as in the repository. Fixed order, time and modes: the same inputs give the
same ZIP.
"""
import json, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "modem-110-full-x86")]
import make_bundle as M
import plan as P

ROOT_FILES = ("compare_task.py", "verify_compare.py", "plan.py", "tasks.tsv", "builds.tsv", "binaries.tsv")
ONE = ".scratch-62/sweep/one.py"


def git(src, *args):
    return subprocess.check_output(["git", "-C", str(src), *args]).decode()


def main(new_src, old_src, new_build, old_build, wheel, out):
    files, pins, static, out = {}, {}, True, Path(out)
    sources, trees = dict(new=Path(new_src), old=Path(old_src)), dict(new=Path(new_build), old=Path(old_build))
    for name, commit in P.builds().items():
        head = git(sources[name], "rev-parse", "HEAD").strip()
        assert head == commit, f"{sources[name]} is at {head}, builds.tsv pins {commit} for {name}"
        dirty = git(sources[name], "status", "--porcelain", "--untracked-files=no")
        assert not dirty, f"{sources[name]} has changes:\n{dirty}"
    for name in git(sources["new"], "ls-files", "-z", "conformance", ONE).split("\0"):
        if name and not name.startswith(M.SKIP):
            files[name.lstrip(".")] = ((sources["new"] / name).read_bytes(), 0o644)
    assert ONE.lstrip(".") in files
    rows = ["build\tname\tsha256"]
    for build in sorted(trees):
        for b in P.BINARIES:
            data = (trees[build] / b).read_bytes()
            static &= M.elf_static_x86_64(data, b)
            files[f"build/{build}/{b}"] = (data, 0o755)
            pins[f"build/{build}/{b}"] = M.sha(data)
            rows.append(f"{build}\t{b}\t{M.sha(data)}")
    (HERE / "binaries.tsv").write_text("\n".join(rows) + "\n")
    for name in ROOT_FILES:
        files[name] = ((HERE / name).read_bytes(), 0o644)
    for name, data, mode in M.wheel_files(wheel):
        assert name not in files, name
        files[name] = (data, mode)
    for name in files:
        assert M.MEMBER.fullmatch(name), f"{name!r} is not a valid bundle name"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(files):
            data, mode = files[name]
            info = zipfile.ZipInfo(name, M.STAMP)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, mode << 16
            z.writestr(info, data, compresslevel=9)
    print(json.dumps({"bundle": {"sha256": M.sha(out.read_bytes()), "bytes": out.stat().st_size, "files": len(files),
                                 "unpacked_bytes": sum(len(d) for d, _ in files.values())},
                      "static_only": static, "binaries": pins}, indent=1))


if __name__ == "__main__":
    if len(sys.argv) != 7:
        sys.exit(__doc__)
    main(*sys.argv[1:])
