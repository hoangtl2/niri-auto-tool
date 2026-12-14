"""Niri Workspace, Window, and Quick Macro Hub backend tests."""

import json
import stat
import tempfile
import queue
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import niri_hub
from core.niri_hub import (
    ALLOWED_NIRI_ACTIONS,
    NiriMacro,
    NiriMacroStore,
    close_window,
    execute_macro,
    focus_window,
    focus_workspace,
    move_window_to_workspace,
    query_niri_snapshot,
    run_niri_action,
    set_workspace_name,
    toggle_window_floating,
)


class NiriHubSnapshotAndActionsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", NIRI_SOCKET=""))

    def test_snapshot_normalizes_and_handles_offline(self):
        workspaces = [
            {"id": 10, "idx": 2, "name": "code", "output": "DP-1", "is_active": False, "is_focused": False, "active_window_id": None},
            {"id": 1, "idx": 1, "name": None, "output": "eDP-1", "is_active": True, "is_focused": True, "active_window_id": 2},
        ]
        windows = [
            {"id": 9, "title": "Docs", "app_id": "firefox", "pid": 100, "workspace_id": 10, "is_focused": False, "is_floating": True, "is_urgent": False},
            {"id": 2, "title": "Editor", "app_id": "antigravity", "pid": 200, "workspace_id": 1, "is_focused": True, "is_floating": False, "is_urgent": False},
        ]
        outputs = {
            "eDP-1": {"name": "eDP-1", "make": "BOE", "model": "Panel", "current_mode": 0, "modes": [{"width": 1920, "height": 1200}]},
        }

        def fake_run(cmd, **_kwargs):
            sub = cmd[3]
            payload = {"workspaces": workspaces, "windows": windows, "outputs": outputs}[sub]
            return Mock(returncode=0, stdout=json.dumps(payload), stderr="")

        with patch.object(niri_hub.subprocess, "run", side_effect=fake_run):
            snap = query_niri_snapshot()

        self.assertTrue(snap["available"])
        self.assertEqual(snap["focused_window_id"], 2)
        self.assertEqual(snap["focused_workspace_id"], 1)
        self.assertEqual(snap["outputs"][0]["mode"], "1920x1200")
        self.assertEqual([w["id"] for w in snap["workspaces"]], [10, 1])
        self.assertEqual([w["window_count"] for w in snap["workspaces"]], [1, 1])
        self.assertEqual([w["id"] for w in snap["windows"]], [2, 9])
        self.assertEqual(snap["windows"][1]["workspace_name"], "code")

        with patch.object(niri_hub.subprocess, "run", side_effect=FileNotFoundError):
            offline = query_niri_snapshot()
        self.assertFalse(offline["available"])
        self.assertIn("not found", offline["error"])

    def test_snapshot_handles_malformed_modes_and_workspace_idx(self):
        payloads = {
            "workspaces": [
                {"id": 1, "idx": None, "name": "main", "output": "eDP-1"},
                {"id": 2, "idx": True, "name": "sec", "output": "eDP-1"},
            ],
            "windows": [],
            "outputs": {
                "eDP-1": {"name": "eDP-1", "current_mode": True, "modes": "bad"},
            },
        }

        def fake_run(cmd, **_kwargs):
            return Mock(returncode=0, stdout=json.dumps(payloads[cmd[3]]), stderr="")

        with patch.object(niri_hub.subprocess, "run", side_effect=fake_run):
            snap = query_niri_snapshot()

        self.assertTrue(snap["available"])
        self.assertEqual([w["idx"] for w in snap["workspaces"]], [0, 0])
        self.assertEqual(snap["outputs"][0]["mode"], "")

    def test_safe_action_wrappers_and_validation(self):
        with patch.object(niri_hub.subprocess, "run", return_value=Mock(returncode=0, stdout="", stderr="")) as run:
            focus_window(12)
            close_window(12)
            toggle_window_floating(12)
            focus_workspace("code")
            focus_workspace(2)
            move_window_to_workspace(12, 3)
            set_workspace_name("work")
            set_workspace_name("   ")
            for act in ALLOWED_NIRI_ACTIONS:
                run_niri_action(act)

        cmds = [c.args[0] for c in run.call_args_list]
        self.assertIn(["niri", "msg", "action", "focus-window", "--id", "12"], cmds)
        self.assertIn(["niri", "msg", "action", "close-window", "--id", "12"], cmds)
        self.assertIn(["niri", "msg", "action", "toggle-window-floating", "--id", "12"], cmds)
        self.assertIn(["niri", "msg", "action", "focus-workspace", "code"], cmds)
        self.assertIn(["niri", "msg", "action", "move-window-to-workspace", "3"], cmds)
        self.assertIn(["niri", "msg", "action", "set-workspace-name", "work"], cmds)
        self.assertIn(["niri", "msg", "action", "unset-workspace-name"], cmds)

        for bad_call in (
            lambda: focus_window(True),
            lambda: focus_window(-1),
            lambda: focus_workspace("-flag"),
            lambda: focus_workspace("bad\nid"),
            lambda: set_workspace_name("--bad"),
            lambda: run_niri_action("quit"),
        ):
            with self.assertRaises(ValueError):
                bad_call()


class NiriMacroStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "niri_macros.json"

    def test_macro_crud_permissions_and_validation(self):
        store = NiriMacroStore(self.path)
        m = store.add_macro("Vesktop", workspace="chat", app_id="vesktop", command="flatpak run dev.vencord.Vesktop")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

        reloaded = NiriMacroStore(self.path)
        self.assertEqual(len(reloaded.list_macros()), 1)
        self.assertEqual(reloaded.get_macro(m.id).app_id, "vesktop")

        updated = reloaded.update_macro(m.id, "Discord Chat", workspace="2", app_id="vesktop", command="")
        self.assertEqual((updated.name, updated.workspace), ("Discord Chat", "2"))

        for bad in (
            {"name": "   ", "workspace": "1"},
            {"name": "Empty target"},
            {"name": "Bad quotes", "command": 'echo "unterminated'},
            {"name": "Flag ws", "workspace": "--evil"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                reloaded.add_macro(**bad)

        self.assertTrue(reloaded.remove_macro(m.id))
        self.assertFalse(reloaded.remove_macro(m.id))

    def test_macro_store_recovers_from_corrupt_json_shapes(self):
        for payload in ("{broken", "[1, 2]", '{"macros": null}', '{"macros": 123}'):
            with self.subTest(payload=payload):
                self.path.write_text(payload, encoding="utf-8")
                recovered = NiriMacroStore(self.path)
                self.assertEqual(recovered.list_macros(), [])

    def test_execute_macro_focuses_existing_or_launches_without_shell(self):
        snap = {
            "available": True,
            "windows": [
                {"id": 42, "title": "Discord", "app_id": "vesktop", "workspace_idx": 2, "workspace_name": "chat", "is_focused": False},
            ],
        }
        macro_focus = NiriMacro(id="1", name="Chat", workspace="chat", app_id="vesktop", command="vesktop")
        with (
            patch("core.niri_hub.focus_workspace") as f_ws,
            patch("core.niri_hub.focus_window") as f_win,
            patch.object(niri_hub.subprocess, "Popen") as popen,
        ):
            res = execute_macro(macro_focus, snapshot=snap)
        self.assertEqual(res, {"action": "focused", "window_id": 42, "title": "Discord"})
        f_ws.assert_called_once_with("chat")
        f_win.assert_called_once_with(42)
        popen.assert_not_called()

        macro_launch = NiriMacro(id="2", name="Terminal", workspace="", app_id="foot", command="foot --title 'Work Shell'")
        proc = Mock()
        with (
            patch("core.niri_hub.focus_window") as f_win,
            patch.object(niri_hub.subprocess, "Popen", return_value=proc) as popen,
        ):
            res = execute_macro(macro_launch, snapshot=snap)
        self.assertEqual(res, {"action": "launched", "command": "foot"})
        f_win.assert_not_called()
        self.assertEqual(popen.call_args.args[0], ["foot", "--title", "Work Shell"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertNotIn("shell", popen.call_args.kwargs)

        bad_macro = NiriMacro(id="3", name="Broken", workspace="", app_id="", command='echo "unclosed')
        with self.assertRaisesRegex(ValueError, "Invalid macro command"):
            execute_macro(bad_macro, snapshot=snap)
        blank_macro = NiriMacro(id="4", name="BlankCmd", workspace="chat", app_id="", command="   ")
        with patch("core.niri_hub.focus_workspace") as f_ws:
            self.assertEqual(execute_macro(blank_macro, snapshot=snap), {"action": "workspace", "workspace": "chat"})
            f_ws.assert_called_once_with("chat")


class NiriHubControllerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.macros_path = self.root / "niri_macros.json"

    def test_controller_refresh_actions_and_macros(self):
        from ui.niri_hub import NiriHubController

        win = Mock()
        snap = {
            "available": True,
            "error": "",
            "outputs": [],
            "workspaces": [{"id": 1, "idx": 1, "name": "dev", "output": "eDP-1", "is_focused": True, "window_count": 1}],
            "windows": [{"id": 7, "title": "Editor", "app_id": "code", "workspace_idx": 1, "workspace_name": "dev", "is_focused": True, "is_floating": False}],
            "focused_window_id": 7,
            "focused_workspace_id": 1,
        }
        controller = NiriHubController(win, macros_path=self.macros_path)
        controller.push_state()
        self.assertEqual(win.emit.call_args.args[0], "niri")

        callbacks = queue.Queue()

        def deliver(fn, *args):
            callbacks.put((fn, args))
            return 1

        def drain():
            while controller._refreshing:
                fn, args = callbacks.get(timeout=2)
                fn(*args)

        with (
            patch("ui.niri_hub.GLib.idle_add", side_effect=deliver),
            patch("ui.niri_hub.query_niri_snapshot", return_value=snap),
            patch.object(niri_hub, "focus_workspace") as macro_workspace,
            patch.object(niri_hub, "focus_window") as macro_window,
            patch("ui.niri_hub.focus_window") as f_win,
            patch("ui.niri_hub.run_niri_action") as act,
        ):
            controller.handle({"action": "niri_refresh"})
            drain()
            self.assertEqual(controller.snapshot["focused_window_id"], 7)

            controller.handle({"action": "niri_focus_window", "id": 7})
            f_win.assert_called_with(7)

            controller.handle({"action": "niri_action", "name": "toggle-overview"})
            act.assert_called_with("toggle-overview")

            controller.handle({"action": "niri_save_macro", "name": "Work", "workspace": "dev", "app_id": "code", "command": ""})
            win.emit.assert_any_call("niri_notice", "niriMacroSaved")
            macro_id = controller.store.macros[0].id

            controller.handle({"action": "niri_run_macro", "id": macro_id})
            drain()
            macro_workspace.assert_called_once_with("dev")
            macro_window.assert_called_once_with(7)
            win.emit.assert_any_call("niri_notice", "niriMacroFocused")

            controller.handle({"action": "niri_save_macro", "name": "", "workspace": ""})
            self.assertTrue(controller.error)

            controller.handle({"action": "niri_remove_macro", "id": macro_id})
            self.assertEqual(controller.store.macros, [])

        controller.cleanup()
        self.assertTrue(controller._closed)
        win.emit.reset_mock()
        controller.notice("niriMacroSaved")
        controller.handle({})
        controller.handle({"action": "niri_refresh"})
        win.emit.assert_not_called()

        fresh = NiriHubController(win, macros_path=self.macros_path)
        fresh.handle({})
        fresh.handle({"action": 123})
        win.emit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
