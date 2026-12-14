"""Controller ownership during sleep and shutdown, without constructing a GUI."""
import unittest
from unittest.mock import Mock

from ui.drop import LocalDropController
from ui.media import MediaStudioController
from ui.niri_hub import NiriHubController
from ui.ocr import ScreenOcrController
from ui.vault import ClipboardVaultController
from ui.window import MainWindow


class LifecycleTests(unittest.TestCase):
    def test_sleep_skips_controller_snapshots(self):
        for kind in (LocalDropController, MediaStudioController, NiriHubController,
                     ScreenOcrController, ClipboardVaultController):
            with self.subTest(controller=kind.__name__):
                controller = kind.__new__(kind)
                controller._closed = False
                controller.window = Mock(closing=False, hibernated=True)
                controller.server = controller.vault = controller.store = Mock()
                controller.push_state()
                controller.window.emit.assert_not_called()
                self.assertFalse(controller.store.mock_calls)

    def test_late_callbacks_are_one_shot(self):
        win = MainWindow.__new__(MainWindow)
        win.closing = True
        win.emit = Mock()
        self.assertIs(win.drive_event("progress", {}), False)
        self.assertIs(win.event("click", "interval", 1), False)
        self.assertIs(win.log("synthetic"), False)
        self.assertIs(win.publish(), False)
        self.assertIs(win.refresh(), False)
        win.emit.assert_not_called()

    def test_termination_from_previous_view_cannot_reload_current_view(self):
        win = MainWindow.__new__(MainWindow)
        win.web = Mock()
        win.ready = True
        win.closing = win.hibernated = False
        old = Mock()
        win.recover(old, None)
        self.assertTrue(win.ready)
        old.load_uri.assert_not_called()
        win.web.load_uri.assert_not_called()
