"""Usage and health of each x86 host for the local page (/api/hosts). Stored probe evidence only: no probe,
no SSH, no write.

now: the host's last stored probe, x86/snapshots/NAME.json. day: the last 24 h of x86/history/NAME.jsonl.
Probes run more often while work is being sent out, so samples are first averaged over 5-minute bins;
median, p90 and p95 are of those averages and max is the highest single sample. The probes record load
average, not CPU utilisation."""
import json
import math
import threading
import time

WINDOW_S = 86400
BIN_S = 300
TAIL_BYTES = 4 << 20  # the first read of a history starts here and doubles until it covers the window
TAIL_LIMIT = 64 << 20
METRICS = ("load_pct", "temp_c", "used_mib")
_lock = threading.RLock()  # board_health.py reads the same histories from other threads
_seen = {}  # history path -> {ino, offset, bins: {bin: {first, samples, metric: [sum, count, max]}}}


def _number(value, low, high):
    """value (a number, or the text of one: the probes send both) within [low, high], else None."""
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if low <= value <= high else None


def sample(row):
    """The measures of one probe row. None for what it does not say; a probe writes 0 for no reading."""
    out = dict(cpus=None, load=None, load_pct=None, temp_c=None, total_mib=None, used_mib=None,
               scratch_free_mib=None, scratch_total_mib=None, swap_mib=None)
    if not isinstance(row, dict) or not row.get("boot"):
        return out  # a failed probe
    cpus = _number(row.get("cpus"), 1, 4096)
    out["cpus"] = None if cpus is None else int(cpus)
    load = row.get("load")
    if isinstance(load, list) and len(load) == 3:
        load = [_number(v, 0, 1e6) for v in load]
        if None not in load:
            out["load"] = load
            if cpus:
                out["load_pct"] = 100 * load[0] / cpus
    temp = _number(row.get("temp"), 1, 150000)
    out["temp_c"] = None if temp is None else temp / 1000
    total, free = _number(row.get("kib"), 1, 2**40), _number(row.get("available"), 1, 2**40)
    if total is not None:
        out["total_mib"] = total / 1024
        if free is not None and free <= total:
            out["used_mib"] = (total - free) / 1024
    size, left = _number(row.get("scratch_total_kib"), 1, 2**50), _number(row.get("scratch_kib"), 0, 2**50)
    if size is not None and left is not None:
        out.update(scratch_total_mib=size / 1024, scratch_free_mib=left / 1024)
    swap = _number(row.get("swap"), 0, 2**40)  # SwapTotal - SwapFree of /proc/meminfo, KiB (x86_probe.py)
    out["swap_mib"] = None if swap is None or total is None else swap / 1024
    return out


