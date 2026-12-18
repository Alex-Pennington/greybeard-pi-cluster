#!/bin/bash
set -eu
cd "$(dirname "$0")"
hosts=$(realpath "$1")
dest=$2
mkdir "$dest"
status=0
while read -r node || [[ -n $node ]]; do
  [[ -z $node || $node == '#'* ]] && continue
  [[ $node =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.@-]*$ && ! -e $dest/$node.json ]] || exit 2
  if timeout 100 ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=yes "$node" 'python3 -' <audit.py >"$dest/$node.tmp" &&
    python3 -c 'import json,sys; d=json.load(sys.stdin); print(sys.argv[1],d["host"],d["memory_KiB"],d["needs_review"])' "$node" <"$dest/$node.tmp"; then
    mv "$dest/$node.tmp" "$dest/$node.json"
  else
    echo "Audit unavailable for $node" >&2
    status=1
  fi
done < "$hosts"
exit "$status"
