import io
import json
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.autoclick import AutoClickWorker
from core.config import ChatConfig, ClickConfig, Preset, load_config, save_config
from core.ipc import IPCServer, request, socket_path, status
from core.vesktop_cdp import AutoChatWorker, render_message_template
from niri_auto_tool.cli import main


class Profiles(unittest.TestCase):
    def test_migrate_edit_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"chat": {"messages": ["Chào"]}, "click": {"button": "right"}}))
            cfg = load_config(path)
            self.assertEqual(cfg.click.button, "right")
            self.assertEqual(cfg.chat.max_duration_min, 0)
            cfg.rename_preset("Default", "Một")
            self.assertEqual(cfg.active_preset, "Một")
            cfg.duplicate_preset("Một", "Hai")
            cfg.chat.messages.append("Ba")
            self.assertEqual(cfg.presets["Hai"].chat.messages, ["Chào"])
            with self.assertRaises(ValueError):
                cfg.rename_preset("Một", "Hai")
            cfg.save_preset("Hai", Preset(ChatConfig(max_duration_min=2), ClickConfig(max_duration_min=3)))
            cfg.delete_preset("Một")
            self.assertEqual(cfg.active_preset, "Hai")
            with self.assertRaises(ValueError):
                cfg.delete_preset("Hai")
            save_config(cfg, path)
            self.assertEqual(json.loads(path.read_text())["version"], 2)
            self.assertEqual(load_config(path), cfg)


class Workers(unittest.TestCase):
    def test_template(self):
        with patch("core.vesktop_cdp.random.choice", side_effect=lambda items: items[-1]):
            result = render_message_template(
                "Chào {rand:bạn|em} {count} {date} {time} {rand:a|b|c} {other}",
                3, datetime(2026, 1, 2, 3, 4, 5),
            )
        self.assertEqual(result, "Chào em 3 2026-01-02 03:04:05 c {other}")

    def test_retry_same_number_and_reset(self):
        log = Mock()
        worker = AutoChatWorker(on_log=log)
        with (
            patch("core.vesktop_cdp.send_vesktop_message",
                  side_effect=[OSError(), OSError(), "ok", OSError(), "ok"]) as send,
            patch("core.vesktop_cdp.compute_next_delay", return_value=0),
        ):
            worker._run_loop(ChatConfig(max_count=2), ["A{count}", "B{count}"])
        self.assertEqual([c.args[0] for c in send.call_args_list], ["A1", "A1", "A1", "B2", "B2"])
        self.assertEqual(sum("liên tiếp 1:" in c.args[0] for c in log.call_args_list), 2)

    def test_expiry_during_countdown(self):
        stopped = Mock()
        worker = AutoClickWorker(on_stopped=stopped)
        with (
            patch("core.duration.time.monotonic", side_effect=[0, 59.75, 60]),
            patch.object(worker._stop_event, "wait", return_value=False) as wait,
            patch("core.autoclick.emit_single_click") as click,
        ):
            worker._run_loop(ClickConfig(max_duration_min=1), "ydotool")
        wait.assert_called_once_with(0.25)
        click.assert_not_called()
        stopped.assert_called_once()

    def test_expiry_during_chat_interval(self):
        stopped = Mock()
        worker = AutoChatWorker(on_stopped=stopped)
        with (
            patch("core.duration.time.monotonic", side_effect=[0, 0, 59.875, 60, 60]),
            patch.object(worker._stop_event, "wait", return_value=False) as wait,
            patch("core.vesktop_cdp.send_vesktop_message") as send,
        ):
            worker._run_loop(ChatConfig(max_duration_min=1), ["test"])
        send.assert_called_once()
        wait.assert_called_once_with(0.125)
        stopped.assert_called_once()


class LocalControl(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=tmp))
        self.path = socket_path()

    def read_status(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--status", "--json"]), 0)
        return json.loads(output.getvalue())

    def test_cli_roundtrip_and_offline(self):
        chat, click = (SimpleNamespace(is_running=False, count=0) for _ in range(2))

        def dispatch(command):
            if command == "toggle-chat":
                chat.is_running = not chat.is_running
            if command == "toggle-click":
                click.is_running = not click.is_running
            if command == "stop-all":
                chat.is_running = click.is_running = False
            return status(chat, click)

        with socket.socket(socket.AF_UNIX) as stale:
            stale.bind(str(self.path))
        server = IPCServer(dispatch)
        server.start()
        try:
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                IPCServer(dispatch)
            for key in ("chat", "click"):
                self.assertEqual(main(["--toggle-" + key]), 0)
                self.assertTrue(self.read_status()[key]["running"])
            self.assertEqual(self.read_status()["class"], "active")
            self.assertEqual(main(["--stop-all"]), 0)
            self.assertEqual(self.read_status(), status())
        finally:
            server.stop()
        self.assertFalse(server.thread.is_alive())
        self.assertFalse(self.path.exists())
        self.assertEqual(self.read_status(), status())
        with self.assertRaises(OSError):
            request("toggle-chat")

    def test_quick_drop_cli_roundtrip(self):
        drop = SimpleNamespace(is_running=False, server=SimpleNamespace(received_files=[], shared_files=[]))
        calls = []
        def dispatch(command, args=None):
            if command == "toggle-drop":
                drop.is_running = not drop.is_running
            elif command == "share-drop":
                drop.is_running = True
                drop.server.shared_files.extend(args)
            calls.append((command, args))
            return status(drop=drop)

        server = IPCServer(dispatch)
        server.start()
        self.addCleanup(server.stop)
        self.assertEqual(main(["--toggle-drop"]), 0)
        self.assertEqual(calls[-1], ("toggle-drop", None))
        self.assertEqual(main(["--ocr-snip"]), 0)
        self.assertEqual(calls[-1], ("ocr-snip", None))
        paths = ["./Tài liệu.pdf", "a file.txt"]
        self.assertEqual(main(["--share-drop", *paths]), 0)
        self.assertEqual(calls[-1], ("share-drop", [str(Path(p).resolve()) for p in paths]))
        state = self.read_status()
        self.assertEqual(state["drop"], {"running": True, "received": 0, "shared": 2})
        self.assertIn("Drop", state["text"])
        self.assertIn("drop", state["class"])
        self.assertIn("Drop", state["tooltip"])

    def test_preserve_unrelated_path(self):
        self.path.write_text("keep")
        with self.assertRaises(FileExistsError):
            IPCServer(status)
        self.assertEqual(self.path.read_text(), "keep")

    def test_uid_fallback(self):
        with patch.dict(os.environ, XDG_RUNTIME_DIR=""):
            self.assertEqual(socket_path(), Path(f"/tmp/niri-auto-tool-{os.getuid()}.sock"))

    def test_remove_stale_ignores_disappearing_socket(self):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(self.path))
        with patch("core.ipc.socket.socket") as sock_cls:
            sock_cls.return_value.__enter__.return_value.connect.side_effect = FileNotFoundError
            server = IPCServer.__new__(IPCServer)
            server.path = self.path
            server._remove_stale()
            sock_cls.return_value.__enter__.return_value.connect.assert_called_once_with(str(self.path))
