import os
import unittest
from unittest.mock import patch

from niri_auto_tool import cli
from niri_auto_tool.rendering import renderer


class RenderingTests(unittest.TestCase):
    def test_system_default_and_invalid_override(self):
        for env in ({}, {"NIRI_AUTO_RENDERER": "unsupported"}):
            with patch.dict(os.environ, env, clear=True), renderer() as software:
                self.assertFalse(software)
                self.assertNotIn("GSK_RENDERER", os.environ)

    def test_opt_in_and_restore(self):
        with patch.dict(os.environ, {"NIRI_AUTO_RENDERER": "low-memory"}, clear=True):
            with renderer() as software:
                self.assertTrue(software)
                self.assertEqual(os.environ["GSK_RENDERER"], "cairo")
                self.assertEqual(os.environ["GDK_DISABLE"], "gl:vulkan")
            self.assertNotIn("GSK_RENDERER", os.environ)
            self.assertNotIn("GDK_DISABLE", os.environ)

    def test_explicit_graphics_configuration_is_preserved(self):
        env = {"NIRI_AUTO_RENDERER": "low-memory", "GDK_DISABLE": "dmabuf"}
        with patch.dict(os.environ, env, clear=True), renderer():
            self.assertEqual(os.environ["GDK_DISABLE"], "dmabuf")
        env = {"NIRI_AUTO_RENDERER": "low-memory", "WEBKIT_FORCE_COMPOSITING_MODE": "1"}
        with patch.dict(os.environ, env, clear=True), renderer() as software:
            self.assertFalse(software)
            self.assertNotIn("GDK_DISABLE", os.environ)

    def test_missing_cairo_uses_gtk_default(self):
        with (patch.dict(os.environ, {"NIRI_AUTO_RENDERER": "low-memory"}, clear=True),
              patch("gi.repository.Gsk", object(), create=True), renderer() as software):
            self.assertTrue(software)
            self.assertNotIn("GSK_RENDERER", os.environ)

    def test_environment_precedence(self):
        env = {"NIRI_AUTO_RENDERER": "low-memory", "GSK_RENDERER": "gl",
               "WEBKIT_DISABLE_COMPOSITING_MODE": "0"}
        with patch.dict(os.environ, env, clear=True), renderer() as software:
            self.assertFalse(software)
            self.assertEqual(dict(os.environ), env)

    def test_ipc_does_not_enter_gui_path(self):
        with (patch.object(cli, "request", return_value={}) as request,
              patch("niri_auto_tool.rendering.renderer") as select):
            self.assertEqual(cli.main(["--stop-all"]), 0)
            request.assert_called_once_with("stop-all")
            select.assert_not_called()
