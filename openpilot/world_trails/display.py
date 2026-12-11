"""Local, read-only data shared between the comma four settings and road view."""

import ipaddress
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

TRAIL_SNAPSHOT = Path("/dev/shm/wf-comma-trail.json")
PAIR_SNAPSHOT = Path("/dev/shm/wf-comma-pair.json")


def trail_fault_label(faults: frozenset[str]) -> str:
  if "worldtraild" in faults:
    return "Recording interrupted"
  if "worldtrailwifi" in faults:
    return "Trail Wi-Fi offline" if "worldtrailphone" not in faults else "Wi-Fi and phone offline"
  if "worldtrailphone" in faults:
    return "Trail server offline"
  return ""


def _read_snapshot(path: Path, max_bytes: int) -> dict:
  # Both producers use atomic rename. Never block the UI on a special file.
  try:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as file:
      metadata = os.fstat(file.fileno())
      if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > max_bytes:
        return {}
      raw = file.read(max_bytes + 1)
      if len(raw) > max_bytes:
        return {}
      result = json.loads(raw)
    return result if isinstance(result, dict) else {}
  except (OSError, ValueError, RecursionError):
    return {}


def phone_pairing(now_ms: int, path: Path = PAIR_SNAPSHOT) -> str | None:
  data = _read_snapshot(path, 1024)
  refreshed, pid = data.get("updatedMonoMs"), data.get("pid")
  code, origin = data.get("code"), data.get("origin")
  if type(refreshed) is not int or not 0 <= now_ms - refreshed <= 10_000 or type(pid) is not int or not 0 < pid < 2**31:
    return None
  if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}", code):
    return None
  match = re.fullmatch(r"http://([0-9.]+):12783", origin) if isinstance(origin, str) else None
  if not match:
    return None
  try:
    addr = ipaddress.IPv4Address(match[1])
    if not addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
      return None
    os.kill(pid, 0)
  except (ValueError, OSError):
    return None
  return f"{origin}\nCode {code}"


Point = tuple[float, float]


@dataclass(frozen=True)
class RoadLines:
  flags: list[str]
  path: list[Point]
  lanes: list[list[Point]]


def _project(forward_mm: float, right_mm: float, up_mm: float) -> Point:
  # Oblique orthographic view, in metres. Positive right goes right on screen.
  return right_mm / 1000, -(0.8 * forward_mm + 0.6 * up_mm) / 1000


def _bounded_int(value: int) -> int:
  if type(value) is not int or abs(value) > 2**53 - 1:
    raise ValueError("invalid local coordinate")
  return value


def _preview_line(points: list) -> list[Point]:
  if not isinstance(points, list) or len(points) > 64:
    raise ValueError("invalid preview line length")
  line = []
  for point in points:
    if not isinstance(point, list) or len(point) != 3:
      raise ValueError("invalid preview point")
    line.append(_project(*(_bounded_int(value) for value in point)))
  return line


def road_lines(now_ms: int, started_ms: int, path: Path = TRAIL_SNAPSHOT) -> RoadLines | None:
  data = _read_snapshot(path, 64 * 1024)
  stamp = data.get("monoMs")
  samples = data.get("samples")
  if type(stamp) is not int or stamp < started_ms or not 0 <= now_ms - stamp <= 1500:
    return None
  if not isinstance(samples, list) or not 1 <= len(samples) <= 128:
    return None
  try:
    current = samples[-1]
    for key in ("xMm", "yMm", "zMm", "yawMrad"):
      _bounded_int(current[key])
    signals = current.get("telemetry", {})
    flags = []
    if signals.get("gasPressed") is True:
      flags.append("Gas pedal")
    if signals.get("brakePressed") is True:
      flags.append("Brake pedal")
    command = signals.get("commandAccelMmps2")
    if type(command) is int and abs(command) <= 100000 and command != 0:
      flags.append("Accel request" if command > 0 else "Decel request")
    speed = signals.get("speedMmps")
    if type(speed) is int and -150000 <= speed < 0:
      flags.append("Reversing")
    preview = data.get("preview") or {}
    lanes = preview.get("lanes", [])
    if not isinstance(lanes, list) or len(lanes) > 4:
      return None
    return RoadLines(flags, _preview_line(preview.get("path", [])), [_preview_line(line) for line in lanes])
  except (AttributeError, KeyError, TypeError, ValueError):
    return None


def settings_parked(ui) -> bool:
  # An ignition-off bench has no CAN stream. With ignition on, a traffic stop,
  # neutral gear or a missing/stale signal must not unlock setup.
  if not ui.started and not ui.ignition:
    return True
  sm = ui.sm
  if not (sm.alive["carState"] and sm.valid["carState"] and sm.alive["carControl"] and sm.valid["carControl"]):
    return False
  now = time.monotonic()
  if any(not 0 <= now - sm.recv_time[service] <= 0.25 for service in ("carState", "carControl")):
    return False
  car, control = sm["carState"], sm["carControl"]
  return (car.canValid and not car.canTimeout and car.standstill and str(car.gearShifter) == "park"
          and abs(car.vEgo) < 0.05 and not control.enabled and not control.latActive and not control.longActive)
