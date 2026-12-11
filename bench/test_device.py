"""Linux root-only tests. All installation paths point inside a disposable temporary directory.

Place the recovery/ directory next to device.py. No ADB, service or physical device is accessed.
"""
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "recovery")]
import device
import test_recovery
import verify_stage


class Bench(device.Session):
    def hardware(self):
        pass

    def quiescent(self):
        with mock.patch.object(device.subprocess, "run", return_value=mock.Mock(returncode=1)):
            super().quiescent()

    def service(self, action="show"):
        if action == "stop":
            self.switch[0] = "inactive"
        elif action == "start":
            self.switch[0] = "active"
        return self.switch[0]


class DeviceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.geteuid() != 0:
            raise unittest.SkipTest("Disposable Linux root guest required for real ownership checks")
        f = test_recovery.Fixture
        f.setUpClass()
        cls.addClassCleanup(f.doClassCleanups)
        cls.f = f
        fixture = Path(f.scratch.name)
        cls.payload = fixture / "payload.zip"
        with zipfile.ZipFile(cls.payload, "w", strict_timestamps=False) as z:
            for p in f.sources.rglob("*"):
                if p.is_file():
                    z.write(p, str(p.relative_to(fixture)))
            for leaf in ("restore.py", "verify_stage.py"):
                z.write(ROOT / "recovery" / leaf, "recovery/" + leaf)
            z.writestr("lfs-objects/" + hashlib.sha256(f.payload).hexdigest(), f.payload)
        cls.pin = {"schema": "comma-pc-v1", "agnos": "19.7", "ph_commit": f.ph, "bus_commit": f.bus,
                       "max_build": f.build, "max_zip_sha256": f.sha, "payload_sha256": device.sha(cls.payload),
                       "payload_bytes": cls.payload.stat().st_size, "device_sha256": device.sha(ROOT / "device.py"),
                       "bench_install": True}

    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = root = Path(area.name).resolve()
        root.chmod(0o755)
        self.txn = root / ("comma-pc-" + "a" * 32)
        self.txn.mkdir()
        shutil.copyfile(ROOT / "device.py", self.txn / "device.py")
        shutil.copyfile(self.payload, self.txn / "payload.zip")
        self.release = self.txn / "release.json"
        self.release.write_text(json.dumps(self.pin))
        self.release_sha = device.sha(self.release)
        self.switch = ["active"]
        self.params = root / "params" / ".tmp_private"
        self.params.mkdir(parents=True)
        (self.params.parent / "d").symlink_to(self.params)
        (self.params / "IsOffroad").write_bytes(b"1")
        self.launch = root / "continue.sh"
        self.launch.write_text("#!/usr/bin/env bash\n\ncd /data/openpilot\nexec ./launch_openpilot.sh\n")
        self.launch.chmod(0o755)
        self.live = root / "openpilot"
        self.rev = test_recovery.new_repo(self.live)
        (self.live / "untracked").write_bytes(b"personal")
        (self.live / "symlink").symlink_to("untracked")
        for p in device.files(self.live):
            os.chown(p, 1000, 1000, follow_symlinks=False)
        self.dbfile = root / "world_trails" / "routes.sqlite3"
        self.dbfile.parent.mkdir()
        with contextlib.closing(sqlite3.connect(self.dbfile)) as db:
            db.executescript("PRAGMA journal_mode=WAL; CREATE TABLE segments(k INT); CREATE TABLE samples(v INT);"
                             "INSERT INTO segments VALUES(1); INSERT INTO samples VALUES (1),(2);")
            db.commit()
        for patch in (mock.patch.object(device, "BASES", {self.rev}),
                      mock.patch.object(verify_stage, "PINS", self.f.pins),
                      mock.patch.object(device.pwd, "getpwnam", return_value=("comma", "", 1000, 1000)),
                      mock.patch.object(device.shutil, "disk_usage", return_value=mock.Mock(free=32 * device.GIB))):
            patch.start()
            self.addCleanup(patch.stop)

    def session(self):
        cfg = device.release_info(self.txn, self.release_sha)
        bench = Bench(self.txn, cfg, self.release_sha)
        bench.switch = self.switch
        return bench

    def act(self, action, digest=None):
        return self.session().run(action, digest)

    def test_install_restore_and_fresh_recordings(self):
        self.assertEqual(self.act("inspect")["current_revision"], self.rev)
        stage = self.act("stage")
        self.assertEqual(stage["verified_repositories"], 3)
        self.assertEqual(stage["active_revision"], self.rev)
        self.assertEqual(stage["staged_revision"], self.pin["ph_commit"])
        self.assertEqual(self.switch[0], "active")
        # Simulate an inactive writer with a WAL containing uncheckpointed rows.
        with contextlib.closing(sqlite3.connect(self.dbfile)) as db:
            db.execute("INSERT INTO samples VALUES(3)")
            db.commit()
            backup = self.act("backup")
            self.assertEqual(backup["routes"], {"segments": 1, "samples": 3})
            self.assertEqual(self.switch[0], "inactive")
            self.assertEqual(self.act("status")["backup_bytes"], self.session().saved.stat().st_size)
            with self.assertRaisesRegex(ValueError, "backup digest"):
                self.act("activate", "0" * 64)
            switched = self.act("activate", backup["backup_sha256"])
            self.assertEqual(switched["active_revision"], self.pin["ph_commit"])
            self.assertFalse(switched["manager_observed"])
            self.assertEqual(self.switch[0], "active")
            self.assertEqual((self.live / "model.onnx").read_bytes(), self.f.payload)
            self.assertEqual((self.live / "model.onnx").stat().st_uid, 1000)
            db.execute("INSERT INTO samples VALUES(4)")
            db.commit()
        (self.params / "updated").write_bytes(b"keep")
        (self.params / "GitCommit").write_text(self.pin["ph_commit"])
        with mock.patch.object(Bench, "processes", return_value=iter([False, True])):
            self.assertTrue(self.act("status")["manager_observed"])
        restored = self.act("rollback")
        self.assertEqual(restored["active_revision"], self.rev)
        self.assertEqual(restored["state"], "rolled_back")
        self.assertEqual((self.live / "symlink").read_bytes(), b"personal")
        self.assertEqual((self.params / "updated").read_bytes(), b"keep")
        with contextlib.closing(sqlite3.connect(self.dbfile)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM samples").fetchone()[0], 4)
        self.assertTrue(self.session().saved.is_file())
        with self.assertRaises(ValueError):
            self.act("rollback")

    def test_no_authorization_or_invalid_payload(self):
        bench = self.session()
        bench.cfg["bench_install"] = False
        with self.assertRaisesRegex(ValueError, "unavailable"):
            bench.stage()
        with self.assertRaisesRegex(ValueError, "PC backup"):
            self.act("activate")
        (self.txn / "payload.zip").write_bytes(b"truncated")
        with self.assertRaisesRegex(ValueError, "Transferred payload"):
            self.act("stage")
        self.assertEqual(self.act("status")["state"], "none")
        self.assertEqual(self.switch[0], "active")
        self.release.write_text("{}")
        with self.assertRaisesRegex(ValueError, "Release digest mismatch"):
            self.act("inspect")

    def test_revision_or_guard_mismatch(self):
        with mock.patch.object(device, "BASES", set()), self.assertRaisesRegex(ValueError, "Unreviewed"):
            self.act("inspect")
        for key, value in (("IsOffroad", "0"), ("UpdateAvailable", "1"), ("IsEngaged", "1"),
                           ("UpdaterState", "checking..."), ("DoReboot", "1")):
            (self.params / key).write_text(value)
            with self.assertRaises(ValueError):
                self.act("inspect")
            (self.params / key).write_text("1" if key == "IsOffroad" else "")
        overlay = self.root / "safe_staging/finalized/.overlay_consistent"
        overlay.parent.mkdir(parents=True)
        overlay.touch()
        with self.assertRaisesRegex(ValueError, "Pending"):
            self.act("inspect")
        overlay.unlink()
        with (mock.patch.object(device.shutil, "disk_usage", return_value=mock.Mock(free=1)),
              self.assertRaisesRegex(ValueError, "space")):
            self.act("inspect")
        (self.live / "original").write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "Tracked edits"):
            self.act("inspect")
        self.launch.write_text("custom boot")
        with self.assertRaisesRegex(ValueError, "Unrecognized"):
            self.act("inspect")
        self.assertEqual(self.switch[0], "active")

    def test_damaged_database_and_resume(self):
        self.act("stage")
        self.dbfile.write_bytes(b"invalid")
        with self.assertRaises(sqlite3.DatabaseError):
            self.act("backup")
        self.assertEqual(self.act("status")["state"], "backing_up")
        self.assertEqual(self.act("resume")["active_revision"], self.rev)
        self.assertEqual(self.switch[0], "active")

    def test_no_implicit_bench_or_shutdown_assumption(self):
        bench = self.session()
        (self.params / "IsOffroad").unlink()
        with self.assertRaisesRegex(ValueError, "Offroad"):
            bench.guard(recovery=True)
        (self.params / "IsOffroad").write_text("1")
        self.switch[0] = "inactive"
        with mock.patch.object(Bench, "processes", return_value=iter([False])), self.assertRaisesRegex(ValueError, "active"):
            bench.stopped()
        with (mock.patch.object(device.subprocess, "run", return_value=mock.Mock(returncode=0)),
              self.assertRaisesRegex(ValueError, "active")):
            device.Session.quiescent(bench)

    def test_tamper_after_backup(self):
        self.act("stage")
        proof = self.act("backup")["backup_sha256"]
        (self.params / "extra").touch()
        with self.assertRaisesRegex(ValueError, "Original files"):
            self.act("activate", proof)
        (self.params / "extra").unlink()
        (self.session().slot / "model.onnx").write_bytes(b"X")
        with self.assertRaisesRegex(ValueError, "Staged checkout"):
            self.act("activate", proof)
        self.assertEqual(self.act("resume")["state"], "resumed")
        self.assertEqual(self.switch[0], "active")
        self.assertEqual(self.act("status")["active_revision"], self.rev)

    def test_power_cut_on_each_side_of_exchange(self):
        self.act("stage")
        proof = self.act("backup")["backup_sha256"]
        with (mock.patch.object(device, "exchange", side_effect=OSError("no exchange")),
              self.assertRaises(OSError)):
            self.act("activate", proof)
        self.assertEqual(self.act("status")["active_revision"], self.rev)
        self.assertEqual(self.act("status")["state"], "switching")
        bench = self.session()
        device.exchange(bench.live, bench.slot)
        self.assertEqual(self.act("resume")["state"], "activated")
        (self.params / "IsOffroad").write_text("0")
        with self.assertRaisesRegex(ValueError, "Offroad"):
            self.act("rollback")
        (self.params / "IsOffroad").unlink()
        self.assertEqual(self.act("rollback")["active_revision"], self.rev)


if __name__ == "__main__":
    unittest.main(verbosity=2)
