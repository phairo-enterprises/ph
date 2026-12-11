"""Optional passive recorder for the comma 4. Started by manager for each enabled on-road session."""
from collections import deque
from itertools import groupby
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import time

from openpilot.world_trails.motion import Breadcrumbs, Motion, model_preview, signed_speed, telemetry
from openpilot.world_trails.storage import DB_PATH, TripStore

HUD_PATH = Path("/dev/shm/wf-comma-trail.json")
FREE_RESERVE = 2 * 1024**3


def update_hud(snapshot):
  # The native renderer only reads complete snapshots; publication never blocks the UI.
  fd, tmp = tempfile.mkstemp(dir=HUD_PATH.parent, prefix=".wf-trail-")
  try:
    with os.fdopen(fd, "w") as output:
      json.dump(snapshot, output, separators=(",", ":"), allow_nan=False)
    os.replace(tmp, HUD_PATH)
  finally:
    Path(tmp).unlink(missing_ok=True)


def capture(sm, calibrator, to_pose, store):
  trip = secrets.token_hex(16)
  path = Breadcrumbs()
  history: deque[dict] = deque(maxlen=64)
  pending: list[tuple[int, int, dict]] = []
  previous_segment = -1
  sample_index = 0
  last_flush = last_space_check = time.monotonic()
  invalid = False
  last_geometry_ms = None

  def flush():
    for segment, group in groupby(pending, key=lambda row: row[0]):
      rows = list(group)
      store.append(trip, segment, [row[2] for row in rows], start=rows[0][1])
    pending.clear()

  try:
    while True:
      sm.update(250)
      now = time.monotonic()
      if now - last_space_check >= 10:
        if shutil.disk_usage(DB_PATH.parent).free < FREE_RESERVE:
          raise OSError("route recorder disk reserve reached")
        last_space_check = now
      if sm.updated["extrinsicsCalibration"]:
        rpy = sm["extrinsicsCalibration"].rpyCalib
        if len(rpy) == 3 and all(map(math.isfinite, rpy)):
          calibrator.feed_extrinsics_calibration(sm["extrinsicsCalibration"])
        else:
          calibrator.calib_valid = False

      motion = sm["deviceMotion"]
      observation = None
      stamp = motion.timestamp
      if (sm.updated["deviceMotion"] and sm.all_alive(["deviceMotion", "carState", "extrinsicsCalibration"])
          and sm.all_valid(["deviceMotion", "carState", "extrinsicsCalibration"]) and calibrator.calib_valid
          and motion.inputsOK and motion.sensorsOK and motion.posenetOK and motion.orientationNED.valid
          and stamp > 0 and abs(stamp - sm.logMonoTime["carState"]) <= 250_000_000):
        speed = signed_speed(sm["carState"])
        if speed is not None:
          pose = calibrator.build_calibrated_pose(to_pose(motion))
          _, pitch, yaw = pose.orientation.xyz
          if math.isfinite(yaw) and math.isfinite(pitch):
            observation = Motion(stamp // 1_000_000, yaw, pitch, speed)
      if observation is None:
        if sm.updated["deviceMotion"] or not sm.alive["deviceMotion"]:
          path.gap()
          if not invalid:
            HUD_PATH.unlink(missing_ok=True)
          invalid = True
      else:
        invalid = False
        sample = path.accept(observation)
        if sample is not None:
          sample["telemetry"] = telemetry(sm["carState"], observation)
          control_fresh = (sm.valid["carControl"] and sm.alive["carControl"] and
                           abs(sm.logMonoTime["carControl"] - stamp) <= 250_000_000)
          if control_fresh:
            command = sm["carControl"]
            accel = command.actuators.accel
            if command.enabled and command.longActive and math.isfinite(accel) and abs(accel) <= 100:
              # controlsd's longitudinal request. The Honda port's output gas/brake fields
              # carry tuning factors, and acceleration sign cannot identify a physical pedal.
              sample["telemetry"]["commandAccelMmps2"] = round(accel * 1000)
          # The renderer receives the current forecast. Persist a smaller once-per-second forecast
          # beside the matching measured pose, never as traveled route points.
          recent_model = (sm.valid["modelV2"] and sm.alive["modelV2"]
                          and abs(sm.logMonoTime["modelV2"] - stamp) < 250_000_000)
          if recent_model and (last_geometry_ms is None or observation.mono_ms - last_geometry_ms >= 1000):
            sample["telemetry"]["preview"] = model_preview(sm["modelV2"], max_points=16)
            last_geometry_ms = observation.mono_ms
          if path.segment != previous_segment:
            history.clear()
            sample_index = 0
            previous_segment = path.segment
          pending.append((path.segment, sample_index, sample))
          sample_index += 1
          history.append({**sample, "telemetry": {k: v for k, v in sample["telemetry"].items() if k != "preview"}})
          snapshot = {"trip": trip, "segment": path.segment, "next": sample_index, "samples": list(history), "monoMs": int(now * 1000)}
          if recent_model:
            snapshot["preview"] = model_preview(sm["modelV2"])
          update_hud(snapshot)
      if now - last_flush >= 1:
        flush()
        last_flush = now
  finally:
    try:
      flush()
    finally:
      HUD_PATH.unlink(missing_ok=True)


def main():
  from openpilot.cereal import messaging
  from openpilot.common.swaglog import cloudlog
  from openpilot.selfdrive.locationd.helpers import Pose, PoseCalibrator

  os.nice(10)
  try:
    DB_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(DB_PATH.parent).free < FREE_RESERVE:
      raise OSError("route recorder disk reserve reached")
    with TripStore() as store:
      services = ["deviceMotion", "extrinsicsCalibration", "carState", "modelV2", "carControl"]
      sm = messaging.SubMaster(services, poll="deviceMotion")
      capture(sm, PoseCalibrator(), Pose.from_device_motion, store)
  except (OSError, sqlite3.Error) as error:
    # Surface the pause in managerState. The manager retries with bounded backoff.
    cloudlog.warning("World trail capture paused: %s", error)
    raise SystemExit(1) from error


if __name__ == "__main__":
  main()
