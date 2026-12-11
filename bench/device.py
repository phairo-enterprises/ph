#!/usr/bin/env python3
"""Offline AGNOS 19.7 bench installer. Invoked in a private transaction over USB."""
import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import platform
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

CHANNEL = "verify/comma4-pc-20261211-v1"
ORIGIN = "https://github.com/phairo-enterprises/ph.git"
BASES = {"f66e80a4c58380aaa0252c9dd1c1f8cdaea5bb66", "55c6d098dd84c7dda7d338ef4f8795e3a793d790",
         "fb39f2101a2ea104d1ba5dca5f95bfa91fad9bf7"}
GIB = 1024**3
RESERVE = 4 * GIB  # 2 GiB recorder reserve and 2 GiB for the first boot build.
BACKUP = ("openpilot", "continue.sh", "params", "world_trails",
          "etc/NetworkManager/system-connections", "etc/netplan")
COMMANDS = ("inspect", "stage", "backup", "activate", "resume", "rollback", "status")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def regular(path):
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1,
            f"Expected an independent file at {path}")
    return path


def directory(path):
    require(path.resolve(strict=True) == path and path.is_dir(), f"Unexpected directory at {path}")
    return path


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exchange(a, b):
    """Never emulate exchange with two renames. A power cut must leave a launchable path."""
    libc = ctypes.CDLL(None, use_errno=True)
    args = (-100, os.fsencode(a), -100, os.fsencode(b), 2)  # AT_FDCWD, RENAME_EXCHANGE
    if hasattr(libc, "renameat2"):
        rc = libc.renameat2(*args)
    else:
        nr = {"aarch64": 276, "x86_64": 316}.get(platform.machine())
        require(nr is not None, "Atomic rename unavailable on this architecture")
        rc = libc.syscall(nr, *args)
    if rc != 0:
        raise OSError(ctypes.get_errno(), "Atomic exchange failed. Check filesystem support")
    sync_dir(a.parent)
    sync_dir(b.parent)


def release_info(txn, expected):
    path = regular(txn / "release.json")
    require(path.stat().st_size < 1024**2 and sha(path) == expected, "Release digest mismatch")
    cfg = json.loads(path.read_bytes())
    require(cfg["schema"] == "comma-pc-v1" and cfg["agnos"] == "19.7", "Unsupported release or AGNOS")
    for key, length in (("ph_commit", 40), ("bus_commit", 40), ("max_build", 12),
                        ("max_zip_sha256", 64), ("payload_sha256", 64), ("device_sha256", 64)):
        require(re.fullmatch(f"[0-9a-f]{{{length}}}", cfg[key]), f"Invalid pin for {key}")
    require(cfg["device_sha256"] == sha(regular(txn / "device.py")), "Device helper digest mismatch")
    require(type(cfg["payload_bytes"]) is int and 0 < cfg["payload_bytes"] < 2 * GIB, "Invalid archive size")
    require(cfg["ph_commit"] not in BASES, "Release must differ from previous software")
    return cfg


def unpack(archive, dest):
    """Unpack only verified bundles, blobs and recovery modules, without archive symlinks."""
    dest.mkdir(mode=0o700)
    with zipfile.ZipFile(archive) as package:
        require(len(package.infolist()) < 4096 and sum(i.file_size for i in package.infolist()) < 2 * GIB,
                "Archive exceeds the installation limit")
        for entry in package.infolist():
            name = entry.filename
            if entry.is_dir() or not re.fullmatch(
                    r"sources/(?:dependencies/)?[a-zA-Z0-9_-]+\.(?:bundle|shallow)|"
                    r"lfs-objects/[0-9a-f]{64}|recovery/(?:restore|verify_stage)\.py", name):
                continue
            require(not stat.S_ISLNK(entry.external_attr >> 16), "Unexpected archive symlink")
            target = dest / name
            target.parent.mkdir(exist_ok=True, parents=True)
            with package.open(entry) as src, target.open("xb") as output:
                shutil.copyfileobj(src, output, 1024**2)
    for leaf in ("restore.py", "verify_stage.py"):
        regular(dest / "recovery" / leaf)


