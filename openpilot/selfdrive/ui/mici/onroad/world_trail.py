import time

import pyray as rl
from openpilot.world_trails.display import RoadLines, road_lines


class WorldTrailView:
  """Draw the same local motion that the phone receives behind the existing HUD."""

  def __init__(self):
    self._next_read_ms = 0
    self._started_ms = -1
    self._lines: RoadLines | None = None

  def draw(self, rect: rl.Rectangle, started_time: float) -> bool:
    now = time.monotonic_ns() // 1_000_000
    started_ms = int(started_time * 1000)
    if now >= self._next_read_ms or started_ms != self._started_ms:
      self._lines = road_lines(now, started_ms)
      self._started_ms = started_ms
      self._next_read_ms = now + 250
    if self._lines is None:
      return False

    origin_x, origin_y = rect.x + rect.width * 0.52, rect.y + rect.height * 0.59
    scale = rect.height / 46.0

    def draw_line(line, color, width):
      previous = None
      for right, depth in line:
        # The viewport is clipped; avoid unbounded coordinates at the graphics API.
        current = rl.Vector2(origin_x + right * scale, origin_y + depth * scale) if abs(right) < 250 and abs(depth) < 250 else None
        if previous is not None and current is not None:
          rl.draw_line_ex(previous, current, width, color)
        previous = current

    rl.draw_rectangle_rec(rect, rl.Color(14, 20, 29, 255))
    for lane in self._lines.lanes:
      draw_line(lane, rl.Color(139, 153, 167, 255), 2)
    draw_line(self._lines.path, rl.Color(157, 200, 233, 255), 3)
    draw_line(self._lines.trail, rl.Color(54, 209, 192, 255), 4)
    rl.draw_circle_v(rl.Vector2(origin_x, origin_y), 6, rl.WHITE)
    return True
