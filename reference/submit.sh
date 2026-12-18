#!/bin/bash
set -eu
[[ $# == 5 ]] || { echo 'Usage: ./submit.sh new-run node1 node2 node3 node4'; exit 2; }
run=$1
shift
[[ $(printf '%s\n' "$@" | sort -u | wc -l) == 4 ]]
for node in "$@"; do [[ $node =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]]; done
python3 pilot.py init "$run"
i=0
for node in "$@"; do
  sbatch --nodelist="$node" --array="$i-63:4%1" pilot.sbatch "$run"
  i=$((i+1))
done