def restore_candidate(txn, cfg):
    kit = directory(txn / "kit")
    dest = txn / "candidate"
    sys.path.insert(0, os.fspath(kit / "recovery"))
    import restore
    import verify_stage as verify

    # The workstation recovery program normally refuses /data. Allow only the
    # private transaction root and its exact verified source and LFS inputs.
    def staged(path):
        require(path in (txn, kit / "sources", kit / "lfs-objects"), "Path outside current transaction")
        return directory(path)

    restore.stage_path = staged
    restore.restore(kit / "sources", dest, cfg["ph_commit"], cfg["bus_commit"], kit / "lfs-objects")
    ph, bus = directory(dest / "ph"), directory(dest / "bus")
    report = {}
    verify.audit_repo(ph, cfg["ph_commit"], verify.PINS, report, "ph")
    verify.audit_repo(bus, cfg["bus_commit"], {}, report, "bus")
    verify.check_agnos(ph, cfg["agnos"], cfg["agnos"])
    verify.check_release(ph, bus, cfg["max_build"], cfg["max_zip_sha256"])
    require(not any((ph / p).exists() for p in ("prebuilt", "build.json", ".overlay_init")),
            "Unexpected boot marker in candidate")
    git = verify.git
    git(ph, "remote", "add", "origin", ORIGIN)
    git(ph, "update-ref", "refs/remotes/origin/" + CHANNEL, cfg["ph_commit"])
    git(ph, "checkout", "-b", CHANNEL, cfg["ph_commit"])
    git(ph, "branch", "--set-upstream-to=origin/" + CHANNEL, CHANNEL)
    verify.audit_repo(ph, cfg["ph_commit"], verify.PINS, report, "ph")
    return report


def files(root):
    yield root
    if stat.S_ISDIR(root.lstat().st_mode):
        for path in sorted(root.iterdir()):
            yield from files(path)


def inventory(root):
    """Hash names, modes, ownership, link targets and every byte, including .git."""
    h = hashlib.sha256()
    for path in files(root):
        s = path.lstat()
        if stat.S_ISREG(s.st_mode):
            content = sha(path)
        elif stat.S_ISDIR(s.st_mode):
            content = ""
        else:
            require(stat.S_ISLNK(s.st_mode), "A backup path contains a special file")
            content = os.readlink(path)
        h.update(json.dumps([str(path.relative_to(root)), s.st_mode, s.st_uid, s.st_gid, content]).encode() + b"\n")
    return h.hexdigest()


def archive_check(backup, output):
    """Validate the database copied from the tar, including outstanding WAL rows."""
    with tarfile.open(backup, "r:") as archive:
        names = {entry.name for entry in archive}
        require({"continue.sh", "params", "openpilot/.git/HEAD"} <= names, "Backup missing startup data")
        path = "world_trails/routes.sqlite3"
        if path not in names:
            require(not any(n.startswith(path + "-") for n in names), "Orphaned SQLite journal")
            return {}
        for ext in ("", "-wal", "-journal"):
            if path + ext in names:
                info = archive.getmember(path + ext)
                require(info.isfile(), "Expected regular recording database")
                with archive.extractfile(info) as src, (output / ("routes.sqlite3" + ext)).open("xb") as dst:
                    shutil.copyfileobj(src, dst, 1024**2)
    with contextlib.closing(sqlite3.connect(output / "routes.sqlite3")) as db:
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "Backup database failed integrity check")
        return {"segments": db.execute("SELECT count(*) FROM segments").fetchone()[0],
                "samples": db.execute("SELECT count(*) FROM samples").fetchone()[0]}


