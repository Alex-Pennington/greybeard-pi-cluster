"""`./fleet status`: the unchanged 80-board report plus a separate `x86` key.

manage.py is an input to the issue 5 and 6 pins, so this wrapper adds the x86 report
without editing it. Every existing field keeps its meaning. No network operations.
"""
import json
import os

import manage


def status():
    result = manage.status()
    try:
        import x86
        result["x86"] = x86.status()
        import x86_book
        x86_book.annotate(result["x86"])      # Memory bookings: added keys only.
    except Exception as error:  # noqa: BLE001
        # Any x86 failure, including a bad import or deep JSON, must never hide the Pi report.
        result["x86"] = {"error": type(error).__name__ + ": " + str(error)}
    return result


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(status(), sort_keys=True))
