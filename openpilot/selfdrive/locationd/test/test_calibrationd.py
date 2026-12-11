import random

import numpy as np

from openpilot.common.test import OpenpilotTestCase
import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.locationd.calibrationd import PITCH_LIMITS, YAW_LIMITS, is_calibration_valid, sanity_clip
from openpilot.selfdrive.locationd.calibrationd import Calibrator, INPUTS_NEEDED, INPUTS_WANTED, BLOCK_SIZE, MIN_SPEED_FILTER, \
                                                         MAX_YAW_RATE_FILTER, SMOOTH_CYCLES, HEIGHT_INIT, MAX_ALLOWED_PITCH_SPREAD, MAX_ALLOWED_YAW_SPREAD


def process_messages(c, cam_odo_calib, cycles,
                     cam_odo_speed=MIN_SPEED_FILTER + 1,
                     carstate_speed=MIN_SPEED_FILTER + 1,
                     cam_odo_yr=0.0,
                     cam_odo_speed_std=1e-3,
                     cam_odo_height_std=1e-3):
  old_rpy_weight_prev = 0.0
  for _ in range(cycles):
    assert (old_rpy_weight_prev - c.old_rpy_weight < 1/SMOOTH_CYCLES + 1e-3)
    old_rpy_weight_prev = c.old_rpy_weight
    c.handle_v_ego(carstate_speed)
    c.handle_cam_odom([cam_odo_speed,
                       np.sin(cam_odo_calib[2]) * cam_odo_speed,
                       -np.sin(cam_odo_calib[1]) * cam_odo_speed],
                        [0.0, 0.0, cam_odo_yr],
                        [0.0, 0.0, 0.0],
                        [cam_odo_speed_std, cam_odo_speed_std, cam_odo_speed_std],
                        [0.0, 0.0, HEIGHT_INIT.item()],
                        [cam_odo_height_std, cam_odo_height_std, cam_odo_height_std])

class TestCalibrationd(OpenpilotTestCase):

  def test_read_saved_params(self):
    msg = messaging.new_message('extrinsicsCalibration')
    msg.extrinsicsCalibration.validBlocks = random.randint(1, 10)
    msg.extrinsicsCalibration.rpyCalib = [random.random() for _ in range(3)]
    msg.extrinsicsCalibration.height = [random.random() for _ in range(1)]
    Params().put("CalibrationParams", msg.to_bytes(), block=True)
    c = Calibrator(param_put=True)

    np.testing.assert_allclose(msg.extrinsicsCalibration.rpyCalib, c.rpy)
    np.testing.assert_allclose(msg.extrinsicsCalibration.height, c.height)
    assert msg.extrinsicsCalibration.validBlocks == c.valid_blocks


  def test_calibration_basics(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED)
    assert c.valid_blocks == INPUTS_WANTED
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)
    c.reset()


  def test_calibration_low_speed_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_speed=MIN_SPEED_FILTER - 1)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, carstate_speed=MIN_SPEED_FILTER - 1)
    assert c.valid_blocks == 0
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)


  def test_calibration_yaw_rate_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_yr=MAX_YAW_RATE_FILTER)
    assert c.valid_blocks == 0
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)


  def test_calibration_speed_std_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_speed_std=1e3)
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, np.zeros(3))


  def test_calibration_speed_std_height_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_height_std=1e3)
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, np.zeros(3))


  def test_mount_change_boundaries(self):
    status = log.ExtrinsicsCalibration.Status
    for axis, bounds, limit in [(1, PITCH_LIMITS, MAX_ALLOWED_PITCH_SPREAD), (2, YAW_LIMITS, MAX_ALLOWED_YAW_SPREAD)]:
      span = sanity_clip(np.full(3, 10.))[axis] - sanity_clip(np.full(3, -10.))[axis]
      assert 0 < limit < bounds[1] - bounds[0] < span
      for delta, reset in [(-1e-6, False), (0., False), (1e-6, True)]:
        c = Calibrator(param_put=False)
        c.valid_blocks = c.block_idx = INPUTS_NEEDED
        middle = np.mean(bounds) if axis == 1 else 0.
        c.rpys[:INPUTS_NEEDED, axis] = middle - (limit + delta) / 2
        c.rpys[INPUTS_NEEDED - 1, axis] = middle + (limit + delta) / 2
        assert all(is_calibration_valid(rpy) for rpy in c.rpys[:INPUTS_NEEDED])
        c.update_status()
        assert c.valid_blocks == (1 if reset else INPUTS_NEEDED)
        assert c.cal_status == (status.recalibrating if reset else status.calibrated)

  def test_calibration_auto_reset(self):
    status = log.ExtrinsicsCalibration.Status
    assert MAX_ALLOWED_PITCH_SPREAD == np.radians(40)
    assert np.radians(18) < MAX_ALLOWED_YAW_SPREAD < np.radians(20)

    def block(c, axis, angle):
      # Invert atan2 exactly. The old small-angle fixture lost large rotations.
      for _ in range(BLOCK_SIZE):
        c.handle_v_ego(20.)
        trans = [20., 20. * np.tan(angle) if axis == 2 else 0., -20. * np.tan(angle) if axis == 1 else 0.]
        c.handle_cam_odom(trans, [0.] * 3, [0.] * 3, [0.] * 3, [0., 0., HEIGHT_INIT.item()], [0.] * 3)

    for axis, bounds, limit in [(1, PITCH_LIMITS, MAX_ALLOWED_PITCH_SPREAD), (2, YAW_LIMITS, MAX_ALLOWED_YAW_SPREAD)]:
      for sign in [-1., 1.]:
        for offset in [-0.002, 0.002]:
          c = Calibrator(param_put=False)
          change = sign * (limit + offset)
          start = np.zeros(3)
          start[axis] = np.mean(bounds) - change / 2
          target = start.copy()
          target[axis] += change
          assert is_calibration_valid(start) and is_calibration_valid(target)
          block(c, axis, start[axis])
          for _ in range(INPUTS_NEEDED - 1):
            block(c, axis, 0.)
          assert c.cal_status == status.calibrated
          np.testing.assert_allclose(c.rpy, start, atol=1e-8)
          block(c, axis, change)
          if offset < 0:
            assert c.valid_blocks == INPUTS_NEEDED + 1
            assert c.cal_status == status.calibrated
            continue
          assert c.valid_blocks == 1
          assert c.cal_status == status.recalibrating
          np.testing.assert_allclose(c.rpy, target, atol=1e-8)
          for _ in range(INPUTS_NEEDED):
            block(c, axis, 0.)
          assert c.valid_blocks == INPUTS_NEEDED
          assert c.cal_status == status.calibrated
          np.testing.assert_allclose(c.rpy, target, atol=1e-8)
