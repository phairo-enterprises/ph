"""One phone session. Linux abstract sockets disappear when the owning process exits."""
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import tempfile


def socket_name():
  return "\0wf-max-telemetry-" + str(os.getuid())


def same_owner(connection):
  cred = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
  return struct.unpack("3i", cred)[1] == os.getuid()


def keep_running(listener):
  try:
    connection, _ = listener.accept()
  except BlockingIOError:
    return True
  with connection:
    connection.settimeout(.25)
    try:
      if same_owner(connection) and connection.recv(32) == b"stop":
        connection.sendall(b"ok")
        return False
    except OSError:
      pass
  return True


def stop():
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
    connection.settimeout(5)
    try:
      connection.connect(socket_name())
    except ConnectionRefusedError:
      print("No detached phone session is running.")
      return
    if not same_owner(connection):
      raise RuntimeError("The phone session belongs to another device user.")
    connection.sendall(b"stop")
    if connection.recv(2) != b"ok":
      raise RuntimeError("The phone session did not acknowledge its stop request.")
    print("Phone session is stopping and saving its remaining samples.")


def run(serve, ready_fd):
  with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
    listener.bind(socket_name())
    listener.listen(2)
    listener.setblocking(False)
    serve(continue_session=lambda: keep_running(listener), ready_fd=ready_fd)


def launch(script: Path):
  read_fd, write_fd = os.pipe()
  with os.fdopen(read_fd, "rb") as ready, os.fdopen(write_fd, "wb") as sender, tempfile.TemporaryFile() as log:
    process = subprocess.Popen([sys.executable, str(script), "--phone-worker", str(write_fd)],
                               stdin=subprocess.DEVNULL, stdout=log, stderr=log, pass_fds=(write_fd,),
                               start_new_session=True)
    sender.close()
    if select.select([ready], [], [], 40)[0] and ready.read(1) == b"1":
      print("Phone session ready at http://192.168.43.1:12783/. The laptop can disconnect. "
            "The session ends on hotspot loss or reboot, or with --stop.")
      return
    process.terminate()
    try:
      process.wait(timeout=10)
    except subprocess.TimeoutExpired:
      process.kill()
      process.wait()
    log.seek(0)
    reason = log.read()[-1200:].decode("utf-8", "replace").strip()
    raise RuntimeError(reason or "The phone session did not finish starting.")
