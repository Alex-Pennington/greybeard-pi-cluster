"""Positive and negative controls on a local qualification receipt. No radio or cluster access."""

from copy import deepcopy
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from plan import KAT, encode, get_row, payload, require, sha
from provider_runtime import verifier


def controls(bundle, attempt):
    h, records = verify(KAT, 990001, attempt, 0, bundle)
    row = get_row(KAT, 990001, bundle)
    expected = payload(row, bundle)
    tested = []

    def reject(what, edit, task=KAT, seed=990001):
        # Recalculate every outer checksum. The error must reach the semantic checks.
        header, obs = deepcopy(h), deepcopy(records)
        edit(header, obs)
        head = encode(header)
        for o in obs:
            o["header"] = sha(head)
        blob = b"".join(map(encode, obs))
        try:
            validated(bundle, task, seed, head, blob, sha(head + blob) + "\n")
        except (KeyError, ValueError, TypeError, IndexError):
            tested.append(what)
        else:
            raise ValueError("accepted tampered receipt: " + what)

    noop = lambda a, b: None
    reject("seed", noop, seed=1)
    reject("wrong task", noop, task="h0000")
    reject("wrong ID", lambda h, r: h.update(replay_id="other"))
    reject("runtime", lambda h, r: h["runtime"].update(emulated=True))
    reject("missing architecture", lambda h, r: h.pop("arch"))
    reject("wrong lock", lambda h, r: h.update(lock="0" * 64))
    reject("wrong master", lambda h, r: h["master"].update(wav="a" * 64))
    reject("payload substitution", lambda h, r: h["master"].update(payload_sha256="0" * 64))
    reject("wrong binary", lambda h, r: r[0].update(binary="f" * 64))
    reject("missing profile", lambda h, r: r.pop())
    reject("duplicate", lambda h, r: r.append(r[0]))
    reject("duplicate profile", lambda h, r: r.__setitem__(1, r[0]))
    reject("invalid clock", lambda h, r: r[1]["data"]["clock"].update(wall_us=1))
    reject("short recording", lambda h, r: r[1]["data"]["clock"].update(supplied=0))
    reject("out of order", lambda h, r: r[1]["data"]["messages"][0]["chunks"][0].__setitem__(0, -1))
    reject("incorrect score", lambda h, r: r[0]["score"].update(payload_exact=False))
    reject("wrong byte count", lambda h, r: r[0]["score"].update(bytes=63))
    reject("wrong bytes", lambda h, r: r[0]["data"]["messages"][0].update(data=bytes(64).hex()))
    reject("wrong end", lambda h, r: r[0]["data"]["messages"][0].update(eom=False))
    reject("truncated", lambda h, r: r[1]["data"]["messages"][0]["chunks"].pop())
    if h["lane"] == "public":
        reject("fallback", lambda h, r: r[1]["data"]["clock"].update(fallback=True))
        reject("unselected variant", lambda h, r: r[-2]["data"].update(markers={}))
        reject("unreported drop", lambda h, r: r[1]["data"]["clock"].update(drops=1))
        reject("oracle", lambda h, r: r[2]["data"]["settings"].append("--expect-file"))
        d = deepcopy(records[2]["data"])
        d["messages"][0]["eom_bit_errors"] = 1
        # Sufficient delivered bytes, imperfect marker.
        s = evaluate("KF", "stock", d, expected, dict(row, id="trial"), h["master"]["frames"])
        require(s["bytes_exact"] and not s["strict_exact"], "strict EOM split")
        d.update(messages=[], acquired=0)
        s = evaluate("KF", "stock", d, expected, dict(row, id="trial"), h["master"]["frames"])
        require(s["payload_exact"] is False and s["missing"] == len(expected), "valid scientific miss")
        s = evaluate(
            "KF", "stock", d, b"", dict(row, id="none", stimulus="null"), h["master"]["frames"]
        )
        require(s["payload_exact"] is None and not s["false_complete"], "null control")
    else:
        reject("callback", lambda h, r: r[0]["data"]["callbacks"].pop())
        reject("carrier", lambda h, r: r[0]["data"].update(acquired=200))
        reject("TX fixture", lambda h, r: h["master"]["tx_control"].update(native_tx_sha256="0" * 64))
    d = deepcopy(records[1]["data"])
    d["clock"]["starved"] += 1
    s = evaluate(
        records[1]["profile"], "stock", d, expected, dict(row, id="trial"), h["master"]["frames"]
    )
    require(s["timely_exact"] is None and s["payload_exact"], "starvation is unverified timing")
    print(h["arch"], h["lane"], len(tested), "corruptions rejected, controls passed")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("bundle", type=Path)
    p.add_argument("attempt", type=Path)
    p.add_argument("--provider", type=Path)
    a = p.parse_args()
    impl = verifier(a.provider)
    validated, verify, evaluate = impl.validated, impl.verify, impl.evaluate
    controls(a.bundle, a.attempt)
