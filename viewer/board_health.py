"""Each host's state, reason and last 24 h for Host health (health.js) (/api/boards, /api/boards/NAME). Stored evidence
only: no probe, no SSH, no write.

The controller keeps no log of state changes, so the past is read from the readings it kept. Each verified
check-in of a board, about every 90 s, adds a row to history/NAME.jsonl. A row the admission limits refuse
(power, temperature, swap, memory) counts as held until the next good one. More than 450 s without a row is
offline, as in manage.state(), but "unknown" when no board had a row then: the controller was not recording.
Earlier drains, unfinished checks and other admission faults leave no trace there, so only the current one shows.
An x86 host is probed on the controller's schedule: only gaps between its good probes show.

The current state is manage.state()'s and x86.state()'s own. Its start is, in order: the last check-in (offline),
the time of the hold or drain file, or the first row of the current run. A run that reaches back to the first row of
the window began at a time the window does not show, so it is None too: not known."""
import json
import re
import time

import host_usage

DAY = 86400
GAP_S = 450                 # manage.state(): no check-in for this long is offline
TAIL_BYTES = 512 << 10      # about a day of one board's rows; doubled until it covers the window
X86_GAP_BINS = 4            # five-minute bins without a good probe: past x86.FRESH_SECONDS
RECOVERED_S = 3600
BOARD = re.compile(r"gb-[0-9a-f]{12}")
STATES = {"awaiting_admin": "pending"}
POWER_NEXT = "The controller retests it after five minutes of good power."
# power_window.power_ok(row, returning=True) needs the time of this boot's last voltage drop. A board that has the
# firmware's history bit but no drop in this boot's kernel log can never show one while its power stays good.
STUCK_WHY = "Under-voltage earlier; its power evidence is incomplete"
# Only a restart clears the bit. What the next step says depends on power_restart.standing().
STUCK_NEXT = {
    "due": "Only a restart clears this. The controller restarts it by itself.",
    "restarting": "The controller is restarting it now.",
    "limit": "It has had 2 restart tries in 24 hours and is still held: check its power supply and lead.",
    "stopped": "Automatic restarts stopped because 3 boards in 24 hours did not return to service.",
    "off": "Automatic restarts are turned off.",
    "uninstalled": "Only a restart clears this. Automatic restarts are not installed on the controller.",
    "refused": "Only a restart clears this, and something else holds it too, so the controller will not restart it.",
    "drained": "It is also drained, so the controller will not restart it.",
    "unknown": "Only a restart clears this. Whether the controller will do it is not known right now.",
}
_lock = host_usage._lock    # the histories are shared by every request, and with /api/hosts


def reading(row):
    """(temperature in C, available MiB, swap in MiB) of a stored row; None for what it does not say."""
    temp = host_usage._number(row.get("temp"), 1, 150000)
    free = host_usage._number(row.get("available"), 0, 2**34)
    swap = host_usage._number(row.get("swap"), 0, 2**34)
    return (None if temp is None else temp / 1000, None if free is None else free / 1024,
            None if swap is None else swap / 1024)


def refused(name, row):
    """Why the admission limits of manage.state() refuse this row, or None."""
    import tolerance
    temp, free, swap = reading(row)
    if not tolerance.admit(name, row):
        return "power"
    if temp is None or temp >= 75:
        return "temperature"
    if swap is None or swap > 0:
        return "swap"
    if free is None or free <= 128:
        return "memory"
    return None


