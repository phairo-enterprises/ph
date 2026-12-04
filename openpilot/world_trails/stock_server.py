"""Read-only phone service on the active stock comma Wi-Fi access point."""
import ipaddress
import os
import subprocess
import time
from uuid import UUID

from .phone import PhoneServer, PORT


ADDRESS = "192.168.43.1"
SUBNET = ipaddress.IPv4Network("192.168.43.0/24")


def nm_fields(*args):
  result = subprocess.run(["nmcli", "--escape", "no", *args], env={**os.environ, "LC_ALL": "C"},
                          capture_output=True, text=True, timeout=2, check=True)
  return result.stdout.splitlines()


def tether_active(read=nm_fields):
  """Check the assigned wlan0 address AND the mode of its active profile."""
  try:
    active = read("-g", "GENERAL.CON-UUID,IP4.ADDRESS", "device", "show", "wlan0")
    if len(active) < 2 or ADDRESS + "/24" not in active[1:]:
      return False
    profile = str(UUID(active[0]))
    fields = "connection.id,802-11-wireless.mode,802-11-wireless-security.key-mgmt,ipv4.method"
    name, mode, security, method = read("-g", fields, "connection", "show", "uuid", profile)
    return name == "Hotspot" and mode == "ap" and security in ("wpa-psk", "sae") and method == "shared"
  except (OSError, ValueError, subprocess.SubprocessError):
    return False


def tether_peer(peer):
  try:
    address = ipaddress.IPv4Address(peer)
    return address in SUBNET and address not in (SUBNET.network_address, SUBNET.broadcast_address,
                                                 ipaddress.IPv4Address(ADDRESS))
  except ipaddress.AddressValueError:
    return False


class StockPhoneServer(PhoneServer):
  def __init__(self, db_path, read_db, site_zip, hud_path, *, port=PORT):
    if not tether_active():
      raise RuntimeError("Turn on the comma four's stock tethering hotspot in Network settings.")
    self.last_verified = time.monotonic()
    super().__init__(ADDRESS, db_path, read_db, port=port, direct=True, site_zip=site_zip, hud_path=hud_path)
    if not self.site or "index.html" not in self.site.files:
      self.server_close()
      raise RuntimeError("The package needs an offline-site.zip containing index.html.")

  def refresh(self):
    if time.monotonic() - self.last_verified >= 1:
      if not tether_active():
        self.retired.set()
        raise RuntimeError("The stock hotspot disconnected. The session ended.")
      self.last_verified = time.monotonic()

  def direct_peer_allowed(self, peer):
    return (not self.retired.is_set() and time.monotonic() - self.last_verified < 2 and tether_peer(peer))

  def verify_request(self, request, client_address):
    return self.direct_peer_allowed(client_address[0])
