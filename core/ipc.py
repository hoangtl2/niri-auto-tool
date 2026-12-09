"""One newline-delimited command and JSON reply per local connection."""

import json
import os
import socket
import socketserver
import stat
import struct
import threading
from pathlib import Path

COMMANDS = ("toggle-chat", "toggle-click", "stop-all", "status")


def socket_path() -> Path:
    runtime = os.getenv("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "niri-auto-tool.sock"
    return Path(f"/tmp/niri-auto-tool-{os.getuid()}.sock")


def status(chat=None, click=None) -> dict:
    states = {
        key: {"running": worker.is_running, "count": worker.count}
        if worker else {"running": False, "count": 0}
        for key, worker in (("chat", chat), ("click", click))
    }
    active = [key.title() for key, state in states.items() if state["running"]]
    return {
        "text": " + ".join(active) or "Idle",
        "tooltip": "\n".join(
            f"{key.title()}: {'running' if state['running'] else 'idle'} ({state['count']})"
            for key, state in states.items()
        ),
        "class": "active" if active else "idle",
        **states,
    }


def _same_user(sock: socket.socket) -> bool:
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return struct.unpack("3i", creds)[1] == os.getuid()


def request(command: str, path: Path | None = None) -> dict:
    if command not in COMMANDS:
        raise ValueError("Unknown command")
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(3)
            sock.connect(str(path or socket_path()))
            if not _same_user(sock):
                raise PermissionError("Unexpected socket owner")
            sock.sendall((command + "\n").encode())
            with sock.makefile("rb") as stream:
                return json.loads(stream.readline(8192))
    except (OSError, ValueError):
        if command == "status":
            return status()
        raise


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(1)
        if not _same_user(self.connection):
            return
        try:
            command = self.rfile.readline(64).decode("ascii").strip()
            if command not in COMMANDS:
                raise ValueError("Unknown command")
            reply = self.server.dispatch(command)
        except Exception as exc:
            reply = {"error": str(exc) or "GUI unavailable"}
        try:
            self.wfile.write(json.dumps(reply).encode() + b"\n")
        except OSError:
            pass


class IPCServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, dispatch, path: Path | None = None):
        self.path = path or socket_path()
        self.dispatch = dispatch
        super().__init__(str(self.path), _Handler, bind_and_activate=False)
        try:
            self._remove_stale()
            self.server_bind()
            self.identity = self.path.lstat()
            self.path.chmod(0o600)
            self.server_activate()
        except BaseException:
            self.server_close()
            raise

    def _remove_stale(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise FileExistsError(str(self.path))
        with socket.socket(socket.AF_UNIX) as probe:
            probe.settimeout(0.5)
            try:
                probe.connect(str(self.path))
            except ConnectionRefusedError:
                self._unlink_owned(info)
                return
        raise FileExistsError("IPC server already running")

    def _unlink_owned(self, info):
        try:
            if os.path.samestat(info, self.path.lstat()):
                self.path.unlink()
        except FileNotFoundError:
            pass

    def start(self):
        self.thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()
        self._unlink_owned(self.identity)
