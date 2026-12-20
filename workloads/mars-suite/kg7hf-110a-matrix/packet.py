"""Offline replay of KG7HF's eight 110A matrix samples (Python 3.10+)."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ARCHIVE = "28e6700e1703f8ec82040e75abbbaf1edbedbf6d4470a26dd4ae0a27086a679f"
TOOLS = {"paul": "m110_app_decode", "alex": "stream_vs_whole"}
PINS = {
    "kg7hf/modem-core": "066305602abefad3599f15b6dbbbc1760db6f089",
    "kg7hf/modem-workspace": "e4fb1e4e2d196b76a61f3d44e1096c4a17a1cc0f",
    "kg7hf/waveform-generator": "8a1c44095d47ca3beef0c6e3eb56896532af359a",
    "bubnikv/pathsim": "b5fa9aef68a0c2cdd2895f149e9baf5f3bccef51",
    "Alex-Pennington/greybeard-ale-public": "94bbc11a6d23b5ab2fa2b55fa8da81081356d80b",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inputs(folder, row):
    for name, size, sha in (("rx.wav", "wav_size", "render_sha256"),
                            ("payload.bin", "payload_size", "payload_sha256")):
        path = folder / name
        require(path.stat().st_size == int(row[size]) and digest(path) == row[sha],
                f"wrong input {path}")


def references(root):
    with (HERE / "reference.csv").open() as f:
        rows = list(csv.DictReader(f))
    ids = {r["replay_id"] for r in rows}
    require(len(rows) == len(ids) == 8 and ids == {p.name for p in (root / "samples").iterdir()},
            "expected eight distinct matrix samples")
    with (root / "data/cases.csv").open() as f:
        published = [r for r in csv.DictReader(f) if r["replay_id"] in ids]
    require(len(published) == 8 and {r["replay_id"] for r in published} == ids, "case mapping")
    for r in rows:
        key = r["replay_id"]
        original = next(x for x in published if x["replay_id"] == key)
        require(all(original[k] == v for k, v in r.items() if k not in ("wav_size", "payload_size")),
                f"reference differs from KG7HF for {key}")
        inputs(root / "samples" / key, r)
    return rows


def stage(archive, dest):
    require(digest(archive) == ARCHIVE, "wrong matrix extension SHA-256")
    dest.mkdir()
    with zipfile.ZipFile(archive) as z:
        z.extractall(dest)
    root = dest / "110a-matrix-extension"
    require(json.loads((root / "reproduce/source-revisions.json").read_text()) == PINS, "pins")
    references(root)


def commands(mode):
    flags = ("--engine adaptive --loss-of-lock-frames 1000000 --cw-cancel --timing-track"
             if mode.startswith("75") else
             "--engine siso --cw-cancel --timing-track --turbo-cir-smoothing 0.5 "
             "--turbo-cir-adaptive 8 --turbo-cir-noise-aware")
    return {
        "paul": ["rx.wav", "--expect-file", "payload.bin", "--single-burst",
                 *flags.split(), "--maximum-payload-octets", "4096"],
        "alex": ["--expect", "payload.bin", "--dump", "decoded", "rx.wav"],
    }


def counts(data, want):
    return dict(mismatches=sum(a != b for a, b in zip(data, want)),
                missing=max(0, len(want) - len(data)), extra=max(0, len(data) - len(want)))


def fields(text, prefix, count=1):
    lines = [s.strip() for s in text.splitlines() if s.strip().startswith(prefix + "=")]
    require(len(lines) == count, f"expected {count} {prefix} lines")
    if not lines:
        return {}
    pairs = [token.split("=", 1) for token in lines[0].split()]
    result = dict(pairs)
    require(len(result) == len(pairs), f"duplicate {prefix} fields")
    return result


def kg7hf(text, rc, want):
    summaries = [s for s in text.splitlines() if s.startswith("summary ")]
    require(len(summaries) == 1, "missing or duplicate summary")
    s = fields(summaries[0][8:], "decoded_bursts")
    n = int(s["decoded_bursts"])
    require(n in (0, 1) and s["audio_quality"] == "pass" and s["required_exact_payloads"] == "1",
            "unexpected burst count or input quality")
    verdict = fields(text, "exact_payload", n)
    eom = fields(text, "eom", n)
    data = bytes.fromhex(fields(text, "payload_hex", n).get("payload_hex", ""))
    diff = counts(data, want)
    errors = int(eom["eom_bit_errors"]) if n else None
    exact = data == want and errors == 0
    require(s["exact_payloads"] == str(int(exact)) and rc == 1 - exact, "KG7HF exit or summary")
    if n:
        require(errors >= 0 and eom["eom"] == ("found" if errors <= 2 else "not-found")
                and verdict["exact_payload"] == ("yes" if exact else "no")
                and int(verdict["expected_bytes"]) == len(want)
                and int(verdict["received_bytes"]) == len(data)
                and int(verdict["missing_bytes"]) == diff["missing"]
                and int(verdict["compared_bits"]) == 8 * min(len(want), len(data))
                and int(verdict["bit_errors"]) == sum((a ^ b).bit_count() for a, b in zip(data, want)), "KG7HF verdict")
    return dict(status="ok", acquired=n, exact=int(exact), bytes_exact=int(data == want),
                eom=int(eom.get("eom") == "found"), bytes=len(data)), dict(**diff, eom_errors=errors)


def receiver_hash(data):
    # stream_vs_whole prints this nonstandard FNV-1a offset.
    h = 1469598103934665603
    for b in data:
        h = ((h ^ b) * 1099511628211) % (1 << 64)
    return f"{h:016x}"


def greybeard(text, rc, want, folder):
    s = fields(text, "file")
    require(s["file"] == "rx.wav" and re.fullmatch(r"-?\d+\.\d{2}", s["whole_q"]), "file or quality")
    stats = dict(status="ok", mode=int(s["mode"]), whole_q=s["whole_q"])
    details, states = {}, []
    for path in ("whole", "stream"):
        data = (folder / f"decoded.{path}.bin").read_bytes()
        details[path] = counts(data, want)
        ok, eom = s[path + "_ok"], s[path + "_eom"]
        require(ok in ("0", "1") and eom in ("0", "1")
                and s[path + "_hash"] == receiver_hash(data)
                and s[path + "_exact"] == str(int(data == want))
                and int(s[path + "_bytes"]) == len(data), f"inconsistent {path} verdict")
        states.append((data, ok, eom))
        for key in ("ok", "eom", "bytes", "exact"):
            stats[path + "_" + key] = int(s[path + "_" + key])
    stats["same"] = int(states[0] == states[1])
    require(s["same"] == str(stats["same"]) and rc == 1 - stats["same"], "Greybeard exit or same")
    return stats, details


def replay(root, build, out, verify=False, case=None):
    rows = references(root)
    if case:
        rows = [r for r in rows if r["replay_id"] == case]
        require(len(rows) == 1, "unknown replay ID")
    info = json.loads((build / "build.json").read_text())
    require(info["sources"] == PINS, "build source revisions")
    tools = {k: build.resolve() / "bin" / name for k, name in TOOLS.items()}
    for exe in tools.values():
        require(digest(exe) == info["sha256"][exe.name], f"binary mismatch {exe.name}")
    if verify:
        require({p.name for p in out.iterdir()} == {"report.json", *(r["replay_id"] for r in rows)},
                "unexpected or missing case")
    else:
        out.mkdir()
    records = []
    for r in rows:
        key = r["replay_id"]
        folder = out / key
        if not verify:
            folder.mkdir()
            for name in ("rx.wav", "payload.bin"):
                (folder / name).write_bytes((root / "samples" / key / name).read_bytes())
        for rx, args in commands(r["mode"]).items():
            inputs(folder, r)
            exe = tools[rx]
            meta = dict(case=key, receiver=exe.name, args=args, sha256=info["sha256"][exe.name],
                        wav=r["render_sha256"], payload=r["payload_sha256"])
            path = folder / (rx + ".json")
            stdout = folder / (rx + ".out")
            stderr = folder / (rx + ".err")
            if not verify:
                with stdout.open("xb") as output, stderr.open("xb") as errors:
                    proc = subprocess.run([exe, *args], cwd=folder, stdout=output,
                                          stderr=errors, timeout=600, check=False)
                path.write_text(json.dumps(dict(**meta, exit=proc.returncode)))
            saved = json.loads(path.read_text())
            rc = saved.pop("exit")
            require(type(rc) is int and saved == meta and stderr.is_file(), f"attempt identity {key}/{rx}")
            inputs(folder, r)
            want = (folder / "payload.bin").read_bytes()
            text = stdout.read_text()
            stats, details = (kg7hf(text, rc, want) if rx == "paul"
                              else greybeard(text, rc, want, folder))
            delta = {k: dict(expected=r[rx + "_" + k], observed=v)
                     for k, v in stats.items() if str(v) != r[rx + "_" + k]}
            records.append(dict(**meta, exit=rc, stats=stats, details=details, differences=delta,
                                stdout_sha256=digest(stdout), stderr_sha256=digest(stderr)))
        expected_files = {"payload.bin", "rx.wav", "decoded.whole.bin", "decoded.stream.bin"}
        expected_files.update(f"{rx}.{ext}" for rx in TOOLS for ext in ("json", "out", "err"))
        require({p.name for p in folder.iterdir()} == expected_files, f"unexpected files in {key}")
    report = out / "report.json"
    content = json.dumps(dict(build=info, records=records), indent=2, sort_keys=True) + "\n"
    if verify:
        require(report.read_text() == content, "report differs from raw evidence")
    else:
        report.write_text(content)
    differences = sum(bool(r["differences"]) for r in records)
    print(f"{len(records)} valid records, {differences} differ from historical rows")
    return int(bool(differences))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    prepare = actions.add_parser("stage")
    prepare.add_argument("archive", type=Path)
    prepare.add_argument("dest", type=Path)
    for name in ("run", "verify"):
        sub = actions.add_parser(name)
        for arg in ("root", "build", "out"):
            sub.add_argument(arg, type=Path)
        sub.add_argument("--case")
    args = parser.parse_args()
    if args.action == "stage":
        stage(args.archive, args.dest)
        return 0
    return replay(args.root, args.build, args.out, args.action == "verify", args.case)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(f"invalid or incomplete attempt: {exc}", file=sys.stderr)
        sys.exit(2)
