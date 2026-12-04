"""Import a completed, local stock openpilot route through the live trail encoder."""
import argparse
import bz2
from hashlib import sha256
from heapq import merge
from itertools import groupby
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

from .capture_state import CaptureState, SERVICES
from .storage import DB_PATH, TripStore

LOG_ROOT = Path("/data/media/0/realdata")
SEGMENT = re.compile(r"(.+)--(\d+)$")


def routes(root):
  """Stock loggerd uses sibling <route>--<segment> directories and an rlog.lock."""
  found, locked = {}, set()
  for folder in root.iterdir():
    match = SEGMENT.fullmatch(folder.name)
    if not match or not folder.is_dir():
      continue
    route, index = match.groups()
    if (folder / "rlog.lock").exists():
      locked.add(route)
    for name in ("rlog.zst", "rlog.bz2"):
      path = folder / name
      if path.is_file():
        found.setdefault(route, []).append((int(index), path))
        break
  eligible = [(name, sorted(parts)) for name, parts in found.items() if name not in locked]
  return sorted(eligible, key=lambda row: row[1][-1][1].stat().st_mtime_ns, reverse=True)


def read_log(path):
  # Use the stock cereal schema directly; release devices need no desktop tools.
  try:
    from openpilot.cereal import log
  except ModuleNotFoundError as exc:
    if exc.name != "openpilot.cereal":
      raise
    from cereal import log
  if path.suffix == ".zst":
    import zstandard
    opener = zstandard.open
  else:
    opener = bz2.open
  with opener(path, "rb") as stream:
    data = stream.read()
  yield from log.Event.read_multiple_bytes(data)


def pose_helpers():
  try:
    from openpilot.selfdrive.locationd.helpers import Pose, PoseCalibrator
  except ImportError:
    return None, None
  convert = getattr(Pose, "from_device_motion", None)
  return (PoseCalibrator(), convert) if convert else (None, None)


def terminal(path, reader):
  end = None
  for msg in reader(path):
    if msg.which() == "sentinel":
      end = str(msg.sentinel.type)
  return end


def completed(root, selector, reader):
  for name, parts in routes(root):
    if selector not in (None, "latest", name):
      continue
    last = parts[-1][1]
    qlog = last.with_name("qlog" + last.suffix)
    if terminal(qlog if qlog.is_file() else last, reader) == "endOfRoute":
      yield name, parts


class LoggedMessages(dict):
  def __init__(self):
    super().__init__()
    self.updated, self.valid, self.alive, self.logMonoTime = {}, {}, {}, {}

  def receive(self, msg):
    name = msg.which()
    self.updated = {name: True}
    self[name] = getattr(msg, name)
    self.valid[name], self.alive[name] = bool(msg.valid), True
    self.logMonoTime[name] = msg.logMonoTime


def ordered(parts, reader, last_index):
  """Keep one segment pending to merge overlapping event times across rotation."""
  pending = []
  emitted = -1
  for idx, path in parts:
    selected, end = [], None
    for msg in reader(path):
      kind = msg.which()
      if kind == "sentinel":
        end = str(msg.sentinel.type)
      if kind in SERVICES:
        selected.append(msg)
    expected = "endOfRoute" if idx == last_index else "endOfSegment"
    if end != expected or (path.parent / "rlog.lock").exists():
      raise ValueError(f"Stock log is incomplete: {path.parent.name}")
    if not selected:
      continue
    selected.sort(key=lambda e: e.logMonoTime)
    earliest = selected[0].logMonoTime
    if earliest < emitted:
      raise ValueError("Stock event clocks overlap by more than one segment")
    cut = 0
    while cut < len(pending) and pending[cut].logMonoTime < earliest:
      emitted = pending[cut].logMonoTime
      yield pending[cut]
      cut += 1
    pending = list(merge(pending[cut:], selected, key=lambda e: e.logMonoTime))
  yield from pending


def sample_chunks(parts, trip, reader, calibrator, to_pose):
  state = CaptureState()
  span, start, batch = None, 0, []
  for _, entries in groupby(enumerate(parts), key=lambda p: p[1][0] - p[0]):
    # Missing files break dead reckoning. Preserve trip time and GNSS origin.
    state.gap()
    sm = LoggedMessages()
    if calibrator is not None:
      calibrator.calib_valid = False
    for event in ordered((p for _, p in entries), reader, parts[-1][0]):
      sm.receive(event)
      result = state.read(sm, calibrator, to_pose)
      if result is None:
        continue
      segment, sample, _ = result
      if span != segment or len(batch) == 512:
        if batch:
          yield {"schema": "wf.comma.trail.v1", "trip": trip, "segment": span, "start": start, "samples": batch}
        start = 0 if segment != span else start + len(batch)
        span, batch = segment, []
      batch.append(sample)
  if batch:
    yield {"schema": "wf.comma.trail.v1", "trip": trip, "segment": span, "start": start, "samples": batch}


