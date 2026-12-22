"""Derive the complete study ledger. No signal rendering or receivers run here."""

import csv
import hashlib
import itertools as it
import json
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / "pins.json").read_text())
VARIANTS = {
    r["variant"]: r["panels"]
    for r in csv.DictReader((HERE / "techniques.csv").read_text().splitlines())
}
WATCH = {
    "A-1200S-60008.greybeard.hfchansim": "arm-change-greybeard",
    "B-75S-awgn--6-70002.greybeard.pathsim": "arm-change-kg",
    "A-1200L-60001.greybeard.pathsim": "legacy-stream-only",
    "B-2400S-awgn-+8-70009.kg7hf.hfchansim": "legacy-whole-only",
}
KAT = "qualification"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def require(ok, what):
    if not ok:
        raise ValueError(what)


def encode(x):
    return (json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def new_cases(b):
    txs = ["kg7hf", "mars", "brain"]
    rates = [75, 150, 300, 600, 1200, 2400]
    modes = [str(q) + i for q in rates for i in "SL"]
    points = {}
    for m in b.values():
        k = m["base"].rsplit("-", 1)[0]
        points[k] = (
            m["mode"],
            int(m["payload_bytes"]),
            m["condition"],
            m["delay_ms"],
            m["spread_hz"],
            m["target_snr_db"],
        )
    require(len(points) == 61, "historical operating points")
    fresh = []

    def add(
        panel,
        block,
        tx,
        sim,
        mode,
        octets,
        condition,
        delay="",
        spread="",
        snr="",
        payload="",
        chan="",
        offset=0,
        point="",
        kind="positive",
        variant="",
    ):
        rid = ".".join([panel + "-" + block, tx, sim] + ([variant] if variant else []))
        fresh.append(
            dict(
                replay_id=rid,
                panel=panel,
                block_id=block,
                tx=tx,
                sim=sim,
                mode=mode,
                payload_bytes=octets,
                condition=condition,
                delay_ms=delay,
                spread_hz=spread,
                target_snr_db=snr,
                payload_seed=payload,
                channel_seed=chan,
                cut_samples=offset,
                point=point,
                stimulus=kind,
                detail=variant,
            )
        )

    for i, (mode, n) in enumerate(it.product(modes, [256, 512])):
        for tx in txs:
            add("C", f"C{i:03}", tx, "none", mode, n, "clean", payload=110000 + i)
    for i, ((point, params), rep) in enumerate(it.product(sorted(points.items()), range(8))):
        for tx in txs:
            add("D", f"D{i:03}", tx, "m110d_chan", *params, 120000 + i, 220000 + i, point=point)
    for i, (point, rep) in enumerate(it.product(["A-600L", "A-1200S", "A-2400S", "A-150L"], range(8))):
        for tx, j in it.product(txs, range(20)):
            add(
                "O",
                f"O{i:03}",
                tx,
                "m110d_chan",
                *points[point],
                130000 + i,
                230000 + i,
                offset=j,
                point=point,
                variant=f"cut{j:02}",
            )
    for i, (mode, cond, rep) in enumerate(it.product(modes, ["clean", "fading"], range(4))):
        rate = int(mode[:-1])
        p = f"B-{mode}-poor-+" + str([3, 6, 8, 10, 13, 20][rates.index(rate)])
        for tx in txs:
            add(
                "L",
                f"L{i:03}",
                tx,
                "none" if cond == "clean" else "m110d_chan",
                mode,
                rate * 4,
                cond,
                *(["", "", ""] if cond == "clean" else list(points[p][3:])),
                140000 + i,
                "" if cond == "clean" else 240000 + i,
                point=p if cond != "clean" else "",
            )
    add("N", "N0000", "none", "none", "", 0, "silence", kind="null", variant="10s")
    for i in range(360):
        add(
            "N",
            f"N{1 + i:04}",
            "none",
            "guard",
            "",
            0,
            "noise",
            chan=250000 + i,
            kind="null",
            variant="10s",
        )
        add(
            "N",
            f"N{361 + i:04}",
            "none",
            "guard",
            "",
            0,
            "tone_noise",
            chan=250500 + i,
            kind="null",
            variant=f"{[750, 1425, 1800, 2175, 2625, 3000][i % 6]}Hz",
        )
    for i, (mode, rep) in enumerate(it.product(modes, range(10))):
        for tx in txs:
            add(
                "N",
                f"N{721 + i:04}",
                tx,
                "none",
                mode,
                512,
                "truncated",
                payload=150000 + i,
                kind="truncated",
                variant="half-data",
            )
    for i, (point, rep) in enumerate(
        it.product(
            ["B-1200S-poor-+10", "B-1200S-poor-+13", "B-2400S-poor-+16", "B-2400S-poor-+20"], range(160)
        )
    ):
        for tx, (panel, sim) in it.product(txs, [("V", "m110d_chan"), ("X", "signal_lab")]):
            add(panel, f"Q{i:03}", tx, sim, *points[point], 160000 + i, 260000 + i, point=point)
    return fresh


def observations(row, lane):
    """Partition by the independently administered reference boundary."""
    if row["id"] == KAT:
        if lane == "reference":
            return [("BF", "stock"), ("BL", "stock")]
        return [
            ("MF", "stock"),
            ("ML", "stock"),
            ("KF", "stock"),
            ("KL", "stock"),
            ("MF", "short"),
            ("ML", "short"),
        ]
    obs = []
    if (lane == "reference") == (row["tx"] == "brain"):
        obs.extend([("KF", "stock"), ("KL", "stock")])
        for v, panels in VARIANTS.items():
            if row["panel"] in panels:
                obs.extend([("MF", v), ("ML", v)])
    if lane == "reference":
        obs.extend([("BF", "stock"), ("BL", "stock")])
    return obs


def payload(row, folder=HERE):
    if row["panel"] in ("T", "H"):
        p = (folder / "payloads" / (row["payload_sha256"] + ".bin")).read_bytes()
    elif row["tx"] == "none":
        p = b""
    else:
        p = hashlib.shake_256(("m110a-c4-v1/payload/" + str(row["payload_seed"])).encode()).digest(
            row["payload_bytes"]
        )
    require(len(p) == row["payload_bytes"] and sha(p) == row["payload_sha256"], "payload")
    return p


def ledger(root):
    def read(name):
        raw = (root / name).read_bytes()
        require(sha(raw) == PINS["paul"]["member_sha256"][name], name)
        return list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))

    b = {r["base"]: r for r in read("reproduce/base-cases.csv")}
    old = read("data/cases.csv")
    samples = {p.parent.name: sha(p.read_bytes()) for p in (root / "samples").glob("*/rx.wav")}
    require(len(b) == 792 and len(samples) == 8, "base/sample count")
    sims = ("pathsim", "signal_lab", "hfchansim")
    want = {f"{base}.{tx}.{sim}" for base, tx, sim in it.product(b, ["kg7hf", "greybeard"], sims)}
    require(
        len(old) == 4752 and {r["replay_id"] for r in old} == want and set(samples) <= want, "H matrix"
    )
    rows = []
    for r in old:
        key = r["replay_id"]
        m = b[r["base"]]
        require(
            key == ".".join([r["base"], r["tx"], r["sim"]])
            and all(
                r[k] == m[k]
                for k in (
                    "seed",
                    "mode",
                    "payload_sha256",
                    "condition",
                    "target_snr_db",
                    "delay_ms",
                    "spread_hz",
                )
            ),
            "H case identity",
        )
        if key in samples:
            require(samples[key] == r["render_sha256"], "H sample digest")
        rows.append(
            dict(
                panel="H",
                replay_id=key,
                tx=r["tx"],
                sim=r["sim"],
                block_id=r["base"],
                published=samples.get(key),
                reference=r["render_sha256"],
                reference_clean=r["clean16_sha256"],
                watch=WATCH.get(key),
            )
        )
    for base, tx, sim in it.product(sorted(b), ["mars", "brain"], sims):
        rows.append(dict(panel="T", replay_id=f"T-{base}.{tx}.{sim}", tx=tx, sim=sim, block_id=base))
    for r in rows:
        m = b[r["block_id"]]
        r.update(
            {
                k: m[k]
                for k in [
                    "mode",
                    "condition",
                    "payload_bytes",
                    "payload_sha256",
                    "delay_ms",
                    "spread_hz",
                    "target_snr_db",
                ]
            }
        )
        r.update(
            channel_seed=m["seed"],
            payload_seed=m["seed"],
            cut_samples=0,
            point=r["block_id"].rsplit("-", 1)[0],
            stimulus="positive",
        )
    rows.extend(new_cases(b))
    require(len(rows) == len({r["replay_id"] for r in rows}) == 18169, "case identities")
    counts = Counter()
    for row in rows:
        label = row["panel"].lower()
        # Counts are local to a panel. An immutable map binds the short task ID to the full key.
        row["id"] = f"{label}{counts[label]:04}"
        counts[label] += 1
    rows.insert(
        0,
        dict(
            id=KAT,
            replay_id="KAT-2400S",
            block_id="KAT",
            panel="K",
            tx="kg7hf",
            sim="none",
            mode="2400S",
            condition="clean",
            payload_bytes=64,
            payload_seed=990001,
            channel_seed="",
            cut_samples=0,
            stimulus="positive",
        ),
    )
    for row in rows:
        for key in ("payload_bytes", "payload_seed", "channel_seed", "cut_samples"):
            row[key] = int(row[key] or 0)
        for key in ("delay_ms", "spread_hz", "target_snr_db"):
            row[key] = float(row[key]) if row.get(key) else None
        row["seed"] = row["channel_seed"] or row["payload_seed"]
        if "payload_sha256" not in row:
            msg = ("m110a-c4-v1/payload/" + str(row["payload_seed"])).encode()
            row["payload_sha256"] = sha(hashlib.shake_256(msg).digest(row["payload_bytes"]))
    coverage(rows)
    return rows


