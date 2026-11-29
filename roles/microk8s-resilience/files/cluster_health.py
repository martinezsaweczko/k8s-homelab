#!/usr/bin/env python3
"""Read-only. Exit 0 only if the whole cluster is healthy, as seen from this node.

Any doubt (a command fails, unexpected output) counts as unhealthy.
"""
import datetime
import json
import socket
import subprocess
import sys

MAX_LEASE_AGE = 45  # kubelet renews its lease every 10 s


def run(*cmd):
    return json.loads(subprocess.run(cmd, check=True, timeout=30, stdout=subprocess.PIPE).stdout)


def kubectl(*args):
    return run("microk8s", "kubectl", *args)


def check_nodes():
    nodes = kubectl("get", "nodes", "-o", "json")["items"]
    if len(nodes) < 3:
        yield "only %d nodes registered" % len(nodes)
    for node in nodes:
        name = node["metadata"]["name"]
        ready = [c["status"] for c in node["status"]["conditions"] if c["type"] == "Ready"]
        if ready != ["True"]:
            yield "%s is not Ready" % name
        if node["spec"].get("unschedulable"):
            yield "%s is cordoned" % name
        for taint in node["spec"].get("taints") or []:
            yield "%s has taint %s" % (name, taint["key"])


def check_cache():
    # resourceVersion=0 is served from the API server's cache. A frozen cache returns an old lease.
    path = "/apis/coordination.k8s.io/v1/namespaces/kube-node-lease/leases/%s?resourceVersion=0"
    renewed = kubectl("get", "--raw", path % socket.gethostname())["spec"]["renewTime"]
    then = datetime.datetime.strptime(renewed[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    age = (datetime.datetime.now(datetime.timezone.utc) - then).total_seconds()
    if abs(age) > MAX_LEASE_AGE:
        yield "API cache is stale: this node's lease is %d s old" % age


def check_ceph():
    status = run("ceph", "--connect-timeout", "15", "-s", "-f", "json")
    if len(status["quorum_names"]) != status["monmap"]["num_mons"]:
        yield "monitors missing from quorum"
    osd = status["osdmap"]
    if not osd["num_osds"] or not osd["num_osds"] == osd["num_up_osds"] == osd["num_in_osds"]:
        yield "not all OSDs are up and in"
    pgs = status["pgmap"]
    clean = sum(s["count"] for s in pgs["pgs_by_state"] if s["state_name"].startswith("active+clean"))
    if not pgs["num_pgs"] or clean != pgs["num_pgs"]:
        yield "%d of %d PGs active+clean" % (clean, pgs["num_pgs"])


def main():
    problems = []
    for check in (check_nodes, check_cache, check_ceph):
        try:
            problems += list(check())
        except Exception as err:  # noqa: BLE001 - any doubt is unhealthy
            problems.append("%s failed: %s" % (check.__name__, err))
    print("\n".join(problems) or "healthy")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
