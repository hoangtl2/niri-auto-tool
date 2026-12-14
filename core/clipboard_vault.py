"""Encrypted-permission Clipboard Vault, snippet templates, and Wayland watcher."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

VAULT_FILE = Path.home() / ".config" / "niri-auto-tool" / "vault.json"
MAX_VAULT_TEXT_CHARS = 32768
DEFAULT_MAX_ITEMS = 80
MIN_MAX_ITEMS = 10
MAX_ITEMS_LIMIT = 500
MAX_SNIPPETS = 200

_TEMPLATE_TOKEN = re.compile(r"\{(date|time|datetime|isodate|year|weekday)\}")
_SENSITIVE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\b"),
)
_WATCHER_CHILD = (
    "import json,sys;"
    f"raw=sys.stdin.buffer.read({MAX_VAULT_TEXT_CHARS * 4 + 1});"
    "text=raw.decode('utf-8','replace');"
    f"text=text[:{MAX_VAULT_TEXT_CHARS}];"
    "print(json.dumps(text,ensure_ascii=False),flush=True)"
)


def normalize_search(text: str) -> str:
    """Fold Vietnamese diacritics cleanly to mirror UI palette search."""
    decomposed = unicodedata.normalize("NFD", str(text))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.lower().replace("đ", "d")


def looks_sensitive(text: str) -> bool:
    """Detect common API tokens, JWTs, or PEM private keys."""
    if not isinstance(text, str) or len(text) < 16:
        return False
    return any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS)


def render_snippet(body: str, *, now: datetime | None = None) -> str:
    """Expand safe date/time placeholders without failing on arbitrary braces."""
    if not isinstance(body, str):
        raise ValueError("Snippet body must be text.")
    stamp = now or datetime.now()
    values = {
        "date": stamp.strftime("%Y-%m-%d"),
        "time": stamp.strftime("%H:%M"),
        "datetime": stamp.strftime("%Y-%m-%d %H:%M"),
        "isodate": stamp.strftime("%Y-%m-%dT%H:%M:%S"),
        "year": stamp.strftime("%Y"),
        "weekday": stamp.strftime("%A"),
    }
    return _TEMPLATE_TOKEN.sub(lambda match: values[match.group(1)], body)


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _clean_text(raw: str, *, max_chars: int = MAX_VAULT_TEXT_CHARS) -> str:
    if not isinstance(raw, str):
        raise ValueError("Text value must be a string.")
    return raw.replace("\0", "")[:max_chars]


@dataclass
class VaultItem:
    id: str
    text: str
    pinned: bool = False
    source: str = "clipboard"
    chars: int = 0
    created_at: str = ""
    updated_at: str = ""


@dataclass
class SnippetItem:
    id: str
    title: str
    body: str
    tag: str = ""
    updated_at: str = ""


class VaultWriter:
    """One active snapshot and at most one newer revision awaiting publication."""
    def __init__(self, write, notify):
        self.write = write
        self.notify = notify
        self.condition = threading.Condition()
        self.pending = self.thread = None
        self.saved = self.revision = 0
        self.closing = False

    def submit(self, payload):
        with self.condition:
            if self.closing:
                raise RuntimeError("Vault is closing")
            self.revision += 1
            self.pending = self.revision, payload
            if self.thread is None:
                self.thread = threading.Thread(target=self.run, name="vault-writer", daemon=True)
                self.thread.start()

    def run(self):
        failed = False
        while True:
            with self.condition:
                if self.pending is None:
                    self.thread = None
                    return
                if not self.closing:
                    self.condition.wait(.25 if failed else .075)
                revision, payload = self.pending
                self.pending = None
            try:
                self.write(payload)
            except (OSError, ValueError):
                with self.condition:
                    if self.pending is None:
                        self.pending = revision, payload
                    if self.closing or failed:
                        self.thread = None
                        self.notify(False)
                        return
                failed = True
            else:
                self.saved = revision
                self.notify(True)
                failed = False

    def close(self):
        with self.condition:
            self.closing = True
            self.condition.notify_all()
            thread = self.thread
        if thread:
            thread.join()
        if self.pending:
            revision, payload = self.pending
            self.write(payload)
            self.saved = revision
            self.pending = None


class ClipboardVault:
    """Thread-safe persistent store for deduplicated clipboard items and snippets."""

    def __init__(
        self,
        path: Path = VAULT_FILE,
        *,
        max_items: int = DEFAULT_MAX_ITEMS,
        ignore_sensitive: bool = True,
        on_write=None,
    ) -> None:
        self.path = Path(path)
        self.database = None
        if self.path == VAULT_FILE or self.path.suffix == ".sqlite3":
            from .vault_db import VaultDB
            self.database = VaultDB(self.path.with_suffix(".sqlite3"))
        self._lock = threading.RLock()
        self.max_items = self._clamp_max_items(max_items)
        self.ignore_sensitive = bool(ignore_sensitive)
        self.history: list[VaultItem] = []
        self.snippets: list[SnippetItem] = []
        self.writer = VaultWriter(self._write, on_write) if on_write else None
        self.load()

    @staticmethod
    def _clamp_max_items(value: int) -> int:
        if type(value) is not int or not MIN_MAX_ITEMS <= value <= MAX_ITEMS_LIMIT:
            raise ValueError(f"max_items must be an integer between {MIN_MAX_ITEMS} and {MAX_ITEMS_LIMIT}.")
        return value

    def configure(self, *, max_items: int | None = None, ignore_sensitive: bool | None = None) -> None:
        with self._lock:
            changed = False
            if max_items is not None:
                clamped = self._clamp_max_items(max_items)
                if clamped != self.max_items:
                    self.max_items = clamped
                    changed = self._trim_history() or changed
            if ignore_sensitive is not None:
                self.ignore_sensitive = bool(ignore_sensitive)
            if changed:
                self.save()

    def load(self) -> None:
        with self._lock:
            self.history.clear()
            self.snippets.clear()
            raw = self.database.load() if self.database else None
            migrate = self.database is not None and raw is None
            if raw is None:
                try:
                    raw = json.loads(self.path.with_suffix(".json").read_text(encoding="utf-8")
                                     if migrate else self.path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    return
            if not isinstance(raw, dict):
                return
            seen_texts: set[str] = set()
            history_entries = raw.get("history")
            if isinstance(history_entries, list):
                for entry in history_entries:
                    item = self._parse_vault_item(entry)
                    if item and item.text not in seen_texts:
                        seen_texts.add(item.text)
                        self.history.append(item)
                self._trim_history()
            snippet_entries = raw.get("snippets")
            if isinstance(snippet_entries, list):
                for entry in snippet_entries:
                    snippet = self._parse_snippet(entry)
                    if snippet and len(self.snippets) < MAX_SNIPPETS:
                        self.snippets.append(snippet)
            if migrate:
                self.save()

    @staticmethod
    def _parse_vault_item(entry) -> VaultItem | None:
        if not isinstance(entry, dict):
            return None
        raw_text = entry.get("text")
        if not isinstance(raw_text, str):
            return None
        text = raw_text.replace("\0", "")[:MAX_VAULT_TEXT_CHARS]
        if not text.strip():
            return None
        item_id = entry.get("id")
        if not isinstance(item_id, str) or not item_id.strip():
            item_id = uuid4().hex[:12]
        source = str(entry.get("source") or "clipboard")[:32]
        stamp = str(entry.get("updated_at") or entry.get("created_at") or _now_str())[:32]
        created = str(entry.get("created_at") or stamp)[:32]
        return VaultItem(
            id=item_id,
            text=text,
            pinned=entry.get("pinned") is True,
            source=source,
            chars=len(text),
            created_at=created,
            updated_at=stamp,
        )

    @staticmethod
    def _parse_snippet(entry) -> SnippetItem | None:
        if not isinstance(entry, dict):
            return None
        raw_title, raw_body = entry.get("title"), entry.get("body")
        if not isinstance(raw_title, str) or not isinstance(raw_body, str):
            return None
        title = raw_title.replace("\0", "").strip()[:120]
        body = raw_body.replace("\0", "")[:MAX_VAULT_TEXT_CHARS]
        if not title or not body.strip():
            return None
        snippet_id = entry.get("id")
        if not isinstance(snippet_id, str) or not snippet_id.strip():
            snippet_id = uuid4().hex[:12]
        tag = str(entry.get("tag") or "").replace("\0", "").strip()[:40]
        updated = str(entry.get("updated_at") or _now_str())[:32]
        return SnippetItem(id=snippet_id, title=title, body=body, tag=tag, updated_at=updated)

    def save(self) -> None:
        with self._lock:
            # Only scalar fields. Copy the records while retaining immutable strings.
            payload = dict(version=1, history=[vars(item).copy() for item in self.history],
                           snippets=[vars(item).copy() for item in self.snippets])
            if self.writer:
                self.writer.submit(payload)
            else:
                self._write(payload)

    def close(self):
        if self.writer:
            self.writer.close()

    def _write(self, payload):
        if self.database:
            return self.database.write(payload)
        parent = self.path.parent
        parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with TemporaryDirectory(dir=parent) as tmp:
            staged = Path(tmp) / "vault.json"
            with staged.open("w", encoding="utf-8") as out:
                os.fchmod(out.fileno(), 0o600)
                json.dump(payload, out, ensure_ascii=False, separators=(",", ":"))
            staged.replace(self.path)

    def _trim_history(self) -> bool:
        removed = False
        while len(self.history) > self.max_items:
            victim_idx = next(
                (idx for idx in range(len(self.history) - 1, -1, -1) if not self.history[idx].pinned),
                None,
            )
            if victim_idx is None:
                break
            self.history.pop(victim_idx)
            removed = True
        return removed

    def add_clip(self, raw_text: str, *, source: str = "clipboard", allow_sensitive: bool = False) -> VaultItem | None:
        text = _clean_text(raw_text)
        if not text.strip():
            return None
        if self.ignore_sensitive and not allow_sensitive and looks_sensitive(text):
            return None
        clean_source = str(source or "clipboard")[:32]
        stamp = _now_str()
        with self._lock:
            for idx, existing in enumerate(self.history):
                if existing.text == text:
                    existing.source = clean_source
                    existing.updated_at = stamp
                    existing.chars = len(text)
                    self.history.pop(idx)
                    self.history.insert(0, existing)
                    self.save()
                    return existing
            item = VaultItem(
                id=uuid4().hex[:12],
                text=text,
                pinned=False,
                source=clean_source,
                chars=len(text),
                created_at=stamp,
                updated_at=stamp,
            )
            self.history.insert(0, item)
            self._trim_history()
            self.save()
            return item

    def get_clip(self, item_id: str) -> VaultItem | None:
        with self._lock:
            return next((item for item in self.history if item.id == item_id), None)

    def toggle_pin(self, item_id: str) -> VaultItem | None:
        with self._lock:
            item = self.get_clip(item_id)
            if item is None:
                return None
            item.pinned = not item.pinned
            self.save()
            return item

    def remove_clip(self, item_id: str) -> bool:
        with self._lock:
            before = len(self.history)
            self.history = [item for item in self.history if item.id != item_id]
            changed = len(self.history) != before
            if changed:
                self.save()
            return changed

    def clear_unpinned(self) -> int:
        with self._lock:
            before = len(self.history)
            self.history = [item for item in self.history if item.pinned]
            removed = before - len(self.history)
            if removed:
                self.save()
            return removed

    @staticmethod
    def _prepare_snippet(title: str, body: str, tag: str = "") -> tuple[str, str, str]:
        clean_title = _clean_text(title, max_chars=120).strip()
        clean_body = _clean_text(body)
        clean_tag = _clean_text(tag, max_chars=40).strip()
        if not clean_title:
            raise ValueError("Snippet title is required.")
        if not clean_body.strip():
            raise ValueError("Snippet body is required.")
        return clean_title, clean_body, clean_tag

    def add_snippet(self, title: str, body: str, tag: str = "") -> SnippetItem:
        clean_title, clean_body, clean_tag = self._prepare_snippet(title, body, tag)
        with self._lock:
            if len(self.snippets) >= MAX_SNIPPETS:
                raise ValueError(f"Maximum of {MAX_SNIPPETS} snippets reached.")
            snippet = SnippetItem(
                id=uuid4().hex[:12],
                title=clean_title,
                body=clean_body,
                tag=clean_tag,
                updated_at=_now_str(),
            )
            self.snippets.insert(0, snippet)
            self.save()
            return snippet

    def update_snippet(self, snippet_id: str, title: str, body: str, tag: str = "") -> SnippetItem | None:
        clean_title, clean_body, clean_tag = self._prepare_snippet(title, body, tag)
        with self._lock:
            snippet = next((s for s in self.snippets if s.id == snippet_id), None)
            if snippet is None:
                return None
            snippet.title = clean_title
            snippet.body = clean_body
            snippet.tag = clean_tag
            snippet.updated_at = _now_str()
            self.save()
            return snippet

    def get_snippet(self, snippet_id: str) -> SnippetItem | None:
        with self._lock:
            return next((s for s in self.snippets if s.id == snippet_id), None)

    def remove_snippet(self, snippet_id: str) -> bool:
        with self._lock:
            before = len(self.snippets)
            self.snippets = [item for item in self.snippets if item.id != snippet_id]
            changed = len(self.snippets) != before
            if changed:
                self.save()
            return changed

    def snapshot(self, query: str = "", *, filter_mode: str = "all") -> dict:
        if filter_mode not in ("all", "pinned", "snippets"):
            filter_mode = "all"
        terms = normalize_search(query).split()
        with self._lock:
            if filter_mode == "snippets":
                history = []
            else:
                history = [
                    asdict(item)
                    for item in self.history
                    if (filter_mode != "pinned" or item.pinned)
                    and self._matches(terms, item.text, item.source)
                ]
            snippets = [
                asdict(item)
                for item in self.snippets
                if filter_mode in ("all", "snippets")
                and self._matches(terms, item.title, item.tag, item.body)
            ]
            return {
                "history": history,
                "snippets": snippets,
                "total_history": len(self.history),
                "pinned_count": sum(1 for item in self.history if item.pinned),
                "total_snippets": len(self.snippets),
            }

    @staticmethod
    def _matches(terms: list[str], *fields: str) -> bool:
        if not terms:
            return True
        haystack = normalize_search(" ".join(fields))
        return all(term in haystack for term in terms)


class ClipboardWatcher:
    """Lightweight Wayland clipboard change monitor backed by wl-paste --watch."""

    def __init__(self, on_clip, *, on_error=None) -> None:
        self.on_clip = on_clip
        self.on_error = on_error
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._process: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._last_seen = ""

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        with self._lock:
            if self.is_running:
                return True
            if not shutil.which("wl-paste"):
                if self.on_error is not None:
                    self.on_error("wl-paste is required to watch the Wayland clipboard.")
                return False
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run, name="vault-watcher", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            process = self._process
            thread = self._thread
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
            except OSError:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        with self._lock:
            self._process = None
            if not self.is_running:
                self._thread = None

    def _run(self) -> None:
        command = [
            "wl-paste",
            "--no-newline",
            "--type",
            "text/plain",
            "--watch",
            sys.executable,
            "-c",
            _WATCHER_CHILD,
        ]
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            if not self._stop_event.is_set() and self.on_error is not None:
                self.on_error(str(exc))
            return

        try:
            with self._lock:
                if self._stop_event.is_set():
                    return
                self._process = process
            assert process.stdout is not None
            for line in process.stdout:
                if self._stop_event.is_set():
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    text = json.loads(stripped)
                except ValueError:
                    continue
                if isinstance(text, str) and text.strip() and text != self._last_seen:
                    self._last_seen = text
                    self.on_clip(text)
            rc = process.wait()
            if rc and not self._stop_event.is_set() and self.on_error is not None:
                detail = process.stderr.read().strip() if process.stderr else ""
                self.on_error(detail or f"Clipboard watcher stopped (exit {rc}).")
        except (OSError, ValueError) as exc:
            if not self._stop_event.is_set() and self.on_error is not None:
                self.on_error(str(exc))
        finally:
            if process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                        process.wait(timeout=1)
                    except (OSError, subprocess.SubprocessError):
                        pass
                except OSError:
                    pass
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            with self._lock:
                if self._process is process:
                    self._process = None
