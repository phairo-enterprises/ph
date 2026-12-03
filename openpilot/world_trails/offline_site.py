"""Serve the canonical web release from its packaged public assets without extraction."""
import mimetypes
import re
import shutil
import struct
import zipfile
from pathlib import Path
from urllib.parse import unquote

SITE_ZIP = Path(__file__).with_name("offline-site.zip")
GZIP_HEADER = bytes.fromhex("1f8b08000000000000ff")
MEDIA = {".js": "text/javascript", ".mjs": "text/javascript", ".webmanifest": "application/manifest+json",
         ".html": "text/html; charset=utf-8", ".wasm": "application/wasm"}


def asset_name(path):
  path = unquote(path)
  if not path.startswith("/") or "\\" in path or "\0" in path:
    return None
  if path.endswith("/"):
    path += "index.html"
  parts = path[1:].split("/")
  return "/".join(parts) if all(p and not p.startswith(".") for p in parts) else None


def accepts_gzip(header):
  for word in header.lower().split(","):
    match = re.fullmatch(r"\s*gzip\s*(?:;\s*q\s*=\s*(0(?:\.\d+)?|1(?:\.0+)?))?\s*", word)
    if match:
      return match[1] is None or float(match[1]) > 0
  return False


class OfflineSite:
  def __init__(self, path=SITE_ZIP):
    self.path = Path(path)
    with zipfile.ZipFile(self.path) as archive:
      # Request paths only resolve against this public release index, never the device filesystem.
      self.files = {item.filename: item for item in archive.infolist()
                    if not item.is_dir() and asset_name("/" + item.filename) == item.filename}

  def serve(self, handler, path):
    name = asset_name(path)
    item = self.files.get(name)
    if not item:
      return handler.reply(404, {"error": "This release has no such asset."})
    gzip = (item.file_size >= 512 and item.compress_type == zipfile.ZIP_DEFLATED and
            accepts_gzip(handler.headers.get("Accept-Encoding", "")))
    tag = f'W/"{item.CRC:x}-{item.file_size:x}"'
    cached = handler.headers.get("If-None-Match") == tag
    handler.send_response(304 if cached else 200)
    handler.send_header("ETag", tag)
    handler.send_header("Vary", "Accept-Encoding")
    handler.send_header("Cache-Control", "private, no-cache")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    if cached:
      handler.end_headers()
      return
    media = MEDIA.get(Path(name).suffix) or mimetypes.guess_type(name)[0] or "application/octet-stream"
    handler.send_header("Content-Type", media)
    if gzip:
      handler.send_header("Content-Encoding", "gzip")
    handler.send_header("Content-Length", str(item.compress_size + 18 if gzip else item.file_size))
    handler.end_headers()
    if gzip:
      # ZIP and gzip carry the same DEFLATE stream. Reuse it to save transfer bytes
      # without making the device recompress the engine while a drive is being captured.
      with self.path.open("rb") as stream:
        stream.seek(item.header_offset)
        header = stream.read(30)
        if len(header) != 30 or header[:4] != b"PK\x03\x04":
          raise OSError("Invalid release archive")
        stream.seek(sum(struct.unpack_from("<HH", header, 26)), 1)
        handler.wfile.write(GZIP_HEADER)
        remaining = item.compress_size
        while remaining:
          data = stream.read(min(remaining, 65536))
          if not data:
            raise OSError("Incomplete release archive")
          handler.wfile.write(data)
          remaining -= len(data)
        handler.wfile.write(struct.pack("<II", item.CRC, item.file_size & 0xffffffff))
    else:
      with zipfile.ZipFile(self.path) as archive, archive.open(item) as stream:
        shutil.copyfileobj(stream, handler.wfile, length=65536)
