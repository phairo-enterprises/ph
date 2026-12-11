import contextlib
import gzip
import http.client
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from openpilot.world_trails.phone import PhoneServer, direct_peer
from openpilot.world_trails.storage import reader, TripStore

ID = "a" * 32
OLD = "b" * 32


class TestDirectPhone(unittest.TestCase):
  def setUp(self):
    self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
    self.hud = self.folder / "hud"
    self.site = self.folder / "site.zip"
    self.db = self.folder / "routes"
    self.html = b"<html>canonical title</html>"
    self.module = b"export const game = true;\n" * 100
    with zipfile.ZipFile(self.site, "w", zipfile.ZIP_DEFLATED) as archive:
      archive.writestr("index.html", self.html)
      archive.writestr("plate/engine.js", self.module)
      archive.writestr("../unwanted", b"never")
    self.server = PhoneServer("127.0.0.1", self.db, reader, port=0, direct=True, site_zip=self.site)
    thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
    thread.start()
    self.addCleanup(self.server.server_close)
    self.addCleanup(self.server.shutdown)
    self.enterContext(patch("openpilot.world_trails.phone.HUD_FILE", self.hud))
    self.peer = self.enterContext(patch("openpilot.world_trails.phone.direct_peer", return_value=True))
    self.profile = self.enterContext(patch("openpilot.world_trails.phone.active_direct_interface", return_value=True))
    self.snap(13)

  def snap(self, end, trip=ID, segment=0, age=0):
    samples = [{"tMs": i * 250, "xMm": i*40, "yMm": 2, "zMm": 3, "yawMrad": 2,
                "telemetry": {"gear":"drive", "preview":{"path":[[1,0,0]], "lanes":[]}}}
               for i in range(max(0,end-64), end)]
    self.samples = samples
    self.hud.write_text(json.dumps({"trip": trip, "segment": segment, "samples": samples, "next": end,
                                    "monoMs": time.monotonic_ns() // 1_000_000 - age,
                                    "preview": {"path":[[3,0,0]],"lanes":[]}}))

  def get(self, path, headers=None):
    with contextlib.closing(http.client.HTTPConnection(*self.server.server_address, timeout=2)) as conn:
      conn.request("GET",path,headers=headers or {})
      response=conn.getresponse()
      return response.status,response.headers,response.read()

  def live(self,q=""):
    status, headers, body = self.get("/wf-trails/live"+q)
    self.assertEqual(status,200)
    self.assertEqual(headers["Cache-Control"],"no-store")
    return json.loads(body)

  def test_direct_serves_canonical_site_with_conditional_and_compressed_assets(self):
    self.assertEqual(self.get("/?open=comma")[2],self.html)
    status, headers, body = self.get("/plate/engine.js?v=abc", {"Accept-Encoding":"br, gzip"})
    self.assertEqual(status,200)
    self.assertEqual(headers["Content-Type"],"text/javascript")
    self.assertEqual(headers["Content-Encoding"],"gzip")
    self.assertEqual(gzip.decompress(body),self.module)
    status, _, body = self.get("/plate/engine.js?v=abc", {"If-None-Match":headers["ETag"]})
    self.assertEqual((status,body),(304,b""))
    self.assertEqual(self.get("/plate/engine.js", {"Accept-Encoding":"gzip;q=0"})[2],self.module)
    for path in ("/%2e%2e/unwanted", "/../unwanted", "/%2fetc/passwd", "/openpilot/world_trails/phone.py"):
      self.assertEqual(self.get(path)[0],404)
    self.assertEqual(self.get("/wf-trails/runs")[0],200)
    with TripStore(self.db) as store:
      store.append(OLD,0,self.samples)
    self.assertEqual(json.loads(self.get("/wf-trails/runs?offset=0")[2])["runs"][0]["trip"],OLD)
    self.assertEqual(self.get("/wf-trails/archive?trip="+OLD)[0],200)
    self.assertNotIn("live",json.loads(self.get("/wf-trails/chunk?trip="+OLD)[2]))

  def test_fresh_sparse_live_window_and_loss(self):
    data=self.live()
    self.assertTrue(data["reset"])
    self.assertEqual((data["next"],data["chunk"]["start"]),(13,12))
    self.assertEqual(len(data["chunk"]["samples"]),1)
    self.assertNotIn("preview",data)
    self.assertNotIn("telemetry",data["chunk"]["samples"][0])
    data=self.live("?trip="+ID+"&segment=0&next=10&details=1")
    self.assertEqual(len(data["chunk"]["samples"]),3)
    self.assertFalse(data["reset"])
    self.assertNotIn("telemetry",data["chunk"]["samples"][0])
    self.assertEqual(data["chunk"]["samples"][-1]["telemetry"],{"gear":"drive"})
    self.assertEqual(data["preview"]["path"], [[3,0,0]])
    self.assertNotIn("chunk",self.live("?trip="+ID+"&segment=0&next=13"))
    self.snap(100)
    self.assertEqual(self.live("?trip="+ID+"&segment=0&next=13")["chunk"]["start"],99)
    self.snap(4,trip=OLD,segment=1)
    self.assertEqual(self.live("?trip="+ID+"&segment=0&next=99")["chunk"]["trip"],OLD)
    self.snap(4,age=1800)
    self.assertEqual(self.live()["state"],"waiting")
    self.hud.unlink()
    self.assertEqual(self.live()["state"],"waiting")

  def test_direct_discovery_matches_live_protocol_and_access_checks(self):
    url = "/wf-trails/capabilities"
    status, headers, body = self.get(url)
    self.assertEqual(status, 200)
    self.assertEqual(headers["Cache-Control"], "no-store")
    caps = json.loads(body)
    self.assertEqual(caps["schema"], "wf.comma.capabilities.v1")
    self.assertEqual(caps["transport"], "direct")
    live = caps["live"]
    self.assertEqual(live, {"schema": "wf.comma.live.v1", "maxSamples": 32, "maxAgeMs": 1500, "details": True})
    self.assertFalse(self.db.exists())
    self.snap(63)
    base = "?details=1&trip=" + ID + "&segment=0&next="
    packet = self.live(base + str(63 - live["maxSamples"]))
    self.assertEqual(packet["schema"], live["schema"])
    self.assertEqual(packet["chunk"]["schema"], caps["chunk"]["schema"])
    self.assertEqual(len(packet["chunk"]["samples"]), live["maxSamples"])
    self.assertFalse(packet["reset"])
    self.assertTrue(self.live(base + str(62 - live["maxSamples"]))["reset"])
    self.snap(64, age=live["maxAgeMs"] + 1)
    self.assertEqual(self.live()["state"], "waiting")
    self.assertEqual(self.get(url)[2], body)
    self.profile.return_value = False
    cookie = {"Cookie": "wf_trail=" + self.server.session_token}
    self.assertEqual(self.get(url, cookie)[0], 403)
    self.profile.return_value = True
    self.peer.return_value = False
    self.assertEqual(self.get(url, cookie)[0], 403)
    self.peer.return_value = True
    self.server.retired.set()
    self.assertEqual(self.get(url)[0], 503)

  def test_no_profile_no_data_even_with_same_bind_address_and_pairing(self):
    self.assertFalse(direct_peer("10.0.0.2"))
    self.assertTrue(direct_peer("192.168.66.2"))
    self.assertEqual(self.get("/wf-trails/live",{"Origin":"https://other.example"})[0],403)
    self.profile.return_value=False
    for url in ("/wf-trails/live", "/wf-trails/runs", "/wf-trails/archive?trip="+OLD, "/wf-trails/chunk?trip="+OLD):
      self.assertEqual(self.get(url)[0],403)
    self.profile.return_value=True
    self.peer.return_value=False
    self.assertEqual(self.get("/wf-trails/live")[0],403)
    self.assertEqual(self.get("/wf-trails/runs")[0],403)
    self.peer.return_value=True
    self.server.direct=False
    self.assertEqual(self.get("/wf-trails/runs")[0],401)
    self.assertEqual(self.get("/wf-trails/archive?trip="+ID)[0],401)
    self.assertEqual(self.get("/wf-trails/live",{"Cookie":"wf_trail="+self.server.session_token})[0],403)
    self.assertNotEqual(self.get("/")[2],self.html)
    self.server.direct=True
    for invalid in ("?details=2","?trip="+ID, "?details=0&details=1", "?trip="+ID+"&segment=0&next=-1", "?extra=1"):
      self.assertEqual(self.get("/wf-trails/live"+invalid)[0],400)

  def test_live_connection_reused_and_invalidated_on_rebind(self):
    with contextlib.closing(http.client.HTTPConnection(*self.server.server_address, timeout=2)) as conn:
      def poll():
        conn.request("GET","/wf-trails/live")
        reply = conn.getresponse()
        reply.read()
        return reply.status
      self.assertEqual(poll(), 200)
      socket = conn.sock
      self.assertIsNotNone(socket)
      self.assertEqual(poll(), 200)
      self.assertIs(conn.sock, socket)
      self.server.retired.set()
      self.assertEqual(poll(),503)

  def test_archive_chunk_marks_only_exact_current_sample(self):
    self.snap(2)
    with TripStore(self.db) as store:
      store.append(OLD,0,self.samples)
      store.append(ID,0,self.samples)
    cookie = {"Cookie":"wf_trail="+self.server.session_token}
    def page(trip):
      return json.loads(self.get("/wf-trails/chunk?trip="+trip,cookie)[2])
    self.assertNotIn("live",page(OLD))
    self.assertTrue(page(ID)["live"])
    self.snap(3)
    self.assertNotIn("live",page(ID))
    self.snap(2,age=2000)
    self.assertNotIn("live",page(ID))


if __name__ == "__main__":
  unittest.main()