def coverage(rows):
    counts = Counter()
    for row in rows:
        if row["id"] == KAT:
            continue
        obs = observations(row, "public") + observations(row, "reference")
        require(len(obs) == len(set(obs)), "overlapping reference assignment")
        counts.update((v, row["panel"], p) for p, v in obs)
    expected = list(csv.DictReader((HERE / "coverage.csv").read_text().splitlines()))
    for arch in ("x86_64", "arm64"):
        require(
            counts
            == {
                (r["variant"], r["panel"], r["profile"]): int(r["planned"])
                for r in expected
                if r["arch"] == arch
            },
            f"{arch} coverage",
        )
    require(sum(counts.values()) * 2 == 593144, "study denominator")
    return counts


def indexed(rows):
    data, offsets = bytearray(), {}
    for r in rows:
        offsets[r["id"]] = len(data)
        data.extend(encode(r))
    return bytes(data), encode(offsets)


def get_row(task, seed, folder=HERE):
    pos = json.loads((folder / "offsets.json").read_bytes())[task]
    with (folder / "plan.jsonl").open("rb") as f:
        f.seek(pos)
        row = json.loads(f.readline())
    require(task == row["id"] and str(row["seed"]) == str(seed), "task identity and seed")
    return row


if __name__ == "__main__":
    import sys

    rows = ledger(Path(sys.argv[1]))
    for name in ("public", "reference"):
        selected = [r for r in rows[1:] if observations(r, name)]
        print(
            name,
            len(selected),
            "tasks per arch plus qualification,",
            sum(len(observations(r, name)) for r in selected),
            "observations per arch",
        )
    print("ledger", sha(indexed(rows)[0]))
