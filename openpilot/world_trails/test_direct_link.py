from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as Result
import unittest
from unittest.mock import patch
import uuid

from openpilot.world_trails import direct_link as link


class DirectLinkTests(unittest.TestCase):
  def setUp(self):
    state = ExitStack()
    self.addCleanup(state.close)
    folder = Path(state.enter_context(tempfile.TemporaryDirectory()))
    for name in ("CONFIG", "SESSION", "READY", "MAC_FILE", "POLICY"):
      state.enter_context(patch.object(link, name, folder / name))
    self.data = link.credentials(link.CONFIG)
    link.MAC_FILE.write_text(self.data["mac"])
    state.enter_context(patch.object(link, "wifi_ipv4", return_value=link.ADDRESS))
    self.previous = "42657552-79f3-4f75-90fb-027f1df9dd6b"
    self.active = self.previous
    self.profiles = {self.previous}
    self.auto = True
    self.saved_auto = {self.previous: True}
    self.bindings = {self.previous: ("802-11-wireless", "", "", "")}
    self.permanent = "a8:b1:c2:d3:e4:f5"
    self.write_error = ""
    self.mask_policy = False
    self.allowed = ""
    self.reconnections: list[str] = []
    self.timeout: bool | str = False
    self.commands: list[tuple[tuple[str, ...], str | None]] = []

    def network(*args, input_data=None, check=True):
      self.commands.append((args, input_data))
      output = ""
      if args[0] == "nmcli":
        if "--active" in args:
          output = (self.active + ":wlan0\n") if self.active else ""
        elif "UUID,TYPE,AUTOCONNECT" in args:
          output = "".join(f"{key}:{self.bindings[key][0]}:{'yes' if auto else 'no'}\n" for key, auto in self.saved_auto.items())
          if self.data["uuid"] in self.profiles:
            output += self.data["uuid"] + ":802-11-wireless:no\n"
        elif "GENERAL.DBUS-PATH" in args:
          output = "/org/freedesktop/NetworkManager/Devices/3\n"
        elif args[-2] == "uuid" and "show" in args:
          self.assertEqual(args[4], "connection.interface-name,802-11-wireless.mac-address,802-11-wireless.mac-address-blacklist")
          output = "\n".join(self.bindings[args[-1]][1:]) + "\n"
        elif "modify" in args:
          self.assertEqual(args, ("nmcli", "connection", "modify", "uuid", args[4], "connection.autoconnect", "no"))
          self.assertFalse(self.auto)
          self.assertIn(args[4], self.saved_auto)
          if self.write_error == "rejected":
            raise RuntimeError("NetworkManager refused the change")
          if not self.write_error:
            self.saved_auto[args[4]] = False
        elif "show" in args:
          output = "\n".join(self.profiles)
        elif "add" in args:
          self.profiles.add(args[args.index("connection.uuid") + 1])
        elif "set" in args:
          self.assertEqual(args, ("nmcli", "device", "set", "wlan0", "autoconnect", "no"))
          self.auto = False
        elif "disconnect" in args:
          self.assertEqual(args[-3:], ("device", "disconnect", "wlan0"))
          self.auto = False
          self.active = ""
        elif "down" in args:
          self.active = ""
        elif "delete" in args:
          profile = args[args.index("uuid") + 1]
          self.assertEqual(profile, self.data["uuid"])
          self.assertNotEqual(profile, self.active)
          self.profiles.remove(profile)
        elif "up" in args:
          self.assertFalse(self.auto)
          self.active = args[args.index("uuid") + 1]
          self.assertEqual(self.active, self.allowed)
          self.assertEqual(self.active, self.data["uuid"])
          self.assertIn(self.active, self.profiles)
          self.auto = True  # Explicit activation can release the device disconnect flag.
          if self.timeout:
            if self.timeout == "fallback":
              self.active = self.previous
            raise subprocess.TimeoutExpired(args, 12)
        else:
          self.fail(f"unexpected network operation {args[:3]}")
        self.maybe_autoactivate()
      elif args[0] == "busctl":
        self.assertEqual(args[3:], ("/org/freedesktop/NetworkManager/Devices/3", "org.freedesktop.NetworkManager.Device.Wireless", "PermHwAddress"))
        output = f's "{self.permanent.upper()}"\n'
      elif args[:2] != ("sudo", "-n"):
        self.fail(f"unexpected tool {args[0]}")
      elif args[2] == "install":
        self.assertEqual(args[3:], ("-D", "-m", "0644", "/dev/stdin", str(link.POLICY) + ".tmp"))
        self.assertEqual(input_data, "[device-world-trails-direct]\nmatch-device=interface-name:wlan0\n"
                         + "allowed-connections=uuid:" + self.data["uuid"] + "\n")
        Path(args[-1]).write_text(input_data)
      elif args[2] == "mv":
        self.assertEqual(args[-1], str(link.POLICY))
        Path(args[-2]).replace(link.POLICY)
      elif args[2] == "NetworkManager":
        output = "" if self.mask_policy else link.POLICY.read_text()
      elif args[2] == "nmcli":
        self.assertEqual(args[3:], ("general", "reload", "conf"))
        self.reload_config()
      elif args[2] == "rm":
        self.assertEqual(args[3:], ("-f", str(link.POLICY)))
        self.assertFalse(self.saved_auto[self.previous])
        link.POLICY.unlink()
      return Result(stdout=output, returncode=1 if "-C" in args else 0)
    state.enter_context(patch.object(link, "command", side_effect=network))

  def reload_config(self):
    self.allowed = ""
    if link.POLICY.exists() and not self.mask_policy:
      self.allowed = link.POLICY.read_text().partition("allowed-connections=uuid:")[2].strip()

  def maybe_autoactivate(self):
    if not self.active and self.auto and self.saved_auto[self.previous] and self.allowed in ("", self.previous):
      self.reconnections.append(self.previous)
      self.active = self.previous

  def restart_network_manager(self):
    # Lose transient flags, the volatile AP and its activation. Check for outside Wi-Fi
    # before the supervisor has a chance to run again.
    self.auto = True
    self.active = ""
    self.profiles.discard(self.data["uuid"])
    self.reload_config()
    self.maybe_autoactivate()
    self.assertFalse(self.active)
    self.assertEqual(self.reconnections, [])

  def assert_offline(self):
    self.assertFalse(self.active)
    self.assertFalse(self.auto)
    self.assertFalse(self.saved_auto[self.previous])
    self.assertFalse(self.allowed)
    self.assertFalse(link.POLICY.exists())
    self.assertEqual(self.reconnections, [])
    self.assertEqual(self.profiles, {self.previous})
    self.assertFalse(link.SESSION.exists())
    self.assertFalse(link.READY.exists())

  def test_saved_credentials_are_private(self):
    self.assertEqual(link.CONFIG.stat().st_mode & 0o777, 0o600)

  def test_saved_qr_no_secret_in_commands_and_no_prior_lan_restored(self):
    self.assertEqual(self.data, link.credentials(link.CONFIG))
    control = link.DirectLink()
    self.assertIsNone(link.join_details())
    control.enable()
    self.assertFalse(self.auto)
    self.assertEqual(link.read_json(link.SESSION), {"uuid": self.data["uuid"]})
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
    self.assert_offline()
    self.assertIsNone(link.join_details())
    control.enable()
    self.assertEqual(self.data, link.credentials(link.CONFIG))
    self.assertTrue(link.direct_active(link.ADDRESS))
    control.stop()
    self.assert_offline()

  def test_guard_is_ipv4_ipv6_interface_scoped_and_no_egress(self):
    link.guard(True)
    rules = [data for args, data in self.commands if "restore" in args[2]]
    self.assertEqual(len(rules), 2)
    ipv4, ipv6 = rules
    assert ipv4 is not None and ipv6 is not None
    self.assertIn("--sport 68 --dport 67", ipv4)
    self.assertIn("-d 192.168.66.1 -p tcp --dport 12783 -j RETURN", ipv4)
    self.assertIn("! -i wlan0 -d 192.168.66.1", ipv4)
    for payload in (ipv4, ipv6):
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
    self.assertEqual(self.profiles, {self.previous})
    self.assertEqual(self.reconnections, [])

  def test_failure_before_firewall_cannot_activate_ap(self):
    ctl = link.DirectLink()
    with patch.object(link, "guard", side_effect=RuntimeError):
      with self.assertRaises(RuntimeError):
        ctl.enable()
    self.assertFalse(self.active)
    self.assertFalse(link.direct_active(link.ADDRESS))
    ctl.stop()
    self.assert_offline()

  def test_activation_timeout_reaches_supervisor_after_cleanup(self):
    self.timeout = True
    warnings = []
    modules = {
      "openpilot.common.params": Result(Params=lambda: Result(get_bool=lambda key: True)),
      "openpilot.common.swaglog": Result(cloudlog=Result(warning=lambda *args: warnings.append(args))),
    }
    with patch.dict(sys.modules, modules), self.assertRaises(SystemExit) as fault:
      link.main()
    self.assertEqual(fault.exception.code, 1)
    self.assertEqual(warnings, [("World trail direct Wi-Fi unavailable (%s)", "TimeoutExpired")])
    self.assert_offline()
    self.timeout = False
    retry = link.DirectLink()
    retry.enable()
    self.assertTrue(link.direct_active(link.ADDRESS))
    retry.stop()
    self.assert_offline()

  def test_unexpected_fallback_during_activation_is_disconnected(self):
    self.timeout = "fallback"
    ctl = link.DirectLink()
    with self.assertRaises(subprocess.TimeoutExpired):
      ctl.enable()
    ctl.stop()
    self.assert_offline()

  def test_crash_recovery_ignores_legacy_previous_network(self):
    link.DirectLink().enable()
    link.atomic_json(link.SESSION, {"uuid": self.data["uuid"], "previous": self.previous})
    self.auto = True
    link.DirectLink().stop()
    self.assert_offline()

  def test_daemon_restart_during_ap_recovery_shutdown_and_explicit_reenable(self):
    self.assertTrue(self.saved_auto[self.previous])
    ctl = link.DirectLink()
    ctl.enable()
    qr = link.join_details()
    self.restart_network_manager()
    ctl.enable()
    self.assertEqual(link.join_details(), qr)
    self.restart_network_manager()
    link.DirectLink().stop()
    self.assert_offline()
    self.restart_network_manager()
    ctl = link.DirectLink()
    ctl.enable()
    self.assertEqual(link.join_details(), qr)
    self.assertEqual(self.active, self.data["uuid"])
    ctl.stop()
    self.assert_offline()
    self.restart_network_manager()
    # Explicit parked maintenance can still activate the intact saved profile.
    self.active = self.previous
    link.DirectLink().stop()
    self.assertEqual(self.active, self.previous)

  def test_daemon_restart_after_partial_setup_and_failed_cleanup(self):
    ctl = link.DirectLink()
    with patch.object(link, "guard", side_effect=RuntimeError), self.assertRaises(RuntimeError):
      ctl.enable()
    self.restart_network_manager()
    with patch.object(link, "guard", side_effect=RuntimeError), self.assertRaises(RuntimeError):
      ctl.stop()
    self.restart_network_manager()
    link.DirectLink().stop()
    self.assert_offline()
    self.restart_network_manager()

  def test_policy_refusal_or_missing_readback_blocks_activation_and_retries(self):
    for reason in ("rejected", "ignored"):
      with self.subTest(reason=reason):
        self.write_error = reason
        self.saved_auto[self.previous] = True
        self.active = self.previous
        ctl = link.DirectLink()
        with self.assertRaises(RuntimeError):
          ctl.enable()
        with self.assertRaises(RuntimeError):
          ctl.stop()
        self.assertFalse(self.active)
        self.assertFalse(self.auto)
        self.assertFalse(link.READY.exists())
        self.assertTrue(link.SESSION.exists())
        self.assertFalse(any("up" in args for args, _ in self.commands))
        self.assertTrue(self.saved_auto[self.previous])
        self.restart_network_manager()
        self.assertEqual(self.allowed, self.data["uuid"])
        self.write_error = ""
        link.DirectLink().stop()
        self.assert_offline()
        self.restart_network_manager()

  def test_shadowed_rule_refuses_activation_but_persists_manual_selection(self):
    self.mask_policy = True
    ctl = link.DirectLink()
    with self.assertRaises(RuntimeError):
      ctl.enable()
    self.assertFalse(link.READY.exists())
    self.assertFalse(self.saved_auto[self.previous])
    self.restart_network_manager()
    self.mask_policy = False
    ctl.stop()
    self.assert_offline()

  def test_only_eligible_wifi_profiles_change_and_shutdown_rechecks(self):
    def saved(kind="802-11-wireless", name="", bound="", denied="", auto=True):
      key = str(uuid.uuid4())
      self.profiles.add(key)
      self.bindings[key] = (kind, name, bound, denied)
      self.saved_auto[key] = auto
      return key

    eligible = {self.previous, saved(name="wlan0"), saved(kind="wifi", bound=self.permanent.upper())}
    unrelated = {saved(name="wlan1"), saved(bound="AA:BB:CC:DD:EE:FF"), saved(denied=self.permanent.upper()),
                 saved(kind="gsm"), saved(kind="802-3-ethernet")}
    manual = saved(auto=False)
    ctl = link.DirectLink()
    ctl.enable()
    added = saved()
    ctl.stop()
    eligible.add(added)
    self.assertEqual({key for key, auto in self.saved_auto.items() if auto}, unrelated)
    self.assertEqual(self.profiles, eligible | unrelated | {manual})
    self.assertCountEqual([args[4] for args, _ in self.commands if "modify" in args], eligible)
    self.restart_network_manager()

  def test_lost_ap_restarts_without_external_fallback(self):
    ctl = link.DirectLink()
    ctl.enable()
    self.active = ""
    link.DirectLink().enable()
    self.assertTrue(link.direct_active(link.ADDRESS))
    link.DirectLink().stop()
    self.assert_offline()

  def test_failed_identity_check_cannot_leave_access_or_reconnect(self):
    ctl = link.DirectLink()
    ctl.enable()
    link.MAC_FILE.write_text("10:20:30:40:50:60")
    with self.assertRaises(RuntimeError):
      ctl.enable()
    self.assertFalse(link.direct_active(link.ADDRESS))
    ctl.stop()
    self.assert_offline()

  def test_interrupted_cleanup_retries_without_reconnecting(self):
    ctl = link.DirectLink()
    ctl.enable()
    with patch.object(link, "guard", side_effect=RuntimeError), self.assertRaises(RuntimeError):
      ctl.stop()
    self.assertTrue(link.SESSION.exists())
    self.assertFalse(link.direct_active(link.ADDRESS))
    link.DirectLink().stop()
    self.assert_offline()

  def test_idle_and_unrelated_session_do_not_change_saved_networks(self):
    link.DirectLink().stop()
    self.assertFalse(self.commands)
    link.atomic_json(link.SESSION, {"uuid": self.previous})
    with self.assertRaises(RuntimeError):
      link.DirectLink().stop()
    self.assertFalse(self.commands)
    self.assertEqual(self.active, self.previous)
    self.assertEqual(self.profiles, {self.previous})

  def test_missing_or_special_state_file_returns_quickly(self):
    self.assertFalse(link.direct_active(link.ADDRESS))
    os.mkfifo(link.READY)
    self.assertFalse(link.direct_active(link.ADDRESS))


if __name__ == "__main__":
  unittest.main()
