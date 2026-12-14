"""Native Clipboard Vault controller, Wayland watcher lifecycle, and tool bridges."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from dataclasses import asdict
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib

from core.clipboard_vault import (
    VAULT_FILE,
    ClipboardVault,
    ClipboardWatcher,
    looks_sensitive, normalize_search,
    render_snippet,
)
from core.config import VaultConfig


class ClipboardVaultController:
    """Coordinate ClipboardVault state, watcher lifecycle, GTK clipboard, and UI bridges."""

    def __init__(self, window, vault_path: Path = VAULT_FILE) -> None:
        self.window = window
        self._closed = False
        self._pause = 0
        self._minutes = 0
        self._previous = None
        self._revision = 0
        self._searching = False
        self._query = None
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
        self._expiry = 0
        self._schedule_cleanup()
        if cfg.watch_clipboard:
            self.sync_watcher()

    @property
    def config(self) -> VaultConfig:
        cfg = getattr(getattr(self.window, "cfg", None), "vault", None)
        return cfg if isinstance(cfg, VaultConfig) else VaultConfig()

    def sync_watcher(self) -> None:
        if self._closed:
            return
        if self.config.watch_clipboard and not self._pause:
            if not self.watcher.is_running:
                self.error = ""
                self.watcher.start()
        else:
            self.watcher.stop()
            self.error = ""

    def _expire(self):
        days = self.config.retention_days
        if self._closed or not days:
            return False
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        keep = [i for i in self.vault.history if i.pinned or not i.updated_at or i.updated_at >= cutoff]
        if len(keep) != len(self.vault.history):
            self.vault.history = keep
            self.vault.save()
            self.push_state()
        return True

    def _schedule_cleanup(self):
        if self._expiry:
            GLib.source_remove(self._expiry)
        self._expiry = GLib.timeout_add_seconds(3600, self._expire) if self._expire() else 0

    def apply_settings(self) -> None:
        if self._closed:
            return
        cfg = self.config
        self._schedule_cleanup()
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
        view = getattr(self.window, "active_view", None)
        if isinstance(view, str) and view != "vault":
            self.reset_view()
            return
        history, snippets = self.vault.history, self.vault.snippets
        previous = self._previous or {}
        current = {i.id: (i.pinned, i.source, i.updated_at) for i in history}
        self._revision += 1
        payload = dict(
            revision=self._revision, delta=self._previous is not None,
            removed=list(previous.keys() - current.keys()),
            first=history[0].id if history else None,
            history=[dict(vars(i), text=i.text[:420] + ("…" if len(i.text) > 420 else ""))
                     for i in history if previous.get(i.id) != current[i.id]],
            snippets=[dict(vars(i), body=i.body[:320] + ("…" if len(i.body) > 320 else ""))
                      for i in snippets],
            total_history=len(history), total_snippets=len(snippets),
            pinned_count=sum(i.pinned for i in history),
            settings=asdict(self.config),
            watching=self.watcher.is_running, paused=self._minutes,
            error=(self.window.tr("Không thể lưu Vault.", "Could not save Vault.")
                   if self._write_error else self.error),
        )
        signature = [(i.id, i.title, i.tag, i.body) for i in snippets]
        if self._previous is not None and self._snippets == signature:
            del payload["snippets"]
        self._snippets = signature
        self._previous = current
        self.window.emit("vault", payload)

    def reset_view(self):
        self._previous = None
        self._snippets = None
        self._query = None

    def search(self, query):
        self._query = query
        if self._searching or not query:
            return
        self._searching = True
        revision = self._revision
        rows = [(i.id, i.text, i.source) for i in self.vault.history]
        rows.extend((i.id, i.title, i.tag, i.body) for i in self.vault.snippets)

        def finish(ids):
            self._searching = False
            if self._closed or not self._query:
                return False
            if query != self._query or revision != self._revision:
                self.search(self._query)
            elif not getattr(self.window, "hibernated", False):
                self.window.emit("vault_matches", dict(query=query, revision=revision, ids=ids))
            return False

        def work():
            terms = normalize_search(query).split()
            ids = []
            for item_id, *fields in rows:
                if self._closed or query != self._query or revision != self._revision:
                    break
                if self.vault._matches(terms, *fields):
                    ids.append(item_id)
            GLib.idle_add(finish, ids)

        threading.Thread(target=work, name="vault-search", daemon=True).start()

    def notice(self, key: str) -> None:
        self.window.emit("vault_notice", key)

    def _on_watched_clip(self, text: str) -> bool:
        if self._closed or self._pause or not self.config.watch_clipboard:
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

    def _resume(self):
        self._pause = self._minutes = 0
        self.sync_watcher()
        self.push_state()
        return False

    def handle(self, data: dict) -> None:
        if self._closed:
            return
        action = data["action"]
        if action == "vault_pause":
            minutes = int(data["minutes"])
            if minutes not in (0, 5, 15, 30):
                raise ValueError("Invalid pause duration")
            if self._pause:
                GLib.source_remove(self._pause)
            self._minutes = minutes
            self._pause = GLib.timeout_add_seconds(minutes * 60, self._resume) if minutes else 0
            self.apply_settings()
        elif action == "vault_merge":
            ids = data.get("ids", [])
            if isinstance(ids, list) and 1 <= len(ids) <= len(self.vault.history):
                items = {i.id: i.text for i in self.vault.history}
                if all(isinstance(i, str) and i in items for i in ids) and len(set(ids)) == len(ids):
                    self._copy_to_clipboard("\n".join(items[i] for i in ids))
        elif action == "vault_search":
            self.search(str(data.get("query", "")))
        elif action == "vault_edit_snippet":
            snippet = self.vault.get_snippet(str(data.get("id", "")))
            if snippet:
                self.window.emit("vault_editor", asdict(snippet))
        elif action == "vault_capture":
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
        if self._expiry:
            GLib.source_remove(self._expiry)
        if self._pause:
            GLib.source_remove(self._pause)
        self.watcher.stop()
        try:
            self.vault.close()
        except (OSError, ValueError):
            self.window.log(self.window.tr("Không thể lưu Vault.", "Could not save Vault."), True)
