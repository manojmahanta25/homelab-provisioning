#!/bin/bash
# Run on a Proxmox node as root: create and start the provisioning server VM.
# Size: 1 core, 1024 MB and 20 GB, unless CORES, MEMORY or DISK_GB say otherwise.
set -euo pipefail
die() { echo "$*" >&2; exit 1; }
[[ $# == 6 || $# == 7 ]] || die "Usage: create-server.sh VMID STORAGE BRIDGE IP/CIDR GATEWAY SSH_PUBLIC_KEY_FILE [VLAN]
Example: create-server.sh 9000 local-lvm vmbr0 192.168.1.10/24 192.168.1.1 ~/id_ed25519.pub"
vmid=$1 storage=$2 bridge=$3 address=$4 gateway=$5 key=$6 vlan=${7:-}

[[ $address == */* ]] || die "Give the address with its network size, such as 192.168.1.10/24."
grep -qE '^(ssh|ecdsa|sk)-' "$key" || die "$key is not an SSH public key (.pub) file."
pvesm status --storage "$storage" > /dev/null || die "There is no storage called $storage."
pvesh get /cluster/nextid --vmid "$vmid" > /dev/null || die "VM ID $vmid is not free. Nothing was changed."

images=https://cloud.debian.org/images/cloud/trixie/latest
name=debian-13-generic-amd64.qcow2
image=${IMAGE_DIR:-/var/tmp}/$name
echo "Downloading Debian 13"
curl -fsSL --retry 3 -o "$image" "$images/$name"
sum=$(curl -fsSL --retry 3 "$images/SHA512SUMS" | awk -v name="$name" '$2 == name {print $1}')
echo "$sum  $image" | sha512sum --check --quiet || die "The Debian download is damaged. Run this again."

qm create "$vmid" --name provision --ostype l26 --cores "${CORES:-1}" --memory "${MEMORY:-1024}" --cpu x86-64-v2-AES \
  --net0 "virtio,bridge=$bridge${vlan:+,tag=$vlan}" --scsihw virtio-scsi-single \
  --scsi0 "$storage:0,import-from=$image,discard=on" --ide2 "$storage:cloudinit" \
  --boot "order=scsi0" --onboot 1 --ciuser provision --sshkeys "$key" \
  --ipconfig0 "ip=$address,gw=$gateway"
qm disk resize "$vmid" scsi0 "${DISK_GB:-20}G"
qm start "$vmid"
rm -f "$image"
echo "Created VM $vmid. In about a minute: ssh provision@${address%/*}"
