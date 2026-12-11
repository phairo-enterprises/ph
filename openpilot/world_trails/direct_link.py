"""One saved Wi-Fi join for the dedicated comma 4 phone network. No vehicle bus access."""
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import time
import uuid

from openpilot.local_remote.controller import wifi_ipv4

ADDRESS = "192.168.66.1"
URL = "http://" + ADDRESS + ":12783/"
IFACE = "wlan0"
CONFIG = Path("/data/world_trails/direct-link.json")
SESSION = Path("/dev/shm/wf-direct-session.json")
READY = Path("/dev/shm/wf-direct-ready.json")
MAC_FILE = Path("/sys/class/net") / IFACE / "address"
POLICY = Path("/run/NetworkManager/conf.d/99-world-trails-direct.conf")
CHAIN = "WF_TRAIL_WIFI"


def read_json(path):
  fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
  with os.fdopen(fd, "rb") as stream:
    meta = os.fstat(fd)
    if not stat.S_ISREG(meta.st_mode) or meta.st_size > 2048:
      raise ValueError("invalid direct-link state file")
    raw = stream.read(2049)
    if len(raw) > 2048:
      raise ValueError("oversized direct-link state")
    return json.loads(raw)


def atomic_json(path, data, *, initialize=False):
  fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".wf-direct-")
  try:
    with os.fdopen(fd, "w") as stream:
      json.dump(data, stream, separators=(",", ":"))
      stream.flush()
      os.fsync(stream.fileno())
    if initialize:
      try:
        os.link(tmp, path)
      except FileExistsError:
        return
      root = os.open(path.parent, os.O_DIRECTORY)
      try:
        os.fsync(root)
      finally:
        os.close(root)
    else:
      os.replace(tmp, path)
  finally:
    Path(tmp).unlink(missing_ok=True)


def credentials(path):
  if not path.exists():
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mac = bytes([2]) + secrets.token_bytes(5)
    atomic_json(path, {"ssid": "WorldsFastest-" + secrets.token_hex(3), "key": secrets.token_hex(16),
                       "uuid": str(uuid.uuid4()), "mac": mac.hex(":")}, initialize=True)
  config = read_json(path)
  if (not re.fullmatch(r"WorldsFastest-[a-f0-9]{6}", config["ssid"])
      or not re.fullmatch(r"[a-f0-9]{32}", config["key"]) or str(uuid.UUID(config["uuid"])) != config["uuid"]
      or not re.fullmatch(r"02(:[0-9a-f]{2}){5}", config["mac"])):
    raise ValueError("invalid saved direct network")
  return config


def ready_status(address):
  if address != ADDRESS:
    return None
  try:
    status = read_json(READY)
    age = time.monotonic() - status["monotonic"]
    # NetworkManager changes the interface MAC on entering/leaving this specific profile.
    # Check the live kernel identity as well as the supervisor's recent active-profile check.
    if 0 <= age <= 5 and MAC_FILE.read_text().strip().lower() == status["mac"] and wifi_ipv4() == ADDRESS:
      return status
  except (OSError, ValueError, TypeError, KeyError):
    pass
  return None


def direct_active(address):
  return ready_status(address) is not None


def join_details():
  status = ready_status(ADDRESS)
  if status:
    try:
      data = read_json(CONFIG)
      if data["uuid"] == status["uuid"] and data["mac"] == status["mac"]:
        return {"ssid": data["ssid"], "wifiQR": f"WIFI:T:WPA;S:{data['ssid']};P:{data['key']};;", "url": URL}
    except (OSError, ValueError, TypeError, KeyError):
      pass
  return None


def command(*args, input_data=None, check=True):
  # Secrets reach NetworkManager over stdin. Never log command input or output.
  run = subprocess.run(list(args), input=input_data, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       env={**os.environ, "LC_ALL": "C"}, timeout=18, check=False)
  if check and run.returncode:
    raise RuntimeError(f"{args[0]} failed ({run.returncode})")
  return run


def active_uuid():
  output = command("nmcli", "-t", "-e", "no", "-f", "UUID,DEVICE", "connection", "show", "--active").stdout
  return next((line.split(":", 1)[0] for line in output.splitlines() if line.endswith(":" + IFACE)), "")


def profile_exists(profile):
  return profile in command("nmcli", "-g", "UUID", "connection", "show").stdout.splitlines()


def block_autoconnect():
  # A connection-level "down" permits NetworkManager to choose a different saved profile.
  command("nmcli", "device", "set", IFACE, "autoconnect", "no")


def permanent_mac():
  # The live MAC can be the cloned AP address, even during supervisor recovery.
  path = command("nmcli", "-g", "GENERAL.DBUS-PATH", "device", "show", IFACE).stdout.strip()
  nm = "org.freedesktop.NetworkManager"
  value = command("busctl", "get-property", nm, path, nm + ".Device.Wireless", "PermHwAddress").stdout.strip().lower()
  match = re.fullmatch(r's "([0-9a-f]{2}(?::[0-9a-f]{2}){5})"', value)
  if not match:
    raise RuntimeError("missing permanent Wi-Fi address")
  return match[1]


