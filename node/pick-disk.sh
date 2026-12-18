#!/bin/bash
# Print the one disk to install on, or explain why there isn't exactly one.
# Usage: lsblk -dnbP -o NAME,SIZE,TYPE,RM,TRAN,RO | pick-disk.sh MIN_GB
min_gb=$1
found=()
while read -r line; do
  [[ $line =~ NAME=\"([^\"]*)\" ]] && name=${BASH_REMATCH[1]}
  [[ $line =~ SIZE=\"([0-9]*)\" ]] && size=${BASH_REMATCH[1]}
  [[ $line == *'TYPE="disk"'* && $line == *'RM="0"'* && $line == *'RO="0"'* ]] || continue
  [[ $line == *'TRAN="usb"'* || $name == zram* ]] && continue
  ((size >= min_gb * 1000000000)) || continue
  found+=("$name")
done

case ${#found[@]} in
  1) echo "${found[0]}" ;;
  0) echo "No usable disk of at least $min_gb GB was found." >&2; exit 1 ;;
  *) echo "More than one disk was found: ${found[*]}. Disconnect all but one." >&2; exit 1 ;;
esac
