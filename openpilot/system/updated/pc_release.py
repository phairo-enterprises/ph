"""Read-only remote verification for the offline PC installation channel."""
import re
import subprocess

CHANNEL = "verify/comma4-pc-20261211-v1"
ORIGIN = "https://github.com/phairo-enterprises/ph.git"


def verify_remote(root: str, head: str) -> None:
  """Require an exact positive HTTPS response. No cached or offline success."""
  ref = f"refs/heads/{CHANNEL}"
  if not re.fullmatch(r"[a-f0-9]{40}", head):
    raise RuntimeError("Invalid local PC release identity")
  remote = subprocess.check_output(
    ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
     "-c", "http.sslVerify=true", "-c", "http.followRedirects=false",
     "ls-remote", "--refs", "--exit-code", ORIGIN, ref],
    cwd=root, timeout=45, encoding="utf-8", stderr=subprocess.STDOUT,
  )
  if remote.splitlines() != [f"{head}\t{ref}"]:
    raise RuntimeError("PC release differs from the published revision. Check for a reviewed PC installer.")
