import json
import math
import os
from pathlib import Path
import tempfile
import unittest

from openpilot.world_trails.display import phone_pairing, road_lines


def sample(x=0, y=0, z=0, yaw=0):
  return {"xMm": x, "yMm": y, "zMm": z, "yawMrad": yaw, "tMs": 0}


class TestNativeTrail(unittest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    self.file = Path(directory.name) / "hud.json"

  def write(self, **fields):
    self.file.write_text(json.dumps(fields))

  def test_trail_and_current_model_share_vehicle_frame(self):
    # Last pose faces right of the initial heading, with the older trail behind.
    self.write(monoMs=2000, samples=[sample(), sample(y=10000, yaw=round(1000 * math.pi / 2))],
               preview={"path": [[0, 0, 0], [10000, 1000, 1000]], "lanes": [[[0, -2000, 0], [8000, -2000, 0]]]})
    result = road_lines(2050, 1000, self.file)
    self.assertAlmostEqual(result.trail[0][0], 0, delta=0.01)
    self.assertAlmostEqual(result.trail[0][1], 8, delta=0.01)
    self.assertEqual(result.trail[-1], (0, 0))
    self.assertEqual(result.path[-1], (1, -8.6))
    self.assertEqual(result.lanes[0][-1], (-2, -6.4))

  def test_missing_model_still_displays_measured_motion(self):
    self.write(monoMs=2000, samples=[sample(x=3)])
    result = road_lines(2001, 1000, self.file)
    self.assertEqual(result.path, [])
    self.assertEqual(result.trail, [(0, 0)])

  def test_fallback_on_wrong_trip_age_invalid_shape_or_file(self):
    self.assertIsNone(road_lines(2000, 1000, self.file))
    self.write(monoMs=1000, samples=[sample()])
    for now, started in [(2000, 1001), (999, 0), (2501, 0)]:
      self.assertIsNone(road_lines(now, started, self.file))
    for malformed in ([], [sample(y="NaN")], [sample()] * 129):
      self.write(monoMs=1000, samples=malformed)
      self.assertIsNone(road_lines(1000, 0, self.file))
    self.file.write_bytes(b"x" * 100_000)
    self.assertIsNone(road_lines(2000, 0, self.file))
    self.file.unlink()
    os.mkfifo(self.file)
    self.assertIsNone(road_lines(1000, 0, self.file))

  def test_pairing_only_from_live_local_wifi_endpoint(self):
    state = dict(origin="http://192.168.43.10:12783", code="ABCD-EF23-JK67", pid=os.getpid(), updatedMonoMs=1000)
    self.write(**state)
    self.assertEqual(phone_pairing(1100, self.file), "http://192.168.43.10:12783\nCode ABCD-EF23-JK67")
    self.assertIsNone(phone_pairing(11_001, self.file))
    for field, value in (("origin", "https://backupstrats.com"), ("code", ""), ("pid", -1)):
      self.write(**(state | {field: value}))
      self.assertIsNone(phone_pairing(1100, self.file))

if __name__ == "__main__":
  unittest.main()
