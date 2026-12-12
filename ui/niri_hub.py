"""Native Niri Workspace & Window Hub controller with async IPC polling and macro runner."""

from __future__ import annotations

import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib

from core.niri_hub import (
    MACROS_FILE,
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


class NiriHubController:
    """Coordinate Niri Hub async compositor polling, window actions, and quick macros."""

    def __init__(self, window, macros_path: Path = MACROS_FILE) -> None:
        self.window = window
        self._closed = False
        self._refreshing = False
        self.error = ""
        self.snapshot = {
            "available": False,
            "error": "",
            "outputs": [],
            "workspaces": [],
            "windows": [],
            "focused_window_id": None,
            "focused_workspace_id": None,
        }
        self.store = NiriMacroStore(macros_path)

    def push_state(self) -> None:
        if self._closed or getattr(self.window, "hibernated", False) is True:
            return
        error = self.error or self.snapshot.get("error", "")
        self.window.emit(
            "niri",
            {
                **self.snapshot,
                "macros": self.store.list_macros(),
                "refreshing": self._refreshing,
                "error": error,
            },
        )

    def notice(self, key: str) -> None:
        if self._closed:
            return
        self.window.emit("niri_notice", key)

    def refresh_async(self) -> None:
        if self._closed or self._refreshing:
            return
        self._refreshing = True

        def poll():
            snap = query_niri_snapshot()
            if not self._closed:
                GLib.idle_add(self._on_refreshed, snap)

        threading.Thread(target=poll, name="niri-hub-poll", daemon=True).start()

    def _on_refreshed(self, snap: dict) -> bool:
        self._refreshing = False
        if self._closed:
            return False
        self.snapshot = snap
        self.push_state()
        return False

    def handle(self, data: dict) -> None:
        if self._closed or not isinstance(data, dict):
            return
        action = data.get("action")
        if not isinstance(action, str):
            return
        try:
            if action == "niri_refresh":
                self.error = ""
                self.refresh_async()
                self.push_state()
                return
            if action == "niri_focus_window":
                focus_window(data["id"])
            elif action == "niri_close_window":
                close_window(data["id"])
            elif action == "niri_toggle_float":
                toggle_window_floating(data["id"])
            elif action == "niri_move_window":
                move_window_to_workspace(data["id"], data["workspace"])
            elif action == "niri_focus_workspace":
                focus_workspace(data["ref"])
            elif action == "niri_set_workspace_name":
                set_workspace_name(str(data.get("name") or ""))
            elif action == "niri_action":
                run_niri_action(str(data.get("name") or ""))
            elif action == "niri_save_macro":
                mid = str(data.get("id") or "")
                fields = dict(
                    workspace=str(data.get("workspace") or ""),
                    app_id=str(data.get("app_id") or ""),
                    command=str(data.get("command") or ""),
                )
                name = str(data.get("name") or "")
                if mid:
                    updated = self.store.update_macro(mid, name, **fields)
                    if updated is None:
                        self.store.add_macro(name, **fields)
                else:
                    self.store.add_macro(name, **fields)
                self.error = ""
                self.notice("niriMacroSaved")
                self.push_state()
                return
            elif action == "niri_remove_macro":
                self.store.remove_macro(str(data.get("id") or ""))
                self.push_state()
                return
            elif action == "niri_run_macro":
                macro = self.store.get_macro(str(data.get("id") or ""))
                if macro is None:
                    return
                cached = self.snapshot if self.snapshot.get("available") else None
                res = execute_macro(macro, snapshot=cached)
                notice_key = {
                    "focused": "niriMacroFocused",
                    "launched": "niriMacroLaunched",
                }.get(res.get("action"), "niriMacroDone")
                self.notice(notice_key)
            else:
                return
        except (KeyError, ValueError, RuntimeError) as exc:
            self.error = str(exc)
            self.push_state()
            return

        self.error = ""
        self.refresh_async()

    def cleanup(self) -> None:
        self._closed = True
