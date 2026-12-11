#!/bin/bash
set -euo pipefail
test "$(uname -m)" = aarch64
mkdir -p artifacts
df -h .
test ! -e source
export GIT_LFS_SKIP_SMUDGE=1
git clone -q --depth=1 -b "$SOURCE_BRANCH" https://github.com/phairo-enterprises/ph.git source
cd source
echo "Downloaded $(git rev-parse HEAD) expected $PIN"
test "$(git rev-parse HEAD)" = "$PIN"
git show -s --format='%H %T %P' | tee ../artifacts/revision.txt
sha256sum -c <<<"$MAX_ZIP  openpilot/world_trails/offline-site.zip"
git submodule update --init --recursive --depth=1 --jobs 4 || git submodule update --init --recursive --depth=1 --jobs 2
git submodule status --recursive | tee ../artifacts/submodules.txt
test "$(grep -c '^ ' ../artifacts/submodules.txt)" = 7
! grep -q '^[^ ]' ../artifacts/submodules.txt || exit 1
unset GIT_LFS_SKIP_SMUDGE
git lfs version
git lfs pull || git lfs pull
git lfs fsck --objects
python3 - <<'PY'
from pathlib import Path
import hashlib, json
items=json.loads(Path('../lfs.json').read_text())
for name,row in items.items():
    p=Path(name)
    with p.open('rb') as f:
        assert p.stat().st_size==row['size'] and hashlib.file_digest(f,'sha256').hexdigest()==row['oid'],name
print('PASS',len(items),'LFS files verified',sum(row['size'] for row in items.values()),'bytes')
PY
git diff --exit-code --stat --ignore-submodules=dirty
python3 scripts/lint/verify_comma_site.py
