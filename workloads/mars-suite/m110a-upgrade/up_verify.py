"""Read-only controller verifier. No target binary and no NumPy import.

The checks are the study's (m110a-study/verify.py) with the upgrade's assignment, arms and
outcomes in place of the study's. The channel check knows every simulator and condition pair of
the plan, white noise through m110d_chan included (`awgn`, no explicit path).
"""

import json
import math
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import candidate
import upgrade
from up_score import outcome
from upgrade import KAT, PINS, encode, require, sha

KAT_WAV = "361b4892851e4a1bea5210aad6554ae8c90d00f233fa117551b98c92e2715591"
KAT_PCM = "5507f79edb68bc8797ab79b996ce52e0de52d4a3754da46e543fedecf3c5b268"
KAT_IQ = "3681106bac1b597d17d0a7f38649d1583d9dfd74252b75d3ee68792daae350cf"
RUNTIME = {"x86_64": ("x86_64", "3.12."), "arm64": ("aarch64", "3.13.")}
NUMPY = "2.2.6"
CHANNEL = {"white": ("awgn", "0"), "fading": ("custom", "2")}   # m110d_chan counts explicit paths


def hash64(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)


def master(row, m, msg):
    require(sha(msg) == m["payload_sha256"] and m["embedded_eom"] == msg.find(bytes.fromhex("d2a6a54d"))
            and all(hash64(m[k]) for k in ("wav", "pcm")) and type(m["frames"]) is int
            and 0 < m["frames"] <= 8640000 and 0 <= m["rail"] <= m["frames"], "master")
    if row["tx"] == "none":
        require(m["authority"] == "synthetic" and m["frames"] == 480000, "negative")
        return
    require(m["authority"] == "regenerated" and m["tx"] == row["tx"] and m["mode"] == row["mode"]
            and hash64(m["clean16_sha256"]) and hash64(m["tx_wav_sha256"])
            and m["total_frames"] == m["frames"] + row["cut_samples"]
            and m["active_frames"] == m["tx_active_end"] - m["tx_active_start"]
            and 48000 <= m["total_frames"] - m["active_frames"] <= 48005, "clean signal")
    sim = row["sim"]
    require(sim in ("none", "m110d_chan", "pathsim", "signal_lab", "hfchansim"), "simulator")
    if sim == "m110d_chan":
        c = m["channel"]
        require(row["condition"] in CHANNEL and int(c["seed"]) == row["seed"] and int(c["fs"]) == 9600
                and float(c["snr_db"]) == row["target_snr_db"] and float(c["noise_bw_hz"]) == 3000
                and int(c["clipped"]) == 0 and (c["preset"], c["paths"]) == CHANNEL[row["condition"]]
                and all(hash64(m[k]) for k in ["fir", "input_9600", "output_9600"]), "channel metadata")
    elif sim != "none":
        cmd = row["target_snr_db"]
        if sim == "pathsim":
            cmd -= 0.40
        if sim == "hfchansim":
            cmd += 10 * math.log10(m["active_frames"] / m["total_frames"]) - 10 * math.log10(8)
        require(abs(m["sim_snr_arg_db"] - cmd) <= 0.000501, "historical SNR argument")
    else:
        require(row["condition"] in ("clean", "truncated"), "clean condition")
    if row["stimulus"] == "truncated":
        require(24000 < m["cut_at"] < m["active_frames"] + 24000, "truncation")


def validated(folder, task_id, seed, head, data, receipt, *, cached=None):
    require(0 < len(head) <= 128 << 10 and 0 < len(data) < 12 << 20, "receipt size")
    require(sha(head + data) + "\n" == receipt, "output checksum")
    header = json.loads(head)
    require(head == encode(header) and type(header["seed"]) is int, "noncanonical input header")
    if cached is None:
        raw = (folder / "lock.json").read_bytes()
        cached = sha(raw), json.loads(raw)
    pin, lock = cached
    arch, lane = lock["arch"], lock["lane"]
    require(arch in ("x86_64", "arm64") and lane in upgrade.LANES and lock["design"] == PINS["design"]
            and lock["candidate"] == PINS["candidate"]["commit"], "bundle identity")
    row, pairs = upgrade.task(task_id, seed, lane, folder, arch)
    want = dict(schema=1, design=PINS["design"], task=task_id, seed=row["seed"], replay_id=row["replay_id"],
                case=sha(encode(row)), arch=arch, candidate=lock["candidate"], panel=row["panel"],
                groups=upgrade.groups(row), lane=lane, lock=pin)
    require(all(header[k] == v for k, v in want.items()), "identity")
    machine, abi = RUNTIME[arch]
    rt = header["runtime"]
    require(rt["machine"] == machine and rt["os"] == "linux" and rt["numpy"] == NUMPY
            and rt["python"].startswith(abi) and not rt.get("emulated", False), "worker runtime")
    msg = upgrade.payload(row, folder)
    m, inputs = header["master"], header["inputs"]
    master(row, m, msg)
    if task_id == KAT:
        require(m["wav"] == KAT_WAV and m["pcm"] == KAT_PCM and m["frames"] == 105600, "known-answer master")
        require(inputs.get("MF", KAT_IQ) == KAT_IQ, "known-answer IQ")
        if lane == "reference":
            fixture = json.loads((folder / "pins.json").read_text())["brain_reference"]["fixture_native_tx"]
            require(m["tx_control"]["native_tx_sha256"] == fixture, "reference transmitter fixture")
    lines = data.splitlines(keepends=True)
    require(pairs and len(lines) == len(pairs) and set(inputs) == {p for p, _ in pairs}, "coverage")
    require(all(hash64(h) for h in inputs.values())
            and all(inputs[p] == m["pcm"] for p in ("ML", "KF", "KL") if p in inputs)
            and inputs.get("BF") == inputs.get("BL"), "profile inputs")
    result = []
    for line, (p, arm) in zip(lines, pairs):
        got = json.loads(line)
        require(encode(got) == line and set(got) == {"profile", "arm", "binary", "input", "header", "data", "outcome"}
                and got["profile"] == p and got["arm"] == arm and got["header"] == sha(head)
                and got["binary"] == lock["files"]["bin/" + candidate.executable(p, arm)]
                and got["input"] == inputs[p], "observation identity")
        require(encode(got["outcome"]) == encode(outcome(p, arm, got["data"], msg, row, m["frames"])),
                "outcome disagrees with the receiver evidence")
        result.append(got)
    require(any(r["outcome"]["status"] in ("scored", "unscored") for r in result),
            "no receiver produced evidence")
    return header, result


def verify(task_id, seed, path, status, folder=HERE):
    require(str(status) == "0", "worker exit")
    dest = Path(path)
    files = [dest / n for n in ("input.json", "observations.jsonl", "receipt.sha256")]
    require(all(f.is_file() and not f.is_symlink() and f.stat().st_size < 12 << 20 for f in files),
            "receipt file")
    return validated(folder, task_id, seed, files[0].read_bytes(), files[1].read_bytes(), files[2].read_text())


if __name__ == "__main__":
    try:
        verify(*sys.argv[1:])
    except Exception as e:
        print(f"invalid upgrade receipt ({type(e).__name__}) {str(e)[:160]}", file=sys.stderr)
        raise SystemExit(1)
