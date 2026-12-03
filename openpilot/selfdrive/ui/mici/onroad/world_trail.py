import time

import pyray as rl
from openpilot.world_trails.display import RoadLines, road_lines
from openpilot.system.ui.lib.application import gui_app, FontWeight


class WorldTrailView:
  """Draw the same local motion that the phone receives behind the existing HUD."""

  def __init__(self):
    self._font = gui_app.font(FontWeight.MEDIUM)
    self._next_read_ms = 0
    self._started_ms = -1
    self._lines: RoadLines | None = None

  def draw(self, rect: rl.Rectangle, started_time: float, show_road: bool, show_flags: bool) -> None:
    now = time.monotonic_ns() // 1_000_000
    started_ms = int(started_time * 1000)
    if now >= self._next_read_ms or started_ms != self._started_ms:
      self._lines = road_lines(now, started_ms)
      self._started_ms = started_ms
      self._next_read_ms = now + 250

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
    if show_road and self._lines is not None:
      for lane in self._lines.lanes:
        draw_line(lane, rl.Color(139, 153, 167, 255), 2)
      draw_line(self._lines.path, rl.Color(157, 200, 233, 255), 3)

    center = rl.Vector2(origin_x, origin_y)
    rl.draw_circle_gradient(center, 13, rl.Color(242, 252, 255, 255), rl.Color(94, 174, 182, 255))
    label = "Waiting for motion" if self._lines is None else " · ".join(self._lines.flags) if show_flags else ""
    if label:
      font_size = 19
      width = rl.measure_text_ex(self._font, label, font_size, 0).x
      rl.draw_text_ex(self._font, label, rl.Vector2(origin_x - width / 2, origin_y + 18), font_size, 0, rl.WHITE)
