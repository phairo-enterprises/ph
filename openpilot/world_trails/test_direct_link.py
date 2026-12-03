from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as Result
import unittest
from unittest.mock import patch

from openpilot.world_trails import direct_link as link


class DirectLinkTests(unittest.TestCase):
  def setUp(self):
    state = ExitStack()
    self.addCleanup(state.close)
    folder = Path(state.enter_context(tempfile.TemporaryDirectory()))
    for name in ("CONFIG", "SESSION", "READY", "MAC_FILE"):
      state.enter_context(patch.object(link, name, folder / name))
    self.data = link.credentials(link.CONFIG)
    link.MAC_FILE.write_text(self.data["mac"])
    state.enter_context(patch.object(link, "wifi_ipv4", return_value=link.ADDRESS))
    self.previous = "42657552-79f3-4f75-90fb-027f1df9dd6b"
    self.active = self.previous
    self.profiles = set()
    self.commands = []
    def network(*args, input_data=None, check=True):
      self.commands.append((args, input_data))
      output = ""
      if args[0] == "nmcli":
        if "--active" in args: output = (self.active + ":wlan0\n") if self.active else ""
        elif "show" in args: output = "\n".join(self.profiles)
        elif "add" in args: self.profiles.add(args[args.index("connection.uuid") + 1])
        elif "down" in args: self.active = ""
        elif "up" in args: self.active = args[args.index("uuid") + 1]
        else: self.fail(f"unexpected network operation {args[:3]}")
      elif args[:2] != ("sudo", "-n"):
        self.fail(f"unexpected tool {args[0]}")
      return Result(stdout=output, returncode=1 if "-C" in args else 0)
    state.enter_context(patch.object(link, "command", side_effect=network))

  def test_saved_qr_no_secret_in_commands_and_prior_lan_restored(self):
    self.assertEqual(link.CONFIG.stat().st_mode & 0o777, 0o600)
    self.assertEqual(self.data, link.credentials(link.CONFIG))
    control = link.DirectLink()
    self.assertIsNone(link.join_details())
    control.enable()
    self.assertEqual(link.join_details()["wifiQR"], f"WIFI:T:WPA;S:{self.data['ssid']};P:{self.data['key']};;")
    self.assertEqual(link.join_details()["url"], link.URL)
    self.assertFalse(link.direct_active("192.168.43.1"))
    self.assertTrue(link.direct_active(link.ADDRESS))
    for args, _ in self.commands:
      self.assertNotIn(self.data["key"], " ".join(args))
    activation = [i for i, (args, data) in enumerate(self.commands) if "up" in args and data]
    self.assertEqual(len(activation), 1)
    self.assertTrue(all(i < activation[0] for i, (args, _) in enumerate(self.commands) if "restore" in " ".join(args)))
    self.assertEqual(self.commands[activation[0]][1], "802-11-wireless-security.psk:" + self.data["key"] + "\n")
    prior = len(self.commands)
    control.enable()
    self.assertTrue(all("--active" in args for args, _ in self.commands[prior:]))
    control.stop()
    self.assertEqual(self.active, self.previous)
    self.assertIsNone(link.join_details())
    self.assertFalse(link.SESSION.exists())

  def test_guard_is_ipv4_ipv6_interface_scoped_and_no_egress(self):
    link.guard(True)
    rules = [data for args, data in self.commands if "restore" in args[2]]
    self.assertEqual(len(rules), 2)
    ipv4, ipv6 = rules
    self.assertIn("--sport 68 --dport 67", ipv4)
    self.assertIn("-d 192.168.66.1 -p tcp --dport 12783 -j RETURN", ipv4)
    self.assertIn("! -i wlan0 -d 192.168.66.1", ipv4)
    for payload in rules:
      self.assertIn("-i wlan0 -j WF_TRAIL_WIFI", payload)
      self.assertIn("-A WF_TRAIL_WIFI -j DROP", payload)
      self.assertNotIn("-F ", payload)
      self.assertNotIn("ACCEPT", payload)
    self.assertNotIn("RETURN", ipv6)

  def test_stale_or_replaced_network_identifiers_withdraw_code_free_access(self):
    ctl = link.DirectLink()
    ctl.enable()
    link.MAC_FILE.write_text("10:20:30:40:50:60")
    self.assertFalse(link.direct_active(link.ADDRESS))
    link.MAC_FILE.write_text(self.data["mac"])
    status = link.read_json(link.READY)
    link.atomic_json(link.READY, dict(status, monotonic=status["monotonic"] - 6))
    self.assertFalse(link.direct_active(link.ADDRESS))
    self.active = "be8a5569-d219-4c3c-9cc1-54d564023af2"
    ctl.stop()
    self.assertEqual(self.active, "be8a5569-d219-4c3c-9cc1-54d564023af2")

  def test_failure_before_firewall_cannot_activate_ap(self):
    ctl = link.DirectLink()
    with patch.object(link, "guard", side_effect=RuntimeError):
      with self.assertRaises(RuntimeError):
        ctl.enable()
    self.assertEqual(self.active, self.previous)
    self.assertFalse(link.direct_active(link.ADDRESS))
    ctl.stop()
    self.assertFalse(link.SESSION.exists())

  def test_missing_or_special_state_file_returns_quickly(self):
    self.assertFalse(link.direct_active(link.ADDRESS))
    os.mkfifo(link.READY)
    self.assertFalse(link.direct_active(link.ADDRESS))


if __name__ == "__main__":
  unittest.main()
