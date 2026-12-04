import contextlib
import http.client
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from openpilot.world_trails import stock_detached, stock_server, stock_session
from openpilot.world_trails.storage import reader


class StockSessionTests(unittest.TestCase):
  def test_stock_profile_and_address_are_both_required(self):
    uuid = "468fa9b3-56bf-4acc-91be-e28e2adbfa78"
    active = [uuid, "192.168.43.1/24"]
    profile = ["Hotspot", "ap", "wpa-psk", "shared"]
    calls = []

    def read(*args):
      calls.append(args)
      return active if "device" in args else profile

    self.assertTrue(stock_server.tether_active(read))
    self.assertEqual(calls[0][-1], "wlan0")
    self.assertEqual(calls[1][-1], uuid)
    for bad in (["Other", "ap", "wpa-psk", "shared"], ["Hotspot", "infrastructure", "wpa-psk", "shared"],
                ["Hotspot", "ap", "none", "shared"]):
      profile[:] = bad
      self.assertFalse(stock_server.tether_active(read))
    profile[:] = ["Hotspot", "ap", "wpa-psk", "shared"]
    active[1] = "192.168.66.1/24"
    self.assertFalse(stock_server.tether_active(read))
    self.assertFalse(stock_server.tether_active(lambda *args: []))

  def test_peer_expiry_and_profile_loss(self):
    self.assertTrue(stock_server.tether_peer("192.168.43.81"))
    for address in ("192.168.43.0", "192.168.43.1", "192.168.43.255", "192.168.66.2", "127.0.0.1", "x"):
      self.assertFalse(stock_server.tether_peer(address))
    with patch.object(stock_server, "tether_active", return_value=False), self.assertRaises(RuntimeError):
      stock_server.StockPhoneServer(None, None, None, None)
    server = stock_server.StockPhoneServer.__new__(stock_server.StockPhoneServer)
    server.retired = threading.Event()
    server.last_verified = time.monotonic() - 10
    self.assertFalse(server.direct_peer_allowed("192.168.43.81"))
    with patch.object(stock_server, "tether_active", return_value=False), self.assertRaises(RuntimeError):
      server.refresh()
    self.assertTrue(server.retired.is_set())

  def test_stock_endpoint_game_live_and_archive_share_an_origin(self):
    with tempfile.TemporaryDirectory() as tmp:
      folder = Path(tmp)
      site, hud = folder / "site.zip", folder / "state.json"
      with zipfile.ZipFile(site, "w") as archive:
        archive.writestr("index.html", "MAX title screen")
      with patch.object(stock_server, "ADDRESS", "127.0.0.1"), patch.object(stock_server, "tether_active", return_value=True), \
           patch.object(stock_server, "tether_peer", return_value=True), contextlib.ExitStack() as stack:
        # The target is Linux. Windows provides neither flag when exercising this private fixture.
        for flag in ("O_NOFOLLOW", "O_NONBLOCK"):
          if not hasattr(os, flag):
            stack.enter_context(patch.object(os, flag, 0, create=True))
        with stock_server.StockPhoneServer(folder / "no-runs", reader, site, hud, port=0) as server:
          thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
          thread.start()
          try:
            with contextlib.closing(http.client.HTTPConnection(*server.server_address, timeout=2)) as conn:
              for path, expected in (("/", b"MAX title screen"), ("/wf-trails/live", b'"waiting"'),
                                     ("/wf-trails/runs", b'"runs":[]')):
                conn.request("GET", path)
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn(expected, response.read())
              conn.request("GET", "/wf-trails/live", headers={"Origin": "https://example.com"})
              response = conn.getresponse()
              self.assertEqual(response.status, 403)
              response.read()
          finally:
            server.shutdown()
            thread.join(timeout=2)

  def test_release_overlay_uses_installed_openpilot_and_bundle_modules(self):
    import openpilot
    with tempfile.TemporaryDirectory() as tmp:
      bundle = Path(tmp) / "world_trails"
      bundle.mkdir()
      (bundle / "__init__.py").write_text("version = 'fixture'\n")
      with patch.dict(sys.modules), patch.object(openpilot, "world_trails"):
        stock_session.load_bundle(bundle, roots=())
        self.assertIs(openpilot, sys.modules["openpilot"])
        self.assertEqual(openpilot.world_trails.version, "fixture")
        self.assertEqual(list(openpilot.world_trails.__path__), [str(bundle)])

  def test_phone_session_continues_until_owner_stop(self):
    # The loopback fixture substitutes for the Linux device's abstract UNIX listener.
    with socket.socket() as listener:
      listener.bind(("127.0.0.1", 0))
      listener.listen(1)
      listener.setblocking(False)
      self.assertTrue(stock_detached.keep_running(listener))
      for owner in (False, True):
        with socket.create_connection(listener.getsockname(), timeout=2) as peer, \
             patch.object(stock_detached, "same_owner", return_value=owner):
          peer.sendall(b"stop")
          self.assertEqual(stock_detached.keep_running(listener), not owner)
          if owner:
            self.assertEqual(peer.recv(2), b"ok")
