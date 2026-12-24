"""The text record of one decoded segment: known data, matching, counting, writing and reading. Standard library only.

A record is made from facts (who decoded what, and what the receiver delivered). Everything counted follows from the
facts, so the verifier reads the facts back, writes the record again and compares the two texts.
"""
import json, re

FORMAT = "recording-decode/1"
SEGMENT_SCHEMA = "recording-segment/1"
RECEIVERS = {"serial": "build/bM/bin/m110_lan", "appc": "build/dsp/appc_rx", "appd": "build/bM/bin/m110d_rx"}
HEAD = ("task_id", "segment", "input_sha256", "receiver", "receiver_sha256", "modem_commit", "machine", "expected_mode",
        "signal_s", "length_s")
M32, M64, M128 = (1 << 32) - 1, (1 << 64) - 1, (1 << 128) - 1


class BadRecord(Exception):
    pass


# ---------------------------------------------------------------- known data

def _seed_words(seed, count):
    """numpy.random.SeedSequence(seed).generate_state(count, uint32)."""
    entropy = [seed >> s & M32 for s in range(0, max(1, seed.bit_length()), 32)]
    const = 0x43B0D7E5

    def hashed(v):
        nonlocal const
        v ^= const
        const = const * 0x931E8875 & M32
        v = v * const & M32
        return v ^ v >> 16

    def mix(x, y):
        r = (0xCA01F9DD * x - 0x4973F715 * y) & M32
        return r ^ r >> 16
    pool = [hashed(entropy[i] if i < len(entropy) else 0) for i in range(4)]
    for src in range(4):
        for dst in range(4):
            if src != dst:
                pool[dst] = mix(pool[dst], hashed(pool[src]))
    for extra in entropy[4:]:
        for dst in range(4):
            pool[dst] = mix(pool[dst], hashed(extra))
    const, out = 0x8B51F9DD, []
    for i in range(count):
        v = pool[i % 4] ^ const
        const = const * 0x58F38DED & M32
        v = v * const & M32
        out.append(v ^ v >> 16)
    return out


def known_bytes(seed, count):
    """The conformance runner's known data, runner_lib.data_chunks for a row without a test pattern:
    numpy Generator(PCG64(seed)).bytes(count). Written out because the controller that verifies has no NumPy."""
    w = _seed_words(seed, 8)
    q = [w[i] | w[i + 1] << 32 for i in range(0, 8, 2)]
    mult = 0x2360ED051FC65DA44385DF649FCCF645
    inc = (q[2] << 64 | q[3]) << 1 & M128 | 1
    state = ((inc + (q[0] << 64 | q[1])) * mult + inc) & M128
    out = bytearray()
    while len(out) < count:
        state = (state * mult + inc) & M128
        x, rot = (state >> 64 ^ state) & M64, state >> 122
        out += ((x >> rot | x << (64 - rot)) & M64).to_bytes(8, "little")
    return bytes(out[:count])


def check_segment(meta):
    """The segment description, exactly the keys and values of recording-segment/1. Raises BadRecord."""
    def need(ok, why):
        if not ok:
            raise BadRecord("segment description: " + why)

    def number(v, low):
        return type(v) is int and v >= low
    need(isinstance(meta, dict) and set(meta) == {"schema", "receiver", "mode", "known", "signal_s"}, "wrong keys")
    need(meta["schema"] == SEGMENT_SCHEMA, "schema is not " + SEGMENT_SCHEMA)
    need(meta["receiver"] in RECEIVERS, "receiver is not one of " + ", ".join(RECEIVERS))
    need(meta["mode"] is None or type(meta["mode"]) is str and re.fullmatch(r"[A-Z0-9]{2,8}", meta["mode"]), "mode")
    need(type(meta["signal_s"]) in (int, float) and 0 <= meta["signal_s"] < 1e6, "signal_s")
    known = meta["known"]
    need(known is None or isinstance(known, list) and known, "known is neither null nor a list of bursts")
    for k in known or ():
        need(isinstance(k, dict) and set(k) == {"generator", "seed", "bytes"} and k["generator"] == "conformance"
             and number(k["seed"], 0) and number(k["bytes"], 1), "a known burst")
    return meta


# ---------------------------------------------------------------- matching and counting

def compare(sent, got):
    """Bits (compared, wrong, missing, extra) by position from the first bit, as the conformance runner counts.
    Nothing is slid, so a slip shows as wrong bits."""
    n = min(len(sent), len(got))
    wrong = (int.from_bytes(sent[:n], "big") ^ int.from_bytes(got[:n], "big")).bit_count()
    return 8 * n, wrong, 8 * (len(sent) - n), 8 * (len(got) - n)


def match(sent, got):
    """Which sent burst each received one is, in order, so that wrong + missing + extra bits are fewest.
    Returns one index into `sent` or None per received burst. On a tie a received burst is paired, not left over."""
    cost = [[0] * (len(got) + 1) for _ in range(len(sent) + 1)]
    pair = [[sum(compare(s, g)[1:]) for g in got] for s in sent]
    for i in range(len(sent), -1, -1):
        for j in range(len(got), -1, -1):
            options = []
            if i < len(sent) and j < len(got):
                options.append(pair[i][j] + cost[i + 1][j + 1])
            if i < len(sent):
                options.append(8 * len(sent[i]) + cost[i + 1][j])
            if j < len(got):
                options.append(8 * len(got[j]) + cost[i][j + 1])
            cost[i][j] = min(options, default=0)
    out, i, j = [], 0, 0
    while j < len(got):
        if i < len(sent) and cost[i][j] == pair[i][j] + cost[i + 1][j + 1]:
            out.append(i)
            i, j = i + 1, j + 1
        elif i < len(sent) and cost[i][j] == 8 * len(sent[i]) + cost[i + 1][j]:
            i += 1
        else:
            out.append(None)
            j += 1
    return out


