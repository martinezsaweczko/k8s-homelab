#!/bin/bash
# Re-apply the Ceph 20.2.x + Python 3.14 NOTIFY_TYPES workaround
# (tracker.ceph.com/issues/70789) before ceph-mgr starts.
#
# Without it most mgr python modules fail to load (AttributeError on
# NOTIFY_TYPES) and every mgr start records a burst of module crashes.
# A ceph-mgr package upgrade restores mgr_module.py and drops the line, so this
# runs from an ExecStartPre drop-in on every start instead of once from Ansible.
#
# It never stops the mgr from starting: on anything unexpected it logs and exits 0.
set -u

file=/usr/share/ceph/mgr/mgr_module.py
anchor='    MGR_POOL_NAME = ".mgr"'
line='    NOTIFY_TYPES = []'

if [ ! -f "$file" ]; then
    echo "notify-types-fix: $file not found, nothing to patch"
    exit 0
fi

if grep -qxF -- "$line" "$file"; then
    exit 0
fi

if [ "$(grep -cxF -- "$anchor" "$file")" != 1 ]; then
    echo "notify-types-fix: anchor line not found exactly once in $file, not patching"
    exit 0
fi

tmp=$(mktemp) || exit 0
if awk -v a="$anchor" -v l="$line" '{ print } $0 == a { print l }' "$file" > "$tmp"; then
    # cat keeps the owner, mode and SELinux label of the packaged file
    cat "$tmp" > "$file"
    echo "notify-types-fix: added NOTIFY_TYPES to MgrModule in $file"
fi
rm -f "$tmp"
exit 0