def route_key(name, parts):
  # Include first log identity for older devices which use only a date as the route name.
  digest = sha256(("wf-stock-1/" + name + "/" + ",".join(str(i) for i, _ in parts)).encode())
  with parts[0][1].open("rb") as first:
    digest.update(first.read(4096))
  return digest.hexdigest()[:32]


def write_archive(chunks, output):
  if output.suffix.lower() != ".json":
    raise ValueError("Archive output must have a .json extension")
  count = 0
  with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=output.parent, delete=False) as f:
    tmp = Path(f.name)
  try:
    with tmp.open("w", encoding="utf-8") as f:
      f.write('{"schema":"wf.comma.archive.v1","chunks":[')
      for chunk in chunks:
        if count:
          f.write(",")
        json.dump(chunk, f, separators=(",", ":"), allow_nan=False)
        count += len(chunk["samples"])
      if not count:
        raise ValueError("The stock log contains no usable motion or GNSS samples")
      f.write("]}")
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, output)
    return count
  finally:
    tmp.unlink(missing_ok=True)


def import_store(chunks, trip, db):
  # Decode and validate fully before the game can see any part of the new trip.
  with TripStore(db) as destination, tempfile.TemporaryDirectory(dir=db.parent) as temp:
    staging = Path(temp) / "staging.sqlite3"
    count = 0
    with TripStore(staging) as stage:
      for chunk in chunks:
        stage.append(trip, chunk["segment"], chunk["samples"], start=chunk["start"])
        count += len(chunk["samples"])
    if not count:
      raise ValueError("The stock log contains no usable motion or GNSS samples")
    conn = destination.db
    conn.execute("ATTACH DATABASE ? AS replay", (str(staging),))
    try:
      with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM segments WHERE trip=?", (trip,)).fetchone():
          query = ("SELECT g.segment,s.idx,s.t,s.x,s.y,s.z,s.yaw,s.telemetry FROM {db}.samples s "
                   "JOIN {db}.segments g ON g.id=s.owner WHERE g.trip=?")
          old, new = query.format(db="main"), query.format(db="replay")
          for first, second in ((old, new), (new, old)):
            if conn.execute(first + " EXCEPT " + second + " LIMIT 1", (trip, trip)).fetchone():
              raise ValueError("Existing stock import differs from this decode; use --output to inspect it")
        else:
          conn.execute("INSERT INTO segments(trip,segment,count) SELECT trip,segment,count FROM replay.segments ORDER BY id")
          conn.execute("""INSERT INTO samples(owner,idx,t,x,y,z,yaw,telemetry)
            SELECT dest.id,s.idx,s.t,s.x,s.y,s.z,s.yaw,s.telemetry
            FROM replay.samples s JOIN replay.segments src ON src.id=s.owner
            JOIN main.segments dest ON dest.trip=src.trip AND dest.segment=src.segment""")
    finally:
      conn.execute("DETACH DATABASE replay")
  return count


def main(argv=None):
  cli = argparse.ArgumentParser(description=__doc__)
  cli.add_argument("--root", type=Path, default=LOG_ROOT, help="stock route log root")
  cli.add_argument("--route", default="latest", help="latest or the stock route name")
  cli.add_argument("--list", action="store_true", help="list finalized drives, newest first")
  output = cli.add_mutually_exclusive_group()
  output.add_argument("--output", type=Path, help="write a portable MAX archive")
  output.add_argument("--db", type=Path, default=DB_PATH, help="game trail database")
  args = cli.parse_args(argv)
  try:
    if args.list:
      names = [name for name, _ in completed(args.root, None, read_log)]
      print("\n".join(names) if names else "No completed stock routes available")
      return 0
    found = next(completed(args.root, args.route, read_log), None)
    if found is None:
      raise ValueError(f"No completed stock route for {args.route!r} under {args.root}")
    name, parts = found
    trip = route_key(name, parts)
    chunks = sample_chunks(parts, trip, read_log, *pose_helpers())
    count = write_archive(chunks, args.output) if args.output else import_store(chunks, trip, args.db)
    missing = parts[-1][0] + 1 - len(parts)
    print(f"Stock route {name}, game trip {trip}: {count} samples from {len(parts)} logs; {missing} missing segments")
    return 0
  except (OSError, ValueError, ImportError, sqlite3.Error) as error:
    print(f"Stock route import: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
  raise SystemExit(main())
