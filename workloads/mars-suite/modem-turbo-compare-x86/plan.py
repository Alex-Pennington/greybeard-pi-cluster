"""What the scripts of modem-turbo-compare-x86 share: the tables beside this file and the rules a record must meet.
Standard library only. Reads files, writes none."""
import json, math, re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "modem-turbo-compare/1"
TEST = ("row", "offset_db", "seconds", "path")                       # the parameters of a task, in argv order
SHORT = ("mode", "channel", "snr_db", "trials", "bytes")
BINARIES = ("dsp/appc_tx", "dsp/appc_rx", "conformance/m110d_chan", "appc_sim")   # under build/old/ and build/new/
HARD_ROUNDS = 8                                                      # one.py: hard = lost or more turbo rounds than this
BITS_PER_SYMBOL = {"9600": 6, "8000": 5, "6400": 4, "4800": 3, "3200": 2}
COUNTS = ("trials", "detected", "mode_ok", "exact", "clean", "clean_exact", "wrong_pass")


class Reject(Exception):
    pass


def need(cond, msg):
    if not cond:
        raise Reject(msg)


def table(name):
    lines = (HERE / name).read_text().splitlines()
    head = lines[0].split("\t")
    return [dict(zip(head, l.split("\t"), strict=True)) for l in lines[1:]]


def tasks():
    """{task ID: its line of tasks.tsv}, in plan order."""
    return {t["task"]: t for t in table("tasks.tsv")}


def builds():
    """{build: modem commit}."""
    return {l.split("\t")[0]: l.split("\t")[1] for l in (HERE / "builds.tsv").read_text().splitlines()}


def binaries():
    """{build: {name: SHA-256}} from binaries.tsv, which make_compare_bundle.py writes."""
    out = {}
    for l in table("binaries.tsv"):
        out.setdefault(l["build"], {})[l["name"]] = l["sha256"]
    return out


def one_name(t):
    """The name one.py gives its output file."""
    return f"{t['row']}_{t['seed']}_{float(t['offset_db']):g}_{t['path']}_{t['build']}.json"


