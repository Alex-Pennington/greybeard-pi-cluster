#!/usr/bin/python3 -B
"""GNU Parallel SSH transport restricted to the private, pinned job roster."""
import json
import os
from pathlib import Path
import sys

from inventory import POOL, records
from remote import command


def main():
    work = Path(os.environ["GREYBEARD_RUN"]).resolve(strict=True)
    if not work.is_relative_to(POOL / "jobs") or sys.argv[2] != "--":
        raise ValueError("Expected scheduler job directory and SSH arguments")
    allowed = json.loads((work / "roster").read_bytes())
    name = sys.argv[1]
    rec, = (v for v in records(POOL / "enrolled") if v["name"] == name)
    if allowed[name]["digest"] != rec["digest"]:
        raise ValueError("Worker no longer matches admission")
    argv = command(rec, work) + sys.argv[3:]
    os.execv("/usr/bin/ssh", argv)


if __name__ == "__main__":
    main()