class Session:
    def __init__(self, txn, cfg, release_sha):
        self.txn, self.cfg, self.data = txn, cfg, txn.parent
        self.release = release_sha
        self.live = self.data / "openpilot"
        self.slot = txn / "candidate" / "ph"
        self.saved = txn / "backup.tar"
        self.record = txn / "transaction.json"
        self.state = {"state": "none", "release": release_sha}
        if self.record.exists():
            self.state = json.loads(regular(self.record).read_bytes())
            require(self.state["release"] == release_sha, "Release changed during transaction")
        self.uid, self.gid = pwd.getpwnam("comma")[2:4]

    def write(self, phase, **changes):
        self.state.update(changes, state=phase)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.txn, delete=False) as out:
            json.dump(self.state, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, self.record)
        sync_dir(self.txn)

    def git(self, root, *args):
        # Run existing checkout operations as the device user. Never run a
        # live checkout's configured helpers or git-lfs processes as root.
        identity = {} if root == self.slot else {"user": self.uid, "group": self.gid, "extra_groups": []}
        args = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                "-c", "maintenance.auto=false", "-c", "safe.directory=" + str(root), *args]
        env = {"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null",
                   "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1",
                   "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_LFS_SKIP_SMUDGE": "1"}
        result = subprocess.run(args, cwd=root, env=env, **identity, capture_output=True, timeout=300, check=False)
        require(not result.returncode, f"Cannot verify checkout metadata at {root.name}")
        return result.stdout.decode(errors="replace").strip()

    def revision(self):
        directory(self.live / ".git")
        return self.git(self.live, "rev-parse", "--verify", "HEAD^{commit}")

    def pinned(self, path):
        git = lambda *args: self.git(path, *args)
        require(git("rev-parse", "HEAD") == git("rev-parse", "@{u}") == self.cfg["ph_commit"]
                and git("symbolic-ref", "HEAD") == "refs/heads/" + CHANNEL
                and git("rev-parse", "--symbolic-full-name", "@{u}") == "refs/remotes/origin/" + CHANNEL
                and git("remote", "get-url", "--all", "origin") == ORIGIN, "Release channel mismatch")

    def service(self, action="show"):
        cmd = ["systemctl", action, "comma.service"]
        if action == "show":
            cmd.extend(["--property=ActiveState", "--value"])
        result = subprocess.run(cmd, capture_output=True, timeout=45, check=False)
        require(result.returncode == 0, f"comma.service {action} failed. Check status before continuing")
        return result.stdout.decode().strip()

    def hardware(self):
        model = Path("/sys/firmware/devicetree/base/model").read_text().strip("\x00\n")
        require(model.split("comma ")[-1] == "mici" and platform.machine() == "aarch64", "Comma 4 required")
        require(Path("/AGNOS").exists() and Path("/VERSION").read_text().strip() == "19.7", "AGNOS 19.7 required")
        require(os.path.ismount(self.data), "Device storage is not mounted")

    def guard(self, *, recovery=False):
        self.hardware()
        require(directory(self.live).stat().st_dev == self.txn.stat().st_dev, "Cross-device switch is unsupported")
        launch = regular(self.data / "continue.sh")
        require(os.access(launch, os.X_OK) and launch.read_bytes() ==
                b"#!/usr/bin/env bash\n\ncd /data/openpilot\nexec ./launch_openpilot.sh\n",
                "Unrecognized /data/continue.sh. Preserve the existing startup configuration")
        require(not any(os.path.lexists(self.data / p) for p in ("__system_reset__", "continue.sh.new",
                    "safe_staging/finalized/.overlay_consistent", "safe_staging/old_openpilot", "openpilot/.git/index.lock")),
                "Pending system change, previous update or Git lock. Resolve before installation")
        params = directory(self.data / "params")
        keys = (params / "d").resolve(strict=True)
        require(keys.parent == params and keys.is_dir(), "Unexpected parameter storage path")

        def value(key):
            p = keys / key
            require(not p.is_symlink(), "Unexpected parameter link")
            return p.read_bytes().strip() if p.is_file() else b""

        # Manager clears IsOffroad before initialization, then publishes a
        # fresh value. A boot crash in between must not strand a bench
        # rollback. Never treat a zero or malformed marker as offroad.
        missing_after_switch = (recovery and self.state["state"] in
                                ("switching", "activated", "rolling_back", "rolled_back")
                                and not os.path.lexists(keys / "IsOffroad"))
        require((value("IsOffroad") == b"1" or missing_after_switch) and all(value(k) in (b"", b"0") for k in
                ("IsOnroad", "IsEngaged", "DoShutdown", "DoReboot", "DoUninstall", "UpdateAvailable")),
                "Offroad state not confirmed or a system change is pending")
        require(value("UpdaterState") in (b"", b"idle"), "Update in progress. Wait until idle")

    def processes(self):
        # Inspect only processes rooted in the active checkout. No command
        # lines or environment data leave the device.
        merged = self.data / "safe_staging" / "merged"
        for process in Path("/proc").glob("[0-9]*"):
            try:
                cwd = Path(os.readlink(process / "cwd"))
                exe = Path(os.readlink(process / "exe"))
                if any(p.is_relative_to(base) for p in (cwd, exe) for base in (self.live, merged)):
                    args = (process / "cmdline").read_bytes().split(b"\0")
                    yield any(arg.rsplit(b"/", 1)[-1] in (b"manager.py", b"openpilot.system.manager.manager")
                              for arg in args if arg)
            except (FileNotFoundError, ProcessLookupError):
                continue

    def manager_observed(self, revision):
        keys = self.data / "params" / "d"
        try:
            return ((keys / "GitCommit").read_bytes().strip() == revision.encode()
                    and (keys / "IsOffroad").read_bytes().strip() == b"1" and any(self.processes()))
        except OSError:
            return False

    def quiescent(self):
        check = subprocess.run(["/usr/bin/tmux", "has-session", "-t", "=comma"],
                               user=self.uid, group=self.gid, extra_groups=[],
                               env={"PATH": "/usr/bin:/bin", "HOME": "/home/comma"},
                               timeout=10, check=False, capture_output=True)
        require(check.returncode == 1 and next(self.processes(), None) is None,
                "A launch session or checkout process remains active. Check device status before recovery")

    def stopped(self, *, recovery=False):
        self.guard(recovery=recovery)
        require(self.service() == "inactive", "Service must be stopped during the switch")
        self.quiescent()
        # AGNOS leaves the updater's lower layer mounted on service shutdown.
        # Never remove a pending update or lazily detach a busy mount.
        merged = self.data / "safe_staging" / "merged"
        if os.path.ismount(merged):
            directory(merged)
            mounts = [l.split() for l in Path("/proc/self/mountinfo").read_text().splitlines()]
            require(any(m[4] == str(merged) and m[-3] == "overlay"
                        and "lowerdir=" + str(self.live) in m[-1].split(",") for m in mounts),
                    "Unexpected updater mount")
            subprocess.run(["umount", str(merged)], capture_output=True, check=True, timeout=30)
        require(not os.path.ismount(merged), "Busy updater mount")

    def backup_paths(self):
        for name in BACKUP:
            path = self.data / name
            if name in BACKUP[:3] or os.path.lexists(path):
                yield regular(path) if name == "continue.sh" else directory(path)

    def estimate(self):
        total = 16 * 1024**2
        scratch = 0
        for root in self.backup_paths():
            for p in files(root):
                st = p.lstat()
                total += st.st_size + 4096
                if p.name.startswith("routes.sqlite3"):
                    scratch += st.st_size
        return total, scratch * 2

    def base(self):
        self.guard()
        rev = self.revision()
        require(rev in BASES, f"Unreviewed starting revision {rev}. Retain the original installation")
        require(self.service() == "active", "Existing comma.service must be active and offroad")
        require(not self.git(self.live, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=untracked"),
                "Tracked edits or altered dependencies found. Preserve and reconcile before installing")
        return rev

    def inspect(self):
        rev = self.base()
        backup, scratch = self.estimate()
        free = shutil.disk_usage(self.data).free
        need = RESERVE + self.cfg["payload_bytes"] + 4 * GIB + backup + scratch
        require(free >= need, f"Insufficient device space. Required {need} bytes, available {free}")
        return {"current_revision": rev, "agnos": "19.7", "free_bytes": free, "required_bytes": need,
                    "backup_estimate_bytes": backup}

    def stage(self):
        require(self.cfg.get("bench_install") is True, "Bench installation is unavailable for this release")
        require(self.state["state"] == "none", "Stage already exists")
        rev = self.base()
        src = regular(self.txn / "payload.zip")
        require(src.stat().st_size == self.cfg["payload_bytes"] and sha(src) == self.cfg["payload_sha256"],
                "Transferred payload failed length or SHA-256 verification")
        require(shutil.disk_usage(self.data).free >= RESERVE + 4 * GIB, "Insufficient staging space")
        unpack(src, self.txn / "kit")
        report = restore_candidate(self.txn, self.cfg)
        self.pinned(self.slot)
        require(self.base() == rev, "Active checkout changed during staging")
        for path in files(self.slot):
            os.chown(path, self.uid, self.gid, follow_symlinks=False)
        os.sync()
        self.write("staged", original=rev, original_inode=self.live.stat().st_ino,
                   candidate_inode=self.slot.stat().st_ino, candidate_hash=inventory(self.slot))
        # Only disposable inputs under the verified private workspace are removed.
        shutil.rmtree(directory(self.txn / "kit"))
        shutil.rmtree(directory(self.txn / "candidate" / "bus"))
        src.unlink()
        return {"staged_revision": self.cfg["ph_commit"], "verified_repositories": len(report)}

    def position(self):
        first, second = directory(self.live).stat().st_ino, directory(self.slot).stat().st_ino
        pair = self.state["original_inode"], self.state["candidate_inode"]
        require((first, second) in (pair, pair[::-1]), "Unexpected installed or recovery checkout")
        return first == pair[1]

    def snapshots(self):
        return {str(path.relative_to(self.data)): inventory(path) for path in self.backup_paths()}

    def backup(self):
        require(self.state["state"] == "staged" and not self.position(), "Verified stage required")
        require(self.base() == self.state["original"], "Previous checkout changed")
        backup, scratch = self.estimate()
        require(shutil.disk_usage(self.data).free >= RESERVE + backup + scratch, "Insufficient backup space")
        self.write("backing_up")
        self.service("stop")
        self.stopped()
        before = self.snapshots()
        with self.saved.open("xb") as stream:
            with tarfile.open(fileobj=stream, mode="w:", format=tarfile.PAX_FORMAT) as archive:
                for root in self.backup_paths():
                    archive.add(root, arcname=str(root.relative_to(self.data)))
            stream.flush()
            os.fsync(stream.fileno())
        with tempfile.TemporaryDirectory(dir=self.txn) as scratch_dir:
            routes = archive_check(self.saved, Path(scratch_dir))
        self.stopped()
        require(self.snapshots() == before, "Data changed during backup. Resume the prior checkout")
        self.saved.chmod(0o600)
        os.chown(self.saved, self.txn.stat().st_uid, self.txn.stat().st_gid)
        self.write("backed_up", snapshots=before, backup_sha256=sha(self.saved),
                   backup_bytes=self.saved.stat().st_size, routes=routes)
        return {"routes": routes}

    def activate(self, digest):
        require(self.cfg.get("bench_install") is True, "Bench installation is unavailable for this release")
        require(self.state["state"] == "backed_up" and not self.position(), "Completed PC backup required")
        self.stopped()
        require(digest and digest == self.state["backup_sha256"] == sha(regular(self.saved)),
                "Independent backup digest required or backup has changed")
        require(self.revision() == self.state["original"] and self.snapshots() == self.state["snapshots"],
                "Original files changed after backup")
        require(inventory(self.slot) == self.state["candidate_hash"], "Staged checkout changed")
        self.pinned(self.slot)
        require(shutil.disk_usage(self.data).free >= RESERVE, "Insufficient boot reserve")
        self.stopped()
        self.write("switching")
        exchange(self.live, self.slot)
        self.pinned(self.live)
        self.write("activated")
        self.service("start")

    def rollback(self):
        require(self.state["state"] in ("switching", "activated", "rolling_back") and self.position(),
                "Current checkout does not match the activated transaction")
        self.guard(recovery=True)
        require(self.revision() == self.cfg["ph_commit"], "Active revision changed after installation")
        require(inventory(self.slot) == self.state["snapshots"]["openpilot"], "Saved checkout differs from backup")
        self.write("rolling_back")
        self.service("stop")
        self.stopped(recovery=True)
        require(self.position(), "Checkout changed before rollback")
        exchange(self.live, self.slot)
        require(self.revision() == self.state["original"], "Unexpected revision after rollback")
        self.write("rolled_back")
        self.service("start")

    def resume(self):
        phase = self.state["state"]
        require(phase not in ("none", "staged"), "No interrupted maintenance operation")
        self.guard(recovery=True)
        if self.position():
            # A terminated USB session may leave an atomic switch complete.
            # Resume never selects the new software for the first time.
            require(phase in ("switching", "activated", "rolling_back"), "Unexpected active checkout")
            self.pinned(self.live)
            phase = "activated"
        else:
            require(self.revision() == self.state["original"], "Unexpected previous revision")
            phase = "rolled_back" if phase in ("rolling_back", "rolled_back") else "resumed"
        self.write(phase)
        if self.service() != "active":
            self.service("start")

    def run(self, action, digest):
        if action == "status":
            extra = {}
        elif action == "activate":
            extra = self.activate(digest)
        else:
            extra = getattr(self, action)()
        service = self.service()
        revision = self.revision()
        if action in ("activate", "resume", "rollback"):
            require(service == "active", "Service startup failed. Check status and recover from the PC")
        public = {k: self.state[k] for k in ("state", "backup_sha256", "backup_bytes") if k in self.state}
        return dict(ok=True, action=action, active_revision=revision, service=service,
                    manager_observed=service == "active" and self.manager_observed(revision),
                    **public, **(extra or {}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=COMMANDS)
    parser.add_argument("--release-sha256", required=True)
    parser.add_argument("--backup-sha256")
    args = parser.parse_args()
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root", LANG="C.UTF-8")
    require(os.geteuid() == 0 and sys.flags.isolated and sys.dont_write_bytecode,
            "Root and isolated Python (-I -B) required")
    txn = directory(Path(__file__).absolute().parent)
    require(txn.parent == Path("/data") and re.fullmatch("comma-pc-[0-9a-f]{32}", txn.name),
            "Unexpected transaction path")
    require(txn.stat().st_uid in (0, pwd.getpwnam("comma").pw_uid) and not txn.stat().st_mode & 0o077,
            "Transaction folder must be private")
    os.chdir(txn)
    with contextlib.ExitStack() as resources:
        fd = os.open(txn.parent, os.O_DIRECTORY | os.O_RDONLY)
        resources.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        session = Session(txn, release_info(txn, args.release_sha256), args.release_sha256)
        print(json.dumps(session.run(args.action, args.backup_sha256)))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - one machine-readable failure reply, no traceback over USB
        print(json.dumps({"ok": False, "error": str(exc)[:500]}))
        sys.exit(1)
