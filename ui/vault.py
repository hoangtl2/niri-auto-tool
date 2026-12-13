"""Native Clipboard Vault controller, Wayland watcher lifecycle, and tool bridges."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib

from core.clipboard_vault import (
    VAULT_FILE,
    ClipboardVault,
    ClipboardWatcher,
    looks_sensitive,
    render_snippet,
)
from core.config import VaultConfig


class ClipboardVaultController:
    """Coordinate ClipboardVault state, watcher lifecycle, GTK clipboard, and UI bridges."""

    def __init__(self, window, vault_path: Path = VAULT_FILE) -> None:
        self.window = window
        self._closed = False
        self._write_error = False
        self.error = ""
        cfg = self.config
        self.vault = ClipboardVault(
            vault_path,
            on_write=lambda ok: GLib.idle_add(self._written, ok),
            max_items=cfg.max_items,
            ignore_sensitive=cfg.ignore_sensitive,
        )
        self.watcher = ClipboardWatcher(
            lambda text: GLib.idle_add(self._on_watched_clip, text),
            on_error=lambda message: GLib.idle_add(self._on_watcher_error, message),
        )
        if cfg.watch_clipboard:
            self.sync_watcher()

    @property
    def config(self) -> VaultConfig:
        cfg = getattr(getattr(self.window, "cfg", None), "vault", None)
        return cfg if isinstance(cfg, VaultConfig) else VaultConfig()

    def sync_watcher(self) -> None:
        if self._closed:
            return
        if self.config.watch_clipboard:
            if not self.watcher.is_running:
                self.error = ""
                self.watcher.start()
        else:
            self.watcher.stop()
            self.error = ""

    def apply_settings(self) -> None:
        if self._closed:
            return
        cfg = self.config
        self.vault.configure(max_items=cfg.max_items, ignore_sensitive=cfg.ignore_sensitive)
        self.sync_watcher()
        self.push_state()

    def _written(self, ok):
        if not self._closed and self._write_error != (not ok):
            self._write_error = not ok
            self.push_state()
        return False

    def push_state(self) -> None:
        if self._closed or getattr(self.window, "hibernated", False) is True:
            return
        payload = self.vault.snapshot()
        payload.update(
            settings=asdict(self.config),
            watching=self.watcher.is_running,
            error=(self.window.tr("Không thể lưu Vault.", "Could not save Vault.")
                   if self._write_error else self.error),
        )
        self.window.emit("vault", payload)

    def notice(self, key: str) -> None:
        self.window.emit("vault_notice", key)

    def _on_watched_clip(self, text: str) -> bool:
        if self._closed or not self.config.watch_clipboard:
            return False
        if self.vault.add_clip(text, source="clipboard") is not None:
            self.error = ""
            self.push_state()
        return False

    def _on_watcher_error(self, message: str) -> bool:
        if self._closed:
            return False
        self.error = str(message)
        self.push_state()
        return False

    def add_text(self, text: str, *, source: str = "manual", allow_sensitive: bool = False) -> bool:
        """Add text programmatically from clipboard actions or sibling tools."""
        if self._closed or not isinstance(text, str) or not text.strip():
            return False
        item = self.vault.add_clip(text, source=source, allow_sensitive=allow_sensitive)
        if item is None:
            if self.vault.ignore_sensitive and not allow_sensitive and looks_sensitive(text):
                self.notice("vaultSensitiveSkipped")
            return False
        self.error = ""
        self.push_state()
        return True

    def _captured_clipboard(self, clipboard, result) -> None:
        if self._closed:
            return
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            self.notice("vaultClipboardError")
            return
        if not text or not text.strip():
            self.notice("vaultClipboardEmpty")
            return
        if self.add_text(text, source="clipboard", allow_sensitive=False):
            self.notice("vaultCaptured")

    def _copy_to_clipboard(self, text: str) -> None:
        self.window.get_clipboard().set(text)
        self.notice("vaultCopied")

    def _send_text_to_drop(self, text: str) -> None:
        if not text.strip():
            self.notice("vaultEmptyText")
            return
        self.window.drop.server.add_text(text, sender="laptop")
        self.window.drop.push_state(show=True)

    def handle(self, data: dict) -> None:
        if self._closed:
            return
        action = data["action"]
        if action == "vault_capture":
            self.window.get_clipboard().read_text_async(None, self._captured_clipboard)
        elif action == "vault_add":
            raw = data.get("text", "")
            if not isinstance(raw, str) or not raw.strip():
                self.notice("vaultEmptyText")
            elif self.add_text(raw, source=str(data.get("source") or "manual"), allow_sensitive=True):
                self.notice("vaultCaptured")
        elif action == "vault_copy_clip":
            item = self.vault.get_clip(str(data.get("id", "")))
            if item is not None:
                self._copy_to_clipboard(item.text)
        elif action == "vault_pin_clip":
            if self.vault.toggle_pin(str(data.get("id", ""))) is not None:
                self.push_state()
        elif action == "vault_remove_clip":
            if self.vault.remove_clip(str(data.get("id", ""))):
                self.push_state()
        elif action == "vault_clear_unpinned":
            if self.vault.clear_unpinned():
                self.push_state()
        elif action == "vault_save_snippet":
            sid = str(data.get("id") or "")
            title = str(data.get("title") or "")
            body = str(data.get("body") or "")
            tag = str(data.get("tag") or "")
            try:
                if sid:
                    saved = self.vault.update_snippet(sid, title, body, tag)
                    if saved is None:
                        self.vault.add_snippet(title, body, tag)
                else:
                    self.vault.add_snippet(title, body, tag)
            except ValueError as exc:
                self.error = str(exc)
                self.push_state()
                return
            self.error = ""
            self.notice("vaultSnippetSaved")
            self.push_state()
        elif action == "vault_copy_snippet":
            snippet = self.vault.get_snippet(str(data.get("id", "")))
            if snippet is not None:
                self._copy_to_clipboard(render_snippet(snippet.body))
        elif action == "vault_remove_snippet":
            if self.vault.remove_snippet(str(data.get("id", ""))):
                self.push_state()
        elif action == "vault_send_to_drop":
            text = ""
            if data.get("clip_id"):
                item = self.vault.get_clip(str(data["clip_id"]))
                text = item.text if item is not None else ""
            elif data.get("snippet_id"):
                snippet = self.vault.get_snippet(str(data["snippet_id"]))
                text = render_snippet(snippet.body) if snippet is not None else ""
            elif isinstance(data.get("text"), str):
                text = data["text"]
            self._send_text_to_drop(text)

    def cleanup(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.watcher.stop()
        try:
            self.vault.close()
        except (OSError, ValueError):
            self.window.log(self.window.tr("Không thể lưu Vault.", "Could not save Vault."), True)
