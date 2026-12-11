#!/usr/bin/env python3
"""Read-only audit of a fresh, offline Linux checkout. Never runs staged code."""
import argparse
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

PINS = {
    "msgq_repo": "e7396e76dadbb49e374d4b664ff6bbb43a39bcb0",
    "opendbc_repo": "0fbd1d50ec31d283fd9cfdf8e8582fba916e8c68",
    "openpilot/sunnypilot/neural_network_data": "03cac2d30e111e0689c0429cb8c1fe6cb5a905af",
    "panda": "74a0adced421e8b7acd728d0f9988ce225423f13",
    "rednose_repo": "28d4a7f69e80e1c3e0d24ca0733d7daeaeade3d0",
    "teleoprtc_repo": "1aa8fc433bef1519a95c0700c96258c3be6dfb34",
    "tinygrad_repo": "f6fc4e3f2c3db5fae1e19cbfbc3ad9fc579a12ae",
}
LFS = b"version https://git-lfs.github.com/spec/v1"
ZIP_PATH = "openpilot/world_trails/offline-site.zip"
SUPPORT = {"map-stream-version.js", "map-stream-manifest.json", "map-stream-worker.js", "vendor/three-LICENSE.txt"}


class Rejected(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Rejected(message)


def git(root, *args, data=b""):
    # No optional index refresh, remote, interactive prompt, smudge or hook.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1", LC_ALL="C")
    result = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
                             "-c", "maintenance.auto=false", *args], check=False, input=data, capture_output=True, env=env, cwd=root)
    require(not result.returncode, f"{root}: git {args[0]} failed: {os.fsdecode(result.stderr).strip()}")
    return result.stdout


def stage_path(path):
    root = Path(path).resolve(strict=True)
    require(root == Path(path).absolute() and root.is_dir(), f"Expected a real staging directory: {path}")
    require(root.parent != root and "/data" not in (p.as_posix() for p in [root, *root.parents]),
            "Use a disposable workstation staging tree outside device paths")
    return root


