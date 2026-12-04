"""Optional passive recorder for the comma 4. Started by manager for each enabled on-road session."""
from collections import deque
from itertools import groupby
from importlib import import_module
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import time

from .capture_state import CaptureState, SERVICES
from .storage import DB_PATH, TripStore

HUD_PATH = Path("/dev/shm/wf-comma-trail.json")
FREE_RESERVE = 2 * 1024**3


def update_hud(snapshot, path=None):
  path = HUD_PATH if path is None else path
  # The native renderer only reads complete snapshots; publication never blocks the UI.
  fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".wf-trail-")
  try:
    with os.fdopen(fd, "w") as output:
      json.dump(snapshot, output, separators=(",", ":"), allow_nan=False)
    os.replace(tmp, path)
  finally:
    Path(tmp).unlink(missing_ok=True)


def capture(sm, calibrator, to_pose, store, *, db_path=None, hud_path=None):
  db_path = DB_PATH if db_path is None else Path(db_path)
  hud_path = HUD_PATH if hud_path is None else Path(hud_path)
  trip = secrets.token_hex(16)
  state = CaptureState()
  history = deque(maxlen=64)
  pending = []
  previous_segment = -1
  sample_index = 0
  last_flush = last_space_check = time.monotonic()
  invalid = False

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
        if shutil.disk_usage(db_path.parent).free < FREE_RESERVE:
          raise OSError("route recorder disk reserve reached")
        last_space_check = now
      row = state.read(sm, calibrator, to_pose)
      if row is not None:
        segment, sample, preview = row
        invalid = False
        if segment != previous_segment:
          history.clear()
          sample_index = 0
          previous_segment = segment
        pending.append((segment, sample_index, sample))
        sample_index += 1
        history.append({**sample, "telemetry": {k: v for k, v in sample["telemetry"].items() if k != "preview"}})
        snapshot = {"trip": trip, "segment": segment, "next": sample_index, "samples": list(history),
                    "monoMs": int(now * 1000)}
        if preview:
          snapshot["preview"] = preview
        update_hud(snapshot, hud_path)
      elif state.kind is None and not invalid:
        hud_path.unlink(missing_ok=True)
        invalid = True
      if now - last_flush >= 1:
        flush()
        last_flush = now
  finally:
    try:
      flush()
    finally:
      hud_path.unlink(missing_ok=True)


def create_source():
  try:
    from openpilot.cereal import messaging
    from openpilot.cereal.services import SERVICE_LIST
  except ModuleNotFoundError as error:
    if error.name != "openpilot.cereal":
      raise
    from cereal import messaging
    from cereal.services import SERVICE_LIST
  supported = [name for name in SERVICES if name in SERVICE_LIST]
  if not any(name in supported for name in ("carState", "gpsLocation", "gpsLocationExternal")):
    raise ValueError("This openpilot build exposes no supported motion data service")
  poll = next((name for name in ("deviceMotion", "carState") if name in supported), None)
  sm = messaging.SubMaster(supported, poll=poll)
  calibrator = to_pose = None
  if "deviceMotion" in supported and "extrinsicsCalibration" in supported:
    try:
      helpers = import_module("openpilot.selfdrive.locationd.helpers")
    except ModuleNotFoundError as error:
      if error.name not in ("openpilot.selfdrive.locationd", "openpilot.selfdrive.locationd.helpers"):
        raise
    else:
      pose_type = getattr(helpers, "Pose", None)
      transform = getattr(pose_type, "from_device_motion", None)
      factory = getattr(helpers, "PoseCalibrator", None)
      if callable(transform) and callable(factory):
        calibrator, to_pose = factory(), transform
  return sm, calibrator, to_pose


def main():
  from openpilot.common.swaglog import cloudlog

  os.nice(10)
  while True:
    try:
      DB_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      if shutil.disk_usage(DB_PATH.parent).free < FREE_RESERVE:
        raise OSError("route recorder disk reserve reached")
      with TripStore() as store:
        capture(*create_source(), store)
    except (OSError, sqlite3.Error) as error:
      cloudlog.warning("World trail capture paused: %s", error)
      time.sleep(30)


if __name__ == "__main__":
  main()
