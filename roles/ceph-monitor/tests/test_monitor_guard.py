"""Run with: python3 -m unittest discover -s roles/ceph-monitor/tests

Runs the real guard tasks with Ansible on temporary directories. Nothing touches /var/lib/ceph.
"""
import os
import subprocess
import tempfile
import unittest

import yaml

TASKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tasks")


def load(name):
    with open(os.path.join(TASKS, name)) as handle:
        return yaml.safe_load(handle)


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for host in ("m1", "m2", "m3"):
            os.makedirs(os.path.join(self.dir, host, "ceph-" + host))

    def data(self, *hosts, name="store.db"):
        for host in hosts:
            os.makedirs(os.path.join(self.dir, host, "ceph-" + host, name))
            with open(os.path.join(self.dir, host, "ceph-" + host, name, "000001.sst"), "w") as handle:
                handle.write("data")

    def run_guard(self, running=(), limit=None, dead=(), answers=True):
        tasks = load("guard_data.yml")
        for task in tasks:
            task.pop("become", None)
            if "ansible.builtin.find" in task:
                args = task["ansible.builtin.find"]
                base = "/{{ mon }}" if "loop" in task else "/{{ inventory_hostname }}"
                args["paths"] = args["paths"].replace("/var/lib/ceph/mon", self.dir + base)
            if "ansible.builtin.systemd" in task:
                del task["ansible.builtin.systemd"]
                task["ansible.builtin.file"] = {
                    "path": self.dir + "/started-{{ inventory_hostname }}", "state": "touch", "mode": "0600"}
            if "ansible.builtin.command" in task:
                task["ansible.builtin.command"] = {"cmd": "true" if answers else "false"}
                task["retries"], task["delay"] = 1, 0
        tasks.append({"ansible.builtin.file": {
            "path": self.dir + "/init-{{ inventory_hostname }}", "state": "touch", "mode": "0600"},
            "when": "not ceph_monitor_running"})
        tasks.append({"ansible.builtin.file": {
            "path": self.dir + "/new-{{ inventory_hostname }}", "state": "touch", "mode": "0600"},
            "when": "hostvars[groups['ceph_monitors'][0]].ceph_monitor_new_cluster | default(false) | bool"})
        pre = [{"ansible.builtin.set_fact": {"ceph_monitor_running": "{{ inventory_hostname in %r }}" % (list(running),)}}]
        play = [{"hosts": "ceph_monitors", "gather_facts": False, "tasks": pre + tasks}]
        hosts = {h: ({"ansible_connection": "ssh", "ansible_host": "127.0.0.1", "ansible_port": 1} if h in dead
                     else {"ansible_connection": "local", "ansible_python_interpreter": "/usr/bin/python3"})
                 for h in ("m1", "m2", "m3")}
        with open(os.path.join(self.dir, "ansible.cfg"), "w") as handle:
            handle.write("[defaults]\nretry_files_enabled = False\n")
        for name, body in (("play.yml", play), ("hosts.yml", {"all": {"children": {"ceph_monitors": {"hosts": hosts}}}})):
            with open(os.path.join(self.dir, name), "w") as handle:
                yaml.safe_dump(body, handle, sort_keys=False)
        cmd = ["ansible-playbook", "-i", self.dir + "/hosts.yml", self.dir + "/play.yml"]
        if limit:
            cmd += ["--limit", limit]
        res = subprocess.run(cmd, cwd=self.dir, capture_output=True, text=True,
                             env=dict(os.environ, ANSIBLE_CONFIG=self.dir + "/ansible.cfg"))
        self.output = res.stdout + res.stderr
        return res.returncode

    def marks(self, kind):
        return [h for h in ("m1", "m2", "m3") if os.path.exists(os.path.join(self.dir, kind + "-" + h))]

    def check(self, rc_ok, init=(), started=(), new=(), **kw):
        rc = self.run_guard(**kw)
        self.assertEqual(rc == 0, rc_ok, self.output)
        self.assertEqual(self.marks("init"), list(init), self.output)
        self.assertEqual(self.marks("started"), list(started), self.output)
        self.assertEqual(self.marks("new"), list(new), self.output)

    def test_first_deployment(self):
        self.check(True, init=("m1", "m2", "m3"), new=("m1", "m2", "m3"))

    def test_all_running_does_nothing(self):
        self.data("m1", "m2", "m3")
        self.check(True, running=("m1", "m2", "m3"))

    def test_stopped_secondary_is_started_not_initialized(self):
        self.data("m1", "m2", "m3")
        self.check(True, started=("m3",), running=("m1", "m2"))

    def test_all_stopped_are_started(self):
        self.data("m1", "m2", "m3")
        self.check(True, started=("m1", "m2", "m3"))

    def test_replaced_secondary_with_limit_joins(self):
        self.data("m1", "m2")
        self.check(True, init=("m3",), running=("m1", "m2"), limit="m3")

    def test_replaced_secondary_joins_while_other_secondary_is_dead(self):
        self.data("m1")
        self.check(True, init=("m3",), limit="m3", dead=("m2",))

    def test_blank_primary_refused(self):
        self.data("m2", "m3")
        rc = self.run_guard(running=("m2", "m3"), limit="m1")
        self.assertNotEqual(rc, 0)
        self.assertIn("would create a new cluster", " ".join(self.output.split()))
        self.assertEqual(self.marks("init"), [])

    def test_blank_primary_does_not_mark_a_new_cluster(self):
        self.data("m2")
        self.assertNotEqual(self.run_guard(running=("m2",)), 0)
        self.assertEqual(self.marks("new"), [])
        self.assertNotIn("m1", self.marks("init"))

    def test_blank_primary_with_unreachable_peer_refused(self):
        self.assertNotEqual(self.run_guard(limit="m1", dead=("m3",)), 0)
        self.assertEqual(self.marks("init"), [])

    def test_incomplete_data_refused(self):
        self.data("m3", name="leftover")
        self.assertNotEqual(self.run_guard(running=("m1", "m2"), limit="m3"), 0)
        self.assertEqual(self.marks("init") + self.marks("started"), [])

    def test_monitor_that_does_not_start_fails_the_run(self):
        self.data("m1", "m2", "m3")
        self.assertNotEqual(self.run_guard(running=("m1", "m2"), limit="m3", answers=False), 0)
        self.assertEqual(self.marks("init"), [])

    def test_data_is_never_deleted(self):
        self.data("m1", "m2", "m3")
        self.run_guard(running=("m1",))
        for host in ("m1", "m2", "m3"):
            self.assertTrue(os.path.exists(os.path.join(self.dir, host, "ceph-" + host, "store.db", "000001.sst")))


class MonmapTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        script = next(t for t in load("main.yml") if t["name"] == "Read monmap from primary monitor")
        self.script = script["ansible.builtin.shell"].replace(
            "/etc/ceph/ceph.conf", self.dir + "/ceph.conf").replace("/tmp/monmap", self.dir + "/monmap")
        self.write("ceph.conf", "fsid = AAA\n")
        self.write("ceph", '#!/bin/bash\n[ -n "$LIVE" ] || exit 1\necho "live $LIVE" > "${@: -1}"\n', 0o755)
        self.write("monmaptool", "#!/bin/bash\necho \"fsid $(awk '{print $2}' \"$2\")\"\n", 0o755)

    def write(self, name, text, mode=0o600):
        path = os.path.join(self.dir, name)
        with open(path, "w") as handle:
            handle.write(text)
        os.chmod(path, mode)

    def rc(self, live="", new="no"):
        return subprocess.run(["bash", "-c", self.script], capture_output=True, env=dict(
            os.environ, PATH=self.dir + ":" + os.environ["PATH"], LIVE=live, NEW_CLUSTER=new)).returncode

    def test_live_monmap(self):
        self.assertEqual(self.rc(live="AAA"), 0)

    def test_live_monmap_of_another_cluster(self):
        self.assertNotEqual(self.rc(live="BBB"), 0)

    def test_old_monmap_refused_without_quorum(self):
        self.write("monmap", "old AAA\n")
        self.assertNotEqual(self.rc(), 0)

    def test_monmap_file_used_for_a_new_cluster(self):
        self.write("monmap", "old AAA\n")
        self.assertEqual(self.rc(new="yes"), 0)

    def test_foreign_monmap_file_refused(self):
        self.write("monmap", "old BBB\n")
        self.assertNotEqual(self.rc(new="yes"), 0)

    def test_role_never_erases_monitor_data(self):
        for name in ("main.yml", "guard_data.yml"):
            with open(os.path.join(TASKS, name)) as handle:
                self.assertNotIn("rm -rf", handle.read())

    def test_guard_runs_before_anything_is_created(self):
        names = [t["name"] for t in load("main.yml")]
        self.assertLess(names.index("Protect existing monitor data"),
                        names.index("Render ceph.conf on primary"))


if __name__ == "__main__":
    unittest.main()
