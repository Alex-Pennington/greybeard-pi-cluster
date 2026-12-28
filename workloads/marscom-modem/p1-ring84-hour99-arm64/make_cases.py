"""Write qualify/ from the real smoke attempt seg/2400S/00, the one attempt the cluster's measurement keeps. Standard library.

    python3 -I make_cases.py SMOKE_ATTEMPT_DIR

One accept case, the attempt as it came, and ten rejected cases, each changing one thing. One of them is a real-looking
wrong decode, restated consistently: the verifier accepts such a result on any other task as a measurement, and rejects
it here only because the smoke task must be exact.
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


def main(smoke):
    cases = [dict(name="good", task="seg/2400S/00", exit=0, expect="accept")]
    copy(smoke, "good")

    def reject(name, fn=None, task="seg/2400S/00"):
        d = copy(smoke, name)
        if fn:
            fn(d)
        cases.append(dict(name=name, task=task, exit=0, expect="reject"))
    reject("wrong-count", lambda d: edit(d, lambda r: r["arms"]["cand"].update(wrong=r["arms"]["cand"]["wrong"] + 1)))

    def flip(d):
        got = bytearray(zlib.decompress((d / "got-base.z").read_bytes()))
        got[0] ^= 1
        (d / "got-base.z").write_bytes(zlib.compress(bytes(got), 9))
    reject("changed-bytes", flip)
    reject("other-task", task="seg/2400S/01")
    reject("false-identical", lambda d: edit(d, lambda r: r["arms"]["cand"].update(got_sha256="0" * 64)))
    reject("other-binary", lambda d: edit(d, lambda r: r["arms"]["cand"].update(binary=r["arms"]["base"]["binary"][::-1])))
    reject("swapped-order", lambda d: edit(d, lambda r: r.update(order=r["order"][::-1])))
    reject("smoke-adverse", lambda d: adverse(d, "2400S", 0))
    reject("other-pins", lambda d: edit(d, lambda r: r["pins"].update(modem_cand=r["pins"]["modem_base"])))
    def bomb(d):                                   # 15 MB of zeros in 15 KB: more than the bound of this segment
        (d / "got-cand.z").write_bytes(zlib.compress(bytes(15_000_000), 9))
    reject("oversized-stream", bomb)
    reject("short-segment", lambda d: edit(d, lambda r: r.update(segment_s=30)))
    (HERE / "qualify" / "cases.json").write_text(json.dumps(cases, indent=1) + "\n")
    print(f"{len(cases)} cases")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
