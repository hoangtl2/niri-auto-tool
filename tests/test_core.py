"""Unit tests for Niri Auto Tool core modules."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call, patch

from core import autoclick, vesktop_cdp as cdp

from core.autoclick import build_click_command, compute_click_delay_sec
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
                ),
                click=ClickConfig(
                    button="right",
                    interval_ms=80,
                    jitter_ms=10,
                    start_delay_sec=4,
                    max_clicks=100,
                ),
                studio=StudioConfig(str(Path(tmp) / "PDF exports")),
                drop=DropConfig(str(Path(tmp) / "Received files")),
            )
            save_config(original, cfg_path)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded, original)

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

    def test_load_missing_returns_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loaded = load_config(Path(tmp) / "does-not-exist.json")
            self.assertEqual(loaded.chat.cdp_port, 9222)
            self.assertEqual(loaded.chat.interval_sec, 15.0)
            self.assertEqual(loaded.click.button, "left")


class TestAutoClick(unittest.TestCase):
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

    def test_build_click_command_dotool(self) -> None:
        self.assertEqual(build_click_command("dotool", "left"), (["dotool"], "click left\n"))

    def test_click_delay_clamped(self) -> None:
        for _ in range(30):
            d = compute_click_delay_sec(10, 50)
            self.assertGreaterEqual(d, 0.01)


class TestVesktopCdp(unittest.TestCase):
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
                    return {"result": {"value": {"ok": True, "channel": "#chung | Server"}}}
                return {}

        with (
            patch("core.vesktop_cdp.discover_vesktop_target", return_value=fake_target),
            patch("core.vesktop_cdp._CdpSession", _FakeSession),
        ):
            ch = asyncio.run(send_vesktop_message_async("Xin chào tiếng Việt!"))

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
