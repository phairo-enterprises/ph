"""Fault injection at the manager boundary, without car, camera or network access."""
import importlib.util
import multiprocessing
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from openpilot.system.manager.process_health import TRAIL_SERVICES, driving_failures, missing_processes
from openpilot.world_trails.display import trail_fault_label


def load_manager():
  # Load the real process lifecycle without requiring a native cereal build on the bench.
  path = Path(__file__).resolve().parents[1] / "system/manager/process.py"
  spec = importlib.util.spec_from_file_location("bench_manager", path)
  assert spec is not None and spec.loader is not None
  manager = importlib.util.module_from_spec(spec)
  log = Mock()
  log.ManagerState.ProcessState.new_message.side_effect = lambda: NS(running=False, shouldBeRunning=False)
  dependencies = {
    "setproctitle": Mock(), "openpilot.cereal": NS(log=log, messaging=Mock()),
    "openpilot.cereal.messaging": Mock(), "opendbc.car.structs": Mock(), "openpilot.system.sentry": Mock(),
    "openpilot.common.basedir": Mock(), "openpilot.common.params": Mock(), "openpilot.common.swaglog": Mock(),
  }
  with patch.dict(sys.modules, dependencies):
    spec.loader.exec_module(manager)
  return manager


def stopped(name):
  return NS(name=name, running=False, shouldBeRunning=True)


class TestServiceHealth(unittest.TestCase):
  def setUp(self):
    self.manager = load_manager()
    self.clock = self.manager.time = Mock()
    self.clock.monotonic.return_value = 1.

  def test_only_trail_services_are_new_exceptions(self):
    self.assertEqual(TRAIL_SERVICES, {"worldtraild", "worldtrailphone", "worldtrailwifi"})
    failures = [stopped(name) for name in TRAIL_SERVICES] + [stopped("mapd")]
    ignored = [NS(name="controlsd", running=True, shouldBeRunning=True),
               NS(name="camerad", running=False, shouldBeRunning=False)]
    self.assertFalse(driving_failures(missing_processes(failures + ignored)))
    for name in ("controlsd", "dmonitoringd", "dmonitoringmodeld", "camerad", "worldtraild2", "unknown"):
      with self.subTest(name=name):
        self.assertEqual(driving_failures(missing_processes(failures + [stopped(name)])), [name])
        with self.assertRaises(ValueError):
          self.manager.TrailProcess(name, "test", lambda *_: True)

  def test_observer_failure_and_recovery_with_real_children(self):
    # A real child exits, then a new child waits until released. Time advances only
    # for the manager. No machine-specific process or signal handling is needed.
    for name, caption in (("worldtraild", "Recording interrupted"), ("worldtrailwifi", "Trail Wi-Fi offline"),
                          ("worldtrailphone", "Trail server offline")):
      with self.subTest(name=name):
        reader, release = multiprocessing.Pipe(duplex=False)
        children = [multiprocessing.Process(target=reader.poll, args=(timeout,)) for timeout in (0, 10)]
        self.manager.Process = Mock(side_effect=children)
        service = self.manager.TrailProcess(name, "unused", lambda *_: True)

        def tick(now, service=service):
          self.clock.monotonic.return_value = now
          self.manager.ensure_running({service.name: service}.values(), True, None, None)
          missing = missing_processes([service.get_process_state_msg()])
          self.assertFalse(driving_failures(missing))
          return trail_fault_label(TRAIL_SERVICES.intersection(missing))

        try:
          tick(0.)
          children[0].join(5)
          self.assertEqual(children[0].exitcode, 0)
          self.assertEqual(tick(1.), caption)
          self.assertEqual(tick(2.99), caption)
          self.assertEqual(self.manager.Process.call_count, 1)
          self.assertEqual(tick(3.), "")
          self.assertEqual(self.manager.Process.call_count, 2)
          self.assertTrue(children[1].is_alive())
          self.assertEqual(tick(63.), "")
          self.assertEqual(service.retry_step, 0)
        finally:
          release.send_bytes(b"stop")
          release.close()
          reader.close()
          for child in children:
            if child.pid is not None:
              child.join(3)
              if child.is_alive():
                child.terminate()
                child.join(3)

  def test_fork_failures_back_off_and_disable_cancels_retry(self):
    self.manager.Process = Mock(side_effect=OSError("fork failed"))
    service = self.manager.TrailProcess("worldtraild", "unused", lambda started, *_: started)
    procs = {"worldtraild": service}.values()
    now = 1.
    for attempt, delay in enumerate((2., 8., 30., 120., 120.), start=1):
      self.clock.monotonic.return_value = now
      self.manager.ensure_running(procs, True, None, None)
      self.assertEqual(missing_processes([service.get_process_state_msg()]), ["worldtraild"])
      now += delay
      self.clock.monotonic.return_value = now - .01
      self.manager.ensure_running(procs, True, None, None)
      self.assertEqual(self.manager.Process.call_count, attempt)
    self.manager.ensure_running(procs, False, None, None)
    self.assertFalse(missing_processes([service.get_process_state_msg()]))
    self.assertIsNone(service.retry_at)
    self.assertEqual(service.retry_step, 0)

  def test_disk_reserve_surfaces_without_opening_or_deleting_routes(self):
    from openpilot.world_trails import recorder
    deps = {"openpilot.cereal": Mock(), "openpilot.common.swaglog": Mock(), "openpilot.selfdrive.locationd.helpers": Mock()}
    with patch.dict(sys.modules, deps), tempfile.TemporaryDirectory() as folder:
      db = Path(folder) / "routes.sqlite3"
      db.write_bytes(b"existing data")
      with patch.object(recorder, "DB_PATH", db), patch.object(recorder.os, "nice", create=True), \
           patch.object(recorder.shutil, "disk_usage", return_value=NS(free=recorder.FREE_RESERVE-1)), \
           patch.object(recorder, "TripStore") as store, self.assertRaises(SystemExit) as stop:
        recorder.main()
      self.assertEqual(stop.exception.code, 1)
      store.assert_not_called()
      self.assertEqual(db.read_bytes(), b"existing data")

  def test_bind_failure_clears_old_pairing_and_reaches_manager(self):
    # The interface probe imports Linux fcntl. No actual interface is used.
    with patch.dict(sys.modules, {"openpilot.local_remote.controller": Mock()}):
      from openpilot.world_trails import phone
    with tempfile.TemporaryDirectory() as folder:
      pairing = Path(folder) / "pair"
      pairing.touch()
      with patch.object(phone, "PAIR_FILE", pairing), patch.object(phone, "wifi_ipv4", return_value="192.168.66.1"), \
           patch.object(phone, "active_direct_interface", return_value=True), \
           patch.object(phone, "PhoneServer", side_effect=OSError("bind failed")), self.assertRaises(OSError):
        phone.serve_phone(Path(folder) / "unused")
      self.assertFalse(pairing.exists())
