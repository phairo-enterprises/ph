"""Project valid, time-aligned sensor observations onto the local game route."""
import math

NS_PER_MS = 1_000_000
MM_LIMIT = 2_147_483_647
GPS_SERVICES = ("gpsLocationExternal", "gpsLocation")


def available(sm, service):
  return (sm.valid.get(service, False) and sm.alive.get(service, False)
          and sm.logMonoTime.get(service, 0) > 0)


def fresh(sm, name, stamp, max_age_ms=250):
  return available(sm, name) and abs(stamp - sm.logMonoTime[name]) <= max_age_ms * NS_PER_MS


def between(value, low, high):
  return isinstance(value, (float, int)) and math.isfinite(value) and low <= value <= high


def optional_signals(sm, stamp):
  result = {}
  if fresh(sm, "carControl", stamp):
    command = sm["carControl"]
    accel = command.actuators.accel
    if command.enabled and command.longActive and between(accel, -100, 100):
      result["commandAccelMmps2"] = round(accel * 1000)
  if fresh(sm, "modelV2", stamp):
    action = getattr(sm["modelV2"], "action", None)
    if action is not None:
      result["modelShouldStop"] = bool(action.shouldStop)
  if fresh(sm, "longitudinalPlan", stamp):
    result["planShouldStop"] = bool(sm["longitudinalPlan"].shouldStop)
  if fresh(sm, "radarState", stamp):
    result["leads"] = []
    state = sm["radarState"]
    for lead in (state.leadOne, state.leadTwo):
      present = getattr(lead, "present", None)
      if present is None:
        present = getattr(lead, "status", False)
      if (present and between(lead.dRel, 0, 2000)
          and between(lead.yRel, -1000, 1000) and between(lead.vRel, -200, 200)):
        result["leads"].append({"rangeMm": round(1000 * lead.dRel), "lateralLeftMm": round(1000 * lead.yRel),
                                "relativeSpeedMmps": round(1000 * lead.vRel), "radarMatched": bool(lead.radar)})
  return result


def ecef(lat, lon, altitude):
  # WGS84 geodetic to Earth-centered Earth-fixed metres.
  s, c = math.sin(lat), math.cos(lat)
  e2 = 6.6943799901413165e-3
  prime = 6378137 / math.sqrt(1 - e2 * s * s)
  return ((prime + altitude) * c * math.cos(lon), (prime + altitude) * c * math.sin(lon),
          (prime * (1 - e2) + altitude) * s)


class GnssTrack:
  def __init__(self):
    self.origin = None
    self.height_origin = None

  def read(self, sm, stamp):
    for service in GPS_SERVICES:
      if not fresh(sm, service, stamp, 1500):
        continue
      fix = sm[service]
      if not (fix.hasFix and between(fix.latitude, -90, 90) and between(fix.longitude, -180, 180)):
        continue
      lat, lon = math.radians(fix.latitude), math.radians(fix.longitude)
      # Horizontal coordinates use the ellipsoid surface. A 2-D fix can be
      # retained even when the receiver has no usable height.
      xyz = ecef(lat, lon, 0)
      if self.origin is None:
        self.origin = (lat, lon, xyz)
      a, b, base = self.origin
      dx, dy, dz = (u - v for u, v in zip(xyz, base))
      north = -math.sin(a) * math.cos(b) * dx - math.sin(a) * math.sin(b) * dy + math.cos(a) * dz
      east = -math.sin(b) * dx + math.cos(b) * dy
      point = dict(northMm=round(north * 1000), eastMm=round(east * 1000))
      if between(fix.altitude, -12000, 100000):
        if self.height_origin is None:
          self.height_origin = fix.altitude
        point["altitudeDeltaMm"] = round((fix.altitude - self.height_origin) * 1000)
      if any(abs(v) > MM_LIMIT for v in point.values()):
        continue
      point["source"] = service
      # The modem's qcomdiag publisher places VDOP in verticalAccuracy. Only the
      # external u-blox publisher supplies metre-valued vertical accuracy here.
      if service == "gpsLocationExternal" and str(getattr(fix, "source", "")) == "ublox":
        for name in ("horizontalAccuracy", "verticalAccuracy"):
          value = getattr(fix, name, None)
          if name == "verticalAccuracy" and "altitudeDeltaMm" not in point:
            continue
          if between(value, 0.001, 10000):
            point[name + "Mm"] = round(value * 1000)
      # Course over ground has no useful direction at rest. It is not body yaw
      # (notably, a reversing vehicle's course and body heading oppose).
      return sm.logMonoTime[service], point
    return None
