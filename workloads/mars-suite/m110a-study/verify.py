"""Read-only controller verifier, no target binary or NumPy import."""

import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from plan import KAT, PINS, encode, payload, require, sha
from parts import public_task
from score import evaluate, executable


def hash64(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)


def validated(folder, task_id, seed, head, data, receipt, *, cached=None):
    require(0 < len(head) <= 128 << 10 and 0 < len(data) < 12 << 20, "receipt size")
    require(sha(head + data) + "\n" == receipt, "output checksum")
    header = json.loads(head)
    require(head == encode(header) and type(header["seed"]) is int, "noncanonical input header")
    if cached is None:
        raw = (folder / "lock.json").read_bytes()
        lock = json.loads(raw)
        ledger = None
        pin = sha(raw)
    else:
        pin, lock, ledger = cached
    row, pairs = public_task(task_id, seed, folder, ledger)
    arch, lane = lock["arch"], lock["lane"]
    require(arch in ("x86_64", "arm64") and lane == "public" and "provider" not in lock, "lane")
    require(lock["pin"] == PINS["modem"]["commit"] and lock["numpy"] == PINS["numpy"][arch], "build")
    require(
        lock["observer"] == PINS["modem"]["observer"]
        and lock["experiment"] == PINS["modem"]["experiment"],
        "experiment revision",
    )
    require(
        all(
            header[k] == value
            for k, value in {
                "schema": 1,
                "task": task_id,
                "seed": row["seed"],
                "replay_id": row["replay_id"],
                "case": sha(encode(row)),
                "arch": arch,
                "source": lock["pin"],
                "panel": row["panel"],
                "lane": lane,
                "lock": pin,
            }.items()
        ),
        "identity",
    )
    machine, abi = ("x86_64", "3.12.") if arch == "x86_64" else ("aarch64", "3.13.")
    rt = header["runtime"]
    require(
        rt["machine"] == machine
        and rt["os"] == "linux"
        and rt["numpy"] == "2.2.6"
        and rt["python"].startswith(abi)
        and not rt.get("emulated", False),
        "worker runtime",
    )
    msg = payload(row, folder)
    m, inputs = header["master"], header["inputs"]
    require(
        sha(msg) == m["payload_sha256"]
        and m["embedded_eom"] == msg.find(bytes.fromhex("d2a6a54d"))
        and all(hash64(m[k]) for k in ("wav", "pcm"))
        and type(m["frames"]) is int
        and 0 < m["frames"] <= 8640000
        and 0 <= m["rail"] <= m["frames"],
        "master",
    )
    fixed = lock.get("frozen", {}).get(row["id"])
    if fixed:
        require(
            m == dict(fixed["metadata"], authority="frozen") and fixed["wav"] == m["wav"], "fixed input"
        )
    elif "frozen" in lock and task_id != KAT:
        raise ValueError("unassigned frozen input")
    elif row.get("published"):
        require(m["authority"] == "published" and row["reference"] == m["wav"], "published file")
    elif row["tx"] == "none":
        require(m["authority"] == "synthetic" and m["frames"] == 480000, "negative")
    else:
        require(
            m["authority"] == "regenerated"
            and m["tx"] == row["tx"]
            and m["mode"] == row["mode"]
            and hash64(m["clean16_sha256"])
            and hash64(m["tx_wav_sha256"])
            and m["total_frames"] == m["frames"] + row["cut_samples"]
            and m["active_frames"] == m["tx_active_end"] - m["tx_active_start"]
            and 48000 <= m["total_frames"] - m["active_frames"] <= 48005,
            "clean signal",
        )
        if row["sim"] == "m110d_chan":
            c = m["channel"]
            # m110d_chan counts explicit paths. AWGN uses an implicit unity
            # path with an empty vector. Fading uses two explicit paths.
            expected = {"white": ("awgn", "0"), "fading": ("custom", "2")}
            require(
                int(c["seed"]) == row["seed"]
                and int(c["fs"]) == 9600
                and float(c["snr_db"]) == row["target_snr_db"]
                and float(c["noise_bw_hz"]) == 3000
                and int(c["clipped"]) == 0
                and row["condition"] in expected
                and (c["preset"], c["paths"]) == expected[row["condition"]]
                and all(hash64(m[k]) for k in ["fir", "input_9600", "output_9600"]),
                "channel metadata",
            )
        if row["sim"] in ("pathsim", "signal_lab", "hfchansim"):
            import math

            cmd = row["target_snr_db"]
            if row["sim"] == "pathsim":
                cmd -= 0.40
            if row["sim"] == "hfchansim":
                cmd += 10 * math.log10(m["active_frames"] / m["total_frames"]) - 10 * math.log10(8)
            require(abs(m["sim_snr_arg_db"] - cmd) <= 0.000501, "historical SNR argument")
        if row["stimulus"] == "truncated":
            require(24000 < m["cut_at"] < m["active_frames"] + 24000, "truncation")
    if row["panel"] == "H":
        require(
            m["historical"] == ("identical" if m["wav"] == row["reference"] else "different-file"),
            "historical equality class",
        )
    if task_id == KAT:
        require(
            m["wav"] == "361b4892851e4a1bea5210aad6554ae8c90d00f233fa117551b98c92e2715591"
            and m["pcm"] == "5507f79edb68bc8797ab79b996ce52e0de52d4a3754da46e543fedecf3c5b268"
            and m["frames"] == 105600,
            "known-answer master",
        )
        if "MF" in inputs:
            require(
                inputs["MF"] == "3681106bac1b597d17d0a7f38649d1583d9dfd74252b75d3ee68792daae350cf",
                "known-answer IQ",
            )
    lines = data.splitlines(keepends=True)
    require(pairs and len(lines) == len(pairs) and set(inputs) == {p for p, _ in pairs}, "coverage")
    require(
        all(hash64(h) for h in inputs.values())
        and all(inputs[p] == m["pcm"] for p in ("ML", "KF", "KL") if p in inputs)
        and set(inputs) <= {"MF", "ML", "KF", "KL"},
        "profile inputs",
    )
    result = []
    for line, (p, v) in zip(lines, pairs):
        got = json.loads(line)
        require(
            encode(got) == line
            and got["profile"] == p
            and got["variant"] == v
            and got["header"] == sha(head)
            and got["binary"] == lock["files"]["bin/" + executable(p, v)]
            and got["input"] == inputs[p],
            "observation identity",
        )
        score = evaluate(p, v, got["data"], msg, row, m["frames"])
        require(encode(got["score"]) == encode(score), "score disagrees with delivery evidence")
        result.append(got)
    return header, result


def verify(task_id, seed, path, status, folder=HERE):
    require(str(status) == "0", "worker exit")
    dest = Path(path)
    files = [dest / n for n in ("input.json", "observations.jsonl", "receipt.sha256")]
    require(
        all(f.is_file() and not f.is_symlink() and f.stat().st_size < 12 << 20 for f in files),
        "receipt file",
    )
    return validated(
        folder, task_id, seed, files[0].read_bytes(), files[1].read_bytes(), files[2].read_text()
    )


if __name__ == "__main__":
    try:
        verify(*sys.argv[1:])
    except Exception as e:
        print(f"invalid study receipt ({type(e).__name__}) {str(e)[:160]}", file=sys.stderr)
        raise SystemExit(1)
