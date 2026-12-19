#!/usr/bin/env bash
# Run only after a successful audit of a single operator-designated station.
set -euo pipefail
umask 077
[[ $# == 4 || ( $# == 6 && $5 == --expected-mbps && $6 =~ ^(100|1000)$ ) ]] ||
  { echo "Usage: $0 functional|soak user@host identity known_hosts [--expected-mbps 100|1000]"; exit 2; }
speed=${6:-1000}
case $1 in
  functional) script=station_check.py; limit=800;;
  soak) script=soak_check.py; limit=360;;
  *) exit 2;;
esac
[[ $2 =~ ^[a-z_][a-z0-9_-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]]
key=$(realpath -e "$3")
pins=$(realpath -e "$4")
cd "$(dirname "$0")"
mkdir -p local
[[ ! -L local && -O local && $(stat -c %a local) == 700 ]]
out=$(mktemp "local/$1-XXXXXXXX.jsonl")
echo "Private output $out"
tar -cf - station_check.py soak_check.py -C cluster ethernet.py -C ../reference pilot.py audit.py |
  ssh -T -F /dev/null -i "$key" -oIdentitiesOnly=yes -oBatchMode=yes \
    -oStrictHostKeyChecking=yes -oGlobalKnownHostsFile=/dev/null \
    -oUserKnownHostsFile="$pins" -oUpdateHostKeys=no -oConnectTimeout=10 "$2" \
    'set -eu; umask 077; d=$(mktemp -d /dev/shm/pi-check.XXXXXXXX); trap "rm -rf -- $d" EXIT; cd "$d"; tar -xf -; timeout ' "$limit" python3 -B "$script" --expected-mbps "$speed" > "$out"
