from pathlib import Path
import hashlib
import tempfile
import unittest

from core.clipboard_vault import ClipboardVault
from core.drop_chunks import Uploads


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_migration_order_and_empty(self):
        legacy = ClipboardVault(self.root / "vault.json")
        legacy.add_clip("old")
        legacy.add_snippet("name", "body")
        path = self.root / "vault.sqlite3"
        db = ClipboardVault(path)
        self.assertEqual(db.history[0].text, "old")
        db.add_clip("new")
        self.assertEqual([i.text for i in ClipboardVault(path).history], ["new", "old"])
        db.clear_unpinned()
        self.assertEqual(ClipboardVault(path).history, [])
        self.assertEqual(ClipboardVault(path).snippets[0].body, "body")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_parts(self):
        session = Uploads()
        self.addCleanup(session.close)
        def send(key, offset, data):
            return session.append(key, self.root, "file.mp4", offset, 6, data, hashlib.sha256(data).hexdigest())
        with self.assertRaises(ValueError):
            session.append("a", self.root, "file.mp4", 0, 6, b"aaa", "bad")
        self.assertEqual(send("a", 0, b"abc"), (3, None))
        self.assertEqual(send("a", 0, b"abc"), (3, None))
        self.assertEqual(send("b", 3, b"xyz"), (0, None))
        self.assertFalse((self.root / "file.mp4").exists())
        self.assertEqual(send("a", 3, b"xyz")[1].read_bytes(), b"abcxyz")
        self.assertEqual(send("a", 3, b"xyz"), (6, None))
        send("c", 0, b"abc")
        session.cancel("c")
        self.assertFalse(list(self.root.glob("*.part")))

    def test_recovery_only_restores_source_paths(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from ui.jobs import Jobs
        source = self.root / "test.png"
        source.write_bytes(b"fake")
        win = SimpleNamespace(
            closing=False, studio=SimpleNamespace(sources={"id": SimpleNamespace(source_path=str(source))},
                layout=[{"id":"id"}], operation=None, load=Mock()),
            media=SimpleNamespace(queue={"a":{"path":str(source), "secret":"excluded"}},
                                  operation=None, add_paths=Mock()))
        session = Jobs(win, self.root)
        session.save()
        self.assertEqual(session.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("excluded", session.path.read_text())
        reopened = Jobs(win, self.root)
        self.assertTrue(reopened.pending)
        win.studio.load.assert_not_called()
        reopened.resolve(True)
        win.studio.load.assert_called_once_with([str(source)])
        win.media.add_paths.assert_called_once_with([str(source)])
        reopened.close()
        self.assertFalse(session.path.exists())

    def test_corrupt_recovery_file_clears_pending(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from ui.jobs import Jobs

        win = SimpleNamespace(
            closing=False, tr=lambda vi, en: en, emit=Mock(),
            studio=SimpleNamespace(operation=None), media=SimpleNamespace(operation=None),
        )
        (self.root / "unfinished.json").write_text("{broken json")
        session = Jobs(win, self.root)
        self.assertTrue(session.pending)
        session.resolve(True)
        self.assertFalse(session.pending)
        self.assertFalse(session.path.exists())

    def test_vault_db_skips_orphan_order_ids(self):
        from contextlib import closing
        import json
        import sqlite3
        from core.vault_db import VaultDB

        db_path = self.root / "vault.sqlite3"
        db = VaultDB(db_path)
        db.load()
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute("INSERT INTO items VALUES ('history', 'a', ?)", (json.dumps({"id": "a", "text": "ok"}),))
            conn.execute("INSERT INTO ordering VALUES ('history', ?)", (json.dumps(["a", "missing"]),))
        loaded = db.load()
        self.assertEqual(loaded["history"], [{"id": "a", "text": "ok"}])

    def test_encoder_choice_and_target(self):
        from unittest.mock import patch
        from core.media_studio import choose_encoder, _transcode_command, MediaTranscodeOptions
        with patch("core.media_studio._run_auxiliary", side_effect=OSError):
            self.assertEqual(choose_encoder("auto"), "cpu")
            with self.assertRaises(ValueError):
                choose_encoder("nvenc")
        for encoder in ("vaapi", "qsv", "nvenc"):
            options = MediaTranscodeOptions(encoder=encoder, target_mib=10)
            cmd = _transcode_command("input", "output", options,
                                     dict(has_audio=False, duration_s=90), 10, 40)
            self.assertIn("h264_" + encoder, cmd)
            self.assertIn("-b:v", cmd)
            self.assertNotIn("-crf", cmd)

    def test_pdf_ocr_language_validation(self):
        from core.pdf_studio import export_pages_to_pdf
        with self.assertRaisesRegex(ValueError, "OCR language"):
            export_pages_to_pdf([], "x.pdf", ocr_lang="bad")

    def test_pipelines_validate_types_and_cancellation(self):
        from concurrent.futures import CancelledError
        from threading import Event
        from core import workflows
        image = self.root / "test.png"
        for paths, steps in [([], ["pdf"]), ([image], ["snip", "ocr", "vault"]),
                             ([image], ["ocr", "compact"]), ([image], ["video"]),
                             ([image], ["resize", "resize", "pdf"]), ([image], ["unknown"])]:
            with self.assertRaises(ValueError):
                workflows.validate(paths, steps)
        workflows.validate([], ["snip", "ocr", "compact", "vault"])
        cancel = Event()
        cancel.set()
        with self.assertRaises(CancelledError):
            workflows.run([], ["snip", "ocr", "vault"], self.root, "eng", cancel, lambda *_: None)

    def test_pipeline_ocr_and_pdf(self):
        from unittest.mock import patch
        from threading import Event
        from core import workflows
        from PIL import Image
        image = self.root / "input.png"
        with Image.new("RGB", (600, 600), "white") as img:
            img.save(image)
        def run(steps):
            return workflows.run([image], steps, self.root, "eng", Event(), lambda *_: None)
        with patch.object(workflows, "run_ocr_image", return_value={"text": " a  b\nc "}):
            self.assertEqual(run(["ocr", "compact", "vault"]), {"text": "a b c"})
        with patch.object(workflows, "export_pages_to_pdf", return_value={"path": "new.pdf"}):
            self.assertEqual(run(["strip", "resize", "pdf"]), {"path": "new.pdf"})

    def test_workflow_presets_persist_without_arbitrary_commands(self):
        from core.config import AppConfig, load_config, save_config
        cfg = AppConfig()
        cfg.workflows = {"receipt": ["ocr", "compact", "vault"], "invalid": ["shell"]}
        path = self.root / "config.json"
        save_config(cfg, path)
        self.assertEqual(load_config(path).workflows, {"receipt": ["ocr", "compact", "vault"]})

    def test_flow_list_pushes_while_running(self):
        from unittest.mock import Mock
        from ui.workflow import Workflow

        win = Mock(closing=False, active_view="workflow")
        win.cfg.workflows = {}
        flow = Workflow(win)
        flow.is_running = True
        flow.handle({"action": "flow_list"})
        win.emit.assert_called_once()
        event, state = win.emit.call_args.args
        self.assertEqual(event, "workflow")
        self.assertTrue(state["running"])
