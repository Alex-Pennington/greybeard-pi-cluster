"""`./fleet status`: the unchanged 80-board report plus a separate `x86` key.

manage.py is an input to the issue 5 and 6 pins, so this wrapper adds the x86 report
without editing it. Every existing field keeps its meaning. No network operations.
"""
import json
import os

import manage
import x86


def status():
    result = manage.status()
    try:
        result["x86"] = x86.status()
    except (OSError, ValueError, KeyError, TypeError) as error:
        # A bad x86 record must never hide the Pi report.
        result["x86"] = {"error": type(error).__name__ + ": " + str(error)}
    return result


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(status(), sort_keys=True))
