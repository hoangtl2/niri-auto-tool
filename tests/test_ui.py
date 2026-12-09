"""Headless display calculations and worker notification contracts."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from core.autoclick import AutoClickWorker
from core.config import AppConfig, ChatConfig, ClickConfig, save_config, load_config
from core.vesktop_cdp import AutoChatWorker
from ui.telemetry import clock, preview, progress


class DisplayTests(unittest.TestCase):
    def test_preview_matches_first_sendable_line(self):
        self.assertEqual(preview("  \n Xin chào {count} {rand:bạn} \n Khác"), "Xin chào 1 bạn")
        self.assertEqual(preview(" \n"), "—")

    def test_progress_clamped_and_unlimited(self):
        self.assertEqual([progress(t, 4) for t in (-1, 1, 5)], [0, .25, 1])
        self.assertEqual(progress(10, 0), 0)
        self.assertEqual(clock(65.9), "01:05")
        self.assertEqual(clock(-1), "00:00")

    def test_background_preference_survives_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = AppConfig()
            self.assertFalse(cfg.background)
            cfg.background = True
            cfg.duplicate_preset("Default", "B")
            cfg.active_preset = "B"
            save_config(cfg, path)
            self.assertEqual(load_config(path), cfg)


class NotificationTests(unittest.TestCase):
    def test_chat_failures_then_completion(self):
        event = Mock()
        worker = AutoChatWorker(on_event=event)
        with (
            patch("core.vesktop_cdp.send_vesktop_message", side_effect=[OSError()] * 4 + ["#ok"]),
            patch("core.vesktop_cdp.compute_next_delay", return_value=0),
        ):
            worker._run_loop(ChatConfig(max_count=1), ["hello"])
        self.assertEqual(event.call_args_list.count(call("failure", 3)), 1)
        self.assertEqual(event.call_args_list[-2:], [call("channel", "#ok"), call("complete", "count")])

    def test_click_completion_immediate(self):
        event = Mock()
        worker = AutoClickWorker(on_event=event)
        with patch("core.autoclick.emit_single_click"), patch.object(worker._stop_event, "wait") as wait:
            worker._run_loop(ClickConfig(max_clicks=1, start_delay_sec=0), "fake")
        wait.assert_not_called()
        event.assert_called_once_with("complete", "count")

    def test_manual_stop_and_backend_error_do_not_complete(self):
        event = Mock()
        worker = AutoClickWorker(on_event=event)
        with patch("core.autoclick.emit_single_click", side_effect=OSError("offline")):
            worker._run_loop(ClickConfig(start_delay_sec=0), "fake")
        event.assert_called_once_with("error", "offline")
        worker.stop()
        worker._run_loop(ClickConfig(), "fake")
        self.assertEqual(event.call_count, 1)

    def test_duration_completion_during_countdown(self):
        event = Mock()
        worker = AutoClickWorker(on_event=event)
        with patch("core.duration.time.monotonic", side_effect=[0, 61]):
            worker._run_loop(ClickConfig(max_duration_min=1), "fake")
        event.assert_called_once_with("complete", "duration")
