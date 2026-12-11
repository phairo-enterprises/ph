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
# The only excluded targets are the GPU-bound driver warp, driver network and driving model.
targets=(openpilot/common openpilot/cereal msgq_repo panda rednose_repo/rednose openpilot/system/loggerd openpilot/system/camerad openpilot/selfdrive/pandad openpilot/selfdrive/controls/lib/longitudinal_mpc_lib openpilot/selfdrive/locationd openpilot/sunnypilot openpilot/selfdrive/modeld/models/tg_input_devices.json openpilot/selfdrive/modeld/models/dmonitoring_model_metadata.pkl)
scons --minimal -j3 -k cache_dir=/data/scons_cache "${targets[@]}" 2>&1 | tee /data/results/build.log | sed '/^progress:/d'
for target in openpilot/system/camerad/camerad openpilot/system/loggerd/{loggerd,encoderd,bootlog} openpilot/selfdrive/pandad/pandad openpilot/cereal/messaging/bridge; do
  test -s "$target"
  readelf -h "$target" | grep -E 'Machine:.*AArch64'
  sha256sum "$target" | tee -a /data/results/elf.sha256
  ldd "$target" | tee -a /data/results/linkage.log
done
if grep -q 'not found' /data/results/linkage.log; then exit 1; fi
find openpilot rednose_repo msgq_repo -type f -name '*.so' -exec sha256sum {} + > /data/results/modules.sha256
scons -n --minimal -j3 cache_dir=/data/scons_cache > /data/results/default-dry-run.log 2>&1
grep -v '^progress:' /data/results/default-dry-run.log | tail -50
python3 scripts/lint/verify_comma_site.py
python3 -m unittest discover -s openpilot/world_trails -p 'test_*.py' 2>&1 | tee /data/results/trail.log
python3 -m unittest max_engine.test_kernel openpilot.local_remote.test_controller
python3 scripts/lint/comma_policy_bench.py .
python3 scripts/lint/comma_event_bench.py
echo "PASS native CPU products for AGNOS 19.7. Physical GPU and device checks excluded."
