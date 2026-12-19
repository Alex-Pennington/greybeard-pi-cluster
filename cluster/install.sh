#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
test "$#" = 3
[[ $1 =~ ^[a-z_][a-z0-9_-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]]
mkdir -p local
[[ -O local && ! -L local && $(stat -c %a local) == 700 ]]
test ! -e local/station
target=$1
key=$(realpath -e "$2")
pins=$(realpath -e "$3")
tar -cf - station_check.py -C reference pilot.py audit.py -C ../cluster station.py greybeard.service ethernet.py |
ssh -T -F /dev/null -i "$key" -oIdentitiesOnly=yes -oBatchMode=yes -oStrictHostKeyChecking=yes \
  -oGlobalKnownHostsFile=/dev/null -oUserKnownHostsFile="$pins" -oUpdateHostKeys=no -oConnectTimeout=10 "$target" '
set -eu
umask 077
test ! -e "$HOME/.config/systemd/user/greybeard.service"
mkdir "$HOME/greybeard"
cd "$HOME/greybeard"
tar -xf -
python3 -B station.py status >/dev/null
loginctl --no-ask-password enable-linger
mkdir -p "$HOME/.config/systemd/user"
ln -s "$PWD/greybeard.service" "$HOME/.config/systemd/user/greybeard.service"
systemctl --user daemon-reload
systemctl --user enable --now greybeard.service
systemctl --user is-active greybeard.service'
printf '%s\n' "$target" "$key" "$pins" > local/station
