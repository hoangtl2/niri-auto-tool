"""Clipboard Vault persistence, deduplication, snippets, and watcher tests."""

import io
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from core import clipboard_vault
from core.clipboard_vault import (
    MAX_VAULT_TEXT_CHARS,
    ClipboardVault,
    ClipboardWatcher,
    _WATCHER_CHILD,
    looks_sensitive,
    normalize_search,
    render_snippet,
)


class ClipboardVaultTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault_path = self.root / "vault.json"

    def test_search_normalization_and_sensitive_filter(self):
        self.assertEqual(normalize_search("Đặng Tiến Tiếng Việt"), "dang tien tieng viet")
        self.assertTrue(looks_sensitive("-----BEGIN OPENSSH PRIVATE KEY-----\nabcdefghij"))
        self.assertTrue(looks_sensitive("token=ghp_" + "A" * 24))
        self.assertTrue(looks_sensitive("AKIAIOSFODNN7EXAMPLE"))
        self.assertTrue(looks_sensitive("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"))
        self.assertFalse(looks_sensitive("https://example.com/path?q=hello"))
        self.assertFalse(looks_sensitive("Short passwordless note"))

    def test_render_snippet_expands_dates_without_breaking_braces(self):
        stamp = datetime(2026, 12, 11, 9, 5, 42)
        body = "Report {date} {time} ({datetime}) {isodate} json={\"ok\": true} {unknown}"
        self.assertEqual(
            render_snippet(body, now=stamp),
            'Report 2026-12-11 09:05 (2026-12-11 09:05) 2026-12-11T09:05:42 json={"ok": true} {unknown}',
        )
        with self.assertRaises(ValueError):
            render_snippet(123)

    def test_persistence_permissions_and_corrupt_recovery(self):
        vault = ClipboardVault(self.vault_path, max_items=20)
        first = vault.add_clip("Xin chào Niri")
        self.assertIsNotNone(first)
        self.assertEqual(stat.S_IMODE(self.vault_path.stat().st_mode), 0o600)
        self.assertIsNone(vault.add_clip("   \n\t "))
        self.assertIsNone(vault.add_clip("AKIAIOSFODNN7EXAMPLE"))
        forced = vault.add_clip("AKIAIOSFODNN7EXAMPLE", allow_sensitive=True)
        self.assertIsNotNone(forced)

        reloaded = ClipboardVault(self.vault_path, max_items=20)
        self.assertEqual([item.text for item in reloaded.history], ["AKIAIOSFODNN7EXAMPLE", "Xin chào Niri"])

        self.vault_path.write_text("{broken json", encoding="utf-8")
        recovered = ClipboardVault(self.vault_path, max_items=20)
        self.assertEqual(recovered.history, [])
        self.assertEqual(recovered.snippets, [])

    def test_dedupe_pin_preservation_eviction_and_clear_unpinned(self):
        vault = ClipboardVault(self.vault_path, max_items=10)
        pinned = vault.add_clip("Keep me forever")
        self.assertIsNotNone(vault.toggle_pin(pinned.id))

        for i in range(15):
            vault.add_clip(f"entry-{i:02d}")
        self.assertEqual(len(vault.history), 10)
        self.assertTrue(any(item.id == pinned.id and item.pinned for item in vault.history))
        self.assertFalse(any(item.text == "entry-00" for item in vault.history))

        vault.add_clip("Keep me forever", source="ocr")
        self.assertEqual(vault.history[0].id, pinned.id)
        self.assertTrue(vault.history[0].pinned)
        self.assertEqual(vault.history[0].source, "ocr")

        removed = vault.clear_unpinned()
        self.assertEqual(removed, 9)
        self.assertEqual([item.id for item in vault.history], [pinned.id])
        self.assertTrue(vault.remove_clip(pinned.id))
        self.assertFalse(vault.remove_clip(pinned.id))

        truncated = vault.add_clip("a" * (MAX_VAULT_TEXT_CHARS + 50))
        self.assertEqual(truncated.chars, MAX_VAULT_TEXT_CHARS)

    def test_snippets_crud_and_search_filtering(self):
        vault = ClipboardVault(self.vault_path)
        vault.add_clip("Ghi chú Tiếng Việt số 1")
        clip2 = vault.add_clip("Địa chỉ văn phòng Hà Nội")
        vault.toggle_pin(clip2.id)

        snip = vault.add_snippet("Chữ ký email", "Trân trọng,\nNgày {date}", tag="work")
        self.assertEqual(snip.tag, "work")
        with self.assertRaises(ValueError):
            vault.add_snippet("   ", "body")
        with self.assertRaises(ValueError):
            vault.add_snippet("title", "   ")

        updated = vault.update_snippet(snip.id, "Chữ ký mới", "Xin chào {time}", tag="office")
        self.assertEqual((updated.title, updated.tag), ("Chữ ký mới", "office"))

        snap_all = vault.snapshot("ha noi", filter_mode="all")
        self.assertEqual([item["id"] for item in snap_all["history"]], [clip2.id])
        self.assertEqual(snap_all["snippets"], [])

        snap_pin = vault.snapshot("", filter_mode="pinned")
        self.assertEqual(len(snap_pin["history"]), 1)
        self.assertEqual(snap_pin["snippets"], [])

        snap_snip = vault.snapshot("chu ky", filter_mode="snippets")
        self.assertEqual(snap_snip["history"], [])
        self.assertEqual([s["id"] for s in snap_snip["snippets"]], [snip.id])

        self.assertTrue(vault.remove_snippet(snip.id))
        self.assertFalse(vault.remove_snippet(snip.id))

    def test_watcher_child_script_and_lifecycle(self):
        encoded = subprocess.check_output(
            [sys.executable, "-c", _WATCHER_CHILD],
            input=b"Line 1\nTi\xe1\xba\xbfng Vi\xe1\xbb\x87t\n",
        )
        self.assertEqual(json.loads(encoded.decode("utf-8")), "Line 1\nTiếng Việt\n")

        errors = []
        watcher = ClipboardWatcher(lambda _t: None, on_error=errors.append)
        with patch.object(clipboard_vault.shutil, "which", return_value=None):
            self.assertFalse(watcher.start())
        self.assertEqual(len(errors), 1)

        seen = []
        proc = Mock()
        proc.poll.side_effect = [None, 0]
        proc.returncode = 0
        proc.wait.return_value = 0
        proc.stdout = io.StringIO(
            json.dumps("first\nline") + "\n"
            + json.dumps("first\nline") + "\n"
            + "not-json\n"
            + json.dumps("   ") + "\n"
            + json.dumps("second clip") + "\n"
        )
        proc.stderr = io.StringIO("")
        watcher2 = ClipboardWatcher(seen.append, on_error=errors.append)
        with (patch.object(clipboard_vault.shutil, "which", return_value="/usr/bin/wl-paste"),
              patch.object(clipboard_vault.subprocess, "Popen", return_value=proc) as popen):
            self.assertTrue(watcher2.start())
            watcher2._thread.join(timeout=3)
        popen.assert_called_once()
        self.assertEqual(seen, ["first\nline", "second clip"])
        self.assertEqual(len(errors), 1)
        watcher2.stop()


if __name__ == "__main__":
    unittest.main()
