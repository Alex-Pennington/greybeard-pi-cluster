"""Optional x86_64 renderer for a separately reviewed fixed-input comparison."""

import argparse
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE), str(HERE / "pylib"), str(HERE / "conformance")]
from plan import KAT, encode, observations, payload, require, sha
from worker import environment


def make(label, destination, keys):
    lock = json.loads((HERE / "lock.json").read_bytes())
    require(lock["arch"] == "x86_64" and "frozen" not in lock, "use the original x86 bundle")
    environment(lock)
    require(
        re.fullmatch("[a-z0-9][a-z0-9-]{0,23}", label)
        and keys
        and KAT not in keys
        and len(keys) == len(set(keys)),
        "fixed replay label or duplicate",
    )
    raw = (HERE / "plan.jsonl").read_bytes()
    rows = {r["id"]: r for r in map(json.loads, raw.splitlines())}
    require(
        all(k in rows and observations(rows[k], lock["lane"]) for k in keys),
        "unknown or unassigned key",
    )
    import render

    destination.mkdir(mode=0o700, parents=True)
    index = dict(
        ledger=sha(raw), label=label, inputs={}, source_lock=sha((HERE / "lock.json").read_bytes())
    )
    total = 0
    for key in sorted(keys):
        r = rows[key]
        with tempfile.TemporaryDirectory(dir=destination) as wd:
            f, _, m = render.master(r, payload(r), Path(wd))
            total += f.stat().st_size
            require(total <= 220 << 20, "split the selection into smaller named packs")
            dst = destination / (key + ".wav")
            shutil.copyfile(f, dst)
            require(sha(dst.read_bytes()) == m["wav"], "changed master")
            index["inputs"][key] = dict(wav=m["wav"], metadata=m)
    (destination / "index.json").write_bytes(encode(index))
    print(label, len(keys), sha(encode(index)))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("label")
    p.add_argument("destination", type=Path)
    p.add_argument("keys", nargs="+")
    a = p.parse_args()
    make(a.label, a.destination.resolve(), a.keys)
