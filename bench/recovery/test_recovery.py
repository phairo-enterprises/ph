"""Synthetic, disposable Git fixture. No network, live checkout or device access."""
import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import restore
from verify_stage import (
    ZIP_PATH,
    Rejected,
    audit_repo,
    check_agnos,
    check_release,
    digest,
    git,
)


def commit(repo, message):
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").decode().strip()


def new_repo(path):
    path.mkdir()
    git(path, "init", "--template=", "-b", restore.BRANCH.removeprefix("refs/heads/"))
    (path / "original").write_bytes(b"prior\n")
    return commit(path, "prior")


def bundle(repo, name, ref, base):
    git(repo, "bundle", "create", str(name.with_suffix(".bundle")), ref)
    name.with_suffix(".shallow").write_bytes((base + "\n").encode())


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.scratch.cleanup)
        root = Path(cls.scratch.name).resolve()
        cls.sources = root / "sources"
        (cls.sources / "dependencies").mkdir(parents=True)
        dep, bus, ph = root / "dep", root / "bus", root / "ph"
        pin, bus_base, ph_base = (new_repo(path) for path in (dep, bus, ph))
        bundle(dep, cls.sources / "dependencies" / "dep", "HEAD", pin)
        cls.pins = {"dep": pin}
        cls.build = "12345678abcd"
        asset = b"synthetic\n"
        integrity = "sha256-" + base64.b64encode(hashlib.sha256(asset).digest()).decode()
        files = {"/index.html": {"bytes": len(asset), "integrity": integrity}}
        manifest = json.dumps({"files": files}).encode()
        version = f'export const version="{hashlib.sha256(manifest).hexdigest()}";\nexport const titleBuild="{cls.build}";'
        archive = ph / ZIP_PATH
        archive.parent.mkdir(parents=True)
        with zipfile.ZipFile(archive, "w") as z:
            for name, body in [("index.html", asset), ("map-stream-manifest.json", manifest),
                               ("map-stream-version.js", version.encode()), ("map-stream-worker.js", b"x"),
                               ("vendor/three-LICENSE.txt", b"license")]:
                (bus / name).parent.mkdir(parents=True, exist_ok=True)
                (bus / name).write_bytes(body)
                z.writestr(name, body)
        cls.sha = digest(archive)
        cls.bus = commit(bus, "fixture bus")
        bundle(bus, cls.sources / "bus", restore.BRANCH, bus_base)
        (ph / "COMMA4_BUILD_PROFILES.md").write_bytes(f"{cls.build} {cls.sha}".encode())
        (ph / "launch_env.sh").write_bytes(b'export AGNOS_VERSION="19.7"\n')
        (ph / ".gitmodules").write_bytes(b'[submodule "dep"]\n path = dep\n url = ./dep\n')
        cls.payload = b"synthetic model bytes"
        pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(cls.payload).hexdigest()}\nsize {len(cls.payload)}\n"
        (ph / "model.onnx").write_bytes(pointer.encode())
        if os.name == "posix":
            (ph / "launch_env.sh").chmod(0o755)
            (ph / "link").symlink_to("original")
        (ph / "dep").mkdir()
        git(ph, "add", ".")
        git(ph, "update-index", "--add", "--cacheinfo", f"160000,{pin},dep")
        git(ph, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture ph")
        cls.ph = git(ph, "rev-parse", "HEAD").decode().strip()
        bundle(ph, cls.sources / "ph", restore.BRANCH, ph_base)
        patches = mock.patch.multiple(restore, PINS=cls.pins, BASE_PH=ph_base, BASE_BUS=bus_base)
        patches.start()
        cls.addClassCleanup(patches.stop)
        cls.root = root / "new"
        cls.result = restore.restore(cls.sources, cls.root, cls.ph, cls.bus)
        cls.tree = cls.root / "ph"
        cls.model = cls.tree / "model.onnx"
        cls.original = cls.model.read_bytes()

    def setUp(self):
        self.model.write_bytes(self.payload)

    def audit(self):
        results = {}
        audit_repo(self.tree, self.ph, self.pins, results, "ph")
        return results

    def test_checkout_identity_and_read_only(self):
        self.assertEqual(self.result["ph"]["lfs_files"], 1)
        def snapshot():
            return [(p, p.stat().st_mtime_ns, digest(p)) for p in sorted(self.root.rglob("*")) if p.is_file()]
        before = snapshot()
        self.assertEqual(self.audit()["ph/dep"]["commit"], self.pins["dep"])
        audit_repo(self.root / "bus", self.bus, {}, {}, "bus")
        check_agnos(self.tree, "19.7", None)
        check_release(self.tree, self.root / "bus", self.build, self.sha)
        self.assertEqual(before, snapshot())

    def test_lfs_missing_corrupt_and_unresolved(self):
        self.model.unlink()
        with self.assertRaisesRegex(Rejected, "missing paths"):
            self.audit()
        for data in [self.original, b"X" * len(self.payload)]:
            self.model.write_bytes(data)
            with self.assertRaisesRegex(Rejected, "LFS payloads"):
                self.audit()

    def test_dirty_dependency_or_extra_content(self):
        dep = self.tree / "dep" / "original"
        previous = dep.read_bytes()
        try:
            dep.write_bytes(b"dirty\n")
            with self.assertRaisesRegex(Rejected, "Working file"):
                self.audit()
        finally:
            dep.write_bytes(previous)
        extra = self.tree / ".unexpected"
        try:
            extra.write_bytes(b"ignored by git status")
            with self.assertRaisesRegex(Rejected, "Unexpected file"):
                self.audit()
        finally:
            extra.unlink()

    def test_bad_pins_version_digest_and_build(self):
        with self.assertRaisesRegex(Rejected, "pins differ"):
            audit_repo(self.tree, self.ph, {"dep": "f" * 40}, {}, "ph")
        with self.assertRaisesRegex(Rejected, "expected"):
            audit_repo(self.tree, "f" * 40, self.pins, {}, "ph")
        with self.assertRaisesRegex(Rejected, "Observed AGNOS"):
            check_agnos(self.tree, "19.7", "19.6")
        with self.assertRaisesRegex(Rejected, "source requirement"):
            check_agnos(self.tree, "19.8", None)
        with self.assertRaisesRegex(Rejected, "digest"):
            check_release(self.tree, None, self.build, "f" * 64)
        with self.assertRaisesRegex(Rejected, "profile"):
            check_release(self.tree, None, "f" * 12, self.sha)

    def test_fresh_only_and_swapped_bundle(self):
        with self.assertRaisesRegex(Rejected, "nonexistent"):
            restore.restore(self.sources, self.root, self.ph, self.bus)
        with self.assertRaisesRegex(Rejected, "identity"):
            restore.prepare(self.sources / "dependencies" / "dep", "HEAD", self.ph, self.pins["dep"])
        with self.assertRaisesRegex(Rejected, "shallow boundary"):
            restore.prepare(self.sources / "ph", restore.BRANCH, self.ph, self.bus)

    def test_verified_local_expansion_and_wrong_payload(self):
        objects = self.sources.parent / "objects"
        objects.mkdir()
        payload = objects / hashlib.sha256(self.payload).hexdigest()
        payload.write_bytes(b"x" * len(self.payload))
        with self.assertRaisesRegex(Rejected, "LFS digest mismatch"):
            restore.restore(self.sources, objects.parent / "wrong", self.ph, self.bus, objects)
        payload.write_bytes(self.payload)
        stage = objects.parent / "expanded"
        result = restore.restore(self.sources, stage, self.ph, self.bus, objects)
        self.assertEqual(result["ph"]["expanded"], 1)
        self.assertEqual((stage / "ph/model.onnx").read_bytes(), self.payload)
        audit_repo(stage / "ph", self.ph, self.pins, {}, "ph")


if __name__ == "__main__":
    unittest.main(verbosity=2)
