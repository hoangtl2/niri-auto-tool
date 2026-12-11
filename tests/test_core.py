"""Unit tests for Niri Auto Tool core modules."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call, patch

from core import autoclick, vesktop_cdp as cdp

from core.autoclick import build_click_command, compute_click_delay_sec, compute_ydotool_batch
from core.config import AppConfig, ChatConfig, ClickConfig, DropConfig, StudioConfig, load_config, save_config
from core.vesktop_cdp import (
    CdpTarget,
    compute_next_delay,
    discover_vesktop_target,
    send_vesktop_message_async,
)


class TestConfig(unittest.TestCase):
    def test_save_and_load_roundtrip_vietnamese(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            original = AppConfig(
                chat=ChatConfig(
                    cdp_port=9333,
                    messages=["Chào buổi tối!", "Đang cày cấp đây 😎"],
                    interval_sec=15.0,
                    jitter_sec=2.5,
                    random_order=True,
                    max_count=20,
                    target_channel_lock="  #chào  ",
                ),
                click=ClickConfig(
                    button="right",
                    interval_ms=80,
                    jitter_ms=10,
                    start_delay_sec=4,
                    max_clicks=100,
                    window_lock_enabled=True,
                    window_lock_app_id="  " + "á" * 125 + "  ",
                ),
                studio=StudioConfig(str(Path(tmp) / "PDF exports")),
                drop=DropConfig(str(Path(tmp) / "Received files")),
            )
            save_config(original, cfg_path)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded, original)
            self.assertEqual(loaded.chat.target_channel_lock, "#chào")
            self.assertTrue(loaded.click.window_lock_enabled)
            self.assertEqual(loaded.click.window_lock_app_id, "á" * 120)

    def test_load_directory_defaults_for_legacy_and_invalid_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            for raw in (
                {"chat": {"cdp_port": 9333}},
                {"presets": {"Default": {"chat": {"cdp_port": 9333}}}},
                {"studio": [], "drop": "invalid"},
                {"studio": {"output_dir": 42}, "drop": {"save_dir": None}},
                {"studio": {"output_dir": " "}, "drop": {"save_dir": "\t"}},
            ):
                with self.subTest(raw=raw):
                    cfg_path.write_text(json.dumps(raw), encoding="utf-8")
                    loaded = load_config(cfg_path)
                    self.assertEqual(loaded.studio.output_dir, str(Path.home() / "Downloads"))
                    self.assertEqual(loaded.drop.save_dir, str(Path.home() / "Downloads" / "LocalDrop"))
                    self.assertFalse(loaded.click.window_lock_enabled)
                    self.assertEqual(loaded.click.window_lock_app_id, "")

    def test_load_missing_returns_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loaded = load_config(Path(tmp) / "does-not-exist.json")
            self.assertEqual(loaded.chat.cdp_port, 9222)
            self.assertEqual(loaded.chat.interval_sec, 15.0)
            self.assertEqual(loaded.click.button, "left")


class TestAutoClick(unittest.TestCase):
    def test_query_niri_focused_window(self):
        focused = {"id": 9, "app_id": "firefox", "title": "Browser"}
        with patch.object(autoclick.subprocess, "run") as run:
            run.return_value = autoclick.subprocess.CompletedProcess([], 0, json.dumps(focused))
            self.assertEqual(autoclick.query_niri_focused_window(), focused)
            run.assert_called_once_with(
                ["niri", "msg", "-j", "focused-window"],
                capture_output=True, text=True, timeout=0.5, check=False,
            )
            for output in ("{", "null", "[]"):
                with self.subTest(output=output):
                    run.return_value.stdout = output
                    self.assertIsNone(autoclick.query_niri_focused_window())
            run.return_value.returncode = 1
            run.return_value.stdout = json.dumps(focused)
            self.assertIsNone(autoclick.query_niri_focused_window())
            for error in (FileNotFoundError(), autoclick.subprocess.TimeoutExpired("niri", 0.5)):
                with self.subTest(error=error):
                    run.side_effect = error
                    self.assertIsNone(autoclick.query_niri_focused_window())

    def test_list_niri_windows(self):
        raw = [
            {"id": 1, "app_id": None, "title": "Untitled app"},
            {"id": 2, "app_id": "firefox", "title": None},
            {"id": 3, "app_id": "vesktop", "title": 123, "is_focused": True},
        ]
        with patch.object(autoclick.subprocess, "run") as run:
            run.return_value = autoclick.subprocess.CompletedProcess([], 0, json.dumps(raw))
            self.assertEqual(autoclick.list_niri_windows(), [
                {"id": 3, "app_id": "vesktop", "title": "123", "is_focused": True},
                {"id": 2, "app_id": "firefox", "title": "", "is_focused": False},
                {"id": 1, "app_id": "", "title": "Untitled app", "is_focused": False},
            ])
            run.assert_called_once_with(
                ["niri", "msg", "-j", "windows"],
                capture_output=True, text=True, timeout=1.0, check=False,
            )
            for output in ("[", "{}", "[null]"):
                with self.subTest(output=output):
                    run.return_value.stdout = output
                    self.assertEqual(autoclick.list_niri_windows(), [])
            run.side_effect = FileNotFoundError()
            self.assertEqual(autoclick.list_niri_windows(), [])

    def test_window_matches_lock(self):
        focused = {"app_id": "org.mozilla.FIREFOX", "title": "Straße — Browser"}
        self.assertTrue(autoclick.window_matches_lock(None, " \t "))
        self.assertTrue(autoclick.window_matches_lock(focused, " firefox "))
        self.assertTrue(autoclick.window_matches_lock(focused, "STRASSE"))
        self.assertFalse(autoclick.window_matches_lock(focused, "vesktop"))
        self.assertFalse(autoclick.window_matches_lock(None, "firefox"))
        self.assertFalse(autoclick.window_matches_lock([], "firefox"))
        self.assertFalse(autoclick.window_matches_lock({"app_id": None}, "none"))

    def test_worker_waits_for_focus_then_completes_without_batching(self):
        callbacks = MagicMock()
        worker = autoclick.AutoClickWorker(on_event=callbacks.event, on_status=callbacks.status)
        callbacks.reset_mock()
        cfg = ClickConfig(
            interval_ms=10, start_delay_sec=0, max_clicks=3, max_duration_min=1,
            window_lock_enabled=True, window_lock_app_id="firefox",
        )
        now = 0.0

        def wait(seconds):
            nonlocal now
            now += seconds
            return False

        with (
            patch.object(autoclick.time, "monotonic", side_effect=lambda: now),
            patch.object(worker._stop_event, "wait", side_effect=wait) as sleep,
            patch.object(autoclick, "query_niri_focused_window",
                         side_effect=[None, {"app_id": "vesktop"}, {"app_id": "firefox"}]) as query,
            patch.object(autoclick, "emit_single_click", callbacks.click),
            patch.object(autoclick, "emit_click_batch") as batch,
        ):
            worker._run_loop(cfg, "ydotool")

        self.assertEqual(query.call_count, 3)
        batch.assert_not_called()
        self.assertEqual(sleep.call_args_list, [call(0.2), call(0.2), call(0.01), call(0.01)])
        self.assertEqual(callbacks.mock_calls, [
            call.event("window_paused", True),
            call.status("Đang chờ cửa sổ (firefox)...", 0),
            call.event("window_paused", False),
            call.click("ydotool", "left"),
            call.status("Đang click (left)...", 1),
            call.click("ydotool", "left"),
            call.click("ydotool", "left"),
            call.event("complete", "count"),
            call.status("Đã dừng", 3),
        ])

    def test_worker_skips_focus_query_without_active_target(self):
        with (
            patch.object(autoclick, "query_niri_focused_window") as query,
            patch.object(autoclick, "emit_single_click") as click,
        ):
            for enabled, target in ((False, "firefox"), (True, "   ")):
                cfg = ClickConfig(
                    start_delay_sec=0, max_clicks=1,
                    window_lock_enabled=enabled, window_lock_app_id=target,
                )
                autoclick.AutoClickWorker()._run_loop(cfg, "dotool")
        query.assert_not_called()
        self.assertEqual(click.call_count, 2)

    def test_persistent_dotool(self):
        with patch.object(autoclick.subprocess, "Popen") as spawn:
            proc = spawn.return_value
            proc.poll.return_value = None
            with autoclick._ClickSession("dotool"):
                spawn.assert_not_called()
                for button in ("left", "right"):
                    autoclick.emit_single_click("dotool", button)
            spawn.assert_called_once()
            self.assertEqual(proc.stdin.method_calls, [
                call.write("click left\n"), call.flush(),
                call.write("click right\n"), call.flush(), call.close(),
            ])
            proc.wait.assert_called_once_with(timeout=1.5)

    def test_build_click_command_ydotool(self) -> None:
        self.assertEqual(build_click_command("ydotool", "left"), (["ydotool", "click", "0xC0"], None))
        self.assertEqual(build_click_command("ydotool", "right"), (["ydotool", "click", "0xC1"], None))
        self.assertEqual(build_click_command("ydotool", "middle"), (["ydotool", "click", "0xC2"], None))
        self.assertEqual(
            build_click_command("ydotool", "left", repeat=1, next_delay_ms=50),
            (["ydotool", "click", "0xC0"], None),
        )
        self.assertEqual(
            build_click_command("ydotool", "right", repeat=5, next_delay_ms=50),
            (["ydotool", "click", "--repeat", "5", "--next-delay", "50", "0xC1"], None),
        )
        self.assertEqual(
            build_click_command("ydotool", "left", repeat=2, next_delay_ms=0),
            (["ydotool", "click", "--repeat", "2", "--next-delay", "10", "0xC0"], None),
        )

    def test_build_click_command_dotool(self) -> None:
        self.assertEqual(build_click_command("dotool", "left"), (["dotool"], "click left\n"))

    def test_click_delay_clamped(self) -> None:
        for _ in range(30):
            d = compute_click_delay_sec(10, 50)
            self.assertGreaterEqual(d, 0.01)

    def test_compute_ydotool_batch(self) -> None:
        self.assertEqual(compute_ydotool_batch(50, 0), 6)
        self.assertEqual(compute_ydotool_batch(5, 0), 10)
        self.assertEqual(compute_ydotool_batch(50, 1), 1)
        self.assertEqual(compute_ydotool_batch(250, 0), 1)
        self.assertEqual(compute_ydotool_batch(50, 0, remaining_clicks=4), 4)
        self.assertEqual(compute_ydotool_batch(50, 0, remaining_clicks=4, remaining_sec=0.16), 3)
        self.assertEqual(compute_ydotool_batch(50, 0, remaining_sec=0.01), 1)

    def test_ydotool_worker_batches_to_click_limit(self) -> None:
        event = MagicMock()
        status = MagicMock()
        worker = autoclick.AutoClickWorker(on_event=event, on_status=status)
        cfg = ClickConfig(interval_ms=50, jitter_ms=0, start_delay_sec=0, max_clicks=10)
        with (
            patch.object(autoclick.shutil, "which", return_value="/usr/bin/ydotool") as which,
            patch.object(autoclick.subprocess, "Popen") as spawn,
            patch.object(worker._stop_event, "wait", return_value=False) as wait,
        ):
            spawn.return_value.communicate.return_value = ("", "")
            spawn.return_value.returncode = 0
            worker._run_loop(cfg, "ydotool")

        which.assert_called_once_with("ydotool")
        self.assertEqual([c.args[0] for c in spawn.call_args_list], [
            ["/usr/bin/ydotool", "click", "--repeat", "6", "--next-delay", "50", "0xC0"],
            ["/usr/bin/ydotool", "click", "--repeat", "4", "--next-delay", "50", "0xC0"],
        ])
        wait.assert_called_once_with(0.05)
        self.assertEqual(worker.count, 10)
        self.assertEqual([c.args[1] for c in status.call_args_list], [6, 10, 10])
        event.assert_called_once_with("complete", "count")

    def test_ydotool_unrecognized_repeat_falls_back_for_session(self) -> None:
        stop = autoclick.threading.Event()
        with (
            patch.object(autoclick.subprocess, "Popen") as spawn,
            patch.object(autoclick, "emit_single_click") as click,
            patch.object(stop, "wait", return_value=False) as wait,
            autoclick._ClickSession("ydotool") as session,
        ):
            spawn.return_value.communicate.return_value = ("", "Unrecognized option '--repeat'")
            spawn.return_value.returncode = 1
            self.assertEqual(autoclick.emit_click_batch("ydotool", "left", 3, 50, stop), 3)
            self.assertFalse(session.batch_supported)
            self.assertEqual(autoclick.emit_click_batch("ydotool", "left", 2, 50, stop), 2)
            spawn.assert_called_once()
            self.assertIn("--repeat", spawn.call_args.args[0])
            self.assertEqual(click.call_args_list, [call("ydotool", "left")] * 5)
            self.assertEqual(wait.call_args_list, [call(0.05)] * 3)

    def test_ydotool_worker_stops_mid_batch(self) -> None:
        cfg = ClickConfig(interval_ms=50, start_delay_sec=0, max_clicks=10)
        for needs_kill in (False, True):
            with self.subTest(needs_kill=needs_kill):
                event = MagicMock()
                stopped = MagicMock()
                worker = autoclick.AutoClickWorker(on_event=event, on_stopped=stopped)
                with patch.object(autoclick.subprocess, "Popen") as spawn:
                    proc = spawn.return_value

                    def communicate(timeout=None):
                        if timeout == 0.05:
                            worker.stop()
                            raise autoclick.subprocess.TimeoutExpired("ydotool", timeout)
                        if timeout is not None and needs_kill:
                            raise autoclick.subprocess.TimeoutExpired("ydotool", timeout)
                        return "", ""

                    proc.communicate.side_effect = communicate
                    worker._run_loop(cfg, "ydotool")

                self.assertEqual(worker.count, 0)
                event.assert_not_called()
                stopped.assert_called_once_with()
                proc.terminate.assert_called_once_with()
                if needs_kill:
                    proc.kill.assert_called_once_with()
                    proc.communicate.assert_called_with()
                else:
                    proc.kill.assert_not_called()
                    proc.communicate.assert_called_with(timeout=0.5)


class TestVesktopCdp(unittest.TestCase):
    def test_channel_matches_lock(self):
        title = "#Chung | Server"
        url = "https://discord.com/channels/123/456"
        for lock in ("", "   ", "Chung", " #cHuNg ", "456", "DISCORD.COM/channels/123/456"):
            with self.subTest(lock=lock):
                self.assertTrue(cdp.channel_matches_lock(title, lock, url))
        self.assertFalse(cdp.channel_matches_lock(title, "#other", url))

    def test_send_rejects_channel_mismatch_before_inserting_text(self):
        session = MagicMock()
        session.call = AsyncMock(return_value={"result": {"value": {
            "ok": True, "channel": "#other", "url": "https://discord.com/channels/123/456",
        }}})
        with self.assertRaises(cdp.ChannelMismatchError) as raised:
            asyncio.run(cdp._send_on_session(session, "#expected", "hello", expected_channel="#expected"))
        self.assertIn("#expected", str(raised.exception))
        self.assertIn("#other", str(raised.exception))
        session.call.assert_awaited_once_with(
            "Runtime.evaluate", {"expression": cdp._FOCUS_TEXTBOX_JS, "returnByValue": True},
        )

    def test_channel_mismatch_keeps_persistent_session_open(self):
        target = CdpTarget("1", "#general", "", "ws://local")
        session = MagicMock()
        focused = {"ok": True, "channel": "#other"}
        session.call = AsyncMock(return_value={"result": {"value": focused}})
        with (
            patch.object(cdp, "discover_vesktop_target", return_value=target) as discover,
            patch.object(cdp, "_CdpSession", return_value=session) as connect,
            cdp._persistent_cdp_context("localhost", 1234),
        ):
            with self.assertRaises(cdp.ChannelMismatchError):
                cdp.send_vesktop_message("hello", "localhost", 1234, expected_channel="#general")
            session.__aexit__.assert_not_awaited()
            focused["channel"] = "#general"
            self.assertEqual(cdp.send_vesktop_message(
                "hello", "localhost", 1234, expected_channel="#general",
            ), "#general")
            discover.assert_called_once()
            connect.assert_called_once()

    def test_session_reuse_and_reconnect(self):
        first, second = MagicMock(), MagicMock()
        first.call = AsyncMock(side_effect=[{}, {}, ConnectionResetError("reset")])
        first.__aexit__ = AsyncMock(side_effect=OSError("closed"))
        second.call = AsyncMock(return_value={"result": {"value": {"ok": True}}})
        with (
            patch.object(cdp, "discover_vesktop_target", return_value=CdpTarget("1", "chat", "", "ws://local")) as discover,
            patch.object(cdp, "_CdpSession", side_effect=[first, second]) as connect,
            cdp._persistent_cdp_context("localhost", 1234),
        ):
            client = cdp._active_client("localhost", 1234)
            loop = client.runner.get_loop()
            self.assertEqual(cdp.read_vesktop_recent_messages("localhost", 1234), ("chat", []))
            client.read_recent()
            discover.assert_called_once()
            connect.assert_called_once()
            self.assertEqual(client.send("hello"), "chat")
            first.__aexit__.assert_awaited_once()
            client.read_recent()
            self.assertEqual(cdp.send_vesktop_message("again", "localhost", 1234), "chat")
            self.assertEqual(connect.call_count, 2)
            self.assertEqual(discover.call_count, 2)
        second.__aexit__.assert_awaited_once()
        self.assertTrue(loop.is_closed())
        self.assertIsNone(cdp._active_client("localhost", 1234))

    def test_compute_next_delay_bounds(self) -> None:
        for _ in range(30):
            d = compute_next_delay(15.0, 2.0)
            self.assertGreaterEqual(d, 13.0)
            self.assertLessEqual(d, 17.0)
        self.assertEqual(compute_next_delay(15.0, 0.0), 15.0)

    def test_discover_prefers_discord_channels_page(self) -> None:
        fake_targets = [
            {
                "id": "1",
                "type": "page",
                "title": "DevTools",
                "url": "devtools://devtools/bundled/inspector.html",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/1",
            },
            {
                "id": "2",
                "type": "page",
                "title": "#general | My Server - Discord",
                "url": "https://discord.com/channels/123/456",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/2",
            },
        ]

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self) -> bytes:
                return json.dumps(fake_targets).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=_FakeResp()):
            target = discover_vesktop_target(port=9222)
        self.assertEqual(target.target_id, "2")
        self.assertIn("#general", target.title)

    def test_send_vesktop_message_calls_cdp_sequence(self) -> None:
        fake_target = CdpTarget(
            target_id="2",
            title="#chung | Server",
            url="https://discord.com/channels/1/2",
            ws_url="ws://127.0.0.1:9222/devtools/page/2",
        )
        calls: list[tuple[str, dict | None]] = []

        class _FakeSession:
            def __init__(self, ws_url: str) -> None:
                self.ws_url = ws_url

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def call(self, method: str, params: dict | None = None, timeout: float = 8.0) -> dict:
                calls.append((method, params))
                if method == "Runtime.evaluate":
                    return {"result": {"value": {
                        "ok": True, "channel": "#chung | Server",
                        "url": "https://discord.com/channels/1/456",
                    }}}
                return {}

        with (
            patch("core.vesktop_cdp.discover_vesktop_target", return_value=fake_target),
            patch("core.vesktop_cdp._CdpSession", _FakeSession),
        ):
            ch = asyncio.run(send_vesktop_message_async("Xin chào tiếng Việt!", expected_channel="456"))

        self.assertEqual(ch, "#chung | Server")
        methods = [m for m, _ in calls]
        self.assertEqual(
            methods,
            [
                "Runtime.evaluate",
                "Input.insertText",
                "Runtime.evaluate",
                "Input.dispatchKeyEvent",
                "Input.dispatchKeyEvent",
            ],
        )
        self.assertEqual(calls[1][1], {"text": "Xin chào tiếng Việt!"})
        self.assertEqual(calls[3][1]["type"], "rawKeyDown")
        self.assertEqual(calls[3][1]["key"], "Enter")
        self.assertEqual(calls[4][1]["type"], "keyUp")


if __name__ == "__main__":
    unittest.main()
