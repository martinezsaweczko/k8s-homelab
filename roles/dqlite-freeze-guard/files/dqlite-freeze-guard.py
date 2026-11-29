#!/usr/bin/python3
"""Detect that this node's API server cache is frozen (k8s-dqlite #364, #379).

Frozen means: the cache returns an old lease for this node while the database, asked through
the same API server, returns a fresh one. Anything else, including any error, is not frozen,
and nothing is done. In "enforce" mode it restarts k8s-dqlite on this node only.
"""
import argparse
import datetime
import json
import os
import re
import socket
import subprocess
import sys
import time

GAP = 30          # s the cache must be behind the database
FRESH = 30        # s: the database lease must be at most this old
CHECKS = 3        # consecutive frozen checks before acting
PER_RANK = 2      # extra checks per position in cluster.yaml, so nodes do not act together
MAX_GAP = 60      # s between two checks for them to count as consecutive
MIN_UPTIME = 120  # s k8s-dqlite must have been running
COOLDOWN = 600    # s between two restarts
SERVICE = "microk8s.daemon-k8s-dqlite"


class Unsure(Exception):
    pass


def run(*cmd):
    try:
        return subprocess.run(cmd, check=True, timeout=12, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True).stdout
    except (OSError, subprocess.SubprocessError) as err:
        raise Unsure("%s failed: %s" % (os.path.basename(cmd[0]), err))


def read(path):
    try:
        with open(path) as handle:
            return handle.read()
    except OSError as err:
        raise Unsure(str(err))


def lease(opts, query):
    out = run(opts.kubectl, "--kubeconfig", opts.kubeconfig, "--request-timeout=8s", "get", "--raw",
              "/apis/coordination.k8s.io/v1/namespaces/kube-node-lease/leases/%s%s" % (opts.node, query))
    try:
        stamp = json.loads(out)["spec"]["renewTime"][:19]
        return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S").replace(
            tzinfo=datetime.timezone.utc).timestamp()
    except (ValueError, KeyError, TypeError) as err:
        raise Unsure("unexpected lease: %r" % err)


def is_frozen(opts):
    cached, stored = lease(opts, "?resourceVersion=0"), lease(opts, "")
    if abs(time.time() - stored) > FRESH:
        raise Unsure("the database lease is not fresh, so this is another problem")
    return stored - cached >= GAP


def members(opts):
    """This node's position among the dqlite members, and the other members."""
    own = re.search(r"^Address: *(\S+)$", read(opts.backend + "/info.yaml"), re.M)
    every = re.findall(r"^ *(?:- )?Address: *(\S+)$", read(opts.backend + "/cluster.yaml"), re.M)
    if not own or own.group(1) not in every or len(set(every)) != len(every):
        raise Unsure("cannot read the dqlite members")
    every.sort()
    return every.index(own.group(1)), [a for a in every if a != own.group(1)]


def peer_answers(address):
    host, port = address.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=2).close()
        return True
    except (OSError, ValueError):
        return False


def dqlite_uptime():
    out = run("systemctl", "show", "snap." + SERVICE, "-p", "ActiveState", "-p", "ActiveEnterTimestampMonotonic")
    values = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    try:
        started = int(values["ActiveEnterTimestampMonotonic"]) / 1e6
    except (KeyError, ValueError):
        raise Unsure("cannot read the k8s-dqlite start time")
    if values.get("ActiveState") != "active":
        raise Unsure("k8s-dqlite is not active")
    return time.monotonic() - started


def load(path):
    try:
        with open(path) as handle:
            state = json.load(handle)
        return {"count": int(state["count"]), "at": float(state["at"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"count": 0, "at": 0.0}


def save(path, state):
    with open(path + ".tmp", "w") as handle:
        json.dump(state, handle)
    os.replace(path + ".tmp", path)


def in_cooldown(path):
    try:
        with open(path) as handle:
            last = float(handle.read())
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as err:
        raise Unsure("cannot read the last restart time: %s" % err)
    # A time in the future means the clock moved. Stay on the safe side.
    return time.time() - last < COOLDOWN


def check(opts):
    state_file = os.path.join(opts.state, "state.json")
    stamp_file = os.path.join(opts.state, "last-" + opts.mode)
    state = load(state_file)
    now = time.time()
    try:
        frozen = is_frozen(opts)
    except Unsure as err:
        save(state_file, {"count": 0, "at": now})
        return "unsure, doing nothing: %s" % err
    if not frozen:
        save(state_file, {"count": 0, "at": now})
        return "recovered" if state["count"] else ""
    count = state["count"] + 1 if 0 <= now - state["at"] <= MAX_GAP else 1
    save(state_file, {"count": count, "at": now})
    try:
        rank, peers = members(opts)
        needed = CHECKS + PER_RANK * rank
        if count < needed:
            return "FROZEN, check %d of %d" % (count, needed)
        if dqlite_uptime() < MIN_UPTIME:
            return "FROZEN, but k8s-dqlite started recently"
        if in_cooldown(stamp_file):
            return "FROZEN, but still in cooldown after the last restart"
        if not any([peer_answers(p) for p in peers]):
            return "FROZEN, but no other dqlite member answers"
    except Unsure as err:
        return "FROZEN, but unsure, doing nothing: %s" % err
    # Written before acting: without it, a restart could repeat forever.
    with open(stamp_file, "w") as handle:
        handle.write("%f" % now)
    if opts.mode != "enforce":
        return "FROZEN, WOULD restart %s now (log mode)" % SERVICE
    try:
        subprocess.run(["snap", "restart", SERVICE], check=True, timeout=90)
    except (OSError, subprocess.SubprocessError) as err:
        return "FROZEN, restart of %s FAILED: %s" % (SERVICE, err)
    save(state_file, {"count": 0, "at": now})
    return "FROZEN, restarted %s" % SERVICE


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("log", "enforce"), default="log")
    parser.add_argument("--node", default=socket.gethostname())
    parser.add_argument("--state", default="/var/lib/dqlite-freeze-guard")
    parser.add_argument("--kubectl", default="/snap/microk8s/current/kubectl")
    parser.add_argument("--kubeconfig", default="/var/snap/microk8s/current/credentials/client.config")
    parser.add_argument("--backend", default="/var/snap/microk8s/current/var/kubernetes/backend")
    message = check(parser.parse_args())
    if message:
        print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