def _add(bins, line, cutoff):
    try:
        row = json.loads(line)
        stamp = _number(row.get("probed", row.get("now")), 0, 2**40)
    except (ValueError, AttributeError):
        return
    if stamp is None or stamp < cutoff:
        return
    values = sample(row)
    if all(values[m] is None for m in METRICS):
        return
    entry = bins.setdefault(int(stamp // BIN_S), dict(first=stamp, samples=0))
    entry["first"] = min(entry["first"], stamp)
    entry["samples"] += 1
    for metric in METRICS:
        value = values[metric]
        if value is not None:
            total = entry.setdefault(metric, [0.0, 0, value])
            total[0] += value
            total[1] += 1
            total[2] = max(total[2], value)


def _starts_before(stream, start, cutoff):
    """True when the first whole line after `start` is already older than the window."""
    stream.seek(start)
    stream.readline()
    try:
        row = json.loads(stream.readline())
        return _number(row.get("received", row.get("probed", row.get("now"))), 0, 2**40) < cutoff
    except (ValueError, AttributeError, TypeError):
        return False


def history(path, now, add=None, tail=None):
    """The window's bins of one history file, made by `add` (board_health.py has its own for the Pis). Reads only what was appended since the last call; a last line
    still being written is left for the next."""
    cutoff = now - WINDOW_S
    info = path.stat()
    known = _seen.get(str(path))
    with path.open("rb") as stream:
        if (known is None or known["ino"] != info.st_ino or info.st_size < known["offset"]
                or info.st_size - known["offset"] > TAIL_LIMIT):
            length = tail or TAIL_BYTES
            while (length < min(info.st_size, TAIL_LIMIT)
                   and not _starts_before(stream, info.st_size - length, cutoff)):
                length *= 2
            start = max(0, info.st_size - min(length, TAIL_LIMIT))
            stream.seek(start)
            if start:
                stream.readline()  # a line cut by the start of the tail
            known = _seen[str(path)] = dict(ino=info.st_ino, offset=stream.tell(), bins={})
        stream.seek(known["offset"])
        for line in stream:
            if not line.endswith(b"\n"):
                break
            known["offset"] += len(line)
            (add or _add)(known["bins"], line, cutoff)
    for key in [k for k in known["bins"] if (k + 1) * BIN_S <= cutoff]:
        del known["bins"][key]
    return known["bins"]


def percentile(ordered, q):
    """The q-th percentile (0 to 100) of a sorted, non-empty list, interpolated between neighbours."""
    at = (len(ordered) - 1) * q / 100
    low = math.floor(at)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (at - low)


def summary(bins, now):
    """{span_s, samples, bins, load_pct, temp_c, used_mib}; a metric is {p50, p90, p95, max} or None."""
    if not bins:
        return None
    out = dict(span_s=int(min(WINDOW_S, max(0, now - min(b["first"] for b in bins.values())))),
               samples=sum(b["samples"] for b in bins.values()), bins=len(bins))
    for metric in METRICS:
        found = [b[metric] for b in bins.values() if metric in b]
        means = sorted(total / count for total, count, _ in found)
        out[metric] = dict(p50=percentile(means, 50), p90=percentile(means, 90), p95=percentile(means, 95),
                           max=max(high for _, _, high in found)) if found else None
    return out


def host(folder, name, state, failed, max_tasks, tasks, now):
    """One host. A disabled host gets its state only; a stale or offline one keeps no "now" numbers."""
    if state == "disabled":
        return dict(state=state)
    try:
        row = json.loads((folder / "snapshots" / (name + ".json")).read_bytes())
        row = row if isinstance(row, dict) else {}
    except (OSError, ValueError):
        row = {}
    stamp = _number(row.get("now"), 0, 2**40)
    out = dict(state=state, reason=None, age_s=None if stamp is None else max(0, int(now - stamp)),
               now=None, day=None, clock_synced=None, link_mbps=None, duplex=None, tasks=tasks,
               max_tasks=max_tasks)
    if state != "ready":
        out["reason"] = ("last probe is too old" if state == "stale" else
                         "no successful probe stored" if state == "offline" else
                         "failed checks: " + ", ".join(failed) if failed else None)
    if state not in ("stale", "offline") and row.get("boot"):
        out["now"] = sample(row)
        out["clock_synced"] = {"yes": True, "no": False}.get(row.get("synced"))
        speed = _number(row.get("speed"), 1, 10**7)
        out["link_mbps"] = None if speed is None else int(speed)
        out["duplex"] = row.get("duplex") if row.get("duplex") in ("full", "half") else None
    try:
        with _lock:
            out["day"] = summary(history(folder / "history" / (name + ".jsonl"), now), now)
    except OSError:
        pass
    return out


def snapshot(server, now=None):
    """The /api/hosts body."""
    import x86
    import x86_lane
    now = time.time() if now is None else now
    report = x86.status()
    flying = [entry["host"] for entry in x86_lane.inflight().values()]
    hosts = {}
    for name, info in sorted(report["hosts"].items()):
        try:
            hosts[name] = host(x86.base(), name, info["state"], info["failed"], info["max_tasks"],
                               flying.count(name), now)
        except Exception as error:  # noqa: BLE001  one bad host leaves its row, never the others
            hosts[name] = dict(state=info["state"], error=type(error).__name__)
    return dict(version=1, generated_at=int(now), stale=False, hosts=hosts)
