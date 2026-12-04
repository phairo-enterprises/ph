import json
import sys
import unittest
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch

from .capture_state import CaptureState
from .test_capture import car
from .signals import NS_PER_MS
from .recorder import create_source


class Stream(dict):
  def __init__(self):
    super().__init__()
    self.updated, self.alive, self.valid, self.logMonoTime = {}, {}, {}, {}

  def send(self, ms, **services):
    self.updated = dict.fromkeys(self, False)
    for name, data in services.items():
      self[name] = data
      self.updated[name] = self.alive[name] = self.valid[name] = True
      self.logMonoTime[name] = ms * NS_PER_MS


def fix(h, lat=33., lon=-117., source="ublox"):
  return NS(hasFix=True, latitude=lat, longitude=lon, altitude=h, verticalAccuracy=3.4,
            horizontalAccuracy=1.5, source=source)


class CarInputTests(unittest.TestCase):
  def setUp(self):
    self.stream = Stream()
    self.capture = CaptureState()
    self.real = NS(brand="honda", carFingerprint="HONDA_ACCORD_11G", wheelbase=2.83, steerRatio=16.)

  def row(self, ms, **services):
    self.stream.send(ms, **services)
    return self.capture.read(self.stream, None, None)

  def test_mock_no_gnss_is_unknown_then_independent_gnss_works(self):
    mock = NS(brand="mock", carFingerprint="MOCK", wheelbase=2.83, steerRatio=16.)
    self.assertIsNone(self.row(1000, carState=car(standstill=True), carParams=mock))
    self.assertIsNone(self.row(1100, gpsLocationExternal=NS(hasFix=False)))
    segment, origin, _ = self.row(1200, gpsLocationExternal=fix(100))
    self.assertEqual(segment, 0)
    self.assertEqual(origin["telemetry"]["poseSource"], "gnss")
    self.assertNotIn("speedMmps", origin["telemetry"])
    self.assertFalse(origin["telemetry"]["headingKnown"])
    _, up, _ = self.row(2200, gpsLocationExternal=fix(106, lon=-116.9999))
    gnss = up["telemetry"]["gnss"]
    self.assertEqual((up["zMm"], gnss["altitudeDeltaMm"], gnss["tMs"]), (6000, 6000, 1000))
    self.assertTrue(9200 < up["yMm"] < 9500)
    self.assertEqual(gnss["verticalAccuracyMm"], 3400)
    self.assertFalse(any(key in json.dumps(up) for key in ("latitude", "longitude")))
    self.assertIsNone(self.row(2250, carState=car()))
    segment, again, _ = self.row(5000, gpsLocation=fix(109, source="qcomdiag"))
    self.assertEqual((segment, again["zMm"], again["telemetry"]["gnss"]["altitudeDeltaMm"]), (1, 0, 9000))
    self.assertNotIn("verticalAccuracyMm", again["telemetry"]["gnss"])

  def test_signed_wheel_model_bounded_gap_and_relative_heading(self):
    _, start, _ = self.row(1000, carState=car(gearShifter="reverse"), carParams=self.real)
    self.assertEqual(start["telemetry"]["speedMmps"], -10000)
    self.assertEqual(start["telemetry"]["steerRatioMilli"], 16000)
    _, moving, _ = self.row(1250, carState=car(gearShifter="reverse"))
    self.assertLess(moving["xMm"], -2400)
    self.assertLess(moving["yawMrad"], 0)
    self.assertNotIn("pitchMrad", moving["telemetry"])
    segment, stopped, _ = self.row(2500, carState=car(standstill=True))
    self.assertEqual((segment, stopped["xMm"], stopped["telemetry"]["speedMmps"]), (1, 0, 0))
    self.assertIsNone(self.row(3000, carState=car(canValid=False)))

  def test_partial_gnss_fix_and_missing_height_hold(self):
    _, initial, _ = self.row(1000, gpsLocationExternal=fix(float("nan")))
    self.assertFalse(initial["telemetry"]["verticalKnown"])
    self.assertNotIn("altitudeDeltaMm", initial["telemetry"]["gnss"])
    self.row(2000, gpsLocationExternal=fix(52))
    _, higher, _ = self.row(3000, gpsLocationExternal=fix(55))
    self.assertEqual(higher["zMm"], 3000)
    _, flat, _ = self.row(4000, gpsLocationExternal=fix(float("inf")))
    self.assertEqual(flat["zMm"], 3000)
    self.assertFalse(flat["telemetry"]["verticalKnown"])
    self.assertNotIn("verticalAccuracyMm", flat["telemetry"]["gnss"])

  def test_labels_separate_lead_distance_and_planner_stop(self):
    lead = NS(present=True, radar=False, dRel=12.5, yRel=-.4, vRel=-2.)
    state = NS(leadOne=lead, leadTwo=NS(present=False))
    edge = NS(x=[1., 2.], y=[4., 4.], z=[1., 1.])
    model = NS(position=edge, laneLines=[], laneLineProbs=[], roadEdges=[edge, edge], roadEdgeStds=[.4, 1.3])
    _, sample, preview = self.row(1000, carParams=self.real, carState=car(), radarState=state, modelV2=model,
                                  longitudinalPlan=NS(shouldStop=True))
    for geometry in (preview, sample["telemetry"]["preview"]):
      self.assertEqual(geometry["edges"], [[[1000, 4000, -1000], [2000, 4000, -1000]]])
      self.assertEqual(geometry["leads"], sample["telemetry"]["leads"])
    self.assertEqual(sample["telemetry"]["leads"], [
      {"rangeMm": 12500, "lateralLeftMm": -400, "relativeSpeedMmps": -2000, "radarMatched": False}])
    self.assertIs(sample["telemetry"]["planShouldStop"], True)
    _, later, _ = self.row(1400, carState=car())
    self.assertNotIn("leads", later["telemetry"])
    self.assertNotIn("planShouldStop", later["telemetry"])

  def test_older_stock_import_and_missing_optional_pose_reader(self):
    cereal = ModuleType("cereal")
    cereal.__path__ = []
    cereal.messaging = NS(SubMaster=lambda names, poll: (set(names), poll))
    services = ModuleType("cereal.services")
    services.SERVICE_LIST = {"gpsLocation", "carState", "carParams"}
    with patch.dict(sys.modules, {"openpilot.cereal": None, "cereal": cereal, "cereal.services": services}):
      sm, calibrator, transform = create_source()
      self.assertEqual(sm, (services.SERVICE_LIST, "carState"))
      self.assertEqual((calibrator, transform), (None, None))
      services.SERVICE_LIST.update(("deviceMotion", "extrinsicsCalibration"))
      with patch("openpilot.world_trails.recorder.import_module", return_value=NS(Pose=NS())):
        sm, calibrator, transform = create_source()
      self.assertEqual(sm, (services.SERVICE_LIST, "deviceMotion"))
      self.assertEqual((calibrator, transform), (None, None))
