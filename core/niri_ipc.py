"""Read-only Niri IPC. Each connection belongs to a single worker."""
import json
import os
import socket
from contextlib import ExitStack

MAX_REPLY = 8 * 1024 * 1024


class Reader(ExitStack):
    def __init__(self, timeout=.2):
        super().__init__()
        self.timeout = timeout
        self.stream = None

    def request(self, name):
        try:
            if self.stream is None:
                sock = self.enter_context(socket.socket(socket.AF_UNIX))
                sock.settimeout(self.timeout)
                sock.connect(os.environ["NIRI_SOCKET"])
                self.sock = sock
                self.stream = self.enter_context(sock.makefile("rb"))
            self.sock.sendall(json.dumps(name).encode() + b"\n")
            line = self.stream.readline(MAX_REPLY)
            if not line.endswith(b"\n"):
                raise ValueError
            return json.loads(line)["Ok"][name]
        except (KeyError, OSError, ValueError, TypeError, RecursionError) as exc:
            self.stream = None
            self.close()
            raise RuntimeError("Invalid or unavailable Niri IPC response.") from exc

    def focused(self):
        # Never authorize input from a cached title or from a partial event.
        try:
            window = self.request("FocusedWindow")
        except RuntimeError:
            return None
        if (isinstance(window, dict) and window.get("is_focused") is True
                and type(window.get("id")) is int
                and all(window.get(k) is None or isinstance(window[k], str) for k in ("title", "app_id"))):
            return window
        return None


class Events:
    """Subscribe only while Hub is visible. Treat events as invalidations."""
    def __init__(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.closed = False

    def close(self):
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # Not yet connected, or already disconnected.
        self.sock.close()

    def watch(self, invalidate):
        try:
            self.sock.settimeout(1)
            self.sock.connect(os.environ["NIRI_SOCKET"])
            self.sock.sendall(b'"EventStream"\n')
            with self.sock.makefile("rb") as stream:
                if json.loads(stream.readline(MAX_REPLY)) != {"Ok": "Handled"}:
                    return
                self.sock.settimeout(None)
                while not self.closed:
                    line = stream.readline(MAX_REPLY)
                    if not line.endswith(b"\n"):
                        break
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        break
                    if any(k.startswith(("Window", "Workspace", "Output")) for k in event):
                        invalidate()
        except (KeyError, ValueError, OSError, RecursionError):
            return  # Owner schedules a reconnect after any stream failure.
        finally:
            self.sock.close()
