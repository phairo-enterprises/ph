import json
from contextlib import closing
import math
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from openpilot.world_trails import recorder
from openpilot.world_trails.motion import Breadcrumbs, Motion, model_preview, signed_speed, telemetry
from openpilot.world_trails.storage import reader, TripStore


def car(**kwargs):
  defaults = dict(canValid=True, canTimeout=False, standstill=False, vEgo=10., gearShifter="drive",
                  steeringAngleDeg=-40.25, aEgo=1.11, brakePressed=False, gasPressed=True)
  return NS(**(defaults | kwargs))


class CaptureTests(unittest.TestCase):
  def test_relative_axes_turn_pitch_reverse_gap(self):
    path = Breadcrumbs()
    start = path.accept(Motion(5000, 2.2, 0, 2))
    self.assertEqual(start, {"tMs": 0, "xMm": 0, "yMm": 0, "zMm": 0, "yawMrad": 0})
    sample = path.accept(Motion(5500, 2.2, 0, 2))
    self.assertEqual(sample["xMm"], 1000)
    # Turn 90 degrees right through the yaw wrapping boundary; grade now rises.
    yaw = math.remainder(2.2 + math.pi/2, math.tau)
    path.accept(Motion(6000, yaw, math.pi/6, 2))
    sample = path.accept(Motion(6500, yaw, math.pi/6, 2))
    self.assertEqual((sample["xMm"], sample["yMm"], sample["zMm"], sample["yawMrad"]), (1500, 1299, 750, 1571))
    path.gap()
    base = path.accept(Motion(7000, yaw, 0, -2))
    self.assertEqual((path.segment, base["xMm"], base["yawMrad"]), (1, 0, 0))
    self.assertEqual(path.accept(Motion(7500, yaw, 0, -2))["xMm"], -1000)
    self.assertEqual(path.accept(Motion(8100, yaw, 0, -2))["xMm"], 0)
    self.assertEqual(path.segment, 2)

  def test_gates_and_telemetry(self):
    self.assertEqual(signed_speed(car(gearShifter="reverse")), -10.)
    self.assertEqual(signed_speed(car(standstill=True, gearShifter="park")), 0)
    for c in [car(gearShifter="neutral"), car(canTimeout=True), car(canValid=False), car(vEgo=float("nan")), car(vEgo=151)]:
      self.assertIsNone(signed_speed(c))
    result = telemetry(car(gearShifter="reverse"), Motion(0, 0, 0.1, -2.3))
    self.assertEqual(result, {"speedMmps": -2300, "pitchMrad": 100, "gear": "reverse", "standstill": False,
                              "gasPressed": True, "brakePressed": False, "steeringMdeg": -40250, "accelMmps2": 1110})
    self.assertNotIn("steeringMdeg", telemetry(car(steeringAngleDeg=math.inf), Motion(0, 0, 0., 0.)))

  def test_model_is_separate_frd_forecast(self):
    line = NS(x=list(range(33)), y=[0.1]*33, z=[-1.]*33)
    empty = NS(x=[1., 2.], y=[math.nan, 0.], z=[0, 0])
    model = NS(position=line, laneLines=[empty, line, line], laneLineProbs=[0.9, 0.2, 1.0])
    preview = model_preview(model, max_points=16)
    self.assertEqual(len(preview["path"]), 16)
    self.assertEqual(len(preview["lanes"]), 1)
    self.assertEqual((preview["path"][0], preview["path"][-1]), ([0, 100, 1000], [32000, 100, 1000]))

  def test_storage_restart_reader_migration_and_transaction(self):
    with tempfile.TemporaryDirectory() as tmp:
      filename = Path(tmp) / "old.sqlite3"
      with closing(sqlite3.connect(filename)) as db:
        db.executescript("""
          CREATE TABLE segments(id INTEGER PRIMARY KEY,trip TEXT,segment INTEGER,count INTEGER, UNIQUE(trip,segment));
          CREATE TABLE samples(owner INTEGER,idx INTEGER,t INTEGER,x INTEGER,y INTEGER,z INTEGER,yaw INTEGER,PRIMARY KEY(owner,idx));
          INSERT INTO segments VALUES(1,'one',0,1);
          INSERT INTO samples VALUES(1,0,0,1,2,3,4);
        """)
      old = {"tMs": 0, "xMm": 1, "yMm": 2, "zMm": 3, "yawMrad": 4}
      with reader(filename) as st:
        self.assertEqual(st.chunk("one", 0, 0)["samples"], [old])
      newer = dict(old, tMs=251, telemetry={"speedMmps": 0, "preview": {"path": [], "lanes": []}})
      with TripStore(filename) as st:
        st.append("one", 0, [newer], start=1)
        st.append("one", 0, [old, newer], start=0)
        with self.assertRaises(ValueError):
          st.append("one", 0, [dict(newer, xMm=1000)], start=1)
        with self.assertRaises(ValueError):
          st.append("bad", 0, [old, dict(newer, telemetry={"bad": math.nan})])
        st.append("two", 0, [old])
      with reader(filename) as st:
        self.assertEqual([r["trip"] for r in st.trips()], ["two", "one"])
        self.assertEqual(st.chunk("one", 0, 0)["samples"], [old, newer])
        self.assertEqual(st.chunk("one", 0, 1)["samples"], [newer])
        self.assertIsNone(st.chunk("one", 0, 2))
        with self.assertRaises(ValueError):
          st.chunk("two", 0, 0, 513)
        with self.assertRaises(sqlite3.OperationalError):
          st.append("two", 0, [old])

  def test_event_loop_to_durable_seed(self):
    ns = 1_000_000_000
    line = NS(x=[1, 2], y=[.2, .3], z=[0, -.5])
    cal = NS(rpyCalib=[0, 0, 0])
    motion = NS(timestamp=ns, inputsOK=True, sensorsOK=True, posenetOK=True, orientationNED=NS(valid=True))
    control = NS(enabled=True, longActive=True, actuators=NS(accel=-1.25))
    source = {"carControl": control, "modelV2": NS(position=line, laneLines=[line], laneLineProbs=[1.]), "carState": car(), "deviceMotion": motion,
              "extrinsicsCalibration": cal, "carParams": NS(brand="honda", carFingerprint="HONDA_ACCORD_11G",
                                                           wheelbase=0, steerRatio=0)}
    class Stream(dict):
      def __init__(self):
        super().__init__(source)
        self.count = 0
        self.updated = self.valid = self.alive = {k: True for k in source}
      def update(self, timeout):
        if self.count == 11:
          raise KeyboardInterrupt()
        motion.timestamp = ns + self.count * 250_000_000
        motion.inputsOK = self.count != 5
        self.logMonoTime = dict.fromkeys(self, motion.timestamp)
        self.valid["carControl"] = self.count != 1
        control.longActive = self.count != 2
        if self.count == 3:
          self.logMonoTime["carControl"] = motion.timestamp - 500_000_000
        self.count += 1
      def all_alive(self, keys):
        return True
      def all_valid(self, keys):
        return True
    calib = NS(calib_valid=True, feed_extrinsics_calibration=lambda _: None,
               build_calibrated_pose=lambda m: NS(orientation=NS(xyz=(0., 0., .2))))
    with tempfile.TemporaryDirectory() as tmp:
      db = Path(tmp) / "runs.db"
      hud = Path(tmp) / "hud.json"
      with patch.object(recorder, "HUD_PATH", hud), patch.object(recorder, "DB_PATH", db), TripStore(db) as st:
        with self.assertRaises(KeyboardInterrupt):
          recorder.capture(Stream(), calib, lambda m: m, st)
      self.assertFalse(hud.exists())
      with reader(db) as st:
        trip, = st.trips()
        self.assertEqual(trip["segments"], [{"segment": 0, "count": 5}, {"segment": 1, "count": 5}])
        for segment in (0, 1):
          data = st.chunk(trip["trip"], segment, 0)
          samples = data["samples"]
          self.assertEqual([s["xMm"] for s in samples], [0, 2500, 5000, 7500, 10000])
          self.assertEqual(samples[-1]["telemetry"]["speedMmps"], 10000)
          self.assertFalse(any(k in json.dumps(data) for k in ("latitude", "longitude", "image", "camera")))
        first = st.chunk(trip["trip"], 0, 0)["samples"]
        self.assertEqual(first[0]["telemetry"]["commandAccelMmps2"], -1250)
        self.assertTrue(all("commandAccelMmps2" not in x["telemetry"] for x in first[1:4]))
        self.assertEqual([s["tMs"] for s in st.chunk(trip["trip"], 0, 0)["samples"] if "preview" in s["telemetry"]], [0, 1000])


if __name__ == "__main__":
  unittest.main()
