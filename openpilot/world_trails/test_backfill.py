import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from . import backfill
from .storage import reader


def event(kind, stamp, **fields):
  return SimpleNamespace(which=lambda: kind, logMonoTime=stamp, valid=True,
                         **{kind: SimpleNamespace(**fields)})


def gps(seconds, altitude):
  return event("gpsLocationExternal", round(seconds * 1e9), hasFix=True, latitude=40., longitude=-118.,
               altitude=altitude, source="ublox", horizontalAccuracy=1., verticalAccuracy=2.)


class StockBackfillTests(unittest.TestCase):
  def setUp(self):
    temp = tempfile.TemporaryDirectory()
    self.addCleanup(temp.cleanup)
    self.root = Path(temp.name)
    self.logs = {}

  def segment(self, name, number, events, end, locked=False):
    folder = self.root / f"{name}--{number}"
    folder.mkdir()
    path = folder / "rlog.zst"
    path.write_bytes(folder.name.encode())
    self.logs[path] = events + [event("sentinel", 0, type=end)]
    if locked:
      (folder / "rlog.lock").touch()
    return number, path

  def test_completed_only_overlap_altitude_and_idempotent_database(self):
    self.segment("good", 0, [gps(1., 10.), gps(2., 11.)], "endOfSegment")
    self.segment("good", 1, [gps(1.5, 12.), gps(3., 10.)], "endOfRoute")
    self.segment("closed-chunk-only", 0, [], "endOfSegment")
    self.segment("recording", 0, [], "endOfSegment")
    self.segment("recording", 1, [], "endOfRoute", locked=True)
    options = list(backfill.completed(self.root, "latest", self.logs.__getitem__))
    name, parts = options[0]
    self.assertEqual([name for name, _ in options], ["good"])
    key = backfill.route_key(name, parts)
    def chunks():
      return backfill.sample_chunks(parts, key, self.logs.__getitem__, None, None)
    archive = self.root / "drive.json"
    self.assertEqual(backfill.write_archive(chunks(), archive), 4)
    data = json.loads(archive.read_text())
    rows = data["chunks"][0]["samples"]
    self.assertEqual([row["zMm"] for row in rows], [0, 2000, 1000, 0])
    self.assertEqual([row["tMs"] for row in rows], [0, 500, 1000, 2000])
    db = self.root / "game.db"
    for _ in range(2):
      self.assertEqual(backfill.import_store(chunks(), key, db), 4)
    with reader(db) as store:
      self.assertEqual(store.chunk(key, 0, 0), data["chunks"][0])
      self.assertEqual(store.trips(), [{"trip": key, "segments": [{"segment": 0, "count": 4}]}])

  def test_gap_is_segment_and_decode_failure_publishes_nothing(self):
    first = self.segment("gaps", 0, [gps(5, 7)], "endOfSegment")
    last = self.segment("gaps", 2, [gps(7, 8)], "endOfRoute")
    parts = [first, last]
    key = backfill.route_key("gaps", parts)
    def chunks():
      return backfill.sample_chunks(parts, key, self.logs.__getitem__, None, None)
    decoded = list(chunks())
    self.assertEqual([chunk["segment"] for chunk in decoded], [0, 1])
    self.assertEqual(decoded[-1]["samples"][0]["telemetry"]["gnss"]["altitudeDeltaMm"], 1000)
    self.logs[last[1]][-1] = event("sentinel", 0, type="endOfSegment")
    archive = self.root / "keep.json"
    archive.write_text("original")
    with self.assertRaisesRegex(ValueError, "incomplete"):
      backfill.write_archive(chunks(), archive)
    self.assertEqual(archive.read_text(), "original")
    db = self.root / "game.db"
    with self.assertRaisesRegex(ValueError, "incomplete"):
      backfill.import_store(chunks(), key, db)
    with reader(db) as store:
      self.assertEqual(store.trips(), [])

  def test_native_rlog_decoder_when_stock_dependencies_are_available(self):
    try:
      import zstandard
      try:
        from openpilot.cereal import log
      except ModuleNotFoundError:
        from cereal import log
    except ImportError:
      self.skipTest("requires the stock cereal schema and zstandard runtime")
    raw = []
    for sec, height in [(1, 7), (2, 8)]:
      msg = log.Event.new_message()
      msg.logMonoTime = sec * 10**9
      fix = msg.init("gpsLocationExternal")
      fix.latitude, fix.longitude, fix.altitude = 40., -118., height
      fix.hasFix, fix.source = True, "ublox"
      raw.append(msg.to_bytes())
    end = log.Event.new_message()
    end.logMonoTime = 3 * 10**9
    end.init("sentinel").type = "endOfRoute"
    raw.append(end.to_bytes())
    folder = self.root / "native--0"
    folder.mkdir()
    (folder / "rlog.zst").write_bytes(zstandard.ZstdCompressor().compress(b"".join(raw)))
    archive = self.root / "native.json"
    self.assertEqual(backfill.main(["--root", str(self.root), "--output", str(archive)]), 0)
    samples = json.loads(archive.read_text())["chunks"][0]["samples"]
    self.assertEqual([row["zMm"] for row in samples], [0, 1000])


if __name__ == "__main__":
  unittest.main()
