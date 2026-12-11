#!/bin/bash
set -euo pipefail
test "$(uname -m)" = aarch64
url=https://commadist.azureedge.net/agnosupdate/system-3c271e2b3d20d2f0a8bf6555a1319f3efb12845490967d6151195174a01e912f.img.xz
curl -fsSL --retry 4 --connect-timeout 30 --max-time 400 "$url" -o agnos.img.xz
sha256sum -c <<<'e7df7ebc6944e806e03495637f114fc671adb21c57dea552fe4c07abc86d1f6d  agnos.img.xz'
python3 unpack.py
df -h .
