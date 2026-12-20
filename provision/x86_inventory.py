#!/usr/bin/env python3
"""Ansible inventory for enabled x86 hosts. Reads private records only, never searches."""
import json
import os
import sys

import x86_hosts


if __name__ == "__main__":
    os.umask(0o077)
    try:
        result = x86_hosts.inventory()
        if sys.argv[1:] == ["--list"]:
            print(json.dumps(result))
        elif len(sys.argv) == 3 and sys.argv[1] == "--host":
            print(json.dumps(result["_meta"]["hostvars"].get(sys.argv[2], {})))
        else:
            raise ValueError("Expected --list or --host NAME")
    except (OSError, KeyError, ValueError, TypeError):
        raise SystemExit("Private x86 host records require review.") from None
