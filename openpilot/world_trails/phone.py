"""Read-only trail sharing on the comma's private Wi-Fi interface."""
import base64
import contextlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import zipfile
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from openpilot.local_remote.controller import wifi_ipv4
from openpilot.world_trails.live_feed import LIVE_WINDOW, MAX_AGE_MS, TRIP_ID, fresh_frame, live_reply
from openpilot.world_trails.offline_site import OfflineSite, SITE_ZIP
from openpilot.world_trails.storage import CHUNK_SIZE

PORT = 12783
PREFIX = "/wf-trails/"
RUN_PAGE_SIZE = 50
PAIR_FILE = Path("/dev/shm/wf-comma-pair.json")
HUD_FILE = Path("/dev/shm/wf-comma-trail.json")
WIFI_RANGES = tuple(ipaddress.IPv4Network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
DIRECT_SUBNET = ipaddress.IPv4Network("192.168.66.0/24")


def capabilities(direct: bool) -> dict:
  """Advertise only the current transport's read protocol, independent of recording state."""
  result = {
    "schema": "wf.comma.capabilities.v1",
    "transport": "direct" if direct else "paired",
    "runs": {"pageSize": RUN_PAGE_SIZE},
    "chunk": {"schema": "wf.comma.trail.v1", "maxSamples": CHUNK_SIZE},
    "archive": {"schema": "wf.comma.archive.v1"},
  }
  if direct:
    result["live"] = {"schema": "wf.comma.live.v1", "maxSamples": LIVE_WINDOW, "maxAgeMs": MAX_AGE_MS, "details": True}
  return result


def private_wifi(address):
  try:
    return any(ipaddress.IPv4Address(address) in block for block in WIFI_RANGES)
  except ipaddress.AddressValueError:
    return False


def write_pair_file(path, server):
  alphabet = server.code
  state = {"origin": server.origin, "code": "-".join(alphabet[i:i+4] for i in range(0, len(alphabet), 4)),
           "pid": os.getpid(), "updatedMonoMs": time.monotonic_ns() // 1_000_000}
  temp = path.with_name(path.name + "." + secrets.token_hex(6))
  try:
    with os.fdopen(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as output:
      json.dump(state, output)
    os.replace(temp, path)
  finally:
    temp.unlink(missing_ok=True)


def active_direct_interface(address):
  from openpilot.world_trails.direct_link import direct_active
  return direct_active(address)


def direct_peer(peer):
  try:
    addr = ipaddress.IPv4Address(peer)
    return addr in DIRECT_SUBNET and addr not in (DIRECT_SUBNET.network_address, DIRECT_SUBNET.broadcast_address)
  except ipaddress.AddressValueError:
    return False


class PhoneServer(ThreadingHTTPServer):
  daemon_threads = True
  server_address: tuple[str, int]

  def __init__(self, address, db_path, read_db, port=PORT, *, direct=False, site_zip=SITE_ZIP):
    self.direct = direct
    self.retired = threading.Event()
    self.site = None
    if direct:
      try:
        self.site = OfflineSite(site_zip)
      except (OSError, zipfile.BadZipFile):
        pass
    self.read_db = read_db
    self.db_path = db_path
    self.page = Path(__file__).with_name("phone.html").read_bytes()
    self.code = base64.b32encode(secrets.token_bytes(8)).decode("ascii")[:12]
    self.session_token = secrets.token_urlsafe(32)
    self.slots = threading.BoundedSemaphore(16)
    super().__init__((address, port), PhoneHandler)
    self.host = f"{address}:{self.server_port}"
    self.origin = "http://" + self.host

  def shutdown(self):
    self.retired.set()
    super().shutdown()

  def process_request(self, request, client_address):
    if not self.slots.acquire(blocking=False):
      self.shutdown_request(request)
      return
    try:
      request.settimeout(6)
      super().process_request(request, client_address)
    except BaseException:
      self.slots.release()
      raise

  def process_request_thread(self, request, client_address):
    try:
      super().process_request_thread(request, client_address)
    finally:
      self.slots.release()


class PhoneHandler(BaseHTTPRequestHandler):
  server: PhoneServer
  client_address: tuple[str, int]

  # The foreground game reuses a Wi-Fi connection for its small live-pose reads.
  protocol_version = "HTTP/1.1"
  disable_nagle_algorithm = True

  def log_message(self, *args):
    pass  # Do not record client addresses, local run IDs, or request headers.

  def headers_for(self, status, kind):
    self.send_response(status)
    self.send_header("Content-Type", kind)
    self.send_header("Cache-Control", "no-store")
    self.send_header("X-Content-Type-Options", "nosniff")
    if kind.startswith("text/html"):
      self.send_header("Referrer-Policy", "no-referrer")
      self.send_header("X-Frame-Options", "DENY")
      self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; " +
                       "connect-src 'self'; frame-src https://backupstrats.com; form-action 'none'; frame-ancestors 'none'; base-uri 'none'")

  def reply(self, status, payload, kind="application/json", cookie=False):
    body = payload if isinstance(payload, bytes) else json.dumps(payload, separators=(",", ":")).encode()
    self.headers_for(status, kind)
    self.send_header("Content-Length", str(len(body)))
    if cookie:
      self.send_header("Set-Cookie", f"wf_trail={self.server.session_token}; Path={PREFIX}; HttpOnly; SameSite=Strict")
    self.end_headers()
    self.wfile.write(body)

  def paired(self):
    cookies = SimpleCookie()
    try:
      cookies.load(self.headers.get("Cookie", ""))
      value = cookies["wf_trail"].value
      return hmac.compare_digest(value.encode(), self.server.session_token.encode())
    except (CookieError, KeyError):
      return False

  def do_GET(self):
    if self.server.retired.is_set():
      self.close_connection = True
      return self.reply(503, {"error": "Wi-Fi changed. Reconnect to the current comma address."})
    source = self.headers.get("Origin")
    if self.headers.get("Host") != self.server.host or (source is not None and source != self.server.origin):
      return self.reply(403, {"error": "Use the Wi-Fi address on the comma."})
    try:
      parts = urlsplit(self.path)
      if parts.scheme or parts.netloc or len(parts.query) > 4096:
        return self.reply(400, {"error": "Invalid URL."})
      path = parts.path
      if self.server.direct and not path.startswith(PREFIX):
        if not self.server.site:
          return self.reply(503, {"error": "The offline game release is missing from this build."})
        return self.server.site.serve(self, path)
      if path in ("/", PREFIX):
        return self.reply(200, self.server.page, "text/html; charset=utf-8")
      # The physical QR grants access on this device's unique WPA profile. Recheck
      # the actual active interface plus the peer before every direct data read.
      # Ordinary Wi-Fi retains the parked code and its separate session cookie.
      if self.server.direct and not (direct_peer(self.client_address[0]) and
                                     active_direct_interface(self.server.server_address[0])):
        return self.reply(403, {"error": "Join the dedicated comma Wi-Fi network."})
      if path == PREFIX + "live":
        if not self.server.direct:
          return self.reply(403, {"error": "Join the dedicated comma Wi-Fi network."})
        query = parse_qs(parts.query, max_num_fields=4, keep_blank_values=True)
        return self.reply(200, live_reply(query, HUD_FILE))
      if path == PREFIX + "pair":
        value = self.headers.get("X-Trail-Code", "").strip().upper().replace("-", "")
        if not hmac.compare_digest(value.encode(), self.server.code.encode()):
          return self.reply(403, {"error": "Check the code displayed on the comma."})
        return self.reply(200, {"paired": True}, cookie=True)
      if not self.server.direct and not self.paired():
        return self.reply(401, {"error": "Pair with the current code displayed on the comma."})
      if path == PREFIX + "capabilities":
        if parts.query:
          return self.reply(400, {"error": "Discovery accepts no parameters."})
        return self.reply(200, capabilities(self.server.direct))
      query = parse_qs(parts.query, max_num_fields=4)
      with contextlib.closing(self.server.read_db(self.server.db_path)) as store:
        if path == PREFIX + "runs":
          offset = integer(query, "offset", 0)
          runs = store.trips(offset=offset, limit=RUN_PAGE_SIZE + 1)
          return self.reply(200, {"runs": runs[:RUN_PAGE_SIZE], "more": len(runs) > RUN_PAGE_SIZE})
        trip = query.get("trip", [""])[0]
        if not TRIP_ID.fullmatch(trip):
          return self.reply(400, {"error": "Invalid run ID."})
        if path == PREFIX + "chunk":
          segment, start = integer(query, "segment", 0), integer(query, "start", 0)
          chunk = store.chunk(trip, segment, start, CHUNK_SIZE)
          if not chunk:
            return self.reply(404, {"error": "Recording unavailable."})
          result = {"chunk": chunk}
          if chunk["samples"]:
            last = chunk["samples"][-1]
            frame = fresh_frame(HUD_FILE)
            matched = (frame and frame["trip"] == trip and frame["segment"] == segment
                       and frame["samples"][-1].get("tMs") == last["tMs"])
            if matched:
              result["live"] = True
            preview = (frame.get("preview") if matched else None) or last.get("telemetry", {}).get("preview")
            if preview is not None:
              result["preview"] = preview
          return self.reply(200, result)
        if path == PREFIX + "archive":
          return self.archive(store, trip)
        return self.reply(404, {"error": "Unknown endpoint."})
    except (ValueError, TypeError):
      return self.reply(400, {"error": "Invalid trail request."})
    except (FileNotFoundError, sqlite3.OperationalError):
      if path == PREFIX + "runs" and not Path(self.server.db_path).exists():
        return self.reply(200, {"runs": [], "more": False})
      return self.reply(503, {"error": "Recording unavailable."})
    except (BrokenPipeError, ConnectionResetError, TimeoutError):
      self.close_connection = True

  def archive(self, store, trip):
    # Freeze per-segment lengths before sending a bounded chunk at a time, including an active drive.
    spans = store.spans(trip)
    if not spans:
      return self.reply(404, {"error": "Recording unavailable."})
    self.headers_for(200, "application/json")
    # Download size is intentionally unknown until the final chunk is streamed.
    self.close_connection = True
    self.send_header("Connection", "close")
    self.send_header("Content-Disposition", f'attachment; filename="wf-trail-{trip}.json"')
    self.end_headers()
    self.wfile.write(b'{"schema":"wf.comma.archive.v1","chunks":[')
    comma = b""
    try:
      for span in spans:
        start = 0
        while start < span["count"]:
          if self.server.retired.is_set():
            return
          chunk = store.chunk(trip, span["segment"], start, min(CHUNK_SIZE, span["count"] - start))
          if not chunk or not chunk["samples"]:
            return  # Truncated download intentionally fails JSON parsing.
          self.wfile.write(comma + json.dumps(chunk, separators=(",", ":"), allow_nan=False).encode())
          comma = b","
          start += len(chunk["samples"])
      self.wfile.write(b"]}")
    except (OSError, sqlite3.Error):
      self.close_connection = True


def integer(query, key, default):
  values = query.get(key, [str(default)])
  if len(values) != 1 or not re.fullmatch(r"[0-9]{1,10}", values[0]):
    raise ValueError(key)
  return int(values[0])


def serve_phone(db_path):
  from openpilot.world_trails.storage import reader
  server = None
  worker = None
  PAIR_FILE.unlink(missing_ok=True)
  try:
    while True:
      if worker is not None and not worker.is_alive():
        raise RuntimeError("Trail phone server stopped")
      address = wifi_ipv4()
      direct = bool(address and active_direct_interface(address))
      if server and (address != server.server_address[0] or direct != server.direct):
        PAIR_FILE.unlink(missing_ok=True)
        server.shutdown()
        server.server_close()
        server = None
        worker = None
      if server is None and private_wifi(address):
        # Surface bind failures to the manager instead of advertising stale access.
        server = PhoneServer(address, db_path, reader, direct=direct)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        try:
          worker.start()
        except RuntimeError:
          server.server_close()
          server = None
          raise
      if server:
        write_pair_file(PAIR_FILE, server)
      time.sleep(2)
  finally:
    PAIR_FILE.unlink(missing_ok=True)
    if server:
      if worker is not None and worker.is_alive():
        server.shutdown()
      server.server_close()


def main():
  from openpilot.world_trails.storage import DB_PATH
  serve_phone(DB_PATH)


if __name__ == "__main__":
  main()
