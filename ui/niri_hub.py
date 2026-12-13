"""Native Niri Workspace & Window Hub controller with async IPC polling and macro runner."""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from core.niri_ipc import Events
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
        self._again = False
        self._pending_macro = None
        self._events = None
        self._retry = 0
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

    def watch(self, active):
        if not active:
            if self._retry:
                GLib.source_remove(self._retry)
                self._retry = 0
            if self._events:
                self._events.close()
                self._events = None
            return
        if self._closed or self._events or self._retry or not os.getenv("NIRI_SOCKET"):
            return
        events = self._events = Events()
        queued = threading.Event()

        def refresh():
            queued.clear()
            if events is self._events:
                self.refresh_async()
            return False

        def invalidate():
            if not queued.is_set():
                queued.set()
                GLib.timeout_add(100, refresh)

        def retry():
            self._retry = 0
            self.watch(True)
            return False

        def disconnected():
            if events is self._events:
                self._events = None
                self.refresh_async()
                self._retry = GLib.timeout_add_seconds(5, retry)
            return False

        def run():
            events.watch(invalidate)
            if not events.closed:
                GLib.idle_add(disconnected)

        threading.Thread(target=run, name="hub-events", daemon=True).start()

    def refresh_async(self) -> None:
        if self._closed:
            return
        if self._refreshing:
            self._again = True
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
        if self._again:
            self._again = False
            self.refresh_async()
            return False
        self.snapshot = snap
        macro, self._pending_macro = self._pending_macro, None
        if macro is not None and self.store.get_macro(macro.id) == macro:
            try:
                result = execute_macro(macro, snapshot=snap)
            except (KeyError, ValueError, RuntimeError) as exc:
                self.error = str(exc)
            else:
                self.error = ""
                self.notice({"focused": "niriMacroFocused", "launched": "niriMacroLaunched"}
                            .get(result.get("action"), "niriMacroDone"))
                self.refresh_async()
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
                if self._pending_macro is None:
                    self._pending_macro = replace(macro)
                    self.refresh_async()
                return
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
        self._pending_macro = None
        self.watch(False)
