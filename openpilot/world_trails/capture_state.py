"""Shared streaming and rlog adapter. Each input timestamp belongs to the device clock."""
import math

from .motion import Breadcrumbs, Motion, model_preview, signed_speed, telemetry
from .signals import GPS_SERVICES, NS_PER_MS, GnssTrack, between, fresh, optional_signals

SERVICES = ("carParams", "carState", "deviceMotion", "extrinsicsCalibration", "carControl", "modelV2",
            "radarState", "longitudinalPlan", *GPS_SERVICES)


def car_observation(sm, now):
  if not sm.valid.get("carParams") or not fresh(sm, "carState", now):
    return None
  params = sm["carParams"]
  brand = str(getattr(params, "brand", "") or getattr(params, "carName", "")).lower()
  fingerprint = str(getattr(params, "carFingerprint", "")).lower()
  if brand in ("", "mock", "unknown") or fingerprint in ("", "mock", "unknown"):
    return None
  car = sm["carState"]
  speed = signed_speed(car)
  if speed is None:
    return None
  geometry = {}
  if between(params.wheelbase, .5, 20) and between(params.steerRatio, 1, 100):
    geometry = {"wheelbaseMm": round(params.wheelbase * 1000), "steerRatioMilli": round(params.steerRatio * 1000)}
  return car, speed, geometry


class CaptureState:
  def __init__(self):
    self.first_ms = None
    self.segment = -1
    self.path = Breadcrumbs()
    self.gps = GnssTrack()
    self.kind = None
    self.last_stamp = -1
    self.last_preview = None
    self.last_receiver = None
    self.last_sample = None

  def gap(self):
    self.kind = None
    self.last_sample = None
    self.path.gap()

  def read(self, sm, calibrator, to_pose):
    if calibrator is not None and sm.updated.get("extrinsicsCalibration"):
      extrinsics = sm["extrinsicsCalibration"]
      if sm.valid.get("extrinsicsCalibration") and len(extrinsics.rpyCalib) == 3 and all(map(math.isfinite, extrinsics.rpyCalib)):
        calibrator.feed_extrinsics_calibration(extrinsics)
      else:
        calibrator.calib_valid = False

    now = max((sm.logMonoTime.get(name, 0) for name in SERVICES), default=0)
    car = car_observation(sm, now)
    fix = self.gps.read(sm, now)
    orientation = None
    if car and calibrator is not None and calibrator.calib_valid and fresh(sm, "deviceMotion", now):
      motion = sm["deviceMotion"]
      if (motion.inputsOK and motion.sensorsOK and motion.posenetOK and motion.orientationNED.valid and motion.timestamp > 0
          and abs(motion.timestamp - sm.logMonoTime["carState"]) <= 250 * NS_PER_MS):
        _, pitch, yaw = calibrator.build_calibrated_pose(to_pose(motion)).orientation.xyz
        if math.isfinite(yaw) and math.isfinite(pitch):
          orientation = (motion.timestamp, yaw, pitch)
    if orientation is not None:
      stamp, yaw, pitch = orientation
      kind = "calibratedMotion"
    elif car and car[2] and between(car[0].steeringAngleDeg, -2000, 2000):
      stamp = sm.logMonoTime["carState"]
      kind = "wheelModel"
    elif fix:
      stamp = fix[0]
      kind = "gnss"
    else:
      if (now - self.last_stamp > 500 * NS_PER_MS
          or (self.kind == "calibratedMotion" and sm.updated.get("deviceMotion"))):
        self.gap()
      return None
    if stamp <= self.last_stamp:
      return None
    # A change in reference frame or missing measurements starts a new segment.
    horizon = 2500 if kind == "gnss" else 500
    reset = (kind != self.kind or stamp - self.last_stamp > horizon * NS_PER_MS
             or (kind == "gnss" and self.last_receiver != fix[1]["source"]))
    if reset:
      self.gap()
      self.segment += 1
      self.kind = kind
    stamp_ms = stamp // NS_PER_MS
    if self.first_ms is None:
      self.first_ms = min(stamp, fix[0] if fix else stamp) // NS_PER_MS
    if kind == "gnss":
      point = fix[1]
      xy = (point["northMm"], point["eastMm"])
      height = point.get("altitudeDeltaMm")
      if reset:
        self.gps_origin = xy
        self.gps_height_origin = height
        self.gps_z = 0
      if height is not None:
        if self.gps_height_origin is None:
          self.gps_height_origin = height
        self.gps_z = height - self.gps_height_origin
      self.last_receiver = point["source"]
      x, y = (a - b for a, b in zip(xy, self.gps_origin))
      z = self.gps_z
      if any(abs(v) > 2_147_483_647 for v in (x, y, z)):
        self.gap()
        return None
      sample = {"xMm": x, "yMm": y, "zMm": z, "yawMrad": 0}
      controls = {"headingKnown": False, "verticalKnown": height is not None}
      if car:
        controls.update(telemetry(car[0], Motion(stamp_ms, 0, 0, car[1])))
        controls.pop("pitchMrad")
    else:
      car_state, speed, geometry = car
      if kind == "wheelModel":
        # Openpilot steering is left-positive; route yaw is clockwise from X.
        road_angle = math.radians(car_state.steeringAngleDeg) / (geometry["steerRatioMilli"] / 1000)
        if abs(road_angle) >= math.pi / 2:
          self.gap()
          return None
        rate = -speed * math.tan(road_angle) / (geometry["wheelbaseMm"] / 1000)
        if reset:
          yaw = 0.
        else:
          yaw = self.wheel_yaw + (self.wheel_rate + rate) * .5 * ((stamp - self.last_stamp) * 1e-9)
        self.wheel_yaw, self.wheel_rate = yaw, rate
        pitch = 0.
      observation = Motion(stamp_ms, yaw, pitch, speed)
      previous_path_segment = self.path.segment
      sample = self.path.accept(observation)
      if not reset and self.path.segment != previous_path_segment:
        self.segment += 1
        self.last_sample = None
      controls = telemetry(car_state, observation) if sample is not None else {}
      if kind == "wheelModel":
        controls.pop("pitchMrad", None)
      controls.update(geometry)
    self.last_stamp = stamp
    if sample is None or (kind == "gnss" and not reset and self.last_sample is not None and stamp - self.last_sample < 250 * NS_PER_MS):
      return None
    self.last_sample = stamp
    controls["poseSource"] = kind
    sample["tMs"] = stamp_ms - self.first_ms
    if fix and 0 <= stamp - fix[0] <= 1500 * NS_PER_MS and fix[0] // NS_PER_MS >= self.first_ms:
      controls["gnss"] = {**fix[1], "tMs": fix[0] // NS_PER_MS - self.first_ms}
    controls.update(optional_signals(sm, stamp))
    preview = None
    if fresh(sm, "modelV2", stamp):
      preview = model_preview(sm["modelV2"])
      if "leads" in controls:
        preview["leads"] = controls["leads"]
      if self.last_preview is None or stamp - self.last_preview >= 1000 * NS_PER_MS:
        controls["preview"] = model_preview(sm["modelV2"], max_points=16)
        if "leads" in controls:
          controls["preview"]["leads"] = controls["leads"]
        self.last_preview = stamp
    sample["telemetry"] = controls
    return self.segment, sample, preview
