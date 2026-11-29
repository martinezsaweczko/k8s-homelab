"""Run with: python3 -m unittest discover -s roles/ceph-osd/tests

Every external command is faked and "devices" are temporary files: no disk is touched.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

FILES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "files")
CHECK = os.path.join(FILES, "check_osd_device.py")
WIPE = os.path.join(FILES, "wipe_foreign_osd.sh")
OURS = "1ae85e60-8b61-4de9-9d05-aa7285434c25"
OTHER = "d77ad92d-b156-4d52-aef1-b764864b1ae0"
OSD = "98bc3ed7-92ea-4ecf-ba7a-5fb0213a9dbe"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = os.path.realpath(self._tmp.name)
        self.bin = os.path.join(self.dir, "bin")
        os.mkdir(self.bin)
        self.log = os.path.join(self.dir, "calls")
        self.dev = self.make_device("sdb")

    def make_device(self, name, size=8192):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as handle:
            handle.write(b"\0" * size)
        return path

    def fake(self, name, out="", rc=0):
        path = os.path.join(self.bin, name)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\necho \"%s $*\" >> '%s'\ncat <<'X'\n%s\nX\nexit %d\n"
                         % (name, self.log, out, rc))
        os.chmod(path, 0o755)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as handle:
            return handle.read().splitlines()


class CheckTests(Base):
    def setUp(self):
        super().setUp()
        self.osds({})
        self.lsblk({})
        self.fake("blkid", rc=2)
        self.fake("systemctl", "inactive", 3)

    def osds(self, value):
        self.fake("ceph-volume", json.dumps(value))

    def lsblk(self, extra):
        node = {"name": "sdb", "type": "disk", "fstype": None, "mountpoint": None}
        node.update(extra)
        self.fake("lsblk", json.dumps({"blockdevices": [node]}))

    @staticmethod
    def vol(dev, cluster=OURS, fsid=OSD):
        return {"devices": [dev], "tags": {"ceph.osd_fsid": fsid, "ceph.cluster_fsid": cluster}}

    def check(self, dev=None, fsid=OURS):
        env = dict(os.environ, PATH=self.bin + ":/usr/bin:/bin")
        return subprocess.run([sys.executable, CHECK, dev or self.dev, fsid], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def state(self, *args):
        res = self.check(*args)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)["state"]

    def assertRefused(self, *args):
        res = self.check(*args)
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertEqual(res.stdout, "")

    def test_regression_own_osd_stopped_is_not_foreign(self):
        self.osds({"0": [self.vol(self.dev)]})
        self.assertEqual(self.state(), "exists")

    def test_own_osd_running(self):
        self.osds({"0": [self.vol(self.dev)]})
        self.fake("systemctl", "active")
        self.assertEqual(self.state(), "active")

    def test_checks_the_service_of_this_device_only(self):
        self.osds({"0": [self.vol("/dev/other")], "7": [self.vol(self.dev)]})
        self.state()
        self.assertIn("systemctl is-active ceph-osd@7", self.calls())

    def test_foreign(self):
        self.osds({"0": [self.vol(self.dev, OTHER)]})
        self.assertEqual(self.state(), "foreign")

    def test_empty(self):
        self.assertEqual(self.state(), "empty")

    def test_similar_device_name_does_not_match(self):
        self.osds({"0": [self.vol(self.dev + "1", OTHER)]})
        self.assertEqual(self.state(), "empty")

    def test_by_id_symlink(self):
        link = os.path.join(self.dir, "by-id")
        os.symlink(self.dev, link)
        self.osds({"0": [self.vol(self.dev)]})
        self.assertEqual(self.state(link), "exists")

    def test_in_use(self):
        for extra in ({"fstype": "LVM2_member"}, {"fstype": "btrfs"}, {"mountpoint": "/"},
                      {"children": [{"name": "sdb1"}]}):
            with self.subTest(extra):
                self.lsblk(extra)
                self.assertEqual(self.state(), "in_use")

    def test_signature_only_seen_by_blkid(self):
        self.fake("blkid", "TYPE=ceph_bluestore")
        self.assertEqual(self.state(), "in_use")

    def test_refuses_every_failure(self):
        for cmd, out, rc in (("ceph-volume", "", 1), ("ceph-volume", "", 0),
                             ("ceph-volume", "garbage", 0), ("ceph-volume", "[]", 0),
                             ("lsblk", "", 1), ("lsblk", "{}", 0), ("blkid", "", 8)):
            with self.subTest(cmd=cmd, out=out, rc=rc):
                self.osds({})
                self.lsblk({})
                self.fake("blkid", rc=2)
                self.fake(cmd, out, rc)
                self.assertRefused()

    def test_refuses_bad_fsid_argument(self):
        for fsid in ("", "abc", OURS + "\n"):
            with self.subTest(fsid):
                self.assertRefused(self.dev, fsid)

    def test_refuses_bad_tags(self):
        for vol in ({"devices": [self.dev]}, self.vol(self.dev, ""), self.vol(self.dev, OURS, "")):
            with self.subTest(vol):
                self.osds({"0": [vol]})
                self.assertRefused()

    def test_refuses_two_osds_on_one_device(self):
        self.osds({"0": [self.vol(self.dev)], "1": [self.vol(self.dev, OTHER, OTHER)]})
        self.assertRefused()

    def test_refuses_missing_or_unreadable(self):
        self.assertRefused(os.path.join(self.dir, "missing"))
        self.assertRefused(self.make_device("short", 10))

    def test_check_is_read_only(self):
        self.state()
        self.assertEqual([c for c in self.calls() if c.split()[0] in
                          ("wipefs", "dd", "vgremove", "pvremove")], [])


class WipeTests(Base):
    def setUp(self):
        super().setUp()
        # PATH contains only fakes plus text tools, so no real disk command can run.
        for tool in ("awk", "sort", "tr"):
            os.symlink(next(p for p in ("/usr/bin/" + tool, "/bin/" + tool)
                            if os.path.exists(p)), os.path.join(self.bin, tool))
        os.symlink("/bin/cat", os.path.join(self.bin, "cat"))
        for tool in ("vgremove", "pvremove", "wipefs", "dd", "systemctl", "rm"):
            self.fake(tool)
        self.fake("pvs", "  ceph-vg")
        self.fake("vgs", "  1")

    def wipe(self, *args):
        return subprocess.run(["/bin/bash", WIPE] + list(args), env={"PATH": self.bin},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode

    def names(self):
        return [c.split()[0] for c in self.calls()]

    def test_order_and_no_service_or_directory_removal(self):
        self.assertEqual(self.wipe(self.dev), 0)
        self.assertEqual(self.names(), ["pvs", "vgs", "vgremove", "pvremove", "wipefs", "dd"])

    def test_refuses_vg_on_several_disks(self):
        self.fake("vgs", "  2")
        self.assertNotEqual(self.wipe(self.dev), 0)
        self.assertEqual(self.names(), ["pvs", "vgs"])

    def test_stops_at_first_failure(self):
        for tool in ("pvs", "vgs", "vgremove", "pvremove", "wipefs"):
            with self.subTest(tool):
                self.fake(tool, rc=5)
                self.assertNotEqual(self.wipe(self.dev), 0)
                self.assertEqual(self.names()[-1], tool)
                self.fake(tool, {"pvs": "  ceph-vg", "vgs": "  1"}.get(tool, ""))

    def test_requires_device(self):
        self.assertNotEqual(self.wipe(), 0)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
