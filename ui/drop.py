"""Native GTK4 lifecycle controller for Local Drop (QR LAN transfer)."""

from __future__ import annotations

import re
import subprocess
import threading
from heapq import nsmallest
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from core.config import AppConfig, save_config
from core.gdrive_pdf import open_saved
from core.local_drop import LocalDropServer, valid_http_url
from .notify import send_desktop_notification


class LocalDropController:
    def __init__(self, window) -> None:
        self.window = window
        self.auto_copy_clipboard = False
        self._dialogs = Gio.Cancellable()
        self._transfer_lock = threading.Lock()
        self._pending_transfer: dict | None = None
        self._transfer_queued = False
        cfg = getattr(window, "cfg", None)
        save_dir = cfg.drop.save_dir if isinstance(cfg, AppConfig) else ""
        self.server = LocalDropServer(
            save_dir=Path(save_dir) if save_dir.strip() else Path.home() / "Downloads" / "LocalDrop",
            on_event=self._dispatch_server_event,
            lang=cfg.lang if isinstance(cfg, AppConfig) else "vi",
            require_pin=cfg.drop.require_pin if isinstance(cfg, AppConfig) else False,
            approve_clients=cfg.drop.approve_clients if isinstance(cfg, AppConfig) else False,
        )

    def _dispatch_server_event(self, event: str, payload: dict) -> None:
        if event == "transfer_progress":
            with self._transfer_lock:
                self._pending_transfer = payload
                if self._transfer_queued:
                    return
                self._transfer_queued = True
            GLib.idle_add(self._flush_transfer)
            return
        GLib.idle_add(self._on_server_event, event, payload)

    def _flush_transfer(self) -> bool:
        with self._transfer_lock:
            payload = self._pending_transfer
            self._pending_transfer = None
            self._transfer_queued = False
        if payload is not None:
            self._on_server_event("transfer_progress", payload)
        return False

    @property
    def is_running(self) -> bool:
        return self.server.is_running

    def resolve_thumb_bytes(self, name: str) -> bytes | None:
        match = re.fullmatch(r"drop/(shared|received)/([0-9a-f]{12})\.jpg", name)
        if match is None:
            return None
        return self.server.get_thumbnail(*match.groups())

    def set_lang(self, lang: str) -> None:
        self.server.set_lang(lang)
        self.push_state()

    def push_state(self, *, show: bool = False) -> None:
        if self.window.closing or getattr(self.window, "hibernated", False) is True:
            return
        snap = self.server.snapshot()
        snap["auto_copy_clipboard"] = self.auto_copy_clipboard
        if show:
            snap["show"] = True
        self.window.emit("drop", snap)

    def stop(self) -> None:
        self._dialogs.cancel()
        self.server.stop()

    def share_paths(self, paths: list[str], *, switch_tab: bool = True) -> None:
        if not self.server.is_running:
            self.server.start()
        self.server.share_files(paths)
        self.push_state(show=switch_tab)
        self.window.publish()

    def share_dropped_paths(self, paths: list[str], *, switch_tab: bool = True) -> None:
        collected = {}
        for raw in paths:
            if not raw or not Path(raw).is_absolute():
                continue
            path = Path(raw)
            try:
                if path.is_dir():
                    children = (child for child in path.iterdir()
                                if not child.name.startswith(".") and not child.is_symlink()
                                and child.is_file() and str(child) not in collected)
                    candidates = nsmallest(200 - len(collected), children, key=lambda child: child.name)
                else:
                    candidates = [path] if path.is_file() else []
                collected.update(dict.fromkeys(str(candidate) for candidate in candidates))
            except OSError:
                continue
            if len(collected) == 200:
                break
        if not collected:
            self.window.emit("drop_notice", "dropNoShareableFiles")
            return
        try:
            self.share_paths(list(collected), switch_tab=switch_tab)
        except (OSError, ValueError) as exc:
            self.window.log(str(exc), True)
        else:
            self.window.log(self.window.tr(f"[Local Drop] Đã chia sẻ {len(collected)} tệp.",
                                           f"[Local Drop] Shared {len(collected)} files."))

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
            dialog.select_folder(self.window, self._dialogs, self._picked, True)
        else:
            dialog.open_multiple(self.window, self._dialogs, self._picked, False)

    def _picked(self, dialog, result, folder: bool) -> None:
        if self.window.closing:
            return
        try:
            if folder:
                path = dialog.select_folder_finish(result).get_path()
                if path:
                    directory = Path(path)
                    self.server.set_save_dir(directory)
                    self.push_state()
                    cfg = getattr(self.window, "cfg", None)
                    if isinstance(cfg, AppConfig):
                        cfg.drop.save_dir = str(directory)
                        save_config(cfg)
            else:
                paths = [f.get_path() for f in dialog.open_multiple_finish(result) if f.get_path()]
                if paths:
                    self.share_paths(paths, switch_tab=False)
        except GLib.Error as exc:
            if (not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                    and not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)):
                self.window.log(exc.message, True)
        except OSError as exc:
            self.window.log(str(exc), True)

    def _on_server_event(self, event: str, payload: dict) -> bool:
        if self.window.closing:
            return False
        if event == "transfer_progress":
            self.window.emit("drop_transfer", payload)
            return False
        if event == "client_pending":
            send_desktop_notification(
                self.window.tr("Local Drop · Yêu cầu kết nối", "Local Drop · Connection Request"),
                self.window.tr(f"Thiết bị {payload['ip']} đang chờ phê duyệt.",
                               f"Device {payload['ip']} is waiting for approval."),
                app=self.window.get_application(),
                notification_id=f"drop-client-{payload['id']}",
            )
        elif event == "received_file":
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
        elif event == "clipboard_sync":
            text = payload.get("text", "")
            self.window.log("[Local Drop] " + self.window.tr("Đã đồng bộ Clipboard", "Clipboard Synced"))
            if self.auto_copy_clipboard and payload.get("sender") == "phone" and text:
                self.window.get_clipboard().set(text)
            send_desktop_notification(
                self.window.tr("Local Drop · Đã đồng bộ Clipboard", "Local Drop · Clipboard Synced"),
                text[:140],
                app=self.window.get_application(),
                notification_id="drop",
            )
        self.push_state()
        self.window.publish()
        return False

    def _paste_and_send(self, clipboard, result):
        if self.window.closing:
            return
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            self.window.emit("drop_notice", "dropClipboardError")
            return
        if not text or not text.strip():
            self.window.emit("drop_notice", "dropClipboardEmpty")
            return
        self.handle({"action": "drop_send_text", "text": text})

    def _clip_pushed(self, clipboard, result) -> None:
        if self.window.closing:
            return
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            self.window.emit("drop_notice", "dropClipboardError")
            return
        try:
            self.server.set_clipboard(text or "", sender="laptop")
        except UnicodeError:
            self.window.emit("drop_notice", "dropClipboardError")
            return
        except ValueError:
            self.window.emit("drop_notice", "dropClipboardEmpty")
            return
        self.push_state()
        self.window.emit("drop_notice", "dropClipPushed")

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
        elif action == "drop_set_security":
            settings = {key: data[key] for key in ("require_pin", "approve_clients")
                        if isinstance(data.get(key), bool)}
            self.server.set_security(**settings)
            cfg = getattr(self.window, "cfg", None)
            if isinstance(cfg, AppConfig):
                cfg.drop.require_pin = self.server.require_pin
                cfg.drop.approve_clients = self.server.approve_clients
                save_config(cfg)
            self.push_state()
        elif action == "drop_regen_pin":
            self.server.regenerate_pin()
            self.push_state()
        elif action in ("drop_approve_client", "drop_deny_client"):
            if action == "drop_approve_client":
                self.server.approve_client(data["id"])
            else:
                self.server.deny_client(data["id"])
            self.push_state()
        elif action == "drop_pick_files":
            self._pick(False)
        elif action == "drop_set_ip":
            snap = self.server.set_lan_ip(data["ip"])
            snap["auto_copy_clipboard"] = self.auto_copy_clipboard
            self.window.emit("drop", snap)
        elif action == "drop_pick_dir":
            self._pick(True)
        elif action == "drop_share_paths":
            self.share_paths(data["paths"], switch_tab=bool(data.get("show", True)))
        elif action == "drop_open_save_dir":
            self.server.save_dir.mkdir(parents=True, exist_ok=True)
            open_saved(self.server.save_dir)
            self.push_state()
            self.window.publish()
        elif action in ("drop_clear_shared", "drop_remove_received", "drop_remove_note"):
            if action == "drop_clear_shared":
                self.server.clear_shared()
            elif action == "drop_remove_received":
                self.server.remove_received(data["id"])
            else:
                self.server.remove_note(data["id"])
            self.push_state()
            self.window.publish()
        elif action == "drop_unshare":
            self.server.unshare_file(data["id"])
            self.push_state()
            self.window.publish()
        elif action == "drop_open_url":
            url = data.get("url")
            if not valid_http_url(url):
                raise ValueError(self.window.tr("Liên kết không hợp lệ.", "Invalid link."))
            proc = subprocess.Popen(["xdg-open", url], start_new_session=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            threading.Thread(target=proc.wait, daemon=True).start()
        elif action == "drop_paste_send":
            self.window.get_clipboard().read_text_async(None, self._paste_and_send)
        elif action == "drop_clip_push":
            self.window.get_clipboard().read_text_async(None, self._clip_pushed)
        elif action == "drop_clip_copy":
            if self.server.clipboard_text:
                self.window.get_clipboard().set(self.server.clipboard_text)
                self.window.emit("drop_notice", "dropClipCopied")
            else:
                self.window.emit("drop_notice", "dropClipboardEmpty")
        elif action == "drop_clip_auto":
            self.auto_copy_clipboard = bool(data.get("enabled"))
            self.push_state()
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
