"""Headless display calculations and worker notification contracts."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from core.autoclick import AutoClickWorker, ClickBackendInfo
from core.config import AppConfig, ChatConfig, ClickConfig, save_config, load_config
from core.ipc import status
from core.vesktop_cdp import AutoChatWorker
from ui.telemetry import clock, preview, progress


class DisplayTests(unittest.TestCase):
    def test_preview_matches_first_sendable_line(self):
        self.assertEqual(preview("  \n Xin chào {count} {rand:bạn} \n Khác"), "Xin chào 1 bạn")
        self.assertEqual(preview(" \n"), "—")

    def test_preview_renders_random_integer(self):
        with patch("core.vesktop_cdp.random.randint", return_value=42) as randint:
            self.assertEqual(preview(" \n {count} · {rand_num:1-100}\n"), "1 · 42")
        randint.assert_called_once_with(1, 100)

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


class ChatPauseTests(unittest.TestCase):
    def test_ipc_status_paused_flag(self):
        worker = Mock(is_running=True, count=4)
        self.assertFalse(status()["chat"]["paused"])
        self.assertFalse(status(worker)["chat"]["paused"])
        worker.is_paused = True
        self.assertEqual(status(worker)["chat"], {"running": True, "count": 4, "paused": True})
        worker.is_paused = False
        self.assertFalse(status(worker)["chat"]["paused"])

    def test_pause_action_and_worker_events_freeze_telemetry(self):
        from ui import window as win_mod

        now = 2.
        win = win_mod.MainWindow.__new__(win_mod.MainWindow)
        win.closing = win.hibernated = win.testing = win.connecting = False
        win.ready, win._last_state, win.web = True, None, Mock()
        win.channel, win.backend, win.ipc = "", ClickBackendInfo(None, False, ""), None
        win.download, win.drop = {}, None
        win.log = Mock()
        rule = dict(id="a", name="A", sent_count=3, next_in_sec=7., delay=9., done=False)
        run = dict(start=0., since=0., delay=0., duration=60., limit=0, error=False, rules=[rule], sampled=0.)
        worker = AutoChatWorker()
        worker._thread = Mock()
        worker._thread.is_alive.return_value = True
        worker._sent_count = 3
        win.runs = {"chat": run}
        win.workers = {"chat": worker, "click": Mock(is_running=False, count=0)}

        with (patch.object(win_mod.time, "monotonic", side_effect=lambda: now),
              patch.object(win_mod, "script", wraps=win_mod.script) as script):
            def chat_state():
                return script.call_args.args[1]["chat"]

            win.handle({"action": "pause_chat"})
            self.assertEqual(run["paused_at"], 2.)
            self.assertTrue(chat_state()["paused"])
            self.assertEqual(chat_state()["timer"], "00:58")
            self.assertEqual(chat_state()["rules"][0]["next_in_sec"], 5.)

            now = 4.
            win.event("chat", "paused", True)
            self.assertEqual(run["paused_at"], 2.)
            self.assertEqual(chat_state()["timer"], "00:58")
            self.assertEqual(chat_state()["rules"][0]["next_in_sec"], 5.)

            now = 12.
            win.handle('{"action": "pause_chat"}')
            win.event("chat", "paused", True)
            win.event("chat", "paused", False)
            self.assertNotIn("paused_at", run)
            self.assertEqual(run["paused_total"], 10.)
            self.assertFalse(chat_state()["paused"])
            self.assertEqual(chat_state()["rules"][0]["next_in_sec"], 5.)

            now = 13.
            worker.pause()
            win.event("chat", "paused", True)
            self.assertEqual(run["paused_at"], 13.)
            now = 15.
            win.event("chat", "rules", {"rules": [dict(rule, next_in_sec=4.)]})
            now = 17.
            worker.resume()
            win.event("chat", "paused", False)
            self.assertEqual(run["paused_total"], 14.)
            self.assertEqual(chat_state()["timer"], "00:57")
            self.assertEqual(chat_state()["rules"][0]["next_in_sec"], 4.)
            self.assertEqual(chat_state()["count"], 3)

            worker._thread.is_alive.return_value = False
            with patch.object(worker, "toggle_pause") as toggle_pause:
                win.handle({"action": "pause_chat"})
                toggle_pause.assert_not_called()
        win.log.assert_not_called()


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

    def test_notify_dbus_payload(self):
        from ui import notify as notify_mod

        bus = Mock()
        with patch.object(notify_mod.Gio, "bus_get_sync", return_value=bus):
            self.assertTrue(notify_mod.send_desktop_notification("Cảnh báo", "Thấy captcha", urgent=True))
            self.assertTrue(notify_mod.send_desktop_notification("Xong", "Đã hoàn tất", urgent=False))

        first = bus.call_sync.call_args_list[0].args
        self.assertEqual(first[0], "org.freedesktop.Notifications")
        self.assertEqual(first[3], "Notify")
        app_name, rep_id, icon, summary, body, actions, hints, expire = first[4].unpack()
        self.assertEqual((app_name, rep_id, summary, body, actions, expire),
                         ("Niri Auto Tool", 0, "Cảnh báo", "Thấy captcha", [], 0))
        self.assertTrue(icon)
        self.assertEqual(hints["urgency"], 2)
        self.assertEqual(hints["desktop-entry"], "dev.local.NiriAutoTool")

        second = bus.call_sync.call_args_list[1].args
        _, _, _, _, _, _, hints2, expire2 = second[4].unpack()
        self.assertEqual(hints2["urgency"], 1)
        self.assertEqual(expire2, 6000)

    def test_notify_fallback_to_notify_send(self):
        from ui import notify as notify_mod

        proc = Mock()
        with (
            patch.object(notify_mod.Gio, "bus_get_sync", side_effect=RuntimeError("no dbus")),
            patch.object(notify_mod.shutil, "which", return_value="/usr/bin/notify-send"),
            patch.object(notify_mod.subprocess, "Popen", return_value=proc) as popen,
        ):
            self.assertTrue(notify_mod.send_desktop_notification("Alert", "Stopped", urgent=True))
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[:2], ["notify-send", "-a"])
        self.assertIn("critical", cmd)
        self.assertEqual(cmd[-2:], ["Alert", "Stopped"])

    def test_chat_guard_stop_urgent_notification(self):
        from ui import window as win_mod
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.cfg = AppConfig()
        win.closing = win.hibernated = win.testing = win.connecting = False
        win.ready = True
        win.runs = {"chat": dict(start=0.0, since=0.0, delay=0.0, duration=0.0, limit=0, error=False)}
        win.emit = Mock()
        win.publish = Mock()
        app = Mock()
        win.get_application = Mock(return_value=app)

        with patch.object(win_mod, "send_desktop_notification") as notify:
            win.event("chat", "guard_stop", {"keyword": "captcha", "snippet": "verify now", "channel": "#bot"})

            self.assertEqual(win.runs["chat"]["guard_stop"]["keyword"], "captcha")
            self.assertFalse(win.runs["chat"]["error"])
            win.emit.assert_any_call("unread", True)
            win.emit.assert_any_call("notice", 'Đã tự dừng Auto Chat vì phát hiện "captcha".')
            title, body = notify.call_args.args
            self.assertIn("tự dừng", title)
            self.assertIn("captcha", body)
            self.assertIn("#bot", body)
            self.assertIn("verify now", body)
            self.assertTrue(notify.call_args.kwargs["urgent"])
            self.assertEqual(notify.call_args.kwargs["notification_id"], "chat")

            notify.reset_mock()
            win.handle('{"action": "test_notify"}')
            notify.assert_called_once()
            self.assertTrue(notify.call_args.kwargs["urgent"])
            win.emit.assert_any_call("notice", "Đã gửi thông báo thử")