def wifi_profiles():
  output = command("nmcli", "-t", "-e", "no", "-f", "UUID,TYPE,AUTOCONNECT", "connection", "show").stdout
  profiles = {}
  for row in output.splitlines():
    profile, kind, auto = row.split(":")
    if kind not in ("wifi", "802-11-wireless"):
      continue
    if auto not in ("yes", "no") or str(uuid.UUID(profile)) != profile:
      raise RuntimeError("invalid Wi-Fi profile status")
    profiles[profile] = auto
  return profiles


def automatic_wifi_profiles(profiles):
  mac = None
  for profile, auto in profiles.items():
    if auto == "no":
      continue
    fields = "connection.interface-name,802-11-wireless.mac-address,802-11-wireless.mac-address-blacklist"
    name, bound, denied = command("nmcli", "-e", "no", "-g", fields, "connection", "show", "uuid", profile).stdout.splitlines()
    if name and name != IFACE:
      continue
    if bound or denied:
      mac = mac or permanent_mac()
      if (bound and bound.lower() != mac) or mac in re.split(r"[,;\s]+", denied.lower()):
        continue
    yield profile


def require_manual_wifi():
  # A daemon restart can forget the adapter flag. Persist only the autoconnect bit on
  # compatible profiles through NetworkManager. Explicit parked maintenance stays possible.
  profiles = list(automatic_wifi_profiles(wifi_profiles()))
  for profile in profiles:
    command("nmcli", "connection", "modify", "uuid", profile, "connection.autoconnect", "no")
  if profiles:
    saved = wifi_profiles()
    if any(saved.get(profile) != "no" for profile in profiles) or any(automatic_wifi_profiles(saved)):
      raise RuntimeError("automatic Wi-Fi policy was not confirmed")


def restrict_wifi(profile):
  # The per-boot device allowlist covers daemon restarts during partial profile writes.
  # Keep this rule across crashes and failed cleanup, including on read-only AGNOS.
  if str(uuid.UUID(profile)) != profile:
    raise ValueError("invalid direct profile")
  header = "[device-world-trails-direct]"
  rule = f"{header}\nmatch-device=interface-name:{IFACE}\nallowed-connections=uuid:{profile}\n"
  try:
    block_autoconnect()
    if POLICY.exists():
      if POLICY.read_text() != rule:
        raise RuntimeError("unexpected direct network policy")
    else:
      tmp = str(POLICY) + ".tmp"
      command("sudo", "-n", "install", "-D", "-m", "0644", "/dev/stdin", tmp, input_data=rule)
      command("sudo", "-n", "mv", "-f", tmp, str(POLICY))
    config = command("sudo", "-n", "NetworkManager", "--print-config").stdout
    section = config.partition(header + "\n")[2].partition("\n[")[0]
    if not set(rule.splitlines()[1:]).issubset(section.splitlines()):
      raise RuntimeError("direct network policy is masked")
    command("sudo", "-n", "nmcli", "general", "reload", "conf")
  finally:
    # Attempt persistent protection even if the runtime rule cannot be installed.
    require_manual_wifi()


def install_profile(data):
  if profile_exists(data["uuid"]):
    return
  # In-memory profile, never autoconnected by NetworkManager. The supervisor owns the AP lifecycle.
  command("nmcli", "connection", "add", "save", "no", "type", "wifi", "ifname", IFACE,
          "con-name", data["ssid"], "ssid", data["ssid"], "connection.uuid", data["uuid"], "connection.autoconnect", "no",
          "wifi.mode", "ap", "wifi.band", "bg", "wifi.cloned-mac-address", data["mac"], "wifi.ap-isolation", "1",
          "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.proto", "rsn", "wifi-sec.pairwise", "ccmp",
          "wifi-sec.group", "ccmp", "wifi-sec.psk-flags", "2", "ipv4.method", "shared",
          "ipv4.addresses", ADDRESS + "/24", "ipv4.never-default", "yes", "ipv6.method", "disabled")


