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
