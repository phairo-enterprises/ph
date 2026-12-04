"""GPS-free odometry. Sensor-space floating point ends at the millimetre route boundary."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Motion:
  mono_ms: int
  yaw: float
  pitch: float
  signed_speed: float


class Breadcrumbs:
  def __init__(self):
    self.first_ms = None
    self.previous = None
    self.segment = -1
    self.last_sample_ms = 0

  def gap(self):
    self.previous = None

  def accept(self, measurement):
    t = measurement.mono_ms
    if self.first_ms is None:
      self.first_ms = t
    if self.previous is not None and t == self.previous.mono_ms:
      return None
    if self.previous is not None and t < self.previous.mono_ms:
      self.gap()
    if t < self.first_ms:
      return None
    new_segment = self.previous is None or t - self.previous.mono_ms > 500
    if new_segment:
      self.segment += 1
      self.origin_yaw = measurement.yaw
      self.xyz = (0., 0., 0.)
    yaw = math.remainder(measurement.yaw - self.origin_yaw, math.tau)
    horizontal = measurement.signed_speed * math.cos(measurement.pitch)
    velocity = (horizontal * math.cos(yaw), horizontal * math.sin(yaw), measurement.signed_speed * math.sin(measurement.pitch))
    if not new_segment:
      dt = (t - self.previous.mono_ms) * 0.001
      self.xyz = tuple(x + (a + b) * 0.5 * dt for x, a, b in zip(self.xyz, self.velocity, velocity, strict=True))
      if any(abs(axis) > 2_147_483 for axis in self.xyz):
        # Keep every exported coordinate representable as signed 32-bit millimetres.
        self.gap()
        return self.accept(measurement)
    self.previous = measurement
    self.velocity = velocity
    if not new_segment and t - self.last_sample_ms < 250:
      return None
    self.last_sample_ms = t
    x, y, z = (round(axis * 1000) for axis in self.xyz)
    return {"tMs": t - self.first_ms, "xMm": x, "yMm": y, "zMm": z, "yawMrad": round(yaw * 1000)}


def signed_speed(car):
  if not car.canValid or car.canTimeout or not math.isfinite(car.vEgo) or abs(car.vEgo) > 150:
    return None
  if car.standstill:
    return 0.
  gear = str(car.gearShifter)
  if gear == "reverse":
    return -abs(car.vEgo)
  if gear in ("drive", "sport", "low", "eco", "manumatic", "brake"):
    return abs(car.vEgo)
  return None


def telemetry(car, measurement):
  result = {"speedMmps": round(measurement.signed_speed * 1000), "pitchMrad": round(measurement.pitch * 1000),
            "standstill": bool(car.standstill), "gear": str(car.gearShifter),
            "brakePressed": bool(car.brakePressed), "gasPressed": bool(car.gasPressed)}
  for key, value, bound in (("steeringMdeg", car.steeringAngleDeg, 2000), ("accelMmps2", car.aEgo, 100)):
    if math.isfinite(value) and abs(value) <= bound:
      result[key] = round(value * 1000)
  return result


def model_preview(model, max_points=64):
  # Model paths are predicted vehicle-relative geometry. Keep them outside the measured archive.
  def points(line):
    if len(line.x) != len(line.y) or len(line.x) != len(line.z) or not 2 <= len(line.x) <= 64:
      return []
    result = []
    for x, y, z in zip(line.x, line.y, line.z, strict=True):
      if not all(math.isfinite(v) and abs(v) <= 1_000 for v in (x, y, z)):
        return []
      result.append([round(x * 1000), round(y * 1000), -round(z * 1000)])
    if len(result) > max_points:
      indices = (round(i * (len(result) - 1) / (max_points - 1)) for i in range(max_points))
      return [result[i] for i in indices]
    return result
  lanes = []
  for line, probability in zip(model.laneLines, model.laneLineProbs):
    if len(lanes) >= 4:
      break
    if math.isfinite(probability) and probability >= 0.5:
      line_points = points(line)
      if line_points:
        lanes.append(line_points)
  preview = {"path": points(model.position), "lanes": lanes}
  edges = []
  # The stock on-road renderer fades a road edge to zero at a standard
  # deviation of one metre. Keep its visible model geometry in the same frame.
  for line, std in zip(getattr(model, "roadEdges", ()), getattr(model, "roadEdgeStds", ())):
    if len(edges) == 2:
      break
    if math.isfinite(std) and 0 <= std < 1:
      edge = points(line)
      if edge:
        edges.append(edge)
  if edges:
    preview["edges"] = edges
  return preview
