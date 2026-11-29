"""Run with: python3 -m unittest discover -s roles/dqlite-freeze-guard/tests

kubectl, snap and systemctl are faked and peers are local ports. Nothing touches a real node.
"""
import datetime
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest

GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "files", "dqlite-freeze-guard.py")


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.cache, self.stored, self.uptime, self.active, self.snap_rc = 120, 5, 5000, "active", 0
        self.listener = socket.socket()
        self.addCleanup(self.listener.close)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(50)
        self.peer = "127.0.0.1:%d" % self.listener.getsockname()[1]
        self.members("127.0.0.0:1", "127.0.0.0:1", self.peer)  # rank 0

    def write(self, name, text, mode=0o644):
        path = os.path.join(self.dir, name)
        with open(path, "w") as handle:
            handle.write(text)
        os.chmod(path, mode)
        return path

    def members(self, own, *every):
        self.write("info.yaml", "ID: 1\nAddress: %s\nRole: 0\n" % own)
        self.write("cluster.yaml", "".join("- ID: %d\n  Address: %s\n  Role: 0\n" % (i, a) for i, a in enumerate(every)))

    def lease(self, age):
        if age is None:
            return "exit 1"
        if isinstance(age, str):
            return "echo '%s'" % age
        when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=age)
        return "echo '%s'" % json.dumps({"spec": {"renewTime": when.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}})

    def guard(self, mode="enforce"):
        kubectl = self.write("kubectl", "#!/bin/bash\ncase \"${@: -1}\" in\n*leases/n1\\?resourceVersion=0) %s;;\n"
                             "*leases/n1) %s;;\n*) exit 9;;\nesac\n" % (self.lease(self.cache), self.lease(self.stored)), 0o755)
        self.write("snap", "#!/bin/bash\necho \"$*\" >> %s/snap.log\nexit %d\n" % (self.dir, self.snap_rc), 0o755)
        self.write("systemctl", "#!/bin/bash\necho ActiveState=%s\necho ActiveEnterTimestampMonotonic=%d\n"
                   % (self.active, (time.monotonic() - self.uptime) * 1e6), 0o755)
        res = subprocess.run(["python3", GUARD, "--mode", mode, "--node", "n1", "--state", self.dir, "--kubectl", kubectl,
                              "--kubeconfig", "/x", "--backend", self.dir], stdout=subprocess.PIPE, text=True,
                             env=dict(os.environ, PATH=self.dir + ":" + os.environ["PATH"]))
        self.assertEqual(res.returncode, 0)
        return res.stdout.strip()

    def restarts(self):
        try:
            with open(os.path.join(self.dir, "snap.log")) as handle:
                return handle.read().splitlines()
        except FileNotFoundError:
            return []

    def times(self, n, **kw):
        return [self.guard(**kw) for _ in range(n)]

    def test_healthy_is_silent(self):
        self.cache = 5
        self.assertEqual(self.times(5), [""] * 5)
        self.assertEqual(self.restarts(), [])

    def test_frozen_restarts_own_dqlite_once(self):
        out = self.times(3)
        self.assertIn("restarted", out[2])
        self.assertEqual(self.restarts(), ["restart microk8s.daemon-k8s-dqlite"])

    def test_two_checks_are_not_enough(self):
        self.times(2)
        self.assertEqual(self.restarts(), [])

    def test_log_mode_never_restarts(self):
        out = self.times(12, mode="log")
        self.assertIn("WOULD restart", out[2])
        self.assertEqual(sum("WOULD" in line for line in out), 1)
        self.assertEqual(self.restarts(), [])

    def test_log_mode_does_not_delay_enforce(self):
        self.times(3, mode="log")
        self.guard()
        self.assertEqual(len(self.restarts()), 1)

    def test_cooldown(self):
        self.times(12)
        self.assertEqual(len(self.restarts()), 1)

    def test_acts_again_after_cooldown(self):
        self.times(3)
        self.write("last-enforce", str(time.time() - 700))
        self.times(3)
        self.assertEqual(len(self.restarts()), 2)

    def test_unreadable_cooldown_does_nothing(self):
        self.write("last-enforce", "garbage")
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_cooldown_in_the_future_does_nothing(self):
        self.write("last-enforce", str(time.time() + 5000))
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_recovery_resets_the_count(self):
        self.times(2)
        self.cache = 5
        self.assertEqual(self.guard(), "recovered")
        self.cache = 120
        self.times(2)
        self.assertEqual(self.restarts(), [])

    def test_old_checks_do_not_count(self):
        self.times(2)
        self.write("state.json", json.dumps({"count": 2, "at": time.time() - 300}))
        self.guard()
        self.assertEqual(self.restarts(), [])

    def test_small_lag_is_normal(self):
        self.cache = 25
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_database_down(self):
        self.stored = None
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_api_down(self):
        self.cache = self.stored = None
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_kubelet_not_renewing(self):
        self.cache, self.stored = 300, 120
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_unexpected_output(self):
        self.cache = "{}"
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_error_resets_the_count(self):
        self.times(2)
        self.stored = None
        self.guard()
        self.stored = 5
        self.times(2)
        self.assertEqual(self.restarts(), [])

    def test_no_peer_answers(self):
        self.listener.close()
        self.assertIn("no other dqlite member", self.times(8)[-1])
        self.assertEqual(self.restarts(), [])

    def test_one_dead_peer_is_expected(self):
        self.members("127.0.0.0:1", "127.0.0.0:1", self.peer, "127.0.0.9:1")
        self.times(3)
        self.assertEqual(len(self.restarts()), 1)

    def test_nodes_wait_different_times(self):
        needed = []
        for own in ("127.0.0.0:1", "127.0.0.0:2", "127.0.0.0:3"):
            for name in ("state.json", "last-enforce", "snap.log"):
                path = os.path.join(self.dir, name)
                if os.path.exists(path):
                    os.remove(path)
            self.members(own, "127.0.0.0:1", "127.0.0.0:2", "127.0.0.0:3", self.peer)
            count = 0
            while not self.restarts() and count < 20:
                self.guard()
                count += 1
            needed.append(count)
        self.assertEqual(needed, [3, 5, 7])

    def test_started_recently(self):
        self.uptime = 60
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_dqlite_not_active(self):
        self.active = "failed"
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_unknown_member(self):
        self.members("127.0.0.5:1", "127.0.0.0:1", self.peer)
        self.times(8)
        self.assertEqual(self.restarts(), [])

    def test_failed_restart_is_not_repeated(self):
        self.snap_rc = 1
        self.assertIn("FAILED", self.times(3)[-1])
        self.times(6)
        self.assertEqual(len(self.restarts()), 1)

    def test_corrupt_state_starts_over(self):
        self.write("state.json", "garbage")
        self.times(2)
        self.assertEqual(self.restarts(), [])

    def test_default_mode_is_log(self):
        with open(GUARD) as handle:
            self.assertIn('choices=("log", "enforce"), default="log"', handle.read())


if __name__ == "__main__":
    unittest.main()
