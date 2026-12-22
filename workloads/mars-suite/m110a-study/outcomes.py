"""Compare repeat passes of a single study bundle. Use only verified private receipts."""

import argparse
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from plan import KAT, encode, require, sha
from provider_runtime import verifier

FORMAT = "m110a-outcome-v1"
COUNTS = {"public": 13145, "reference": 18169}
HEX = re.compile("[0-9a-f]{64}")


def select(obj, keys):
    return {key: obj[key] for key in keys.split() if key in obj}


def message(m):
    payload = bytes.fromhex(m["data"])
    return dict(
        select(
            m, "mode complete eom eom_source eom_bit_errors accepted quality verdict route selection"
        ),
        bytes=len(payload),
        sha256=sha(payload),
    )


def observation(r):
    d = r["data"]
    return dict(
        select(r, "profile variant binary input"),
        receiver=select(d, "acquired ambiguous markers"),
        messages=[message(m) for m in d["messages"]],
        score=select(
            r["score"],
            "payload_exact bytes_exact strict_exact eom acquired complete wrong_delivered "
            "possible_false_complete bytes delivered_sha256 messages candidate_active accepted "
            "ordered mode quality prefix overlap_bit_errors missing extra false_complete accepted_wrong",
        ),
    )


def digest(header, records):
    """The verifier has checked the original bytes and established the observation order."""
    stable = dict(
        format=FORMAT,
        identity=select(header, "schema source lock arch lane task replay_id panel case seed"),
        master=select(
            header["master"],
            "authority payload_sha256 tx_wav_sha256 clean16_sha256 before_cut_pcm pcm wav frames",
        ),
        observations=[observation(r) for r in records],
    )
    return sha(encode(stable))


def primary_root(report):
    """Exclude qualification from the root, but require a verified qualification and full coverage."""
    require(report["format"] == FORMAT, "unknown outcome format")
    require(report["arch"] in ("arm64", "x86_64") and report["lane"] in COUNTS, "lane")
    require(HEX.fullmatch(report["bundle"]), "bundle digest")
    tasks = report["tasks"]
    require(isinstance(tasks, dict) and KAT not in tasks, "primary task set")
    qual = report["qualification"]
    require(qual is None or HEX.fullmatch(qual), "qualification digest")
    require(all(HEX.fullmatch(value) for value in tasks.values()), "task digest")
    require(len(tasks) <= COUNTS[report["lane"]], "excess tasks")
    if qual is None or report["invalid"] or report["conflicts"] or len(tasks) != COUNTS[report["lane"]]:
        return None
    return sha(encode(select(report, "format arch lane bundle tasks")))


def export(out, arch, lane, bundle, assigned, verified, stats):
    require(len(assigned) == COUNTS[lane] + 1 and KAT in assigned, "unexpected assignment set")
    require(set(verified) <= assigned, "extra task")
    report = dict(
        format=FORMAT,
        arch=arch,
        lane=lane,
        bundle=bundle,
        qualification=verified.get(KAT),
        tasks={key: value for key, value in verified.items() if key != KAT},
        invalid=stats.get("invalid", 0),
        conflicts=stats.get("conflicts", 0),
    )
    report["root"] = primary_root(report)
    path = out / f"outcomes-{arch}-{lane}.json"
    path.write_bytes(encode(report))
    return dict(
        file=path.name,
        format=FORMAT,
        qualification=report["qualification"],
        root=report["root"],
        verified=len(report["tasks"]),
        expected=COUNTS[lane],
    )


def read(path):
    raw = path.read_bytes()
    report = json.loads(raw)
    require(encode(report) == raw and report["root"] == primary_root(report), "invalid outcome file")
    return report


def compare(a, b):
    require(all(a[k] == b[k] for k in ("format", "arch", "lane", "bundle")), "different packages")
    x, y = a["tasks"], b["tasks"]
    changed = sorted(k for k in x.keys() & y.keys() if x[k] != y[k])
    qual = a["qualification"] != b["qualification"]
    complete = a["root"] is not None and b["root"] is not None and x.keys() == y.keys()
    result = dict(
        complete=complete,
        qualification_changed=qual,
        changed=changed,
        left_only=sorted(x.keys() - y.keys()),
        right_only=sorted(y.keys() - x.keys()),
        common=len(x.keys() & y.keys()),
    )
    return result, (int(bool(changed or qual)) if complete else 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    one = commands.add_parser("receipt", help="check a receipt against an audited unpacked bundle")
    one.add_argument("bundle", type=Path)
    one.add_argument("attempt", type=Path)
    one.add_argument("task")
    one.add_argument("seed", type=int)
    one.add_argument("status", type=int)
    one.add_argument("--provider", type=Path)
    two = commands.add_parser("compare", help="compare two outcome files from review.py")
    two.add_argument("left", type=Path)
    two.add_argument("right", type=Path)
    args = parser.parse_args()
    if args.action == "receipt":
        impl = verifier(args.provider)
        header, records = impl.verify(args.task, args.seed, args.attempt, args.status, args.bundle)
        print(digest(header, records))
        return 0
    result, status = compare(read(args.left), read(args.right))
    print(encode(result).decode().strip())
    return status


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, OSError, IndexError, AttributeError) as e:
        print("invalid comparison input (%s)" % type(e).__name__, file=sys.stderr)
        raise SystemExit(2)
