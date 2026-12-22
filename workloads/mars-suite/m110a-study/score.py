"""Independent byte-boundary scoring. Standard library, usable on the controller."""

import math
import re

from plan import KAT, VARIANTS, require, sha

LIVE = ("ML", "KL")


def executable(profile, variant):
    if profile == "MF":
        return "m110a_rx" if variant == "stock" else "study_rx"
    if profile == "ML":
        return "observed_lan" if variant == "stock" else "study_lan"
    require(profile in ("KF", "KL"), "unexpected public profile")
    return "m110_app_decode"


def count(x, low=0):
    return type(x) is int and x >= low


def clock_check(p, d, frames):
    clock = d["clock"]
    n, block, rate = {
        "KL": (frames, 240, 48000),
        "ML": (frames, 480, 48000),
    }[p]
    require(
        all(
            count(clock[k])
            for k in (
                "blocks",
                "supplied",
                "wall_us",
                "drops",
                "stalls",
                "starved",
                "wake_us",
                "worst_us",
            )
        ),
        "clock values",
    )
    require(type(clock["settled"]) is bool and type(clock["fallback"]) is bool, "clock flags")
    if p == "KL":
        extra = clock["blocks"] - (n + block - 1) // block
        require(
            0 <= extra <= 18000 and clock["supplied"] == clock["blocks"] * block, "KG7HF sample clock"
        )
        require(
            d["native"]["bursts"] == len(d["messages"])
            and int(clock["settled"]) == d["native"]["settled"],
            "KG7HF settle status",
        )
    else:
        tail = 96000
        require(
            clock["supplied"] == n + tail
            and clock["blocks"] == (n + block - 1) // block + tail // block,
            "paced length",
        )
        if p == "ML":
            require(
                d["read_samples"] == n + tail
                and clock["fallback"] == bool(d["forced"] or d["fallbacks"]),
                "station observation",
            )
    require(clock["wall_us"] + 1000 >= clock["supplied"] * 1e6 / rate, "accelerated feed")
    for m in d["messages"]:
        chunks = m["chunks"]
        require(all(len(c) == 4 and all(count(num) for num in c) for c in chunks), "callback fields")
        require(sum(c[2] for c in chunks) == len(m["data"]) // 2, "callback byte count")
        stamp = pos = 0
        for t, sample, size, flag in chunks:
            require(
                stamp <= t <= m["close_us"] <= clock["wall_us"] + 1000
                and pos <= sample <= clock["supplied"]
                and sample * 1e6 <= (t + 1000) * rate,
                "callback position or time",
            )
            stamp, pos = t, sample
        if p == "ML":
            ids = m["packets"]
            require(
                len(ids) == len(chunks) and all(re.fullmatch("[0-9a-f]{24}", x) for x in ids),
                "terminal packet IDs",
            )
            require(m["complete"] == any(c[3] in (2, 4) for c in chunks), "terminal LAST")
            if m["eom"] is not None:
                require(
                    m["eom_source"] == "stream-finish"
                    and len(d["ends"]) == len(d["messages"]) == 1
                    and bool(d["ends"][0][2]) == m["eom"],
                    "explicit stream EOM",
                )
        if p == "KL":
            require(all(c[3] in (0, 1) for c in chunks), "live route")
    return clock


def order_ok(m):
    flags = [chunk[3] for chunk in m["chunks"]]
    packet_ids = m["packets"]
    return (flags == [2] or flags == [1] + [3] * (len(flags) - 2) + [4]) and all(
        a < b for a, b in zip(packet_ids, packet_ids[1:])
    )


def activation(p, v, d):
    """Validate detected modes. A whole-record fallback is not a live MMSE block."""
    require(v in VARIANTS and (v == "stock" or p in ("MF", "ML")), "unknown technique")
    markers = d["markers"]
    require(
        isinstance(markers, dict) and all(count(k, 1) for k in markers.values()),
        "activation counters",
    )
    require(v != "stock" or not markers, "stock activation")
    if p == "ML":
        require(count(d["fallbacks"]) and count(d["forced"]), "fallback counters")
    file_calls = 0
    active = False
    for key, n in markers.items():
        match = re.fullmatch("(file|block|norm|slow) (150|300|600|1200|2400) (30|36|240|288)", key)
        require(match is not None, "unknown activation")
        name, rate, bf = match.groups()
        # stream_fallback calls the recording decoder once. It can emit a
        # file marker for a short mode, even on the live station interface.
        fallback_file = p == "ML" and name == "file"
        if fallback_file:
            file_calls += n
        path = "file" if p == "MF" or fallback_file else "block"
        expected_name = v if v in ("norm", "slow") else path
        if v == "repeat":
            geometry = rate in ("150", "300") and (bf == "36" or (name == "block" and bf == "288"))
        else:
            geometry = rate in ("600", "1200", "2400") and bf == ("30" if rate == "2400" else "36")
        require(
            name == expected_name and geometry and (not fallback_file or file_calls <= d["fallbacks"]),
            f"inconsistent activation {p}/{v} {key}",
        )
        # Preserve the original activation signal for every previously
        # admitted marker. A fallback file marker adds no live activation.
        # The clock check separately disqualifies fallback for timely_exact.
        if not fallback_file:
            active = True
    return active


def evaluate(p, v, d, expected, row, frames):
    cost = d["cost"]
    require(
        all(
            type(cost[k]) in (float, int) and math.isfinite(cost[k]) and cost[k] >= 0
            for k in ("child_cpu_s", "child_peak_kib", "wall_s")
        )
        and cost["wall_s"] > 0
        and cost["child_peak_kib"] > 0,
        "resource evidence",
    )
    require(count(d["acquired"]) and isinstance(d["messages"], list), "acquisition count")
    require(p in ("MF", "ML", "KF", "KL"), "unexpected public profile")
    candidate_active = activation(p, v, d)
    if p in ("MF", "ML"):
        for samples, support, dropped, failed, singular, symbols, variance in d["fits"]:
            require(
                all(count(x) for x in (samples, support, dropped, failed, singular, symbols))
                and failed <= samples <= support
                and math.isfinite(variance)
                and variance >= 0
                and (v in ("split", "joint") or dropped == 0),
                "estimator evidence",
            )
        if p == "ML":
            require(d["acquired"] == max(len(d["messages"]), d["preambles"]), "station acquisitions")
            for row_id, index, fed, read, last, passed, size in d["blocks"]:
                require(
                    all(count(x) for x in (row_id, index, fed, read, last, passed, size))
                    and fed <= read <= d["read_samples"]
                    and last <= 1
                    and passed <= 1,
                    "block progress",
                )
        else:
            require(
                d["exit_code"] == int(not any(m["accepted"] for m in d["messages"])), "recording status"
            )

    if p in ("KF", "KL"):
        require(
            d["acquired"] == len(d["messages"])
            and "--expect-file" not in d["settings"]
            and "--profile" not in d["settings"],
            "KG7HF configuration",
        )
        if p == "KF":
            opts = (
                "--engine adaptive --loss-of-lock-frames 1000000 --cw-cancel --timing-track"
                if row["mode"].startswith("75")
                else "--engine siso --cw-cancel --timing-track --turbo-cir-smoothing 0.5 "
                "--turbo-cir-adaptive 8 --turbo-cir-noise-aware"
            )
            require(
                len(d["messages"]) <= 1
                and d["settings"]
                == [
                    "--single-burst",
                    *opts.split(),
                    "--maximum-payload-octets",
                    "16384" if row["panel"] == "L" else "4096",
                ],
                "whole-burst settings",
            )
        else:
            require(d["settings"] == ["--receiver", "live", "--cw-cancel"], "live settings")
    for m in d["messages"]:
        require(
            re.fullmatch("(?:[0-9a-f]{2})*", m["data"])
            and type(m["complete"]) is bool
            and all(type(m[k]) is bool or m[k] is None for k in ["accepted", "eom"]),
            "message fields",
        )
        require(m["quality"] is None or math.isfinite(m["quality"]), "quality")
        if p in ("KF", "KL"):
            require(count(m["eom_bit_errors"]) and type(m["eom"]) is bool, "KG7HF end evidence")
    delivered = [m for m in d["messages"] if m["data"]]
    raw = b"".join(bytes.fromhex(m["data"]) for m in delivered)
    single = delivered[0] if len(delivered) == 1 else None
    positive = row["stimulus"] == "positive"
    valid_order = all(order_ok(m) for m in delivered) if p == "ML" else True
    unique = bool(single and not d.get("ambiguous") and valid_order)
    byte_match = (unique and raw == expected) if positive else None
    exact = (byte_match and single["complete"]) if positive else None
    eom = single["eom"] if single else None
    strict = (
        None
        if exact is None or (exact and eom is None)
        else bool(exact and eom and single.get("eom_bit_errors", 0) == 0)
    )
    overlap = min(len(raw), len(expected))
    errors = sum((a ^ b).bit_count() for a, b in zip(raw, expected))
    first_wrong = next((i for i, (a, b) in enumerate(zip(raw, expected)) if a != b), overlap)
    complete = [m for m in delivered if m["complete"]]
    accepted = (
        True
        if any(m["accepted"] is True for m in complete)
        else None
        if any(m["accepted"] is None for m in complete)
        else False
    )
    wrong = bool(errors or len(raw) > len(expected) or not valid_order or len(delivered) > 1)
    wrong_accepted = accepted if not exact else False
    s = dict(
        payload_exact=exact,
        bytes_exact=byte_match,
        strict_exact=strict,
        eom=eom,
        acquired=d["acquired"] > 0,
        complete=bool(complete),
        wrong_delivered=wrong if positive else bool(raw),
        possible_false_complete=None if positive else any(m["accepted"] is not False for m in complete),
        before_end_bytes=None,
        after_deadline_bytes=None,
        progressive=None,
        backlog_growth=None,
        bytes=len(raw),
        delivered_sha256=sha(raw),
        messages=len(delivered),
        candidate_active=candidate_active,
        accepted=accepted,
        ordered=valid_order,
        mode=single["mode"] if single else None,
        quality=single["quality"] if single else None,
        prefix=first_wrong,
        overlap_bit_errors=errors,
        missing=len(expected) - overlap,
        extra=len(raw) - overlap,
        false_complete=None if positive else accepted,
        accepted_wrong=wrong_accepted,
        timely_exact=None,
        first_us=None,
        last_us=None,
        finish_delta_us=None,
        timing_valid=None,
    )
    if p in LIVE:
        clock = clock_check(p, d, frames)
        valid = clock["starved"] == 0 and clock["settled"]
        s["timing_valid"] = valid
        chunks = [c for m in delivered for c in m["chunks"] if c[2]]
        duration = round(frames * 1e6 / 48000)
        s["before_end_bytes"] = sum(c[2] for c in chunks if c[0] < duration)
        s["after_deadline_bytes"] = sum(c[2] for c in chunks if c[0] > duration + 2000000)
        s["progressive"] = bool(s["before_end_bytes"]) if valid else None
        if p == "ML" and valid:
            changes = []
            prev = None
            for sid, idx, fed, read, last, _, _ in d["blocks"]:
                if not last and prev is not None and (sid, idx) == (prev[0], prev[1] + 1):
                    changes.append(read - fed - prev[2])
                prev = (sid, idx, read - fed)
            s["backlog_growth"] = max(changes) if changes else None
        if chunks:
            s["first_us"], s["last_us"] = chunks[0][0], chunks[-1][0]
            completion = single["close_us"] if p == "KL" and single else s["last_us"]
            if p == "ML" and single and single["chunks"]:
                completion = single["chunks"][-1][0]
            s["finish_delta_us"] = completion - round(frames * 1e6 / 48000)
        if positive and valid:
            s["timely_exact"] = bool(
                exact
                and single["complete"]
                and chunks
                and s["finish_delta_us"] <= 2000000
                and not clock["drops"]
                and not clock["fallback"]
                and not (p == "KL" and d["native"]["deadline_hits"])
            )
    if row["id"] == KAT:
        require(
            exact and s["mode"] == "2400S" and (strict or p == "ML" and eom is None),
            "known-answer byte, mode or end mismatch",
        )
        if v == "short":
            require(
                ("block 2400 30" if p == "ML" else "file 2400 30") in d["markers"], "short activation"
            )
        if p in LIVE:
            require(
                not clock["fallback"] and not clock["drops"] and clock["settled"], "live smoke failed"
            )
    return s
