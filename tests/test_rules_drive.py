"""Rules, scheduler timing and Drive preview tests with no network activity."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from core import gdrive_pdf as drive
from core import vesktop_cdp as chat
from core.config import AppConfig, ChatConfig, ChatRule, GDriveConfig, load_config, save_config
from ui.bridge import edit, form_state, script


class RuleTests(unittest.TestCase):
    def test_migration_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            old = dict(messages=["Chào {count}"], interval_sec=23, jitter_sec=3,
                       random_order=True, max_count=4, max_duration_min=12, cdp_port=9999)
            path.write_text(json.dumps(dict(version=2, presets={"A": {"chat": old}})))
            cfg = load_config(path)
            self.assertEqual(cfg.chat.rules[0], ChatRule(id="rule-1", messages=old["messages"],
                             interval_sec=23, jitter_sec=3, random_order=True, max_count=4))
            self.assertEqual(cfg.chat.max_duration_min, 12)
            self.assertEqual(cfg.chat.cdp_port, 9999)
            cfg.chat.rules.append(ChatRule(name="Hai", enabled=False))
            cfg.gdrive.recent_downloads = [{"path": str(i)} for i in range(12)]
            save_config(cfg, path)
            saved = load_config(path)
            self.assertEqual(saved.chat, cfg.chat)
            self.assertEqual(len(saved.gdrive.recent_downloads), 10)

    def test_validation_and_empty(self):
        cfg = ChatConfig(rules=[ChatRule(id="dup", enabled=False),
                                ChatRule(id="dup", messages=["  "], interval_sec=-1,
                                         jitter_sec=-1, max_count=-2)])
        self.assertNotEqual(cfg.rules[0].id, cfg.rules[1].id)
        rule = cfg.rules[1]
        self.assertEqual((rule.interval_sec, rule.jitter_sec, rule.max_count), (1, 0, 0))
        with self.assertRaises(ValueError):
            chat.AutoChatWorker().start(cfg)

    def test_independent_clocks(self):
        now = 0.
        sent, events = [], []
        worker = chat.AutoChatWorker(on_event=lambda k, v: events.append((k, v)))

        def wait(seconds):
            nonlocal now
            now += seconds
            return False

        def send(text, **kwargs):
            self.assertTrue(chat._SEND_LOCK.locked())
            sent.append((text, round(now, 2)))
            return "#mock"

        rules = [
            ChatRule(messages=["A{count}"], interval_sec=1, jitter_sec=0, max_count=3),
            ChatRule(messages=["B{count}"], interval_sec=1.5, jitter_sec=0, max_count=2),
            ChatRule(messages=["C"], enabled=False),
            ChatRule(messages=[" "]),
        ]
        with (patch.object(chat, "monotonic", side_effect=lambda: now),
              patch.object(worker._stop_event, "wait", side_effect=wait),
              patch.object(chat, "send_vesktop_message", side_effect=send)):
            worker._run_loop(ChatConfig(rules=rules))
        self.assertEqual(sent[:3], [("A1", 0.), ("B1", .5), ("A2", 1.)])
        self.assertEqual({text for text, _ in sent[3:]}, {"B2", "A3"})
        self.assertGreaterEqual(sent[-1][1] - sent[-2][1], .349)
        last = [v for k, v in events if k == "rules"][-1]
        self.assertEqual(last["total"], 5)
        self.assertEqual([r["sent_count"] for r in last["rules"]], [3, 2])
        self.assertTrue(all(r["done"] for r in last["rules"]))
        self.assertEqual(events[-1], ("complete", "count"))

    def test_single_rule_test(self):
        with patch.object(chat, "send_vesktop_message") as send:
            chat.send_rule_test(ChatRule(messages=[" ", "Chào {count}"]), "localhost", 9999)
            send.assert_called_once_with("Chào 1", host="localhost", port=9999)

    def test_bridge(self):
        cfg = AppConfig()
        cfg.chat.rules.append(ChatRule(id="two"))
        edit(cfg, "chat", "messages", "A\nB", "two")
        edit(cfg, "gdrive", "scale_factor", 1)
        payload = json.loads(script("form", form_state(cfg)).removeprefix('window.receive("form", ')[:-1])
        self.assertEqual(payload["chat"]["rules"][1]["messages"], ["A", "B"])
        self.assertEqual(payload["gdrive"]["scale_factor"], 1)
        self.assertNotEqual(cfg.chat.messages, ["A", "B"])


class DriveTests(unittest.TestCase):
    def test_ids(self):
        key = "ab-123456789_X"
        for raw in [key, f"https://drive.google.com/file/d/{key}/view?usp=sharing",
                    f"https://drive.google.com/file/d/{key}/preview", f"https://drive.google.com/open?id={key}"]:
            self.assertEqual(drive.extract_gdrive_file_id(raw), key)
        for raw in ["", "  ", "bad", "bad id!", f"https://example.org/?id={key}", "https://drive.google.com/"]:
            with self.assertRaises(ValueError):
                drive.extract_gdrive_file_id(raw)

    def test_filename(self):
        self.assertEqual(drive.sanitize_pdf_filename("../a:b?*.PDF"), "ab.pdf")
        self.assertEqual(drive.sanitize_pdf_filename(".../"), "gdrive-document.pdf")
        self.assertEqual(drive.sanitize_pdf_filename("Bài học"), "Bài học.pdf")

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = GDriveConfig(output_dir=str(self.folder))
        self.events = []
        self.worker = drive.GDriveDownloadWorker(lambda k, v: self.events.append((k, v)))
        factory = MagicMock()
        pw = factory.return_value.__aenter__.return_value
        self.browser = AsyncMock()
        pw.chromium.launch = AsyncMock(return_value=self.browser)
        self.page = self.browser.new_page.return_value
        self.page.url = "https://drive.google.com/preview"
        self.page.title.return_value = "Bài học - Google Drive"
        self.page.evaluate.return_value = "YWJj"
        pages = MagicMock()
        pages.first.wait_for = AsyncMock()
        pages.nth.return_value.scroll_into_view_if_needed = AsyncMock()
        pages.count = AsyncMock(return_value=2)
        self.page.locator = Mock(return_value=pages)
        image = MagicMock()
        self.rgb = image.open.return_value.__enter__.return_value.convert.return_value
        self.rgb.save.side_effect = lambda stream, **kw: stream.write(b"%PDF")
        self.enterContext(patch.object(drive, "dependencies", return_value=(factory, image)))

    def test_download(self):
        (self.folder / "Bài học.pdf").write_bytes(b"keep")
        self.worker._run("mock", self.cfg, "")
        self.browser.close.assert_awaited_once()
        self.assertEqual(self.page.evaluate.await_args.args[1], [drive.PAGE, 1])
        self.assertEqual([v["current_page"] for k, v in self.events if k == "progress"], [0, 1, 2])
        event, result = self.events[-1]
        self.assertEqual(event, "complete")
        self.assertEqual(result["name"], "Bài học (1).pdf")
        self.assertEqual((self.folder / "Bài học.pdf").read_bytes(), b"keep")
        self.assertEqual(self.rgb.save.call_args.kwargs["resolution"], 150.)

    def test_cancel_after_first_page(self):
        self.worker.emit = lambda k, v: self.worker.stop() if k == "progress" and v["current_page"] else self.events.append((k, v))
        self.worker._run("mock", self.cfg, "")
        self.browser.close.assert_awaited_once()
        self.assertEqual(self.page.evaluate.await_count, 1)
        self.assertEqual(self.events[-1][0], "cancelled")
        self.assertFalse(list(self.folder.iterdir()))

    def test_sign_in(self):
        self.page.url = "https://accounts.google.com/"
        self.worker._run("mock", self.cfg, "")
        self.assertIn("đăng nhập", self.events[-1][1])
        self.browser.close.assert_awaited_once()
