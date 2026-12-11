"""Device-private, append-only route samples shared by capture, native UI and phone readers."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3

DB_PATH = Path("/data/world_trails/routes.sqlite3")
SAMPLE_KEYS = ("tMs", "xMm", "yMm", "zMm", "yawMrad")
CHUNK_SIZE = 512


class TripStore:
  def __init__(self, db_path=DB_PATH, *, readonly=False):
    path = Path(db_path)
    if readonly:
      self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
      self.db.execute("PRAGMA query_only=ON")
      self.has_telemetry = self._has_telemetry_column()
      return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    self.db = sqlite3.connect(path, timeout=1)
    self.db.execute("PRAGMA journal_mode=WAL")
    self.db.execute("PRAGMA synchronous=FULL")
    self.db.execute("PRAGMA foreign_keys=ON")
    self.db.executescript("""
      CREATE TABLE IF NOT EXISTS segments (
        id INTEGER PRIMARY KEY, trip TEXT NOT NULL, segment INTEGER NOT NULL, count INTEGER NOT NULL,
        UNIQUE(trip, segment)
      );
      CREATE TABLE IF NOT EXISTS samples (
        owner INTEGER NOT NULL REFERENCES segments(id), idx INTEGER NOT NULL, t INTEGER NOT NULL,
        x INTEGER NOT NULL, y INTEGER NOT NULL, z INTEGER NOT NULL, yaw INTEGER NOT NULL, telemetry TEXT,
        PRIMARY KEY(owner, idx)
      ) WITHOUT ROWID;
    """)
    if not self._has_telemetry_column():
      self.db.execute("ALTER TABLE samples ADD COLUMN telemetry TEXT")
    self.has_telemetry = True

  def _has_telemetry_column(self):
    return any(row[1] == "telemetry" for row in self.db.execute("PRAGMA table_info(samples)"))

  def __enter__(self):
    return self

  def __exit__(self, *_):
    self.db.close()

  def close(self):
    self.db.close()

  def append(self, trip, segment, samples, *, start=None):
    if not samples:
      return
    with self.db:
      self.db.execute("INSERT OR IGNORE INTO segments(trip, segment, count) VALUES (?, ?, 0)", (trip, segment))
      owner, count = self.db.execute("SELECT id, count FROM segments WHERE trip=? AND segment=?", (trip, segment)).fetchone()
      if start is not None:
        if start > count:
          raise ValueError("missing route samples")
        overlap = min(count - start, len(samples))
        if overlap:
          existing = self.chunk(trip, segment, start, overlap)
          if existing is None or existing["samples"] != samples[:overlap]:
            raise ValueError("conflicting route samples")
          samples = samples[overlap:]

      def rows():
        for idx, sample in enumerate(samples):
          telemetry = sample.get("telemetry")
          payload = None if telemetry is None else json.dumps(telemetry, allow_nan=False, separators=(",", ":"))
          yield (owner, count + idx, *(sample[k] for k in SAMPLE_KEYS), payload)

      self.db.executemany("INSERT INTO samples(owner, idx, t, x, y, z, yaw, telemetry) VALUES(?, ?, ?, ?, ?, ?, ?, ?)", rows())
      self.db.execute("UPDATE segments SET count=count+? WHERE id=?", (len(samples), owner))

  def trips(self, *, offset=0, limit=-1):
    # Page whole trips in newest-segment order. A page boundary must never split
    # one trip's segments, even after a recorder interruption.
    rows = self.db.execute("""
      SELECT trip, segment, count FROM segments WHERE trip IN (
        SELECT trip FROM segments GROUP BY trip ORDER BY MAX(id) DESC LIMIT ? OFFSET ?
      ) ORDER BY id DESC
    """, (limit, offset))
    trips: dict[str, list[dict[str, int]]] = {}
    for trip, segment, count in rows:
      trips.setdefault(trip, []).append({"segment": segment, "count": count})
    return [{"trip": trip, "segments": segments[::-1]} for trip, segments in trips.items()]

  def spans(self, trip):
    rows = self.db.execute("SELECT segment, count FROM segments WHERE trip=? ORDER BY id", (trip,))
    return [{"segment": segment, "count": count} for segment, count in rows]

  def chunk(self, trip, segment, start, limit=CHUNK_SIZE):
    if start < 0 or limit < 1 or limit > CHUNK_SIZE:
      raise ValueError("invalid sample window")
    extra = ", s.telemetry" if self.has_telemetry else ", NULL"
    with closing(self.db.execute(f"""
      SELECT s.t, s.x, s.y, s.z, s.yaw{extra} FROM segments g JOIN samples s ON g.id=s.owner
      WHERE g.trip=? AND g.segment=? AND s.idx>=? ORDER BY s.idx LIMIT ?
    """, (trip, segment, start, limit))) as rows:
      samples = []
      for row in rows:
        sample = dict(zip(SAMPLE_KEYS, row[:5], strict=True))
        if row[5] is not None:
          sample["telemetry"] = json.loads(row[5])
        samples.append(sample)
    if not samples:
      return None
    return {"schema": "wf.comma.trail.v1", "trip": trip, "segment": segment, "start": start, "samples": samples}


def reader(db_path=DB_PATH):
  return TripStore(db_path, readonly=True)
