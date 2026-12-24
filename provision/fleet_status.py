"""`./fleet status`: the unchanged 80-board report plus a separate `x86` key.

manage.py is an input to the issue 5 and 6 pins, so this wrapper adds the x86 report
without editing it. Every existing field keeps its meaning. No network operations.
"""
import json
import os
from pathlib import Path
import sys
import time

import manage

VIEWER = Path(__file__).resolve().parent.parent / "viewer"


def status():
    result = manage.status()
    try:
        import x86
        import x86_book                         # First: it sets how many tasks a CPU may hold (pack_checks).
        result["x86"] = x86.status()
        x86_book.annotate(result["x86"])      # Memory bookings: added keys only.
    except Exception as error:  # noqa: BLE001
        # Any x86 failure, including a bad import or deep JSON, must never hide the Pi report.
        result["x86"] = {"error": type(error).__name__ + ": " + str(error)}
    return result


def feed(path=None, now=None):
    """The public feed's last-sent age and stale flag, read from the publisher's file. Never raises."""
    try:
        sys.path.insert(0, str(VIEWER))
        import feed_freshness
        if path is None:
            # The published version is one setting in the publisher's unit: report the record sent last.
            folder = VIEWER.parent / "local" / "cluster-watch"
            path = max((feed_freshness.path_for(folder / ("publish-state-v%d.json" % version)) for version in (6, 7)),
                       key=lambda p: feed_freshness.read(p).get("time", 0))
        info = feed_freshness.assess(path, time.time() if now is None else now)
        if info["age_s"] is None:
            return {"state": "no publisher record"}
        return dict(info, state="STALE" if info["stale"] else "fresh", limit_s=feed_freshness.STALE_AFTER)
    except Exception as error:  # noqa: BLE001  the feed report never hides the Pi report
        return {"error": type(error).__name__}


if __name__ == "__main__":
    os.umask(0o077)
    out = dict(status(), feed=feed())       # beside status(), whose keys test_x86 pins
    age = manage.pi_hold_age()
    if age is not None:
        out["pi_hold"] = dict(age_s=int(age), end="./fleet resume-pi")
    print(json.dumps(out, sort_keys=True))
