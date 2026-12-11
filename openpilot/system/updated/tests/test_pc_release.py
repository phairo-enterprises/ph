import subprocess
import unittest
from unittest.mock import patch

from openpilot.system.updated import pc_release as release


class TestPCRelease(unittest.TestCase):
  def test_exact_ref(self):
    head = "b" * 40
    ref = f"refs/heads/{release.CHANNEL}"
    with patch.object(subprocess, "check_output", return_value=f"{head}\t{ref}\n") as cmd:
      release.verify_remote(".", head)
      assert cmd.call_args.args[0][-5:] == ["ls-remote", "--refs", "--exit-code", release.ORIGIN, ref]
      assert cmd.call_args.kwargs["timeout"] == 45

  def test_no_substitution_or_partial_match(self):
    head = "b" * 40
    ref = f"refs/heads/{release.CHANNEL}"
    for text in ("", f"{'c' * 40}\t{ref}", f"{head}\t{ref}-next", f"{head}\t{ref}\n{head}\t{ref}"):
      with self.subTest(reply=text), patch.object(subprocess, "check_output", return_value=text):
        with self.assertRaises(RuntimeError):
          release.verify_remote(".", head)
    with patch.object(subprocess, "check_output") as cmd:
      with self.assertRaises(RuntimeError):
        release.verify_remote(".", "b" * 7)
      cmd.assert_not_called()

  def test_no_offline_success(self):
    for error in (subprocess.CalledProcessError(2, ["git"]), subprocess.TimeoutExpired(["git"], 45)):
      with self.subTest(reason=error), patch.object(subprocess, "check_output", side_effect=error):
        with self.assertRaises(type(error)):
          release.verify_remote(".", "b" * 40)
