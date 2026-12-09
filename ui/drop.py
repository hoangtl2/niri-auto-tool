"""Native GTK4 lifecycle controller for Local Drop (QR LAN transfer)."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from core.gdrive_pdf import open_saved
from core.local_drop import LocalDropServer
from .notify import send_desktop_notification


class LocalDropController:
    def __init__(self, window) -> None:
        self.window = window
        self.server = LocalDropServer(
            save_dir=Path.home() / "Downloads" / "LocalDrop",
            on_event=lambda event, payload: GLib.idle_add(self._on_server_event, event, payload),
            lang=window.cfg.lang,
        )

    @property
    def is_running(self) -> bool:
        return self.server.is_running

    def set_lang(self, lang: str) -> None:
        self.server.set_lang(lang)
        self.push_state()

    def push_state(self, *, show: bool = False) -> None:
        snap = self.server.snapshot()
        if show:
            snap["show"] = True
        self.window.emit("drop", snap)

    def stop(self) -> None:
        self.server.stop()

    def share_paths(self, paths: list[str], *, switch_tab: bool = True) -> None:
        if not self.server.is_running:
            self.server.start()
        self.server.share_files(paths)
        self.push_state(show=switch_tab)
        self.window.publish()

    def _pick(self, folder: bool) -> None:
        title = (
            self.window.tr("Chọn thư mục nhận tệp", "Select Download Folder")
            if folder
            else self.window.tr("Chọn tệp gửi sang điện thoại", "Select Files to Send to Phone")
        )
        dialog = Gtk.FileDialog(title=title)
        if folder:
            target = self.server.save_dir
            start_dir = target if target.is_dir() else target.parent
            if start_dir.is_dir():
                dialog.set_initial_folder(Gio.File.new_for_path(str(start_dir)))
            dialog.select_folder(self.window, None, self._picked, True)
        else:
            dialog.open_multiple(self.window, None, self._picked, False)

    def _picked(self, dialog, result, folder: bool) -> None:
        try:
            if folder:
                path = dialog.select_folder_finish(result).get_path()
                if path:
                    self.server.set_save_dir(Path(path))
                    self.push_state()
            else:
                paths = [f.get_path() for f in dialog.open_multiple_finish(result) if f.get_path()]
                if paths:
                    self.share_paths(paths, switch_tab=False)
        except GLib.Error as exc:
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self.window.log(exc.message, True)

    def _on_server_event(self, event: str, payload: dict) -> None:
        if self.window.closing:
            return
        if event == "received_file":
            name = payload.get("name", "")
            self.window.log(f"[Local Drop] + {name}")
            send_desktop_notification(
                self.window.tr("Local Drop · Đã nhận tệp", "Local Drop · File Received"),
                name,
                app=self.window.get_application(),
                notification_id="drop",
            )
        elif event == "received_text":
            text = payload.get("text", "")
            self.window.log(f"[Local Drop] {text[:80]}")
            send_desktop_notification(
                self.window.tr("Local Drop · Đã nhận ghi chú", "Local Drop · Note Received"),
                text[:140],
                app=self.window.get_application(),
                notification_id="drop",
            )
        self.push_state()
        self.window.publish()

    def handle(self, data: dict) -> None:
        action = data["action"]
        if action == "drop_start":
            snap = self.server.start()
            self.window.log(f"[Local Drop] {snap['url'].split('?')[0]}")
            self.push_state()
            self.window.publish()
        elif action == "drop_stop":
            self.server.stop()
            self.window.log(self.window.tr("[Local Drop] Đã dừng máy chủ.", "[Local Drop] Server stopped."))
            self.push_state()
            self.window.publish()
        elif action == "drop_toggle":
            self.handle({"action": "drop_stop" if self.is_running else "drop_start"})
        elif action == "drop_pick_files":
            self._pick(False)
        elif action == "drop_pick_dir":
            self._pick(True)
        elif action == "drop_share_paths":
            self.share_paths(data["paths"], switch_tab=bool(data.get("show", True)))
        elif action == "drop_unshare":
            self.server.unshare_file(data["id"])
            self.push_state()
            self.window.publish()
        elif action == "drop_send_text":
            note = self.server.add_text(data["text"], sender="laptop")
            self.window.log(f"[Local Drop] -> {note['text'][:80]}")
            self.push_state()
        elif action == "drop_open_file":
            item = self.server.get_received(data["id"])
            if item is None or not Path(item.path).exists():
                raise ValueError(self.window.tr("Không tìm thấy tệp đã nhận.", "Received file not found."))
            path = Path(item.path)
            open_saved(path.parent if data.get("folder") else path)
        elif action == "drop_to_studio":
            item = self.server.get_received(data["id"])
            if item is None or not Path(item.path).is_file():
                raise ValueError(self.window.tr("Không tìm thấy tệp để mở.", "File not found."))
            self.window.studio.load([item.path])
        elif action == "drop_clear_history":
            self.server.clear_history()
            self.push_state()
            self.window.publish()
