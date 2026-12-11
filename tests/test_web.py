"""Offline tests for local launcher selection and WebKit messages."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock, call, patch

from core import vesktop_cdp as cdp
from core.config import AppConfig, load_config, save_config
from ui.bridge import edit, form_state, script


class WebTranslationKeys(HTMLParser):
    def __init__(self):
        super().__init__()
        self.keys = set()

    def handle_starttag(self, tag, attrs):
        self.keys.update(value for attr, value in attrs
                         if attr.startswith("data-i18n") and value)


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
    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_palette_search(self):
        subprocess.run(["node", Path(__file__).with_name("palette_check.js")], check=True)

    def test_html_translation_keys_exist_in_both_languages(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        parser = WebTranslationKeys()
        parser.feed((web / "index.html").read_text(encoding="utf-8"))
        source = (web / "i18n.js").read_text(encoding="utf-8")
        for path in web.glob("*.js"):
            if path.name == "i18n.js":
                continue
            js = path.read_text(encoding="utf-8")
            parser.keys.update(key for _, key in re.findall(
                r"""\bdata-i18n[\w-]*\s*=\s*(["'])([\w.-]+)\1""", js,
            ))
            parser.keys.update(key for _, key in re.findall(
                r"""\bI18N\.t\(\s*(["'])([\w.-]+)\1\s*[,)]""", js,
            ))
        # app.js also builds data-i18n attributes and a status label from expressions.
        parser.keys.update({
            "autoChatTitle", "autoClickTitle", "sentUnit", "clicksUnit",
            "clickIntervalMs", "clickJitterMs", "clickDelaySec", "clickMaxClicks",
            "autoStopMin", "stateWindowPaused",
        })
        self.assertTrue(parser.keys)
        dictionaries = {}
        for locale in ("vi", "en"):
            table = re.search(rf"^    {locale}: {{\n(.*?)^    }},$", source, re.M | re.S)
            self.assertIsNotNone(table, locale)
            dictionaries[locale] = set(re.findall(r'^      (\w+): "', table[1], re.M))
        vi_keys, en_keys = dictionaries["vi"], dictionaries["en"]
        self.assertSetEqual(vi_keys, en_keys)
        for locale, translated in dictionaries.items():
            with self.subTest(locale=locale):
                self.assertSetEqual(parser.keys - translated, set())

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_studio_selection_and_history(self):
        subprocess.run(["node", Path(__file__).with_name("studio_history.js")], check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_drop_defers_hidden_updates(self):
        subprocess.run(["node", Path(__file__).with_name("drop_rendering.js")], check=True)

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

    def test_window_lock_settings_round_trip(self):
        cfg = AppConfig()
        edit(cfg, "click", "window_lock_enabled", 1)
        edit(cfg, "click", "window_lock_app_id", "  " + "x" * 125 + "\t")
        self.assertIs(cfg.click.window_lock_enabled, True)
        self.assertEqual(cfg.click.window_lock_app_id, "x" * 120)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(cfg, path)
            loaded = load_config(path)
        self.assertEqual(form_state(loaded)["click"], form_state(cfg)["click"])
        edit(loaded, "click", "window_lock_enabled", False)
        self.assertFalse(loaded.click.window_lock_enabled)
        self.assertEqual(loaded.click.window_lock_app_id, "x" * 120)

    def test_click_modes_and_settings_round_trip(self):
        cfg = AppConfig()
        for mode in ("single", "double", "hold", "key"):
            edit(cfg, "click", "mode", mode)
            self.assertEqual(form_state(cfg)["click"]["mode"], mode)
        edit(cfg, "click", "key_name", " Control ")
        edit(cfg, "click", "hold_duration_ms", "725")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(cfg, path)
            state = form_state(load_config(path))
        self.assertEqual(state["click"], form_state(cfg)["click"])
        self.assertEqual(state["click"]["key_name"], "ctrl")
        self.assertEqual(state["click"]["hold_duration_ms"], 725)
        self.assertEqual(state["click_key_names"]["control"], "ctrl")
        self.assertEqual(state["click_key_names"]["space"], "space")

    def test_invalid_click_settings_leave_config_intact(self):
        cfg = AppConfig()
        click = form_state(cfg)["click"]
        for key, value in (("mode", "spam"), ("key_name", "ctrl+f"), ("hold_duration_ms", 19),
                           ("hold_duration_ms", 10001), ("hold_duration_ms", float("nan"))):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                edit(cfg, "click", key, value)
        self.assertEqual(form_state(cfg)["click"], click)
        for duration in (20, 10000):
            edit(cfg, "click", "hold_duration_ms", duration)
            self.assertEqual(cfg.click.hold_duration_ms, duration)

    def test_invalid_patch_rejected(self):
        cfg = AppConfig()
        for key, value in [("cdp_port", 0), ("interval_sec", float("nan")), ("cdp_host", "remote")]:
            with self.assertRaises(ValueError):
                edit(cfg, "chat", key, value)
        with self.assertRaises(ValueError):
            edit(cfg, "app", "lang", "fr")
        self.assertEqual(cfg, AppConfig())


class LowMemoryWindowTests(unittest.TestCase):
    def test_list_niri_windows_dispatches_on_idle_and_respects_shutdown(self):
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.closing = False
        win.emit = Mock()
        windows = [{"id": 1, "app_id": "firefox", "title": "Browser", "is_focused": True}]
        with (
            patch("ui.window.threading.Thread") as thread,
            patch("ui.window.list_niri_windows", return_value=windows) as scan,
            patch("ui.window.GLib.idle_add") as idle,
        ):
            win.handle({"action": "list_niri_windows"})
            self.assertIs(thread.call_args.kwargs["daemon"], True)
            thread.return_value.start.assert_called_once_with()
            scan.assert_not_called()

            work = thread.call_args.kwargs["target"]
            work()
            scan.assert_called_once_with()
            win.emit.assert_not_called()
            deliver, payload = idle.call_args.args
            self.assertFalse(deliver(payload))
            win.emit.assert_called_once_with("niri_windows", windows)

            win.closing = True
            win.emit.reset_mock()
            self.assertFalse(deliver(payload))
            win.emit.assert_not_called()
            idle.reset_mock()
            work()
            idle.assert_not_called()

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

    def test_publish_deduplicates_delivered_state(self):
        from core.autoclick import ClickBackendInfo
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.workers = {k: Mock(is_running=False, count=0) for k in ("chat", "click")}
        win.testing = win.connecting = win.closing = win.hibernated = False
        win.backend = ClickBackendInfo(None, False, "")
        win.ipc = win._last_state = None
        win.runs, win.download = {}, {}
        win.channel = ""
        win.drop = Mock(is_running=False)
        win.drop.server.received_files = win.drop.server.shared_files = []
        win.web = Mock()
        win.ready = False
        win.publish()
        win.ready = True
        win.publish()
        win.publish()
        win.web.evaluate_javascript.assert_called_once()
        win.channel = "new"
        win.publish()
        self.assertEqual(win.web.evaluate_javascript.call_count, 2)

        win.workers["click"].is_running = True
        win.event("click", "window_paused", True)
        self.assertTrue(win.runs["click"]["window_paused"])
        self.assertIn('"window_paused": true', win._last_state)
        win.event("click", "window_paused", False)
        self.assertIn('"window_paused": false', win._last_state)

        win.event("click", "window_paused", True)
        win.workers["click"].is_running = False
        win.publish()
        self.assertIn('"window_paused": false', win._last_state)

        win.workers["click"].is_running = True
        win.toggle("click")
        win.workers["click"].stop.assert_called_once_with()
        self.assertNotIn("window_paused", win.runs["click"])

    def test_refresh_by_view(self):
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.connecting = win.testing = False
        win.workers = {"chat": Mock(is_running=False)}
        win.connect_cdp = Mock()
        win.publish = Mock()
        with patch("ui.window.detect_click_backend") as detect:
            win.active_view = "studio"
            win.refresh()
            win.connect_cdp.assert_not_called()
            detect.assert_not_called()
            win.active_view = "click"
            win.refresh()
            detect.assert_called_once()
            win.connect_cdp.assert_not_called()
            win.workers["chat"].is_running = True
            win.refresh()
            win.connect_cdp.assert_called_once_with("poll")
            win.workers["chat"].is_running = False
            win.active_view = "chat"
            win.refresh()
            self.assertEqual(win.connect_cdp.call_count, 2)
            self.assertEqual(detect.call_count, 2)

    def test_unfocused_hibernation_and_refocus(self):
        from ui.window import IDLE_HIBERNATE_SECONDS, MainWindow

        win = MainWindow.__new__(MainWindow)
        win.cfg = AppConfig()
        win.cfg.background = False
        win.closing = win.hibernated = False
        win.poll = 42
        win.is_active = Mock(return_value=False)
        win.hibernate_ui = Mock()
        win.wake_ui = Mock()
        with patch("ui.window.GLib.timeout_add_seconds", return_value=17) as schedule, patch(
            "ui.window.GLib.source_remove"
        ) as remove:
            win._on_active_changed()
            schedule.assert_not_called()
            win.cfg.background = True
            win._on_active_changed()
            win._on_active_changed()
            schedule.assert_called_once_with(IDLE_HIBERNATE_SECONDS, win._hibernate_if_idle)
            win.is_active.return_value = True
            win._on_active_changed()
            remove.assert_called_once_with(17)
            win.hibernate_ui.assert_not_called()
            self.assertEqual(win._idle_hibernate, 0)
            win.is_active.return_value = False
            win._on_active_changed()
            self.assertFalse(win._hibernate_if_idle())
            win.hibernate_ui.assert_called_once()
            win.hibernated = True
            win.poll = 0
            win.is_active.return_value = True
            win._on_active_changed()
            win.wake_ui.assert_called_once()
            schedule.assert_called_with(6, win.refresh)

    def test_focus_changes_notify_ready_webview(self):
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.cfg = AppConfig()
        win.cfg.background = False
        win.closing = win.hibernated = False
        win.poll = 42
        win.is_active = Mock(return_value=False)
        win.web = Mock()
        win._on_active_changed()
        win.web.evaluate_javascript.assert_not_called()

        win.ready = True
        win._on_active_changed()
        win.is_active.return_value = True
        win._on_active_changed()
        self.assertEqual(win.web.evaluate_javascript.call_args_list, [
            call(script("active", False), -1, None, None, None, None, None),
            call(script("active", True), -1, None, None, None, None, None),
        ])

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
            add_tick.assert_called_once_with(250, win.tick)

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
