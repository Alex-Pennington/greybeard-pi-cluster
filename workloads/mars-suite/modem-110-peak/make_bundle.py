#!/usr/bin/env python3
"""Build the worker bundle ZIP for job.yaml. It is the same bundle as modem-110-short's, byte for byte.

Usage: python3 -I make_bundle.py MODEM_SRC BUILD_DIR NUMPY_WHEEL OUT.zip
The arguments, the contents and the printed pins are those of ../modem-110-short/make_bundle.py, which this
runs. The bundle holds that workload's verify_task.py, rows.txt and row_table.tsv, so the two workloads share
one bundle hash and one set of binary hashes; each is staged under its own name.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "modem-110-short"))
import make_bundle as B

if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    B.main(*sys.argv[1:])
