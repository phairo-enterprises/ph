import contextlib
import http.client
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from openpilot.world_trails.phone import PREFIX, PhoneServer, private_wifi, write_pair_file
from openpilot.world_trails.storage import TripStore, reader


class TestPhone(unittest.TestCase):
  def setUp(self):
    root = Path(self.enterContext(tempfile.TemporaryDirectory()))
    self.db_path = root / "test.sqlite"
    self.server = PhoneServer("127.0.0.1", self.db_path, reader, port=0)
    self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
    self.thread.start()
    self.addCleanup(self.cleanup)
    self.cookie = ""
    self.trip = "7b" * 16

  def cleanup(self):
    self.server.shutdown()
    self.thread.join(1)
    self.server.server_close()

  def get(self, path, headers=None):
    with contextlib.closing(http.client.HTTPConnection(*self.server.server_address, timeout=2)) as conn:
      conn.request("GET", path, headers={"Cookie": self.cookie, **(headers or {})})
      response = conn.getresponse()
      return response.status, response.headers, response.read()

  def pair(self):
    self.assertEqual(self.get(PREFIX+"runs")[0], 401)
    self.assertEqual(self.get(PREFIX+"pair", {"X-Trail-Code": "bad"})[0], 403)
    status, headers, _ = self.get(PREFIX+"pair", {"X-Trail-Code":self.server.code})
    self.assertEqual(status, 200)
    self.cookie = headers["Set-Cookie"].split(";")[0]
    self.assertIn("HttpOnly", headers["Set-Cookie"])

  def test_rebind_and_origin(self):
    self.assertEqual(self.get("/", {"Host":"unrelated.example"})[0], 403)
    self.assertEqual(self.get(PREFIX+"pair", {"Origin":"https://unrelated.example","X-Trail-Code":self.server.code})[0], 403)
    self.assertEqual(self.get("/")[0], 200)
    self.assertTrue(private_wifi("192.168.55.12"))
    self.assertTrue(private_wifi("172.31.254.250"))
    for address in ("172.32.0.1", "127.0.0.1", "100.64.15.0", "0.0.0.0", None, "::1", "8.8.8.8"):
      self.assertFalse(private_wifi(address))

  def test_parked_pair_file(self):
    path = self.db_path.parent / "pair.json"
    write_pair_file(path, self.server)
    state = json.loads(path.read_text())
    self.assertEqual(state["pid"], os.getpid())
    self.assertEqual(state["code"].replace("-", ""), self.server.code)
    self.assertEqual(state["origin"], self.server.origin)
    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

  def test_resume_and_download_across_chunks_and_gaps(self):
    self.pair()
    self.assertEqual(json.loads(self.get(PREFIX+"runs")[2])["runs"], [])
    def samples(size):
      return [{"tMs": i * 250, "xMm": i, "yMm": 0, "zMm": 0, "yawMrad": 0} for i in range(size)]
    with TripStore(self.db_path) as db:
      db.append(self.trip, 0, samples(520))
      db.append(self.trip, 1, samples(3))
    key = "?trip=" + self.trip
    runs = json.loads(self.get(PREFIX+"runs")[2])["runs"]
    self.assertEqual(runs[0]["segments"], [{"segment":0,"count":520},{"segment":1,"count":3}])
    body = json.loads(self.get(PREFIX+"chunk"+key+"&segment=0&start=512")[2])
    self.assertEqual(body["chunk"]["samples"][0]["xMm"], 512)
    status, headers, data = self.get(PREFIX+"archive"+key)
    self.assertEqual(status, 200)
    self.assertIn(self.trip, headers["Content-Disposition"])
    archive = json.loads(data)
    self.assertEqual(archive["schema"], "wf.comma.archive.v1")
    self.assertEqual([(c["segment"],c["start"],len(c["samples"])) for c in archive["chunks"]], [(0,0,512),(0,512,8),(1,0,3)])
    self.assertEqual(self.get(PREFIX + "chunk" + key + "&start=-1")[0], 400)
    self.assertEqual(self.get(PREFIX + "chunk" + key + "&segment=0&start=599")[0], 404)


if __name__ == "__main__":
  unittest.main()
