#!/bin/bash
# Run on a Proxmox node as root: create an empty VM that boots from the network.
# It is not started, so you can open its console first.
set -euo pipefail
die() { echo "$*" >&2; exit 1; }
[[ $# -ge 4 && $# -le 6 ]] || die "Usage: create-node.sh VMID NAME STORAGE BRIDGE [bios|uefi] [VLAN]
Example: create-node.sh 9001 cp1 local-lvm vmbr0 bios"
vmid=$1 name=$2 storage=$3 bridge=$4 firmware=${5:-bios} vlan=${6:-}

case $firmware in
  bios) extra=(--bios seabios) ;;
  # UEFI network boot needs the random number device. No keys: Secure Boot off.
  uefi) extra=(--bios ovmf --efidisk0 "$storage:1,efitype=4m,pre-enrolled-keys=0"
    --rng0 source=/dev/urandom) ;;
  *) die "Firmware must be bios or uefi, not $firmware." ;;
esac
pvesh get /cluster/nextid --vmid "$vmid" > /dev/null || die "VM ID $vmid is not free. Nothing was changed."

# Rocky 10 needs x86-64-v3. Hosts older than that can only run Rocky 9.
qm create "$vmid" --name "$name" --ostype l26 --cores 2 --memory 4096 \
  --cpu "${CPU_TYPE:-x86-64-v3}" --net0 "virtio,bridge=$bridge${vlan:+,tag=$vlan}" \
  --scsihw virtio-scsi-single --scsi0 "$storage:40,discard=on" \
  --boot "order=scsi0;net0" "${extra[@]}"
echo "Created VM $vmid. Open its console, then start it: qm start $vmid"
