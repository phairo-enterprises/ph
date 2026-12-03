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
                       timeout=18, check=False)
  if check and run.returncode:
    raise RuntimeError(f"{args[0]} failed ({run.returncode})")
  return run


def active_uuid():
  output = command("nmcli", "-t", "-e", "no", "-f", "UUID,DEVICE", "connection", "show", "--active").stdout
  return next((line.split(":", 1)[0] for line in output.splitlines() if line.endswith(":" + IFACE)), "")


def install_profile(data):
  profiles = command("nmcli", "-g", "UUID", "connection", "show").stdout.splitlines()
  if data["uuid"] in profiles:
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
      atomic_json(SESSION, {"uuid": data["uuid"], "previous": active if active != data["uuid"] else ""})
    if active != data["uuid"]:
      READY.unlink(missing_ok=True)
      install_profile(data)
    if not self.guarded:
      guard(True)
      self.guarded = True
    if active != data["uuid"]:
      command("nmcli", "-w", "12", "connection", "up", "uuid", data["uuid"], "ifname", IFACE, "passwd-file", "/dev/stdin",
              input_data="802-11-wireless-security.psk:" + data["key"] + "\n")
    if active_uuid() != data["uuid"] or wifi_ipv4() != ADDRESS or MAC_FILE.read_text().strip().lower() != data["mac"]:
      raise RuntimeError("direct Wi-Fi profile has not acquired its dedicated address")
    atomic_json(READY, {"mac": data["mac"], "uuid": data["uuid"], "monotonic": time.monotonic()})

  def stop(self):
    READY.unlink(missing_ok=True)
    if not SESSION.exists():
      return
    state = read_json(SESSION)
    active = active_uuid()
    if active == state["uuid"]:
      command("nmcli", "-w", "5", "connection", "down", "uuid", state["uuid"])
      active = active_uuid()
      if active == state["uuid"]:
        raise RuntimeError("direct network is still active")
    guard(False)
    self.guarded = False
    if not active and state["previous"]:
      # Respect a replacement network selected elsewhere; restore the old one if still available.
      command("nmcli", "-w", "5", "connection", "up", "uuid", state["previous"], "ifname", IFACE, check=False)
    SESSION.unlink(missing_ok=True)


def main():
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog

  params = Params()
  link = DirectLink()
  try:
    while True:
      try:
        if params.get_bool("WorldTrailDirect"):
          link.enable()
        else:
          link.stop()
        time.sleep(2)
      except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        cloudlog.warning("World trail direct Wi-Fi unavailable (%s)", type(error).__name__)
        # Undo a partial setup and restore the prior connection. Loss of validation also withdraws code-free access.
        try:
          link.stop()
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired):
          pass
        time.sleep(15)
  finally:
    link.stop()


if __name__ == "__main__":
  main()
