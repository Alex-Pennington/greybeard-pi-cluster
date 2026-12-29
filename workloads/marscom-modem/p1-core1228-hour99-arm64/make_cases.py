"""Write qualify/ from the real smoke attempt seg/2400S/00, the one attempt the cluster's measurement keeps. Standard library.

    python3 -I make_cases.py SMOKE_ATTEMPT_DIR

One accept case, the attempt as it came, and rejected cases, each changing one thing. One of them is a real-looking
wrong decode, restated consistently: the verifier accepts such a result on any other task as a measurement, and rejects
it here only because the smoke task must be exact.

Four more accept cases are made of the same attempt moved to the task seg/2400S/01 (the smoke task must be exact, so a
measurement that is not exact needs another task): a failure in the candidate only, in the baseline only, in both arms,
and a stream longer than the segment but under the verifier's cap. They are accepted as measurements; the offline tests
check the verdict each one gets in summarize.py. Two rejected cases hold a stream over the cap, on the smoke task and
on seg/2400S/01.
"""
import json
import shutil
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hour99 as H  # noqa: E402
import verify as V  # noqa: E402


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


def moved(smoke, name, segment, base, cand):
    """The smoke attempt as a result of segment `segment` of 2400S. base and cand are (delivered bytes or None for the
    exact payload, failed message or None). A failed arm carries what task.py writes for one: found none, no message."""
    mode = "2400S"
    d = copy(smoke, name)
    sent = H.payload(mode, segment)
    r = json.loads((d / "result.json").read_text())
    seed = H.seed(mode, segment)
    r.update(segment=segment, seed=seed, phase=H.phase(mode, segment), bytes=len(sent), payload_sha256=H.sha256(sent),
             order=list(H.ARMS) if seed % 2 == 0 else list(H.ARMS[::-1]))
    for arm, (got, failed) in (("base", base), ("cand", cand)):
        got = sent if got is None else got
        (d / f"got-{arm}.z").write_bytes(zlib.compress(got, 9))
        a = r["arms"][arm]
        a.update(H.errors(sent, got), got_sha256=H.sha256(got), got_bytes=len(got), failed=failed)
        if failed is not None:
            a.update(found="none", messages=0, eom=False)
        a["exact"] = H.exact(mode, a)
    r["identical"] = H.same_arms(r["arms"]["base"], r["arms"]["cand"])
    (d / "result.json").write_text(json.dumps(r, indent=1, sort_keys=True) + "\n")
    return sent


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
    cap = V.CAP_FACTOR * len(H.payload("2400S", 0)) + V.CAP_PAD
    reject("stream-over-cap", lambda d: (d / "got-cand.z").write_bytes(zlib.compress(bytes(cap + 1), 9)))
    # a consistent record of a stream over the cap, off the smoke task: refused for its size alone
    over = H.payload("2400S", 1) + bytes(V.CAP_FACTOR * len(H.payload("2400S", 1)) + V.CAP_PAD)
    moved(smoke, "stream-over-cap-measurement", 1, (None, None), (over, None))
    cases.append(dict(name="stream-over-cap-measurement", task="seg/2400S/01", exit=0, expect="reject"))
    for name, base, cand in (("failed-cand-only", (None, None), (b"", "RunError: candidate crashed")),
                             ("failed-base-only", (b"", "RunError: baseline crashed"), (None, None)),
                             ("failed-both", (b"", "RunError: boom"), (b"", "RunError: boom"))):
        moved(smoke, name, 1, base, cand)
        cases.append(dict(name=name, task="seg/2400S/01", exit=0, expect="accept"))
    moved(smoke, "overlong-under-cap", 1, (None, None), (H.payload("2400S", 1) + bytes(50_000), None))
    cases.append(dict(name="overlong-under-cap", task="seg/2400S/01", exit=0, expect="accept"))
    (HERE / "qualify" / "cases.json").write_text(json.dumps(cases, indent=1) + "\n")
    print(f"{len(cases)} cases")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
