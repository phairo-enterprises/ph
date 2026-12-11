"""Read the current route from the recorder's bounded memory window."""
import re
import time

from openpilot.world_trails.display import TRAIL_SNAPSHOT, _read_snapshot
from openpilot.world_trails.storage import SAMPLE_KEYS

TRIP_ID = re.compile(r"^[a-f0-9]{32}$")
LIVE_WINDOW = 32
MAX_AGE_MS = 1500


def fresh_frame(path=TRAIL_SNAPSHOT):
  data = _read_snapshot(path, 128_000)
  stamp, samples = data.get("monoMs"), data.get("samples")
  trip, segment = data.get("trip"), data.get("segment")
  if (type(stamp) is not int or not 0 <= time.monotonic_ns() // 1_000_000 - stamp <= MAX_AGE_MS or
      not isinstance(trip, str) or not TRIP_ID.fullmatch(trip) or type(segment) is not int or segment < 0 or
      not isinstance(samples, list) or not 1 <= len(samples) <= 64 or not isinstance(samples[-1], dict)):
    return None
  return data


def live_reply(query, path=TRAIL_SNAPSHOT):
  keys = query.keys() - {"details"}
  if (keys and keys != {"trip", "segment", "next"}) or any(len(v) != 1 for v in query.values()):
    raise ValueError("Invalid live cursor")
  details = query.get("details", ["0"])[0]
  if details not in ("0", "1"):
    raise ValueError("Invalid telemetry detail")
  trip = None
  if keys:
    trip = query["trip"][0]
    if not TRIP_ID.fullmatch(trip) or any(not re.fullmatch(r"[0-9]{1,10}", query[k][0]) for k in ("segment", "next")):
      raise ValueError("Invalid live cursor")
  state: dict[str, object] = {"schema": "wf.comma.live.v1", "state": "waiting"}
  frame = fresh_frame(path)
  if not frame:
    return state
  samples, end = frame["samples"], frame.get("next")
  if type(end) is not int or end < len(samples):
    return state
  same = trip == frame["trip"] and int(query["segment"][0]) == frame["segment"]
  offset = int(query["next"][0]) if same else end - 1
  reset = not same or not max(end - min(len(samples), LIVE_WINDOW), 0) <= offset <= end
  if reset:
    offset = end - 1
  state.update(state="live", next=end, reset=reset)
  if offset == end:
    return state
  try:
    rows = [{k: row[k] for k in SAMPLE_KEYS} for row in samples[offset-end:]]
  except (KeyError, TypeError):
    return {"schema": "wf.comma.live.v1", "state": "waiting"}
  if details == "1":
    telemetry = samples[-1].get("telemetry")
    if isinstance(telemetry, dict):
      rows[-1]["telemetry"] = {key: val for key, val in telemetry.items() if key != "preview"}
    if frame.get("preview"):
      state["preview"] = frame["preview"]
  state["chunk"] = {"schema": "wf.comma.trail.v1", "trip": frame["trip"], "segment": frame["segment"],
                    "start": offset, "samples": rows}
  return state
