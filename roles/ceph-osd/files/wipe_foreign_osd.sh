#!/bin/bash
# DESTRUCTIVE. Erase a device already classified as "foreign" by check_osd_device.py.
# Never stops services or removes /var/lib/ceph/osd/ceph-N: N belongs to the foreign
# cluster and may be the number of a healthy local OSD.
set -euo pipefail

DEVICE="${1:?device required}"

VGS=$(pvs --noheadings -o vg_name "$DEVICE" | awk 'NF {print $1}' | sort -u)
for vg in $VGS; do
  pvs_in_vg=$(vgs --noheadings -o pv_count "$vg" | tr -d ' ')
  if [ "$pvs_in_vg" != "1" ]; then
    echo "Refusing: VG $vg spans $pvs_in_vg devices" >&2
    exit 1
  fi
done

# Every step must succeed. LVM refuses to remove a volume that is in use.
for vg in $VGS; do
  vgremove -f -y "$vg"
done
pvremove -f -y "$DEVICE"
wipefs -a "$DEVICE"
dd if=/dev/zero of="$DEVICE" bs=1M count=100 conv=fsync
