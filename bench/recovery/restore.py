#!/usr/bin/env python3
"""Restore local shallow source bundles only into a new workstation folder."""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

# Only the trusted recovery kit supplies code. No imports from staged trees.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_stage import PINS, digest, entries, git, pointers, require, stage_path

BRANCH = "refs/heads/candidate/comma4-dec11"
BASE_PH = "55c6d098dd84c7dda7d338ef4f8795e3a793d790"
BASE_BUS = "04e110da89dbc8df8bf1acd6dfe0ee2d58452e58"


def prepare(source, ref, expected, base):
    require(re.fullmatch("[0-9a-f]{40}", expected), "Full lowercase source commit required")
    bundle = source.with_suffix(".bundle")
    shallow = source.with_suffix(".shallow")
    for path in [bundle, shallow]:
        require(path.is_file() and path.resolve() == path, f"Missing or indirect source file: {path}")
    require(shallow.read_bytes() == (base + "\n").encode(), f"Unexpected shallow boundary: {shallow}")
    heads = git(source.parent, "bundle", "list-heads", str(bundle)).decode().splitlines()
    require(f"{expected} {ref}" in heads, f"Wrong source ref or dependency identity: {bundle}")
    return bundle, expected, base


def populate_lfs(folder, tree, lfs, objects):
    # Retain the original pointer in the Git index. Populate verified local
    # content without depending on a remote, Git filters or network access.
    helper = shutil.which("git-lfs")
    entries_by_name = {name: lfs[oid] for name, (mode, oid) in tree.items() if oid in lfs}
    checked = set()
    for name, (sha, size) in entries_by_name.items():
        source = objects / sha
        require(source.is_file() and source.resolve() == source and source.stat().st_size == size,
                f"Missing or incomplete LFS payload for {name}: {sha}")
        if sha not in checked:
            require(digest(source) == sha, f"LFS digest mismatch for {name}: {sha}")
            checked.add(sha)
            if helper:
                location = folder / ".git" / "lfs" / "objects" / sha[:2] / sha[2:4] / sha
                location.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, location)
        target = folder / name
        require(target.resolve() == target and target.is_file() and target.stat().st_nlink == 1,
                f"Unexpected LFS working path: {target}")
        shutil.copyfile(source, target)
        require(target.stat().st_size == size and digest(target) == sha, f"LFS expansion failed for {name}")
    if helper and checked:
        # Only new local Git config changes. No global setup or remote fetch.
        git(folder, "config", "--local", "filter.lfs.clean", "git-lfs clean -- %f")
        git(folder, "config", "--local", "filter.lfs.smudge", "git-lfs smudge --skip -- %f")
    return len(entries_by_name)


def unpack(folder, source, pins, objects):
    bundle, expected, base = source
    if not folder.exists():
        folder.mkdir()
    require(folder.is_dir() and folder.resolve() == folder and not any(folder.iterdir()),
            f"Expected an empty staging folder: {folder}")
    meta = folder / ".git"
    git(folder, "init", "--bare", "--template=", "--object-format=sha1", str(meta))
    (meta / "shallow").write_bytes((base + "\n").encode())
    prefix = ("--git-dir=" + str(meta),)
    git(folder, *prefix, "bundle", "unbundle", str(bundle))
    git(folder, *prefix, "update-ref", BRANCH, expected)
    git(folder, *prefix, "symbolic-ref", "HEAD", BRANCH)
    git(folder, *prefix, "fsck", "--connectivity-only")
    git(folder, *prefix, "merge-base", "--is-ancestor", base, expected)
    git(folder, *prefix, "config", "--local", "core.bare", "false")
    git(folder, "config", "--local", "core.symlinks", "true")
    git(folder, "config", "--local", "core.autocrlf", "false")
    git(folder, "config", "--local", "core.eol", "lf")
    git(folder, "checkout", "--detach", expected)
    tree, small = entries(folder, expected)
    actual = {path: oid for path, (mode, oid) in tree.items() if mode == "160000"}
    require(actual == pins, f"Pinned gitlinks differ: {folder}")
    lfs = pointers(folder, small)
    expanded = populate_lfs(folder, tree, lfs, objects) if objects else 0
    return {"commit": expected, "shallow": base, "expanded": expanded,
            "lfs_files": sum(oid in lfs for _, oid in tree.values())}


def restore(sources, destination, ph_commit, bus_commit, objects=None):
    sources = stage_path(sources)
    objects = stage_path(objects) if objects else None
    destination = destination.absolute()
    parent = stage_path(destination.parent)
    require(destination.name not in {"", ".", ".."} and not destination.exists() and not destination.is_symlink(),
            "Use a new, nonexistent destination")
    require(not destination.is_relative_to(sources), "Keep sources and staging separate")
    require(not objects or not destination.is_relative_to(objects), "Keep LFS objects and staging separate")
    for path in [parent, *parent.parents]:
        require(not (path / ".git").exists(), "Keep staging outside existing source checkouts")
    ph = prepare(sources / "ph", BRANCH, ph_commit, BASE_PH)
    bus = prepare(sources / "bus", BRANCH, bus_commit, BASE_BUS)
    deps = {name: prepare(sources / "dependencies" / Path(name).name, "HEAD", oid, oid)
            for name, oid in PINS.items()}
    # No deletion, retries into partially restored trees or replacement.
    destination.mkdir(mode=0o700)
    result = {"ph": unpack(destination / "ph", ph, PINS, objects), "bus": unpack(destination / "bus", bus, {}, objects)}
    for name, dependency in deps.items():
        result["ph/" + name] = unpack(destination / "ph" / name, dependency, {}, objects)
    git(destination / "ph", "config", "--local", "submodule.active", ".")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-bus-commit", required=True)
    parser.add_argument("--lfs-objects", type=Path, help="Local directory of verified payloads named by SHA-256")
    args = parser.parse_args()
    try:
        result = restore(args.sources, args.destination, args.expected_commit, args.expected_bus_commit, args.lfs_objects)
        print(json.dumps({"result": "restored_source_only", "payload_verification": "pending",
                          "repositories": result}, indent=2, sort_keys=True))
    except (ValueError, OSError) as exc:
        print(json.dumps({"result": "rejected", "reason": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
