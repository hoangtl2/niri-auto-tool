import json
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from core.niri_ipc import Events, Reader
from core.niri_hub import query_niri_snapshot, execute_macro, NiriMacro


class LocalIPC(unittest.TestCase):
    def setUp(self):
        path = self.enterContext(tempfile.TemporaryDirectory()) + "/ipc"
        self.enterContext(patch.dict("os.environ", NIRI_SOCKET=path))
        self.server = self.enterContext(socket.socket(socket.AF_UNIX))
        self.server.bind(path)
        self.server.listen()
        self.server.settimeout(2)

    def serve(self, groups):
        def run():
            for replies in groups:
                with self.server.accept()[0] as conn, conn.makefile("rb") as stream:
                    for value in replies:
                        name = json.loads(stream.readline())
                        conn.sendall(json.dumps({"Ok": {name: value}}).encode() + b"\n")
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)

    def test_revalidation_and_loss(self):
        good = dict(id=9, title="test", app_id="test", is_focused=True)
        self.serve([[good, dict(good, is_focused=False), None], [dict(good, id=10)]])
        with Reader() as ipc:
            self.assertEqual(ipc.focused(), good)
            self.assertIsNone(ipc.focused())
            self.assertIsNone(ipc.focused())
            self.assertIsNone(ipc.focused())
            self.assertEqual(ipc.focused()["id"], 10)

    def test_snapshot_and_offline_macro(self):
        self.serve([[[], [], {}]])
        with patch("subprocess.run") as run, patch("subprocess.Popen") as launch:
            self.assertTrue(query_niri_snapshot()["available"])
            with self.assertRaises(RuntimeError):
                execute_macro(NiriMacro("1", "test", "1", "test", "test"), {"available": False})
            run.assert_not_called()
            launch.assert_not_called()

    def test_notifications_and_shutdown(self):
        events = Events()
        self.addCleanup(events.close)
        changed = threading.Event()
        thread = threading.Thread(target=events.watch, args=(changed.set,), daemon=True)
        thread.start()
        with self.server.accept()[0] as conn:
            self.assertEqual(conn.recv(128), b'"EventStream"\n')
            conn.sendall(b'{"Ok":"Handled"}\n{"WindowFocusChanged":{"id":4}}\n')
            self.assertTrue(changed.wait(1))
            events.close()
            thread.join(1)
            self.assertFalse(thread.is_alive())
