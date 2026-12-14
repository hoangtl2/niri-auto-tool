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
from core.config import AppConfig, VaultConfig, load_config, save_config
from ui.bridge import edit, form_state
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
        body = "Report {date} {time} ({datetime}) {isodate} {year} {weekday} json={\"ok\": true} {unknown}"
        self.assertEqual(
            render_snippet(body, now=stamp),
            'Report 2026-12-11 09:05 (2026-12-11 09:05) 2026-12-11T09:05:42 2026 Friday json={"ok": true} {unknown}',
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

        for corrupt in ("{broken json", "[1, 2, 3]", '{"history": null, "snippets": 42}'):
            with self.subTest(corrupt=corrupt):
                self.vault_path.write_text(corrupt, encoding="utf-8")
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


class VaultConfigAndControllerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault_path = self.root / "vault.json"

    def test_config_round_trip_and_bridge_edits(self):
        cfg_file = self.root / "config.json"
        cfg_file.write_text(json.dumps({"lang": "en"}), encoding="utf-8")
        legacy = load_config(cfg_file)
        self.assertEqual(legacy.vault, VaultConfig())

        cfg = AppConfig(vault=VaultConfig(watch_clipboard=True, max_items=120, ignore_sensitive=False))
        save_config(cfg, cfg_file)
        reloaded = load_config(cfg_file)
        self.assertEqual(reloaded.vault, VaultConfig(watch_clipboard=True, max_items=120, ignore_sensitive=False))

        state = form_state(reloaded)
        self.assertEqual(state["vault"], {"watch_clipboard": True, "max_items": 120, "ignore_sensitive": False, "retention_days": 0})

        edit(reloaded, "vault", "max_items", 50)
        edit(reloaded, "vault", "watch_clipboard", False)
        self.assertEqual(reloaded.vault.max_items, 50)
        self.assertFalse(reloaded.vault.watch_clipboard)
        for bad in (("max_items", 5), ("max_items", 999), ("watch_clipboard", "yes"), ("unknown", True)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                edit(reloaded, "vault", *bad)

    def test_controller_capture_snippets_bridge_and_cleanup(self):
        from ui.vault import ClipboardVaultController

        cfg = AppConfig()
        win = Mock(cfg=cfg)
        clipboard = win.get_clipboard.return_value
        watcher = Mock(is_running=False)
        with patch("ui.vault.ClipboardWatcher", return_value=watcher):
            controller = ClipboardVaultController(win, vault_path=self.vault_path)
            controller.push_state()
            self.assertEqual(win.emit.call_args.args[0], "vault")

            controller.handle({"action": "vault_capture"})
            cb = clipboard.read_text_async.call_args.args[1]
            clipboard.read_text_finish.return_value = "   "
            cb(clipboard, object())
            win.emit.assert_called_with("vault_notice", "vaultClipboardEmpty")

            clipboard.read_text_finish.return_value = "AKIAIOSFODNN7EXAMPLE"
            cb(clipboard, object())
            win.emit.assert_called_with("vault_notice", "vaultSensitiveSkipped")

            clipboard.read_text_finish.return_value = "Ghi chú nhanh"
            cb(clipboard, object())
            win.emit.assert_called_with("vault_notice", "vaultCaptured")
            clip_id = controller.vault.history[0].id

            controller.handle({"action": "vault_copy_clip", "id": clip_id})
            clipboard.set.assert_called_with("Ghi chú nhanh")
            controller.handle({"action": "vault_pin_clip", "id": clip_id})
            self.assertTrue(controller.vault.history[0].pinned)

            controller.handle({"action": "vault_save_snippet", "title": "Daily", "body": "Hi {date}", "tag": "work"})
            snip_id = controller.vault.snippets[0].id
            with patch("core.clipboard_vault.datetime") as dt:
                dt.now.return_value = datetime(2026, 12, 11, 8, 30)
                controller.handle({"action": "vault_copy_snippet", "id": snip_id})
                clipboard.set.assert_called_with("Hi 2026-12-11")
                controller.handle({"action": "vault_send_to_drop", "snippet_id": snip_id})
                win.drop.server.add_text.assert_called_with("Hi 2026-12-11", sender="laptop")
                win.drop.push_state.assert_called_with(show=True)

            edit(cfg, "vault", "watch_clipboard", True)
            controller.apply_settings()
            watcher.start.assert_called_once()
            controller.cleanup()
            watcher.stop.assert_called()

    def test_watcher_early_stop_terminates_and_closes_pipes_safely(self):
        watcher = ClipboardWatcher(lambda _text: None)
        watcher._stop_event.set()
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("wl-paste", 1), None]
        proc.stdout.close.side_effect = OSError("closed stdout")
        proc.stderr.close.side_effect = OSError("closed stderr")

        with patch.object(clipboard_vault.subprocess, "Popen", return_value=proc):
            watcher._run()

        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
        self.assertEqual(proc.wait.call_count, 2)
        proc.stdout.close.assert_called_once()
        proc.stderr.close.assert_called_once()
        self.assertIsNone(watcher._process)


if __name__ == "__main__":
    unittest.main()


class BackgroundStorage(unittest.TestCase):
    def test_burst_restart_and_retry(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "vault.json"
        results = []
        vault = ClipboardVault(path, max_items=500, on_write=results.append)
        write = vault.writer.write
        attempts = []

        def flaky(snapshot):
            attempts.append(snapshot)
            if len(attempts) == 1:
                raise OSError("simulated")
            write(snapshot)

        vault.writer.write = flaky
        for i in range(100):
            vault.add_clip(f"synthetic {i}")
        vault.toggle_pin(vault.history[0].id)
        vault.close()
        self.assertEqual(vault.writer.saved, 101)
        self.assertLess(len(attempts), 10)
        self.assertEqual(ClipboardVault(path, max_items=500).history, vault.history)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIsNone(vault.writer.thread)

    def test_failure_retains_previous_file_and_new_revision_can_recover(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "vault.json"
        ClipboardVault(path).add_clip("before")
        vault = ClipboardVault(path, on_write=lambda ok: None)
        with patch.object(vault.writer, "write", side_effect=OSError("full")):
            vault.add_clip("after")
            with self.assertRaises(OSError):
                vault.close()
        self.assertEqual(ClipboardVault(path).history[0].text, "before")
        vault.close()
        self.assertEqual(ClipboardVault(path).history[0].text, "after")

    def test_preview_delta_full_search_and_hidden_resync(self):
        import queue
        from ui.vault import ClipboardVaultController
        win = Mock(cfg=AppConfig(), active_view="vault", hibernated=False)
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "vault.json"
        ctrl = ClipboardVaultController(win, path)
        self.addCleanup(ctrl.cleanup)
        text = "x" * 1000 + " đường phố"
        ctrl.add_text(text)
        first = win.emit.call_args.args[1]
        self.assertFalse(first["delta"])
        self.assertNotIn("đường", str(first))
        ctrl.add_text("other")
        delta = win.emit.call_args.args[1]
        self.assertTrue(delta["delta"])
        self.assertEqual(len(delta["history"]), 1)
        self.assertNotIn("snippets", delta)
        jobs = queue.Queue()
        with patch("ui.vault.GLib.idle_add", side_effect=lambda *args: jobs.put(args)):
            ctrl.handle(dict(action="vault_search", query="duong pho"))
            while win.emit.call_args.args[0] != "vault_matches":
                fn, *args = jobs.get(timeout=2)
                fn(*args)
        self.assertEqual(win.emit.call_args.args[1]["ids"], [first["first"]])
        win.active_view = "chat"
        win.emit.reset_mock()
        ctrl.add_text("hidden")
        win.emit.assert_not_called()
        win.active_view = "vault"
        ctrl.push_state()
        self.assertEqual(len(win.emit.call_args.args[1]["history"]), 3)
