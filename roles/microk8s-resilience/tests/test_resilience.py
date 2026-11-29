"""Run with: python3 -m unittest discover -s roles/microk8s-resilience/tests

Every external command is faked. Nothing touches a real node.
"""
import datetime
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest

ROLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def write(self, name, text, mode=0o644):
        path = os.path.join(self.dir, name)
        with open(path, "w") as handle:
            handle.write(text)
        os.chmod(path, mode)
        return path

    def env(self):
        return dict(os.environ, PATH=self.dir + ":" + os.environ["PATH"])


class HealthTest(Base):
    def setUp(self):
        super().setUp()
        self.nodes = [{"metadata": {"name": "n%d" % i}, "spec": {},
                       "status": {"conditions": [{"type": "Ready", "status": "True"}]}} for i in range(3)]
        self.age = 5
        self.ceph = {"quorum_names": ["a", "b", "c"], "monmap": {"num_mons": 3},
                     "osdmap": {"num_osds": 3, "num_up_osds": 3, "num_in_osds": 3},
                     "pgmap": {"num_pgs": 97, "pgs_by_state": [{"state_name": "active+clean", "count": 97}]}}

    def health(self, kubectl_rc=0, ceph_rc=0):
        now = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=self.age)
        self.write("nodes.json", json.dumps({"items": self.nodes}))
        self.write("lease.json", json.dumps({"spec": {"renewTime": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}}))
        self.write("ceph.json", json.dumps(self.ceph))
        host = socket.gethostname()
        self.write("microk8s", "#!/bin/bash\n[ %d = 0 ] || exit 1\ncase \"$*\" in\n"
                   "*kube-node-lease/leases/%s\\?resourceVersion=0) cat %s/lease.json;;\n"
                   "'kubectl get nodes -o json') cat %s/nodes.json;;\n*) exit 9;;\nesac\n"
                   % (kubectl_rc, host, self.dir, self.dir), 0o755)
        self.write("ceph", "#!/bin/bash\ncat %s/ceph.json\nexit %d\n" % (self.dir, ceph_rc), 0o755)
        return subprocess.run(["python3", os.path.join(ROLE, "files", "cluster_health.py")],
                              env=self.env(), stdout=subprocess.PIPE, text=True).returncode

    def test_healthy(self):
        self.assertEqual(self.health(), 0)

    def test_scrubbing_is_healthy(self):
        self.ceph["pgmap"]["pgs_by_state"] = [{"state_name": "active+clean", "count": 96},
                                              {"state_name": "active+clean+scrubbing+deep", "count": 1}]
        self.assertEqual(self.health(), 0)

    def test_node_unknown(self):
        self.nodes[1]["status"]["conditions"][0]["status"] = "Unknown"
        self.assertEqual(self.health(), 1)

    def test_node_missing(self):
        self.nodes.pop()
        self.assertEqual(self.health(), 1)

    def test_out_of_service_taint(self):
        self.nodes[2]["spec"]["taints"] = [{"key": "node.kubernetes.io/out-of-service"}]
        self.assertEqual(self.health(), 1)

    def test_cordoned(self):
        self.nodes[2]["spec"]["unschedulable"] = True
        self.assertEqual(self.health(), 1)

    def test_frozen_cache(self):
        self.age = 120
        self.assertEqual(self.health(), 1)

    def test_lease_from_the_future(self):
        self.age = -120
        self.assertEqual(self.health(), 1)

    def test_monitor_missing(self):
        self.ceph["quorum_names"].pop()
        self.assertEqual(self.health(), 1)

    def test_osd_down(self):
        self.ceph["osdmap"]["num_up_osds"] = 2
        self.assertEqual(self.health(), 1)

    def test_osd_out(self):
        self.ceph["osdmap"]["num_in_osds"] = 2
        self.assertEqual(self.health(), 1)

    def test_degraded(self):
        self.ceph["pgmap"]["pgs_by_state"] = [{"state_name": "active+undersized+degraded", "count": 97}]
        self.assertEqual(self.health(), 1)

    def test_kubectl_fails(self):
        self.assertEqual(self.health(kubectl_rc=1), 1)

    def test_ceph_fails(self):
        self.assertEqual(self.health(ceph_rc=1), 1)


class RestartNeededTest(Base):
    def needed(self, started, *ages):
        self.write("systemctl", "#!/bin/bash\necho '%s'\n" % started, 0o755)
        files = []
        for i, age in enumerate(ages):
            path = self.write("args%d" % i, "x")
            os.utime(path, (time.time() - age, time.time() - age))
            files.append(path)
        res = subprocess.run(["bash", os.path.join(ROLE, "files", "restart_needed.sh"), "svc"] + files,
                             env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return res.stdout.strip() if res.returncode == 0 else "error"

    def stamp(self, ago):
        return datetime.datetime.fromtimestamp(time.time() - ago, datetime.timezone.utc).strftime(
            "%a %Y-%m-%d %H:%M:%S UTC")

    def test_unchanged(self):
        self.assertEqual(self.needed(self.stamp(100), 500, 600), "no")

    def test_changed_after_start(self):
        self.assertEqual(self.needed(self.stamp(100), 10), "yes")

    def test_second_file_changed(self):
        self.assertEqual(self.needed(self.stamp(100), 500, 10), "yes")

    def test_service_with_empty_start_time(self):
        self.assertEqual(self.needed("", 10), "error")

    def test_missing_file(self):
        self.write("systemctl", "#!/bin/bash\necho '%s'\n" % self.stamp(1), 0o755)
        self.assertNotEqual(subprocess.run(
            ["bash", os.path.join(ROLE, "files", "restart_needed.sh"), "svc", "/nonexistent"],
            env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode, 0)

    def test_service_never_started(self):
        self.write("systemctl", "#!/bin/bash\nexit 1\n", 0o755)
        self.assertNotEqual(subprocess.run(
            ["bash", os.path.join(ROLE, "files", "restart_needed.sh"), "svc", "/etc/hostname"],
            env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode, 0)


if __name__ == "__main__":
    unittest.main()