def count(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def load(text, what):
    try:
        r = json.loads(text)
    except ValueError as e:
        raise Reject(f"{what} is not JSON: {e}")
    need(isinstance(r, dict), f"{what} is not an object")
    return r


def check_meta(t, m):
    """task.json: the task, its parameters, the commit and the binaries that ran."""
    need(m.get("schema") == SCHEMA, f"schema {m.get('schema')!r}")
    for k in ("task", "set", "build", "seed", *(TEST if t["set"] == "test" else SHORT)):
        need(m.get(k) == t[k], f"{k} {m.get(k)!r} is not the task's {t[k]!r}")
    need(m.get("commit") == builds()[t["build"]], f"commit {m.get('commit')!r} is not that of build {t['build']}")
    need(m.get("binaries") == binaries()[t["build"]], f"binary hashes are not those of build {t['build']}")
    need(m.get("machine") == "x86_64", f"machine {m.get('machine')!r} is not x86_64")
    need(number(m.get("children_cpu_s")) and m["children_cpu_s"] > 0, "children_cpu_s missing")


def check_test(t, r):
    """one.py's record: it is this task's, and every count that follows from its per-block lists does."""
    want = dict(row=t["row"], seed=int(t["seed"]), snr_offset_db=float(t["offset_db"]), seconds=float(t["seconds"]),
                path=t["path"], label=t["build"], rc=0)
    for k, v in want.items():
        need(r.get(k) == v and not isinstance(r.get(k), bool), f"record {k} {r.get(k)!r} is not {v!r}")
    rate = re.search(r"-C-(\d+)VL-", t["row"])[1]
    bits = int(int(rate) * float(t["seconds"])) // 8 * 8
    size = 72 * 256 * BITS_PER_SYMBOL[rate] * 3 // 4 // 8            # payload bytes of one very long block
    blocks = bits // 8 // size
    need(r.get("bits_sent") == bits, f"bits_sent {r.get('bits_sent')!r} is not {bits}")
    need(r.get("blocks") == blocks, f"blocks {r.get('blocks')!r} is not {blocks}")
    for k in ("blocks", "lost", "hard", "bits_sent", "errors_full_blocks"):
        need(count(r.get(k)), f"{k} {r.get(k)!r} is not a count")
    errs, rounds, got = r.get("errs"), r.get("rounds"), r.get("bits_got")
    need(count(got) and got % 8 == 0, f"bits_got {got!r}")
    for k, v in (("errs", errs), ("rounds", rounds)):
        need(isinstance(v, list) and len(v) == blocks and all(map(count, v)), f"{k} is not {blocks} counts")
    for b, e in enumerate(errs):
        need(e <= size * 8 + 1, f"block {b} has {e} errors, more than its bits")
        need(e > 0 or (b + 1) * size * 8 <= got, f"block {b} was not all received and is not lost")
    lost = [e > 0 for e in errs]
    hard = [l or n > HARD_ROUNDS for l, n in zip(lost, rounds)]
    need(r.get("lost") == sum(lost), f"lost {r.get('lost')!r} is not the {sum(lost)} blocks with errors")
    need(r.get("hard") == sum(hard), f"hard {r.get('hard')!r} is not {sum(hard)}")
    need(r.get("errors_full_blocks") == sum(errs), "errors_full_blocks is not the sum of errs")
    missing = sum((b + 1) * size * 8 > got for b in range(blocks))   # one.py counts a block with missing bytes one higher
    tail = r.get("bit_errors")
    need(count(tail) and 0 <= tail - (sum(errs) - missing) <= bits - blocks * size * 8,
         f"bit_errors {tail!r} does not fit the blocks' errors")
    need(number(r.get("rx_cpu_s")) and r["rx_cpu_s"] > 0, "rx_cpu_s missing")
    return dict(lost=lost, hard=hard, cpu=float(r["rx_cpu_s"]))


def check_short(t, r, trials_text):
    """appc_sim's line: it is this task's, and its counts are those of the per-trial lines."""
    n, seed = int(t["trials"]), int(t["seed"])
    want = dict(mode=t["mode"], channel=t["channel"], snr_db=int(t["snr_db"]), trials=n, seeds=f"{seed}-{seed + n - 1}")
    for k, v in want.items():
        need(r.get(k) == v and not isinstance(r.get(k), bool), f"record {k} {r.get(k)!r} is not {v!r}")
    for k in COUNTS:
        need(count(r.get(k)) and r[k] <= n, f"{k} {r.get(k)!r} is not a count of {n} trials")
    lines = [load(l, "a line of trials.jsonl") for l in trials_text.splitlines()]
    seeds = [l.get("seed") for l in lines]
    need(len(set(seeds)) == len(seeds) and all(count(s) and seed <= s < seed + n for s in seeds), "trials.jsonl seeds")
    for l in lines:
        need(l.get("mode") == t["mode"] and l.get("channel") == t["channel"] and l.get("snr") == int(t["snr_db"])
             and l.get("exact") in (0, 1) and l.get("clean") in (0, 1), "a line of trials.jsonl is not this task's")
    for k, v in (("detected", len(lines)), ("exact", sum(l["exact"] for l in lines)), ("clean", sum(l["clean"] for l in lines)),
                 ("clean_exact", sum(l["clean"] and l["exact"] for l in lines)),
                 ("wrong_pass", sum(l["clean"] and not l["exact"] for l in lines))):
        need(r[k] == v, f"{k} {r[k]} is not the {v} of trials.jsonl")
    ber = r.get("payload_ber")
    need(number(ber) and 0 <= ber <= 1 and (ber == 0 or r["exact"] < n), f"payload_ber {ber!r}")
    return dict(exact=r["exact"], trials=n, ber=float(ber))


def check(t, files):
    """Every rule for the task `t` on its attempt's files {name: text}. -> what compare.py sums."""
    names = {"record.json", "task.json", "exit"} | ({"trials.jsonl"} if t["set"] == "short" else set())
    need(names <= set(files), f"missing {', '.join(sorted(names - set(files)))}: the task is incomplete")
    need(files["exit"].strip() == "0", f"exit {files['exit'].strip()!r}: the run did not complete")
    meta, record = load(files["task.json"], "task.json"), load(files["record.json"], "record.json")
    check_meta(t, meta)
    if t["set"] == "test":
        return check_test(t, record)
    return dict(check_short(t, record, files["trials.jsonl"]), cpu=float(meta["children_cpu_s"]))
