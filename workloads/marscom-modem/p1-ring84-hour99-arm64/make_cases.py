"""Write qualify/ from two real attempts: the smoke task seg/2400S/00 and one odd-seed task, seg/75L/01. Standard library.

    python3 -I make_cases.py SMOKE_ATTEMPT_DIR ODD_ATTEMPT_DIR

Each rejected case changes one thing. Two cases show that a wrong decode is a measurement, not a fault: the same
consistent adverse change is refused on the smoke task, which must be exact, and accepted on another task.
"""
import json
import shutil
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hour99 as H  # noqa: E402


def copy(src, name):
    d = HERE / "qualify" / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    for f in ("result.json", "got-base.z", "got-cand.z"):
        shutil.copy(Path(src) / f, d / f)
    return d


def edit(d, fn):
    r = json.loads((d / "result.json").read_text())
    fn(r)
    (d / "result.json").write_text(json.dumps(r, indent=1, sort_keys=True) + "\n")


def adverse(d, mode, segment):
    """Flip one delivered bit of the candidate and restate the record consistently: a real, wrong decode."""
    got = bytearray(zlib.decompress((d / "got-cand.z").read_bytes()))
    got[len(got) // 2] ^= 0x10
    (d / "got-cand.z").write_bytes(zlib.compress(bytes(got), 9))

    def fn(r):
        c = r["arms"]["cand"]
        c.update(H.errors(H.payload(mode, segment), bytes(got)), got_sha256=H.sha256(bytes(got)), got_bytes=len(got))
        c["exact"] = H.exact(mode, c)
        r["identical"] = False
    edit(d, fn)


def main(smoke, odd):
    cases = [dict(name="good", task="seg/2400S/00", exit=0, expect="accept"),
             dict(name="good-odd-seed", task="seg/75L/01", exit=0, expect="accept")]
    copy(smoke, "good")
    copy(odd, "good-odd-seed")
    d = copy(smoke, "wrong-count")
    edit(d, lambda r: r["arms"]["cand"].update(wrong=r["arms"]["cand"]["wrong"] + 1))
    cases.append(dict(name="wrong-count", task="seg/2400S/00", exit=0, expect="reject"))
    d = copy(smoke, "changed-bytes")
    got = bytearray(zlib.decompress((d / "got-base.z").read_bytes()))
    got[0] ^= 1
    (d / "got-base.z").write_bytes(zlib.compress(bytes(got), 9))
    cases.append(dict(name="changed-bytes", task="seg/2400S/00", exit=0, expect="reject"))
    copy(smoke, "other-task")
    cases.append(dict(name="other-task", task="seg/2400S/01", exit=0, expect="reject"))
    d = copy(odd, "false-identical")
    edit(d, lambda r: r["arms"]["cand"].update(got_sha256="0" * 64))
    cases.append(dict(name="false-identical", task="seg/75L/01", exit=0, expect="reject"))
    d = copy(smoke, "other-binary")
    edit(d, lambda r: r["arms"]["cand"].update(binary=r["arms"]["base"]["binary"][::-1]))
    cases.append(dict(name="other-binary", task="seg/2400S/00", exit=0, expect="reject"))
    d = copy(odd, "swapped-order")
    edit(d, lambda r: r.update(order=r["order"][::-1]))
    cases.append(dict(name="swapped-order", task="seg/75L/01", exit=0, expect="reject"))
    adverse(copy(smoke, "smoke-adverse"), "2400S", 0)
    cases.append(dict(name="smoke-adverse", task="seg/2400S/00", exit=0, expect="reject"))
    adverse(copy(odd, "adverse-measured"), "75L", 1)
    cases.append(dict(name="adverse-measured", task="seg/75L/01", exit=0, expect="accept"))
    (HERE / "qualify" / "cases.json").write_text(json.dumps(cases, indent=1) + "\n")
    print(f"{len(cases)} cases")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
