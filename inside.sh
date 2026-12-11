#!/bin/bash
set -euo pipefail
cd /data/openpilot
export AGNOS_VERSION=19.7 TMPDIR=/tmp
source launch_env.sh
export PYTHONPATH="$PWD:$PWD/msgq_repo:$PWD/opendbc_repo:$PWD/rednose_repo:$PWD/teleoprtc_repo:$PWD/tinygrad_repo"
{
  uname -a; id; cat /VERSION; cat /etc/os-release; clang --version; python3 --version; scons --version; getconf GNU_LIBC_VERSION
  echo 'Model for compilation only: comma mici (fixture)'
  git rev-parse HEAD
  for mod in msgq opendbc rednose teleoprtc tinygrad; do ln -sfn "${mod}_repo/$mod" "$mod"; done
  python3 -c 'from openpilot.common.hardware import HARDWARE, AGNOS; assert AGNOS and HARDWARE.get_device_type()=="mici"; print("AGNOS mici target")'
} | tee /data/results/environment.txt
if [ "$1" = installer ]; then
  bash /data/check/installer/build.sh "$PWD" /data/results/pinned
  exit 0
fi
# Compile all native CPU products. Test the metadata parser separately on the CPU.
targets=(openpilot/common openpilot/cereal msgq_repo panda rednose_repo/rednose openpilot/system/loggerd openpilot/system/camerad openpilot/selfdrive/pandad openpilot/selfdrive/controls/lib/longitudinal_mpc_lib openpilot/selfdrive/locationd openpilot/sunnypilot openpilot/selfdrive/modeld/models/tg_input_devices.json)
scons --minimal -j3 -k cache_dir=/data/scons_cache "${targets[@]}" 2>&1 | tee /data/results/build.log | sed '/^progress:/d'
for target in openpilot/system/camerad/camerad openpilot/system/loggerd/{loggerd,encoderd,bootlog} openpilot/selfdrive/pandad/pandad openpilot/cereal/messaging/bridge openpilot/sunnypilot/selfdrive/locationd/locationd; do
  test -s "$target"
  readelf -h "$target" | grep -E 'Machine:.*AArch64'
  sha256sum "$target" | tee -a /data/results/elf.sha256
  ldd "$target" | tee -a /data/results/linkage.log
done
if grep -q 'not found' /data/results/linkage.log; then exit 1; fi
find openpilot rednose_repo msgq_repo -type f -name '*.so' -exec sha256sum {} + > /data/results/modules.sha256
scons -n --minimal -j3 cache_dir=/data/scons_cache > /data/results/default-dry-run.log 2>&1
grep -v '^progress:' /data/results/default-dry-run.log | tail -50
echo "QCOM-only jobs remaining after CPU build:"
grep -E "compile_modeld.py|compile_dm_warp.py|compile3.py|get_model_metadata.py|^  \[CHUNK" /data/results/default-dry-run.log || true
DEV=CPU python3 openpilot/selfdrive/modeld/get_model_metadata.py openpilot/selfdrive/modeld/models/dmonitoring_model.onnx
test -s openpilot/selfdrive/modeld/models/dmonitoring_model_metadata.pkl
python3 scripts/lint/verify_comma_site.py
python3 -m unittest openpilot.system.updated.tests.test_pc_release
python3 - <<'PY'
from unittest.mock import patch
from openpilot.system.updated import pc_release, updated
with patch.object(updated, "Params"), patch.object(updated, "get_short_branch", return_value=pc_release.CHANNEL):
  u=updated.Updater()
  assert u.pc_channel and u.target_branch==pc_release.CHANNEL
  head=u.get_commit_hash(updated.BASEDIR)
  with patch.object(pc_release,"verify_remote") as check:
    u.check_for_update()
    check.assert_called_once_with(updated.BASEDIR,head)
    assert u.has_internet and dict(u.branches)=={pc_release.CHANNEL:head}
    check.side_effect=RuntimeError('mismatch')
    try: u.check_for_update()
    except RuntimeError: pass
    else: raise AssertionError('mismatch accepted')
    assert not u.has_internet and not u.branches
  try: u.fetch_update()
  except RuntimeError as e: assert 'PC installer' in str(e)
  else: raise AssertionError('automatic replacement allowed')
print('PASS isolated PC updater success, rejection, fetch refusal')
PY
python3 -m unittest discover -s openpilot/world_trails -p 'test_*.py' 2>&1 | tee /data/results/trail.log
python3 -m unittest max_engine.test_kernel openpilot.local_remote.test_controller
python3 scripts/lint/comma_policy_bench.py .
python3 scripts/lint/comma_event_bench.py
echo "PASS native CPU products for AGNOS 19.7. Physical GPU and device checks excluded."
