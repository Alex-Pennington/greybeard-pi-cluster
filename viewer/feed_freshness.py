"""How fresh the public feed is: the publisher's last successful send, in a small file beside its state.

The publisher writes it (publish_feed.py). `./fleet status` reads it. Nothing here touches the network or
the snapshot contract. A feed that was never sent counts its age from the first run that looked for it.
"""
import json
import os
from pathlib import Path
import tempfile

INTERVAL = 60                # seconds between publish timer firings (viewer/systemd/cluster-watch-publish.timer)
STALE_AFTER = 3 * INTERVAL   # a last success older than this is stale
SUFFIX = ".sent"


def path_for(state_path):
    """The freshness file of a publisher state file."""
    state_path = Path(state_path)
    return state_path.with_name(state_path.name + SUFFIX)


def read(path):
    """The recorded {"seq", "time", "since"}, or {} when absent or unreadable."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: data[key] for key in ("seq", "time", "since")
            if type(data.get(key)) is int and not isinstance(data.get(key), bool)}


def write(path, data):
    path = Path(path)
    scratch = tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False)
    try:
        with scratch:
            scratch.write(json.dumps(data, sort_keys=True))
            scratch.flush()
            os.fsync(scratch.fileno())
        os.chmod(scratch.name, 0o600)
        os.replace(scratch.name, path)
    finally:
        Path(scratch.name).unlink(missing_ok=True)


def note_start(path, now):
    """Remember when the publisher first looked, so a feed that never sends still goes stale."""
    data = read(path)
    if "since" not in data:
        data["since"] = int(now)
        write(path, data)


def record_sent(path, seq, now):
    data = read(path)
    data.update(seq=int(seq), time=int(now))
    data.setdefault("since", int(now))
    write(path, data)


def assess(path, now, stale_after=STALE_AFTER):
    """{"last_seq", "last_sent", "age_s", "stale"}. age_s is None when nothing is recorded at all."""
    data = read(path)
    mark = data.get("time", data.get("since"))
    if mark is None:
        return dict(last_seq=None, last_sent=None, age_s=None, stale=False)
    age = max(0, int(now) - mark)
    return dict(last_seq=data.get("seq"), last_sent=data.get("time"), age_s=age, stale=age > stale_after)