def entries(root, commit):
    require(re.fullmatch(r"[0-9a-f]{40}", commit), "A full lowercase 40-digit commit is required")
    meta = root / ".git"
    require(meta.is_dir() and not meta.is_symlink(), f"{root}: independent staging clone required")
    for path in ["commondir", "objects/info/alternates", "index.lock", "MERGE_HEAD", "rebase-apply",
                 "rebase-merge", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG"]:
        require(not (meta / path).exists(), f"{root}: staging metadata contains {path}")
    require(Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel")).strip()).resolve() == root,
            f"{root}: unexpected work tree")
    actual = git(root, "rev-parse", "--verify", "HEAD^{commit}").strip().decode()
    require(actual == commit, f"{root}: expected {commit}, found {actual}")
    tree = {}
    small = set()
    for row in git(root, "ls-tree", "-rlz", "--full-tree", commit).split(b"\0")[:-1]:
        header, name = row.split(b"\t", 1)
        mode, kind, oid, size = header.decode().split()
        path = os.fsdecode(name)
        require(mode in ("100644", "100755", "120000", "160000"), f"Unsupported mode: {path}")
        require(not set(path.split("/")).intersection(("", ".", "..", ".git")), f"Unsafe path: {path}")
        tree[path] = (mode, oid)
        if kind == "blob" and int(size) <= 1024:
            small.add(oid)
    index = {}
    for row in git(root, "ls-files", "--stage", "-z").split(b"\0")[:-1]:
        header, name = row.split(b"\t", 1)
        mode, oid, stage = header.decode().split()
        require(stage == "0", f"{root}: unresolved index entry")
        index[os.fsdecode(name)] = (mode, oid)
    require(index == tree, f"{root}: index differs from expected commit")
    require(all(row.startswith(b"H ") for row in git(root, "ls-files", "-v", "-z").split(b"\0")[:-1]),
            f"{root}: skipped or hidden index entry")
    return tree, small


def pointers(root, small):
    # Inspect the committed blob, never the potentially missing working payload.
    batch = git(root, "cat-file", "--batch", data=b"".join(x.encode() + b"\n" for x in sorted(small)))
    found = {}
    offset = 0
    for oid in sorted(small):
        end = batch.index(b"\n", offset)
        actual, kind, size = batch[offset:end].decode().split()
        require(actual == oid and kind == "blob", f"Unreadable source object: {oid}")
        offset = end + 1 + int(size)
        blob = batch[end+1:offset]
        offset += 1
        if blob.startswith(LFS):
            match = re.fullmatch(LFS + rb"\noid sha256:([0-9a-f]{64})\nsize ([0-9]+)\n?", blob)
            require(match, f"Unsupported or malformed Git LFS pointer: {oid}")
            found[oid] = (match[1].decode(), int(match[2]))
    return found


def digest(path, algorithm="sha256", prefix=b""):
    h = hashlib.new(algorithm, prefix)
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def audit_repo(root, commit, links, report, label):
    tree, small = entries(root, commit)
    paths = {p: oid for p, (mode, oid) in tree.items() if mode == "160000"}
    require(paths == links, f"{root}: dependency names or pins differ from the Honda source record")
    lfs = pointers(root, small)
    dirs = {p.as_posix() for name in tree for p in Path(name).parents}
    pending, found = [root], set()
    unresolved = []
    count = 0
    while pending:
        folder = pending.pop()
        for path in sorted(folder.iterdir()):
            name = path.relative_to(root).as_posix()
            if name == ".git":
                continue
            status = path.lstat()
            if name in dirs:
                require(stat.S_ISDIR(status.st_mode), f"Expected tree directory: {path}")
                pending.append(path)
                continue
            require(name in tree, f"Unexpected file or directory, including ignored content: {path}")
            found.add(name)
            mode, oid = tree[name]
            if mode == "160000":
                require(stat.S_ISDIR(status.st_mode), f"Expected dependency directory: {path}")
                # No child gitlinks exist under the seven pinned dependency commits.
                audit_repo(path, oid, {}, report, label + "/" + name)
                continue
            if mode == "120000":
                require(stat.S_ISLNK(status.st_mode), f"Expected a real Linux symlink: {path}")
                target = os.fsencode(os.readlink(path).replace(os.sep, "/"))
                require(hashlib.sha1(f"blob {len(target)}\0".encode() + target).hexdigest() == oid,
                        f"Symlink differs from source: {path}")
                require(path.resolve(strict=True).is_relative_to(root), f"Symlink escapes stage: {path}")
                continue
            require(stat.S_ISREG(status.st_mode) and status.st_nlink == 1, f"Expected independent regular file: {path}")
            if os.name == "posix":
                require(bool(status.st_mode & stat.S_IXUSR) == (mode == "100755"), f"Executable mode mismatch: {path}")
            if oid in lfs:
                sha, size = lfs[oid]
                count += 1
                if status.st_size != size or digest(path) != sha:
                    unresolved.append(f"{name} ({size} bytes, sha256 {sha})")
            else:
                header = f"blob {status.st_size}\0".encode()
                require(digest(path, "sha1", header) == oid, f"Working file differs from commit: {path}")
    missing = sorted(tree.keys() - found)
    require(not missing, f"{root}: missing paths: {missing[:5]}")
    require(not unresolved, f"{root}: {len(unresolved)}/{count} unresolved or corrupt LFS payloads: {unresolved[:4]}")
    report[label] = {"commit": commit, "files": len(tree)-len(paths), "lfs_files": count}


def check_release(root, bus, expected_build, expected_zip):
    archive = root / ZIP_PATH
    require(re.fullmatch("[a-f0-9]{64}", expected_zip) and digest(archive) == expected_zip,
            "Embedded MAX ZIP digest differs from release")
    require(re.fullmatch("[a-f0-9]{12}", expected_build), "Expected a 12-digit MAX build")
    profile = (root / "COMMA4_BUILD_PROFILES.md").read_text(encoding="utf-8")
    require(expected_build in profile and expected_zip in profile, "Build profile differs from expected ZIP or build")
    with zipfile.ZipFile(archive) as z:
        manifest = z.read("map-stream-manifest.json")
        version = z.read("map-stream-version.js").decode()
        manifest_sha = hashlib.sha256(manifest).hexdigest()
        require(f'export const version="{manifest_sha}"' in version and
                f'export const titleBuild="{expected_build}"' in version, "Manifest or build differs from MAX version")
        files = json.loads(manifest)["files"]
        names = {url[1:] for url in files} | SUPPORT
        require(len(names) == len(z.namelist()) and names == set(z.namelist()), "Unexpected ZIP contents")
        for name in sorted(names):
            require(name and not name.startswith("/") and "\\" not in name and
                    not set(name.split("/")).intersection(("", ".", "..")), f"Invalid MAX path: {name}")
            data = z.read(name)
            if "/" + name in files:
                item = files["/" + name]
                integrity = "sha256-" + base64.b64encode(hashlib.sha256(data).digest()).decode()
                require(item["bytes"] == len(data) and item["integrity"] == integrity, f"Invalid asset: {name}")
            if bus:
                require((bus / name).read_bytes() == data, f"Embedded asset differs from bus: {name}")
    return {"build": expected_build, "zip_sha256": expected_zip, "manifest_sha256": manifest_sha, "files": len(names)}


def check_agnos(root, expected, observed):
    source = (root / "launch_env.sh").read_text(encoding="utf-8")
    versions = re.findall(r'^\s*export AGNOS_VERSION="([^"]+)"\s*$', source, re.MULTILINE)
    require(versions == [expected] and expected == "19.7", f"Unexpected AGNOS source requirement: {versions}")
    require(observed is None or observed == expected, "Observed AGNOS differs from source requirement")
    return {"source_requirement": expected, "observed": observed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-agnos", required=True)
    parser.add_argument("--observed-agnos")
    parser.add_argument("--expected-zip-sha256", required=True)
    parser.add_argument("--expected-max", required=True)
    parser.add_argument("--bus", type=Path)
    parser.add_argument("--expected-bus-commit")
    args = parser.parse_args()
    try:
        require(sys.platform == "linux", "Use a fresh Linux checkout to verify file modes and symlinks")
        require(bool(args.bus) == bool(args.expected_bus_commit), "Supply both bus checkout and full bus commit")
        root = stage_path(args.stage)
        bus = stage_path(args.bus) if args.bus else None
        repos = {}
        audit_repo(root, args.expected_commit, PINS, repos, "ph")
        if bus:
            audit_repo(bus, args.expected_bus_commit, {}, repos, "bus")
        agnos = check_agnos(root, args.expected_agnos, args.observed_agnos)
        release = check_release(root, bus, args.expected_max, args.expected_zip_sha256)
        print(json.dumps({"result": "source_verified", "agnos": agnos, "release": release,
                          "repositories": repos}, indent=2, sort_keys=True))
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, zipfile.BadZipFile) as exc:
        print(json.dumps({"result": "rejected", "reason": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
