#!/usr/bin/env python3
"""Classify one block device for the ceph-osd role. Read-only.

Usage: check_osd_device.py DEVICE CLUSTER_FSID

Prints one JSON object whose "state" is:
  active   OSD of this cluster, service running
  exists   OSD of this cluster, service not running
  foreign  OSD of another cluster
  empty    no signature, partition, LVM or mount
  in_use   anything else, never touched by the role

Any doubt is an error (non-zero exit), never "empty" or "foreign".
"""
import json
import os
import re
import subprocess
import sys

FSID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class CheckError(Exception):
    pass


def run(*cmd):
    try:
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckError("cannot run %s: %s" % (cmd[0], exc))


def run_json(*cmd):
    res = run(*cmd)
    if res.returncode != 0:
        raise CheckError("%s failed (rc=%s): %s" % (cmd[0], res.returncode, res.stderr[-300:]))
    try:
        return json.loads(res.stdout)
    except ValueError as exc:
        raise CheckError("%s returned invalid JSON: %s" % (cmd[0], exc))


def osds_on_device(device):
    """Return {(osd_id, osd_fsid, cluster_fsid)} stored on exactly this device."""
    listing = run_json("ceph-volume", "lvm", "list", "--format", "json")
    if not isinstance(listing, dict):
        raise CheckError("unexpected ceph-volume output")
    found = set()
    for osd_id, volumes in listing.items():
        for vol in volumes:
            if device not in [os.path.realpath(d) for d in vol.get("devices", [])]:
                continue
            tags = vol.get("tags", {})
            osd_fsid = tags.get("ceph.osd_fsid", "")
            cluster = tags.get("ceph.cluster_fsid", "")
            if not FSID.fullmatch(osd_fsid) or not FSID.fullmatch(cluster):
                raise CheckError("OSD %s on %s has no valid fsid tags" % (osd_id, device))
            found.add((str(osd_id), osd_fsid, cluster))
    return found


def is_blank(device):
    nodes = run_json("lsblk", "-J", "-o", "NAME,TYPE,FSTYPE,MOUNTPOINT", device).get("blockdevices")
    if not nodes or len(nodes) != 1:
        raise CheckError("unexpected lsblk output for %s" % device)
    node = nodes[0]
    if node.get("children") or node.get("fstype") or node.get("mountpoint"):
        return False
    # blkid also exits 2 when it cannot read the device, so prove it is readable.
    try:
        with open(device, "rb") as handle:
            if len(handle.read(4096)) != 4096:
                raise CheckError("short read on %s" % device)
    except OSError as exc:
        raise CheckError("cannot read %s: %s" % (device, exc))
    res = run("blkid", "-p", device)
    if res.returncode == 0:
        return False
    if res.returncode == 2 and not res.stdout.strip():
        return True
    raise CheckError("blkid is ambiguous for %s (rc=%s)" % (device, res.returncode))


def classify(device_arg, cluster_fsid):
    if not FSID.fullmatch(cluster_fsid):
        raise CheckError("invalid cluster fsid: %r" % cluster_fsid)
    device = os.path.realpath(device_arg)
    if not os.path.exists(device):
        raise CheckError("device not found: %s" % device_arg)
    result = {"device": device_arg, "osd_id": "", "osd_fsid": ""}
    osds = osds_on_device(device)
    if not osds:
        result["state"] = "empty" if is_blank(device) else "in_use"
        return result
    if len(osds) > 1:
        raise CheckError("more than one OSD on %s" % device_arg)
    osd_id, osd_fsid, cluster = osds.pop()
    result.update(osd_id=osd_id, osd_fsid=osd_fsid)
    if cluster != cluster_fsid:
        result["state"] = "foreign"
    else:
        service = run("systemctl", "is-active", "ceph-osd@%s" % osd_id).stdout.strip()
        result["state"] = "active" if service == "active" else "exists"
    return result


def main(argv):
    if len(argv) != 3:
        print("usage: check_osd_device.py DEVICE CLUSTER_FSID", file=sys.stderr)
        return 2
    try:
        print(json.dumps(classify(argv[1], argv[2])))
    except (CheckError, AttributeError, TypeError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
