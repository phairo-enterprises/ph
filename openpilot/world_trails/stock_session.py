"""Run a temporary, read-only MAX telemetry session beside the installed openpilot."""
import importlib.util
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
DATABASE = Path("/data/wf-stock-session/recordings/routes.sqlite3")


def load_bundle(directory=HERE, roots=(Path("/data/openpilot"), Path("/data/pythonpath"))):
  # AGNOS supplies openpilot and its compiled dependencies. Only world_trails comes from this package.
  for root in roots:
    if root.is_dir() and str(root) not in sys.path:
      sys.path.insert(0, str(root))
  import openpilot
  name = "openpilot.world_trails"
  spec = importlib.util.spec_from_file_location(name, directory / "__init__.py", submodule_search_locations=[str(directory)])
  module = importlib.util.module_from_spec(spec)
  sys.modules[name] = module
  spec.loader.exec_module(module)
  openpilot.world_trails = module


def stop_session(signum, frame):
  raise KeyboardInterrupt


def capture_file(hud, ready_fd=None):
  from openpilot.world_trails.recorder import capture, create_source, FREE_RESERVE
  from openpilot.world_trails.storage import TripStore
  import shutil
  DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  if shutil.disk_usage(DATABASE.parent).free < FREE_RESERVE:
    raise RuntimeError("Recorder needs at least 2 GiB available.")
  os.nice(10)
  sm, calibrator, to_pose = create_source()
  with TripStore(DATABASE) as store:
    if ready_fd is not None:
      with os.fdopen(ready_fd, "wb") as ready:
        ready.write(b"1")
    print("Recorder connected to openpilot. Waiting for valid vehicle motion or positioning.", flush=True)
    capture(sm, calibrator, to_pose, store, db_path=DATABASE, hud_path=hud)


def serve(*, archive_only=False, continue_session=lambda: True, ready_fd=None):
  from openpilot.world_trails.stock_server import StockPhoneServer
  from openpilot.world_trails.storage import reader
  with tempfile.TemporaryDirectory(prefix="wf-stock-", dir="/dev/shm") as tmp:
    hud = Path(tmp) / "live.json"
    with StockPhoneServer(DATABASE, reader, HERE / "offline-site.zip", hud) as server:
      server.timeout = .25
      print(f"Join the comma hotspot and open {server.origin}/. Ctrl+C ends the session.", flush=True)
      if archive_only:
        print("Parked replay is ready. Open Driving trails to select an imported route.", flush=True)
        while True:
          server.refresh()
          server.handle_request()
      command = [sys.executable, str(HERE / "stock_session.py"), "--capture", str(hud)]
      if ready_fd is not None:
        command.append(str(ready_fd))
      with subprocess.Popen(command, pass_fds=(() if ready_fd is None else (ready_fd,))) as recorder:
        if ready_fd is not None:
          os.close(ready_fd)
        try:
          while recorder.poll() is None and continue_session():
            server.refresh()
            server.handle_request()
          if recorder.returncode:
            raise RuntimeError(f"The recorder stopped (exit {recorder.returncode}). See the terminal above.")
        finally:
          server.retired.set()
          if recorder.poll() is None:
            recorder.terminate()
            try:
              recorder.wait(timeout=8)
            except subprocess.TimeoutExpired:
              recorder.kill()


def main(argv):
  os.umask(0o077)
  sys.dont_write_bytecode = True
  os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
  for sig in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(sig, stop_session)
  load_bundle()
  if argv == ["--phone-session"] or argv == ["--stop"] or argv[:1] == ["--phone-worker"]:
    from openpilot.world_trails import stock_detached
    if argv == ["--phone-session"]:
      stock_detached.launch(HERE / "stock_session.py")
    elif argv == ["--stop"]:
      stock_detached.stop()
    else:
      stock_detached.run(serve, int(argv[1]))
    return 0
  if argv[:1] == ["--import"]:
    from openpilot.world_trails import backfill
    options = argv[1:]
    if not any(arg in ("--db", "--output") or arg.startswith(("--db=", "--output=")) for arg in options):
      options = ["--db", str(DATABASE), *options]
    return backfill.main(options)
  if argv == ["--import-and-serve"]:
    from openpilot.world_trails import backfill
    from openpilot.world_trails.storage import reader
    result = backfill.main(["--db", str(DATABASE), "--route", "latest"])
    if result:
      try:
        with reader(DATABASE) as stored:
          if not stored.trips():
            return result
      except (OSError, sqlite3.Error):
        return result
      print("The latest drive was not imported. Serving previously saved trips.", flush=True)
    serve(archive_only=True)
    return 0
  if argv == ["--check"]:
    from openpilot.world_trails.offline_site import OfflineSite
    from openpilot.world_trails.recorder import create_source
    if "index.html" not in OfflineSite(HERE / "offline-site.zip").files:
      raise RuntimeError("The packaged game has no index.html.")
    create_source()
    print("Packaged game and installed openpilot subscriber bindings loaded. Vehicle data awaits a route.")
  elif len(argv) in (2, 3) and argv[0] == "--capture":
    capture_file(Path(argv[1]), int(argv[2]) if len(argv) == 3 else None)
  elif not argv:
    serve()
  else:
    raise ValueError("Use --check, --import [route options], --import-and-serve, or no arguments for live capture.")
  return 0


if __name__ == "__main__":
  try:
    # Non-login SSH commands may bypass AGNOS /etc/profile, which activates this environment.
    venv = Path("/usr/local/venv")
    interpreter = venv / "bin/python"
    if Path("/AGNOS").exists() and interpreter.is_file() and Path(sys.prefix).resolve() != venv.resolve():
      os.execv(str(interpreter), [str(interpreter), str(HERE / "stock_session.py"), *sys.argv[1:]])
    sys.exit(main(sys.argv[1:]))
  except KeyboardInterrupt:
    pass
  except (ImportError, OSError, RuntimeError, ValueError, AttributeError) as err:
    sys.exit(f"MAX telemetry: {err}")
