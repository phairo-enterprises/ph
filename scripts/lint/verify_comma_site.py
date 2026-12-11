"""Bound and verify the one distributable static site in the Honda source tree."""
import base64
import hashlib
import json
from pathlib import Path, PurePosixPath
import zipfile

SITE = Path("openpilot/world_trails/offline-site.zip")
BUILD = "dc8d8217ca9a"
ARCHIVE_SHA256 = "6d01caa7d9f742cb2e5e4dc426a606755581b8f2a6236567b69047b99bd769bc"
MANIFEST_SHA256 = "f63d10a23f6215cb4904d189bd71f5c9a0ac730894635e086ac7d8ef1c689e68"
SUPPORT = {"map-stream-manifest.json", "map-stream-version.js", "map-stream-worker.js", "vendor/three-LICENSE.txt"}


def verify_site(path: Path = SITE) -> int:
  if path.is_symlink() or path.stat().st_size > 4 * 1024**2 or hashlib.sha256(path.read_bytes()).hexdigest() != ARCHIVE_SHA256:
    raise ValueError("Unexpected embedded MAX package size or digest")
  profile = Path("COMMA4_BUILD_PROFILES.md").read_text(encoding="utf8")
  if not all(value in profile for value in [ARCHIVE_SHA256, BUILD, MANIFEST_SHA256]):
    raise ValueError("Build profile does not identify the pinned MAX release")
  with zipfile.ZipFile(path) as z:
    if len(z.namelist()) != len(set(z.namelist())) or sum(i.file_size for i in z.infolist()) > 24 * 1024**2:
      raise ValueError("Duplicated or oversized MAX assets")
    manifest = z.read("map-stream-manifest.json")
    version = z.read("map-stream-version.js").decode()
    if (hashlib.sha256(manifest).hexdigest() != MANIFEST_SHA256 or f'titleBuild="{BUILD}"' not in version
        or f'version="{MANIFEST_SHA256}"' not in version):
      raise ValueError("Unexpected MAX release")
    files = json.loads(manifest)["files"]
    if set(z.namelist()) != {k[1:] for k in files} | SUPPORT or z.testzip() is not None:
      raise ValueError("Unexpected MAX asset inventory or CRC error")
    for url, row in files.items():
      path_parts = PurePosixPath(url[1:])
      if path_parts.is_absolute() or ".." in path_parts.parts or url != "/" + str(path_parts):
        raise ValueError("Unsafe MAX path")
      b = z.read(url[1:])
      digest = base64.b64encode(hashlib.sha256(b).digest()).decode()
      if row["integrity"] != "sha256-" + digest or row["bytes"] != len(b):
        raise ValueError(f"Bad MAX asset: {url}")
  return len(files)


if __name__ == "__main__":
  print(f"MAX {BUILD}: {verify_site()} verified assets and {len(SUPPORT)} support files")