def adder(name):
    """host_usage.history's callback for one board's file: the readings and, per row, what refuses it."""
    def add(bins, line, cutoff):
        try:
            row = json.loads(line)
            stamp = host_usage._number(row.get("received"), 0, 2**40)
            if stamp is None or stamp < cutoff:
                return
            temp, free, _ = reading(row)
            why = refused(name, row)
        except (ValueError, AttributeError, TypeError):
            return
        entry = bins.setdefault(int(stamp // host_usage.BIN_S), dict(first=stamp, rows=[], temp=None, free=None))
        entry["first"] = min(entry["first"], stamp)
        entry["rows"].append((stamp, why))
        if temp is not None:
            entry["temp"] = temp if entry["temp"] is None else max(entry["temp"], temp)
        if free is not None:
            entry["free"] = free if entry["free"] is None else min(entry["free"], free)
    return add


def board_bins(pool, name, now):
    try:
        return host_usage.history(pool / "history" / (name + ".jsonl"), now, adder(name), TAIL_BYTES)
    except OSError:
        return {}


def quiet(all_bins, now):
    """[(from, to)] in the window when no board at all had a row for GAP_S: the controller was not recording."""
    minutes = sorted({int(t // 60) for bins in all_bins for b in bins.values() for t, _ in b["rows"]})
    edges = [int((now - DAY) // 60)] + minutes + [int(now // 60)]
    return [(a * 60, b * 60) for a, b in zip(edges, edges[1:]) if (b - a) * 60 > GAP_S]


def spells(bins, silent, now):
    """The day from the rows: [state, from, to] for each time that was not ready, oldest first.
    A run that is still open ends at the last row."""
    rows = sorted(r for b in bins.values() for r in b["rows"] if r[0] > now - DAY)
    out, held, before = [], None, now - DAY
    for stamp, why in rows:
        if stamp - before > GAP_S:
            if held:
                out.append(["held", held, before])
                held = None
            dark = sum(max(0, min(stamp, b) - max(before, a)) for a, b in silent)
            # Before the first row nothing is known: the history may simply start there.
            unknown = before == now - DAY or dark > (stamp - before) / 2
            out.append(["unknown" if unknown else "offline", before, stamp])
        if why and not held:
            held = stamp
        elif not why and held:
            out.append(["held", held, stamp])
            held = None
        before = stamp
    if held:
        out.append(["held", held, before])
    if not rows:
        out.append(["unknown", now - DAY, now])
    return out


def with_current(past, state, since, now):
    """The day's spells with the current state at the end, open (to is None), in place of what it overlaps.
    With no known start its `from` is None too."""
    if state == "ready":
        return past
    start = now if since is None else since
    kept = [[s, a, min(b, start)] for s, a, b in past if a < start]
    return kept + [[state, since, None]]


def mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def ago(seconds):
    return "%d s" % seconds if seconds < 60 else "%d min" % (seconds // 60) if seconds < 3600 else "%d h" % (seconds // 3600)


def stuck_next(pool, name, row, now):
    """The words for a board that only a restart can clear. A state that cannot be read does not stop the page."""
    try:
        if (pool / "drain" / name).exists():
            return STUCK_NEXT["drained"]
        import power_restart
        return STUCK_NEXT[power_restart.standing(name, row, now, pool)]
    except Exception:  # noqa: BLE001
        return STUCK_NEXT["unknown"]


def power_reason(manage, row, pool, name, now):
    """(why, the same words for every board held this way, next)."""
    import power_window
    if "active_undervoltage" in manage.alerts(row.get("flags")):
        return "Under-voltage now", "Under-voltage now", POWER_NEXT
    detail = row.get("power") if isinstance(row.get("power"), dict) else {}
    if row.get("flags") in power_window.VOLTAGE_HISTORY and host_usage._number(detail.get("lost"), 0, 2**31) is None:
        return STUCK_WHY, STUCK_WHY, stuck_next(pool, name, row, now)
    up, back = (host_usage._number(detail.get(k), 0, 2**31) for k in ("uptime", "restored"))
    if up is not None and back is not None and up >= back:
        return ("Under-voltage earlier; power good for %s at its last reading" % ago(up - back),
                "Under-voltage earlier; power good again", POWER_NEXT)
    return "Power warning", "Power warning", POWER_NEXT


def drain_reason(path):
    """Who wrote the drain file, from its text; the text itself never leaves here."""
    import maintenance_cli
    try:
        with path.open("rb") as stream:
            text = stream.read(256).decode("utf-8", "replace")
    except OSError:
        text = None
    if text == maintenance_cli.SWAP:
        return "Drained automatically for a reboot that clears its swap", "It returns when that work succeeds; a failure keeps it drained."
    if text == maintenance_cli.SWAPOFF:
        return "Drained automatically while its swap is turned off", "It returns when that work succeeds; a failure keeps it drained."
    return "Drained by the operator", "It stays out until the drain is lifted."


def fault(row, now):
    """An admission fault that is none of the four limits (manage.valid)."""
    def number(key):
        return host_usage._number(row.get(key), 0, 2**50)
    if row.get("synced") != "yes":
        return "Clock not synced"
    if row.get("speed") not in ("100", "1000") or (row.get("duplex"), row.get("carrier")) != ("full", "1"):
        return "Network link is not 100 or 1000 Mb/s full duplex"
    if number("free") is not None and number("free") <= 2**30:
        return "Less than 1 GiB free on its SD card"
    if number("now") is None or now - number("now") >= 1000:
        return "Its last health reading is too old"
    return "Failed an admission check"


def board(server, pool, name, state, row, bins, silent, now):
    manage = server.manage
    seen = host_usage._number(manage.read(pool / "seen" / (name + ".json")).get("checked_in"), 0, 2**40)
    past = spells(bins, silent, now)
    temp, free, swap = reading(row)
    alerts = manage.alerts(row.get("flags"))
    out = dict(name=name, kind="pi", state=STATES.get(state, state), why=None, why_group=None, next=None, since=None, seen=seen,
               read=host_usage._number(row.get("now"), 0, 2**40), temp_c=temp, free_mib=free, swap_mib=swap,
               power="now" if "active_undervoltage" in alerts else "earlier" if "historical_undervoltage" in alerts
               else "unknown" if "unknown_telemetry" in alerts else "ok",
               clock_synced={"yes": True, "no": False}.get(row.get("synced")),
               link_mbps=host_usage._number(row.get("speed"), 1, 10**7),
               duplex=row.get("duplex") if row.get("duplex") in ("full", "half") else None)
    # The start of a held run that the last row still belongs to.
    last = max((t for b in bins.values() for t, _ in b["rows"]), default=None)
    run = past[-1][1] if past and past[-1][0] == "held" and past[-1][2] == last else None
    shown = run
    if run is not None and run == min(t for b in bins.values() for t, _ in b["rows"] if t > now - DAY):
        run = None      # it was already held at the start of the window: when it began is not known
    if state == "offline":
        if seen is not None and now - seen <= GAP_S:
            out.update(why="Checked in, but its readings are not verified", next="The controller reads it again at its next check-in.")
        else:
            out.update(why="No check-in", since=seen, next="Check its power and network cable.")
    elif state == "held":
        hold = pool / "power-hold" / name
        cause = server.hold_reason(name, hold.exists(), row, alerts, temp, swap, None if free is None else free * 1024)
        if cause == "power":
            why, group, then = power_reason(manage, row, pool, name, now)
            out.update(why=why, why_group=group, since=min((t for t in (mtime(hold), run) if t), default=None), next=then)
        elif cause == "temperature":
            out.update(why="Too hot: %.0f \u00b0C, limit 75 \u00b0C" % temp, since=run, next="It returns when it cools down.")
        elif cause == "swap":
            out.update(why="Swap in use", since=run, next="See clear-swap in MANAGEMENT.md.")
        elif cause == "memory":
            out.update(why="Low memory: %d MiB available" % free, since=run, next="It returns when memory frees up.")
        else:
            out.update(why=fault(row, now), since=run)
    elif state == "drained":
        why, then = drain_reason(pool / "drain" / name)
        out.update(why=why, since=mtime(pool / "drain" / name), next=then)
    elif state in ("pending", "awaiting_admin"):
        out.update(why="Waiting for its LED control to confirm" if state == "awaiting_admin" else "Waiting for the controller's checks",
                   next="The controller does this by itself.")
    # A hold of unknown start still fills the part of the day it was seen in.
    seen_from = shown if state == "held" and out["since"] is None else out["since"]
    out["spells"] = with_current(past, out["state"], seen_from, now)
    return finish(out, now)


def finish(out, now):
    """What the page would otherwise count: how often today, and whether it has only just recovered."""
    out["times"] = sum(s == out["state"] and (b is None or b > now - DAY) for s, _, b in out["spells"])
    ended = [s for s in out["spells"] if s[0] in ("held", "offline", "stale") and s[2] is not None and s[2] > now - RECOVERED_S]
    out["recovered"] = ended[-1] if out["state"] == "ready" and ended else None
    return out


def x86_spells(bins, now):
    first = int((now - DAY) // host_usage.BIN_S)
    known = [first] + sorted(bins) + [int(now // host_usage.BIN_S)]
    out = []
    for a, b in zip(known, known[1:]):
        if b - a > X86_GAP_BINS:
            start, end = max(now - DAY, (a + 1) * host_usage.BIN_S), min(now, b * host_usage.BIN_S)
            out.append(["unknown" if a == first else "stale", start, end])
    return out


X86_WHY = dict(arch="not an x86_64 host", boot="restarted", role="role not applied", code="worker code changed", smoke="smoke test not passed",
               clock="clock not synced", link="network link", memory="not enough free memory", temperature="too hot", slots="slots busy or misconfigured",
               manager="service manager", cgroup="resource limits unavailable", capacity="no room in its budget", fault="a slot refused its confinement")


def x86_host(name, info, row, bins, now):
    state = info["state"]
    read = host_usage._number(row.get("now"), 0, 2**40)
    out = dict(name=name, kind="x86", state=state, why=None, next=None, since=None, seen=read, read=read)
    if state == "disabled":
        out["why"] = "Not in service"
    elif state == "stale":
        out.update(why="No recent probe", since=read)
    elif state == "offline":
        out["why"] = "No successful probe stored"
    elif state != "ready":
        text = ", ".join(X86_WHY.get(k, k) for k in info["failed"]) or "Failed an admission check"
        out["why"] = text[0].upper() + text[1:]
    last = int(now // host_usage.BIN_S)
    load = [bins.get(k, {}).get("load_pct") for k in range(last - DAY // host_usage.BIN_S + 1, last + 1)]
    out["load_day"] = [] if state == "disabled" else [None if v is None else round(v[2]) for v in load]
    out["spells"] = [] if state == "disabled" else with_current(x86_spells(bins, now), state, out["since"], now)
    return finish(out, now)


def x86_part(now):
    """(hosts, None), or (None, error class): an unreadable x86 record leaves the boards whole."""
    try:
        import x86
        import x86_book     # noqa: F401  sets how many tasks a CPU may hold (pack_checks)
        hosts = []
        for name, info in sorted(x86.status()["hosts"].items()):
            row = x86.read(x86.base() / "snapshots" / (name + ".json")) if info["state"] != "disabled" else {}
            try:
                bins = host_usage.history(x86.base() / "history" / (name + ".jsonl"), now) if info["state"] != "disabled" else {}
            except OSError:
                bins = {}
            hosts.append(x86_host(name, info, row, bins, now))
        return hosts, None
    except Exception as error:  # noqa: BLE001
        return None, type(error).__name__


def snapshot(server, now=None):
    """The /api/boards body."""
    now = time.time() if now is None else now
    pool = server.spool.POOL
    if not (pool / "enrolled").is_dir():
        raise FileNotFoundError
    members = server.manage.state()
    with _lock:
        bins = {name: board_bins(pool, name, now) for name in members}
        silent = quiet(bins.values(), now)
        boards = [board(server, pool, name, state, row, bins[name], silent, now) for name, (state, row) in sorted(members.items())]
        hosts, error = x86_part(now)
    return dict(version=1, generated_at=now, stale=False, boards=boards, x86=hosts, x86_error=error)


def series(server, name, now=None):
    """The /api/boards/NAME body: the worst reading of each five minutes, oldest first. None for an unknown name."""
    now = time.time() if now is None else now
    pool = server.spool.POOL
    if BOARD.fullmatch(name):
        if not (pool / "enrolled" / (name + ".json")).is_file():
            return None
        with _lock:
            bins = board_bins(pool, name, now)
            picked = {key: dict(temp_c=b["temp"], free_mib=b["free"]) for key, b in bins.items()}
        metrics = ("temp_c", "free_mib")
    else:
        import x86
        if name not in {rec["name"] for rec in x86.records() if rec["enabled"]}:
            return None
        metrics = host_usage.METRICS
        with _lock:
            try:
                bins = host_usage.history(x86.base() / "history" / (name + ".jsonl"), now)
            except OSError:
                bins = {}
            picked = {key: {m: b[m][2] if m in b else None for m in metrics} for key, b in bins.items()}
    last = int(now // host_usage.BIN_S)
    keys = range(last - DAY // host_usage.BIN_S + 1, last + 1)
    return dict(version=1, name=name, generated_at=now, bin_s=host_usage.BIN_S, first=keys[0] * host_usage.BIN_S,
                **{m: [picked.get(k, {}).get(m) for k in keys] for m in metrics})
