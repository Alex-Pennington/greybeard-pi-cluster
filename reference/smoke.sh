#!/bin/bash
set -euo pipefail
python3 pilot.py init "$1"
seq 0 63 | xargs -P 4 -n 1 python3 pilot.py run "$1"
python3 pilot.py check "$1"
