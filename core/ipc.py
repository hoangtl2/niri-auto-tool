"""One newline-delimited command and JSON reply per local connection."""

import json
import os
import socket
import socketserver
import stat
import struct
import threading
from pathlib import Path

COMMANDS = ("toggle-chat", "toggle-click", "toggle-drop", "share-drop", "ocr-snip", "stop-all", "status")


def socket_path() -> Path:
    runtime = os.getenv("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "niri-auto-tool.sock"
    return Path(f"/tmp/niri-auto-tool-{os.getuid()}.sock")


def status(chat=None, click=None, drop=None) -> dict:
    states = {
        key: {"running": worker.is_running, "count": worker.count}
        if worker else {"running": False, "count": 0}
        for key, worker in (("chat", chat), ("click", click))
    }
    states["chat"]["paused"] = getattr(chat, "is_paused", False) is True
    active = [key.title() for key, state in states.items() if state["running"]]
    drop_state = {"running": bool(drop and drop.is_running),
                  "received": len(drop.server.received_files) if drop else 0,
                  "shared": len(drop.server.shared_files) if drop else 0}
    if drop_state["running"]:
        active.append("Drop")
    return {
        "drop": drop_state,
        "text": " + ".join(active) or "Idle",
        "tooltip": "\n".join(
            f"{key.title()}: {'running' if state['running'] else 'idle'} ({state['count']})"
            for key, state in states.items()
        ) + (f"\nDrop: running ({drop_state['received']} received, {drop_state['shared']} shared)"
             if drop_state["running"] else ""),
        "class": ["active", "drop"] if drop_state["running"] else ("active" if active else "idle"),
        **states,
    }


def _same_user(sock: socket.socket) -> bool:
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return struct.unpack("3i", creds)[1] == os.getuid()


def request(command: str, path: Path | None = None, args=None) -> dict:
    if command not in COMMANDS:
        raise ValueError("Unknown command")
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(3)
            sock.connect(str(path or socket_path()))
            if not _same_user(sock):
                raise PermissionError("Unexpected socket owner")
            line = command if args is None else json.dumps({"command": command, "args": args}, ensure_ascii=False)
            raw = (line + "\n").encode()
            if len(raw) > 32768:
                raise ValueError("Command exceeds 32768 bytes")
            sock.sendall(raw)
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
            line = self.rfile.readline(32769)
            if len(line) > 32768 or not line.endswith(b"\n"):
                raise ValueError("Invalid command line")
            command = line.decode().strip()
            args = None
            if command.startswith("{"):
                packet = json.loads(command)
                if not isinstance(packet, dict):
                    raise ValueError("Invalid command packet")
                command = packet.get("command")
                args = packet.get("args")
                if args is not None and (command != "share-drop" or not isinstance(args, list)
                                         or not all(isinstance(arg, str) for arg in args)):
                    raise ValueError("Invalid command arguments")
            if command not in COMMANDS:
                raise ValueError("Unknown command")
            reply = self.server.dispatch(command) if args is None else self.server.dispatch(command, args)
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
        self.thread: threading.Thread | None = None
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
            except FileNotFoundError:
                return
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
        self.thread = threading.Thread(target=self.serve_forever, args=(0.5,), daemon=True)
        self.thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()
        if getattr(self, "thread", None) is not None and self.thread.is_alive():
            self.thread.join(timeout=1.5)
        self._unlink_owned(self.identity)