def guard(enable):
  # AGNOS's kernel provides xtables-legacy. Raw PREROUTING precedes NetworkManager's forwarding/NAT rules.
  # Leave interface clients just local DHCP and the read-only trail HTTP origin. The AP does not route Internet traffic.
  for version in ("iptables", "ip6tables"):
    xt = ("sudo", "-n", version + "-legacy", "-w", "3", "-t", "raw")
    hook = ("PREROUTING", "-i", IFACE, "-j", CHAIN)
    present = command(*xt, "-C", *hook, check=False).returncode == 0
    wrong_interface = ("PREROUTING", "!", "-i", IFACE, "-d", ADDRESS, "-p", "tcp", "--dport", "12783", "-j", "DROP")
    other_present = version == "iptables" and command(*xt, "-C", *wrong_interface, check=False).returncode == 0
    if enable:
      # Restore the *named chain only*, in one transaction. Other firewall rules survive.
      rules = [f"*raw\n:{CHAIN} - [0:0]"]
      if version == "iptables":
        for target in (ADDRESS, "255.255.255.255"):
          rules.append(f"-A {CHAIN} -d {target} -p udp --sport 68 --dport 67 -j RETURN")
        rules.append(f"-A {CHAIN} -d {ADDRESS} -p tcp --dport 12783 -j RETURN")
      rules.append(f"-A {CHAIN} -j DROP")
      if not present:
        rules.append(f"-I PREROUTING 1 -i {IFACE} -j {CHAIN}")
      if version == "iptables" and not other_present:
        rules.append(f"-I PREROUTING 1 ! -i {IFACE} -d {ADDRESS} -p tcp --dport 12783 -j DROP")
      command("sudo", "-n", version + "-legacy-restore", "-w", "3", "--noflush", input_data="\n".join([*rules, "COMMIT", ""]))
    else:
      if other_present:
        command(*xt, "-D", *wrong_interface)
      if present:
        command(*xt, "-D", *hook)
      if command(*xt, "-S", CHAIN, check=False).returncode == 0:
        command(*xt, "-F", CHAIN)
        command(*xt, "-X", CHAIN)


class DirectLink:
  def __init__(self):
    self.guarded = False

  def enable(self):
    data = credentials(CONFIG)
    active = active_uuid()
    if not SESSION.exists():
      atomic_json(SESSION, {"uuid": data["uuid"]})
    elif not self.guarded and read_json(SESSION)["uuid"] != data["uuid"]:
      raise RuntimeError("direct Wi-Fi session does not match the saved profile")
    if not self.guarded or active != data["uuid"]:
      READY.unlink(missing_ok=True)
      try:
        restrict_wifi(data["uuid"])
      except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        if active and active != data["uuid"]:
          command("nmcli", "-w", "5", "device", "disconnect", IFACE)
        raise
    if active != data["uuid"]:
      if active:
        command("nmcli", "-w", "5", "device", "disconnect", IFACE)
      install_profile(data)
    if not self.guarded:
      guard(True)
      self.guarded = True
    if active != data["uuid"]:
      try:
        command("nmcli", "-w", "12", "connection", "up", "uuid", data["uuid"], "ifname", IFACE, "passwd-file", "/dev/stdin",
                input_data="802-11-wireless-security.psk:" + data["key"] + "\n")
      finally:
        # Explicit activation may reset the adapter's disconnect flag, even on a timeout.
        block_autoconnect()
        if active_uuid() not in ("", data["uuid"]):
          command("nmcli", "-w", "5", "device", "disconnect", IFACE)
    if active_uuid() != data["uuid"] or wifi_ipv4() != ADDRESS or MAC_FILE.read_text().strip().lower() != data["mac"]:
      raise RuntimeError("direct Wi-Fi profile has not acquired its dedicated address")
    atomic_json(READY, {"mac": data["mac"], "uuid": data["uuid"], "monotonic": time.monotonic()})

  def stop(self):
    READY.unlink(missing_ok=True)
    if not SESSION.exists():
      return
    # Legacy sessions may contain a previous network. Never select a fallback profile.
    profile = read_json(SESSION)["uuid"]
    if profile != read_json(CONFIG)["uuid"]:
      raise RuntimeError("direct Wi-Fi session does not match the saved profile")
    active = active_uuid()
    restrict_wifi(profile)
    if active == profile:
      command("nmcli", "-w", "5", "device", "disconnect", IFACE)
      if active_uuid() == profile:
        raise RuntimeError("direct network is still active")
    # Remove only the dedicated AP. Keep the session marker until cleanup succeeds so a
    # restarted supervisor can finish after an interrupted activation or firewall update.
    if profile_exists(profile):
      command("nmcli", "-w", "5", "connection", "delete", "uuid", profile)
    self.guarded = False
    guard(False)
    command("sudo", "-n", "rm", "-f", str(POLICY))
    command("sudo", "-n", "nmcli", "general", "reload", "conf")
    SESSION.unlink(missing_ok=True)


def main():
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog

  params = Params()
  link = DirectLink()
  try:
    try:
      while True:
        if params.get_bool("WorldTrailDirect"):
          link.enable()
        else:
          link.stop()
        time.sleep(2)
    finally:
      # Withdraw code-free access and release the dedicated AP, even after partial setup.
      link.stop()
  except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as error:
    # Signal a fault for managed retry without sending Wi-Fi credentials in crash locals.
    cloudlog.warning("World trail direct Wi-Fi unavailable (%s)", type(error).__name__)
    raise SystemExit(1) from None


if __name__ == "__main__":
  main()
