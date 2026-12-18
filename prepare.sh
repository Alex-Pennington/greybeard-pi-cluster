#!/bin/bash
# Build a single Pi 4 image inside an empty private output directory.
set -euo pipefail
umask 077
[[ $# == 5 ]] || { echo "Usage: $0 stock.img hostname username key.pub new-directory"; exit 2; }
src=$(realpath "$1")
host=$2
user=$3
[[ -f $src && $host =~ ^[a-z][a-z0-9-]{0,61}[a-z0-9]$ && $user =~ ^[a-z][a-z0-9_]{0,30}$ && $user != root ]]
[[ $(sha256sum "$src" | cut -d' ' -f1) == ec68062d92a7ec9ed1a794badb3ce4d1a7723245de4dc07ea89cd5fdaba3bb08 ]]
read -r type pub rest < "$4"
[[ $type == ssh-ed25519 && $pub =~ ^[a-zA-Z0-9+/=]+$ ]]
printf '%s %s\n' "$type" "$pub" | ssh-keygen -lf - >/dev/null
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
helper=$(realpath "$(dirname "$0")/seed_host.py")
[[ $(realpath -m "$5")/ != "$repo/"* ]]
mkdir -m 700 -- "$5"
cd -- "$5"
cp --reflink=auto "$src" node.img
boot=node.img@@8388608
cat > user-data <<DATA
#cloud-config
hostname: $host
manage_etc_hosts: true
users:
  - name: $user
    shell: /bin/bash
    lock_passwd: true
    ssh_authorized_keys:
      - $type $pub
ssh_pwauth: false
disable_root: true
ssh_deletekeys: false
ssh_genkeytypes: [ed25519]
runcmd:
  - [systemctl, enable, --now, ssh.service]
DATA
cat > network-config <<DATA
version: 2
ethernets:
  eth0:
    dhcp4: true
DATA
printf 'dsmode: local\ninstance_id: %s\n' "$(cat /proc/sys/kernel/random/uuid)" > meta-data
cloud-init schema --config-file user-data
for file in user-data network-config meta-data; do
  mcopy -o -i "$boot" "$file" "::$file"
  mtype -i "$boot" "::$file" | cmp - "$file"
done
python3 -B "$helper" "$host"
sha256sum node.img > node.img.sha256
sha256sum -c node.img.sha256
