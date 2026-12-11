import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from openpilot.world_trails.display import phone_pairing, road_lines, settings_parked


def sample(x=0, y=0, z=0, yaw=0):
  return {"xMm": x, "yMm": y, "zMm": z, "yawMrad": yaw, "tMs": 0}


class TestNativeTrail(unittest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    self.file = Path(directory.name) / "hud.json"

  def write(self, **fields):
    self.file.write_text(json.dumps(fields))

  def test_optional_model_and_active_flags(self):
    current = sample()
    current["telemetry"] = {"gasPressed": True, "brakePressed": False, "speedMmps": -1000,
                            "accelMmps2": 999, "commandAccelMmps2": -80}
    self.write(monoMs=2000, samples=[current],
               preview={"path": [[0, 0, 0], [10000, 1000, 1000]], "lanes": [[[0, -2000, 0], [8000, -2000, 0]]]})
    result = road_lines(2050, 1000, self.file)
    assert result is not None
    self.assertEqual(result.flags, ["Gas pedal", "Decel request", "Reversing"])
    self.assertEqual(result.path[-1], (1, -8.6))
    self.assertEqual(result.lanes[0][-1], (-2, -6.4))

  def test_quiet_ball_when_idle_and_no_inferred_commands(self):
    point = sample()
    for signals, expected in [
      ({}, []), ({"gear": "reverse", "speedMmps": 0, "accelMmps2": -947}, []),
      ({"brakePressed": True, "commandAccelMmps2": 25}, ["Brake pedal", "Accel request"]),
      ({"brakePressed": 1, "gasPressed": "true", "commandAccelMmps2": None}, []),
    ]:
      point["telemetry"] = signals
      self.write(monoMs=2000, samples=[point])
      result = road_lines(2001, 1000, self.file)
      assert result is not None
      self.assertEqual(result.path, [])
      self.assertEqual(result.flags, expected)

  def test_parked_access_with_ignition_on(self):
    class Signals(dict):
      alive: dict[str, bool]
      valid: dict[str, bool]
      recv_time: dict[str, float]
    sm = Signals(carState=NS(canValid=True, canTimeout=False, standstill=True, gearShifter="park", vEgo=0.),
                 carControl=NS(enabled=False, longActive=False, latActive=False))
    sm.alive = dict.fromkeys(sm, True)
    sm.valid = dict.fromkeys(sm, True)
    sm.recv_time = dict.fromkeys(sm, 10.)
    ui = NS(started=True, ignition=True, sm=sm)
    with patch("openpilot.world_trails.display.time.monotonic", return_value=10.):
      self.assertTrue(settings_parked(ui))
      for obj, key, value in [(sm["carState"], "gearShifter", "drive"), (sm["carState"], "canTimeout", True),
                               (sm["carState"], "vEgo", 1.), (sm["carControl"], "latActive", True)]:
        with patch.object(obj, key, value):
          self.assertFalse(settings_parked(ui))
      sm.recv_time["carControl"] = 0.
      self.assertFalse(settings_parked(ui))
    self.assertTrue(settings_parked(NS(started=False, ignition=False)))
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
    state = {"origin": "http://192.168.43.10:12783", "code": "ABCD-EF23-JK67", "pid": os.getpid(), "updatedMonoMs": 1000}
    self.write(**state)
    self.assertEqual(phone_pairing(1100, self.file), "http://192.168.43.10:12783\nCode ABCD-EF23-JK67")
    self.assertIsNone(phone_pairing(11_001, self.file))
    for field, value in (("origin", "https://backupstrats.com"), ("code", ""), ("pid", -1)):
      self.write(**(state | {field: value}))
      self.assertIsNone(phone_pairing(1100, self.file))

if __name__ == "__main__":
  unittest.main()
