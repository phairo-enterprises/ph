"""Exercise original source bodies in isolation. No native C++/Cap'n Proto bindings or sensor devices."""

import ast
import collections
from enum import Enum
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock
import numpy as np

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve() / "openpilot"
D = ROOT / "selfdrive/locationd"


def load(path, env, keep):
  tree = ast.parse(path.read_text(encoding="utf8"))
  tree.body = [n for n in tree.body if keep(n)]
  tree.body.insert(0, ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0))
  exec(compile(ast.fix_missing_locations(tree), str(path), "exec"), env)
  return env


def rot_from_euler(v):
  sr, sp, sy = np.sin(v)
  cr, cp, cy = np.cos(v)
  return np.array(
    [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr], [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr], [-sp, cp * sr, cp * cr]]
  )


def euler_from_rot(m):
  return np.array([np.arctan2(m[2, 1], m[2, 2]), np.arcsin(-m[2, 0]), np.arctan2(m[1, 0], m[0, 0])])


def code(n):
  return isinstance(n, (ast.Assign, ast.ClassDef, ast.FunctionDef))


status = NS(uncalibrated=0, calibrated=1, recalibrating=2, invalid=3)
env = {
  "np": np,
  "os": os,
  "rot_from_euler": rot_from_euler,
  "euler_from_rot": euler_from_rot,
  "log": NS(ExtrinsicsCalibration=NS(Status=status)),
  "CV": NS(MPH_TO_MS=0.44704),
  "Params": lambda: NS(get=lambda k: None),
  "OpenpilotTestCase": object,
}
load(D / 'calibrationd.py', env, code)
load(D / 'test/test_calibrationd.py', env, code)
tests = env['TestCalibrationd']()
tests.test_mount_change_boundaries()
tests.test_calibration_auto_reset()
for axis, name in ((1, 'PITCH'), (2, 'YAW')):
  span = env['sanity_clip'](np.full(3, 10.0)) - env['sanity_clip'](np.full(3, -10.0))
  limit = env['MAX_ALLOWED_' + name + '_SPREAD']
  print(f'{name} clipped span {np.degrees(span[axis]):.7f} degrees, reset above {np.degrees(limit):.7f} degrees')
  print('PASS below/equal/above and fresh positive/negative threshold crossings, calibrated -> recalibrating -> calibrated')
car = load(ROOT / 'selfdrive/car/card.py', {}, lambda n: getattr(n, 'name', '') == 'platform_for_run')['platform_for_run']
for pc, mode, fp in (
  (False, '1', 'TOYOTA_COROLLA_TSS2'),
  (True, None, 'TOYOTA_COROLLA_TSS2'),
  (True, '0', 'x'),
  (True, '1', ''),
  (True, '1', 'HONDA_ACCORD_11G'),
):
  assert car(pc, mode, fp) == 'HONDA_ACCORD_11G'
assert car(True, '1', 'TOYOTA_COROLLA_TSS2') == 'TOYOTA_COROLLA_TSS2'
print('PASS Accord pin plus explicit PC replay selector. No native radar replay.')
services = runpy.run_path(str(ROOT / 'cereal/services.py'))['SERVICE_LIST']
env.update(
  PoseKalman=NS(initial_x=None, initial_P=None),
  defaultdict=collections.defaultdict,
  Enum=Enum,
  log=NS(SensorEventData=NS(SensorSource=NS(bmx055=0))),
  cloudlog=Mock(),
  SERVICE_LIST=services,
  config_realtime_process=lambda *a: None,
)
load(D / 'locationd.py', env, code)
Estimator = env['LocationEstimator']


class Done(Exception):
  pass


class SM:
  def __init__(self):
    self.step = -1
    self.updated = {'cameraOdometry': True}
    self.valid = {'cameraOdometry': True}
    self.logMonoTime = {}

  def update(self):
    self.step += 1
    self.logMonoTime['cameraOdometry'] = int((1 + self.step / 104) * 1e9)
    if self.step > 1200:
      raise Done

  def all_valid(self):
    return True

  def all_checks(self):
    return True

  def __getitem__(self, key):
    return None


def run(sensor):
  sm = SM()
  observed = []
  allowed = []
  times = []
  e = Estimator.__new__(Estimator)
  e.kf = NS(t=np.nan, x=np.zeros(3), predict_and_observe=lambda *args: allowed.append(sm.step))
  e.camodo_yawrate_distribution = np.array([0.0, 0.01])
  e.get_msg = lambda sensors, inputs, ready: inputs
  raw = e.handle_log

  def handle(t, which, msg):
    if which == 'cameraOdometry':
      return env['HandleLogResult'].SUCCESS
    result = raw(t, which, msg)
    observed.append(result.name)
    return result

  e.handle_log = handle

  def drain(which):
    if sensor != which:
      return []
    bad = 1 <= sm.step <= 52
    t = sm.logMonoTime['cameraOdometry']
    data = NS(
      timestamp=t - int(bad and sensor == 'accelerometer') * 150000000,
      source=1,
      which=lambda: 'acceleration' if sensor == 'accelerometer' else 'gyroUncalibrated',
      acceleration=NS(v=[0.0, 0.0, 0.0]),
      gyroUncalibrated=NS(v=[3.0 if bad else 0.0, 0.0, 0.0]),
    )
    return [NS(logMonoTime=t, which=lambda: sensor, valid=True, **{sensor: data})]

  env.update(
    LocationEstimator=lambda debug: e,
    States=NS(GYRO_BIAS=slice(3)),
    ObservationKind=NS(PHONE_ACCEL=0, PHONE_GYRO=1),
    sensor_all_checks=lambda *a: True,
    messaging=NS(
      SubMaster=lambda *a, **k: sm, PubMaster=lambda *a: NS(send=lambda name, ok: times.append(ok)), sub_sock=lambda name, **k: name, drain_sock=drain
    ),
  )
  try:
    env['main']()
  except Done:
    pass
  invalid = 'TIMING_INVALID' if sensor == 'accelerometer' else 'INPUT_INVALID'
  assert observed[:52] == [invalid] * 52 and observed[52:] == ['SUCCESS'] * (1200 - 52)
  assert allowed == list(range(53, 1201))
  changes = np.flatnonzero(np.diff(np.asarray(times, dtype=int))) + 1
  assert list(changes) in ([52, 1092], [52, 1093]), changes
  print(
    f'PASS {sensor} at 104 Hz: all 52 samples rejected, aggregate transitions {changes.tolist()}, {((changes[1] - 52) / 104):.4f} s recovery'
  )


run('gyroscope')
run('accelerometer')
print('Synthetic bench only. Actual Python bodies, NumPy orientation adapter, mock transports, filter sink and parameter store.')
