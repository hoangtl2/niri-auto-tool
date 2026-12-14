import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from core.config import AppConfig, load_config, save_config
from core.resources import budget
from niri_auto_tool.rendering import renderer
from ui.bridge import edit, form_state


class Profiles(unittest.TestCase):
    def test_live_limits_and_restart(self):
        from ui.window import MainWindow
        self.addCleanup(budget.configure, "balanced")
        win = MainWindow.__new__(MainWindow)
        win.poll = win._idle_hibernate = 0
        win.drop = Mock()
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "cfg"
        cfg = win.cfg = AppConfig()
        for name, cap, thumbs, idle, poll in (("eco", 1, 16, 60, 15), ("balanced", 2, 48, 180, 6),
                                             ("performance", 4, 96, 420, 6)):
            edit(cfg, "app", "performance_profile", name)
            for n in (0, 1, 2, 4):
                edit(cfg, "app", "heavy_workers", n)
                win._apply_policy()
                self.assertEqual(budget.workers(99), min(n or cap, os.process_cpu_count() or 1))
                win.drop.server.set_thumbnail_limit.assert_called_with(thumbs)
                self.assertEqual((win._sleep_seconds(), win._poll_seconds()), (idle, poll))
                save_config(cfg, path)
                data = form_state(load_config(path))
                self.assertEqual((data["performance_profile"], data["heavy_workers"]), (name, n))
        raw = json.loads(path.read_text())
        raw.update(performance_profile=[], heavy_workers=True, theme=3)
        path.write_text(json.dumps(raw))
        loaded = load_config(path)
        self.assertEqual((loaded.performance_profile, loaded.heavy_workers, loaded.theme), ("balanced", 0, 3))
        for key, value in (("performance_profile", "turbo"), ("heavy_workers", 3), ("heavy_workers", True)):
            with self.assertRaises(ValueError):
                edit(cfg, "app", key, value)

    def test_eco_and_override(self):
        with patch.dict(os.environ, {}, clear=True), renderer("eco") as software:
            self.assertTrue(software)
            self.assertEqual(os.environ["GSK_RENDERER"], "cairo")
        with patch.dict(os.environ, {"NIRI_AUTO_RENDERER": "system"}, clear=True), renderer("eco") as software:
            self.assertFalse(software)
            self.assertNotIn("GSK_RENDERER", os.environ)
