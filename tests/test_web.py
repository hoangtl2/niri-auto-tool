"""Offline tests for local launcher selection and WebKit messages."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from core import vesktop_cdp as cdp
from core.config import AppConfig, load_config, save_config
from ui.bridge import edit, form_state, script


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.target = cdp.CdpTarget("1", "#chung", "local", "ws://localhost")
        self.discover = self.enterContext(patch.object(cdp, "discover_vesktop_target"))
        self.which = self.enterContext(patch.object(cdp.shutil, "which", return_value="installed"))
        self.run = self.enterContext(patch.object(cdp.subprocess, "run"))
        self.launch = self.enterContext(patch.object(cdp.subprocess, "Popen"))
        self.sleep = self.enterContext(patch.object(cdp.time, "sleep"))
        self.run.return_value = Mock(returncode=0, stdout="")

    def test_reuse(self):
        self.discover.return_value = self.target
        self.assertIs(cdp.restart_vesktop_with_cdp(), self.target)
        self.run.assert_not_called()
        self.launch.assert_not_called()

    def test_flatpak_wait_and_retry(self):
        self.discover.side_effect = [cdp.CdpError(), cdp.CdpError(), self.target]
        self.run.side_effect = [Mock(returncode=0), Mock(), Mock(stdout="dev.vencord.Vesktop"), Mock(stdout="")]
        self.assertIs(cdp.restart_vesktop_with_cdp(9555), self.target)
        self.assertEqual(self.run.call_args_list[1].args[0], ("flatpak", "kill", "dev.vencord.Vesktop"))
        self.assertEqual(self.launch.call_args.args[0], [
            "flatpak", "run", "dev.vencord.Vesktop", "--remote-debugging-port=9555"])
        self.assertTrue(self.launch.call_args.kwargs["start_new_session"])
        self.assertEqual(self.sleep.call_args_list, [call(.1), call(.5)])

    def test_native_if_flatpak_app_missing(self):
        self.run.return_value.returncode = 1
        self.discover.side_effect = [cdp.CdpError(), self.target]
        cdp.restart_vesktop_with_cdp()
        commands = [c.args[0] for c in self.run.call_args_list]
        self.assertIn(("pkill", "-x", "vesktop.bin"), commands)
        self.assertIn(("pkill", "-x", "vesktop"), commands)
        self.assertEqual(self.launch.call_args.args[0], ["vesktop", "--remote-debugging-port=9222"])

    def test_timeout(self):
        self.discover.side_effect = cdp.CdpError()
        with self.assertRaisesRegex(cdp.CdpError, "9222"):
            cdp.restart_vesktop_with_cdp(wait_timeout=0)

    def test_missing_install(self):
        self.which.return_value = None
        self.discover.side_effect = cdp.CdpError()
        with self.assertRaisesRegex(cdp.CdpError, "Không tìm thấy"):
            cdp.restart_vesktop_with_cdp()
        self.launch.assert_not_called()


class BridgeTests(unittest.TestCase):
    def test_serialization_and_settings(self):
        cfg = AppConfig()
        text = 'Chào "bạn"\n</script> {count} 🪷'
        edit(cfg, "chat", "messages", text)
        edit(cfg, "app", "theme", 3)
        edit(cfg, "app", "glass", False)
        edit(cfg, "app", "lang", "en")
        edit(cfg, "click", "interval_ms", 250)
        cfg.duplicate_preset("Default", "Phụ")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(cfg, path)
            state = form_state(load_config(path))
        payload = json.loads(script("form", state).removeprefix('window.receive("form", ')[:-1])
        self.assertEqual(payload["names"], ["Default", "Phụ"])
        self.assertEqual(payload["chat"]["messages"], text.splitlines())
        self.assertEqual(payload["click"]["interval_ms"], 250)
        self.assertEqual(payload["theme"], 3)
        self.assertEqual(payload["lang"], "en")
        self.assertFalse(payload["glass"])

    def test_invalid_patch_rejected(self):
        cfg = AppConfig()
        for key, value in [("cdp_port", 0), ("interval_sec", float("nan")), ("cdp_host", "remote")]:
            with self.assertRaises(ValueError):
                edit(cfg, "chat", key, value)
        with self.assertRaises(ValueError):
            edit(cfg, "app", "lang", "fr")
        self.assertEqual(cfg, AppConfig())


class LowMemoryWindowTests(unittest.TestCase):
    def test_low_memory_webview_settings(self):
        import gi
        gi.require_version("Gdk", "4.0")
        gi.require_version("WebKit", "6.0")
        from gi.repository import Gdk, WebKit
        if Gdk.Display.get_default() is None:
            self.skipTest("No graphical display available")
        from ui.window import build_low_memory_webview

        web, ctx, session, manager, signals = build_low_memory_webview(
            lambda *a: None, lambda *a: False, lambda *a: None
        )
        try:
            self.assertEqual(ctx.get_cache_model(), WebKit.CacheModel.DOCUMENT_VIEWER)
            self.assertFalse(ctx.get_spell_checking_enabled())
            self.assertTrue(session.is_ephemeral())
            settings = web.get_settings()
            for prop in (
                "enable-page-cache", "enable-offline-web-application-cache",
                "enable-webgl", "enable-webaudio",
                "enable-webrtc", "enable-media", "enable-mediasource",
                "enable-media-stream", "enable-encrypted-media",
                "enable-site-specific-quirks", "enable-2d-canvas-acceleration",
            ):
                self.assertFalse(settings.get_property(prop), prop)
        finally:
            for obj, hid in signals:
                obj.disconnect(hid)
            web.terminate_web_process()

    def test_dynamic_tick_and_hibernation_lifecycle(self):
        from ui import window as win_mod
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.cfg = AppConfig()
        win.cfg.background = True
        win.ready = True
        win.closing = win.testing = win.connecting = win.hibernated = False
        win.timer = 0
        win.poll = 200
        win.was_busy = True
        win.workers = {"chat": Mock(is_running=False), "click": Mock(is_running=False)}
        win.studio = Mock(operation=None)
        win.drive = Mock(is_running=False)
        win.drop = Mock(is_running=False)
        sig_obj = Mock()
        fake_web = Mock()
        win.web = fake_web
        win._web_context = object()
        win._network_session = object()
        win._user_content_manager = object()
        win._web_signals = ((sig_obj, 77),)
        win.set_content = Mock()
        win.set_visible = Mock()
        win.publish = Mock()
        win._mount_webview = Mock()

        with (
            patch.object(win_mod.GLib, "timeout_add", return_value=101) as add_tick,
            patch.object(win_mod.GLib, "timeout_add_seconds", return_value=202) as add_poll,
            patch.object(win_mod.GLib, "source_remove") as remove_src,
            patch.object(win_mod, "save_config") as save_cfg,
        ):
            win._ensure_tick()
            self.assertEqual(win.timer, 101)
            win._ensure_tick()
            add_tick.assert_called_once()

            # Once workers are idle, tick publishes final state and stops itself
            self.assertFalse(win.tick())
            self.assertEqual(win.timer, 0)
            win.publish.assert_called_once()

            # Close in background while busy -> hides window and hibernates WebView
            win.workers["chat"].is_running = True
            win.timer = 105
            self.assertTrue(win.close_request(win))
            save_cfg.assert_called_once()
            win.set_visible.assert_called_once_with(False)
            self.assertTrue(win.hibernated)
            self.assertFalse(win.ready)
            self.assertIsNone(win.web)
            sig_obj.disconnect.assert_called_once_with(77)
            fake_web.terminate_web_process.assert_called_once()
            remove_src.assert_any_call(105)
            remove_src.assert_any_call(200)

            # Tick must not start while hibernated
            win._ensure_tick()
            self.assertEqual(win.timer, 0)

            # Waking up while busy remounts webview, restarts poll & tick
            win.wake_ui()
            self.assertFalse(win.hibernated)
            win._mount_webview.assert_called_once()
            add_poll.assert_called_once()
            self.assertEqual(win.poll, 202)
            self.assertEqual(win.timer, 101)