# ---------------------------------------------------------------- writing and reading

def write(facts):
    """The record's text. facts: the HEAD keys; known (list or None); bursts, a list of dicts start_s, end_s, mode, eom
    (yes or no), rx (the receiver's own lines) and data (bytes); unread, a list of line lists; cpu_s, peak_mib,
    peak_source."""
    known, bursts = facts["known"], facts["bursts"]
    out = ["format " + FORMAT] + [f"{k} {facts[k]}" for k in HEAD]
    if known is None:
        out.append("known none")
        sent, pairs = [], []
    else:
        out += [f"known {n} conformance seed {k['seed']} bytes {k['bytes']}" for n, k in enumerate(known, 1)]
        sent = [known_bytes(k["seed"], k["bytes"]) for k in known]
        pairs = match(sent, [b["data"] for b in bursts])
    total = [0, 0, 0, 0]
    for n, b in enumerate(bursts, 1):
        out += [f"burst {n}", f"start_s {b['start_s']}", f"end_s {b['end_s']}", f"mode {b['mode']}", f"eom {b['eom']}"]
        out += ["rx." + line for line in b["rx"]]
        out.append(f"bits {8 * len(b['data'])} {b['data'].hex() or '-'}")
        if known is None:
            out.append("no error count")
            continue
        i = pairs[n - 1]
        c = compare(sent[i], b["data"]) if i is not None else (0, 0, 0, 8 * len(b["data"]))
        total = [x + y for x, y in zip(total, c)]
        out += [f"known_burst {'none' if i is None else i + 1}", "compared %d\nwrong %d\nmissing %d\nextra %d" % c]
    lost = [i for i in range(len(sent)) if i not in pairs]
    for i in lost:
        c = compare(sent[i], b"")
        total = [x + y for x, y in zip(total, c)]
        out += [f"lost {i + 1}", "compared %d\nwrong %d\nmissing %d\nextra %d" % c]
    for n, lines in enumerate(facts["unread"], 1):
        out += [f"unread {n}"] + ["rx." + line for line in lines]
    out += ["total", f"bursts_found {len(bursts)}"]
    if known is None:
        out.append("no error count")
    else:
        out += [f"bursts_sent {len(sent)}", f"bursts_lost {len(lost)}", f"sent {8 * sum(map(len, sent))}",
                "compared %d\nwrong %d\nmissing %d\nextra %d" % tuple(total)]
    out += [f"cpu_s {facts['cpu_s']}", f"peak_mib {facts['peak_mib']} {facts['peak_source']}", "end"]
    return "\n".join(out) + "\n"


def read(text):
    """The facts of a record. Raises BadRecord unless the text is exactly what write() makes of them."""
    try:
        facts = _facts(text)
        again = write(facts)
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise BadRecord(f"malformed record ({type(e).__name__}: {e})") from None
    if again != text:
        a, b = text.split("\n"), again.split("\n")
        n = next((n for n, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        raise BadRecord("line %d is %r, its own bits give %r" % (n + 1, a[n][:80] if n < len(a) else "missing",
                                                               b[n][:80] if n < len(b) else "nothing"))
    return facts


def _facts(text):
    lines = text.split("\n")
    if lines[0] != "format " + FORMAT or lines[-2:] != ["end", ""]:
        raise BadRecord("not a whole " + FORMAT + " record")
    facts = dict(known=None, bursts=[], unread=[])
    for n, key in enumerate(HEAD, 1):
        name, _, facts[key] = lines[n].partition(" ")
        if name != key:
            raise BadRecord(f"line {n + 1} is not {key}")
    into = None
    for line in lines[len(HEAD) + 1:-2]:
        key, _, value = line.partition(" ")
        if line.startswith("rx."):
            (into["rx"] if isinstance(into, dict) else into).append(line[3:])
        elif key == "known" and value != "none":
            w = value.split(" ")
            facts["known"] = (facts["known"] or []) + [dict(generator=w[1], seed=int(w[3]), bytes=int(w[5]))]
        elif key == "burst":
            into = dict(rx=[], data=None)
            facts["bursts"].append(into)
        elif key in ("start_s", "end_s", "mode", "eom") and isinstance(into, dict):
            into[key] = value
        elif key == "bits":
            digits = value.split(" ")[1]
            into["data"] = bytes.fromhex("" if digits == "-" else digits)
        elif key == "unread":
            into = []
            facts["unread"].append(into)
        elif key == "cpu_s":
            facts["cpu_s"] = value
        elif key == "peak_mib":
            facts["peak_mib"], facts["peak_source"] = value.split(" ")
    return facts


def counts(facts):
    """Totals of a record's facts as a dict; the bit counts are None without known data."""
    out = dict(found=len(facts["bursts"]), sent_bursts=None, lost=None, sent=None, compared=None, wrong=None,
               missing=None, extra=None, eom=sum(b["eom"] == "yes" for b in facts["bursts"]))
    if facts["known"] is None:
        return out
    tail = write(facts).split("\ntotal\n")[-1].split("\n")
    t = {k: int(v) for k, v in (l.split(" ") for l in tail if l.count(" ") == 1) if v.isdigit()}
    return dict(out, sent_bursts=t["bursts_sent"], lost=t["bursts_lost"],
                **{k: t[k] for k in ("sent", "compared", "wrong", "missing", "extra")})


def exact(facts):
    """Every sent burst received whole, without a wrong or an extra bit, each with its end of message."""
    c = counts(facts)
    return bool(facts["known"]) and c["lost"] == c["wrong"] == c["missing"] == c["extra"] == 0 and c["eom"] == c["sent_bursts"]
