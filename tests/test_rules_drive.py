"""Rules, scheduler timing and Drive preview tests with no network activity."""

import asyncio
import base64
import io
import json
import re
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

from PIL import Image

from core import gdrive_pdf as drive
from core import vesktop_cdp as chat
from core.config import AppConfig, ChatConfig, ChatRule, GDriveConfig, load_config, save_config
from ui.bridge import edit, form_state, script


class RuleTests(unittest.TestCase):
    def test_deadline_and_pause_interrupts(self):
        signal = chat._ScheduleSignal()
        for delay, wake, expected in ((3600, signal.interrupt, False),
                                      (None, signal.interrupt, False), (3600, signal.set, True)):
            started = threading.Event()
            result = []

            def wait():
                started.set()
                result.append(signal.wait(delay))

            worker = threading.Thread(target=wait, daemon=True)
            worker.start()
            self.assertTrue(started.wait(1))
            wake()
            worker.join(1)
            self.assertEqual(result, [expected])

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
            self.assertEqual(cfg.chat.target_channel_lock, "")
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

    def test_random_integer_template_bounds(self):
        for token, bounds, number in (
            ("{rand_num:1-10}", (1, 10), 10),
            ("{rand_num:10-5}", (5, 10), 5),
            ("{rand_num:-3-3}", (-3, 3), -3),
            ("{rand_num:-2--5}", (-5, -2), -4),
        ):
            with self.subTest(token=token), patch.object(chat.random, "randint", return_value=number) as randint:
                self.assertEqual(chat.render_message_template("{count} {rand:hello} " + token, 7), f"7 hello {number}")
                randint.assert_called_once_with(*bounds)
        self.assertEqual(chat.render_message_template("{rand_num:1-a}", 1), "{rand_num:1-a}")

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

    def test_pause_preserves_counts_and_shifts_schedule_and_duration(self):
        now, pause_waits = 0., 0
        sent, events = [], []
        status, log = Mock(), Mock()
        worker = chat.AutoChatWorker(
            on_event=lambda k, v: events.append((k, v)), on_status=status, on_log=log,
        )
        worker._thread = Mock()
        worker._thread.is_alive.return_value = True

        def wait(seconds):
            nonlocal now, pause_waits
            if worker.is_paused:
                self.assertIsNone(seconds)  # no deadline while paused
                self.assertEqual(sent, [("A1", 0.)])
                self.assertEqual(worker.count, 1)
                now += 40
                pause_waits += 1
                if pause_waits == 2:
                    self.assertFalse(worker.toggle_pause())
            elif now == 0:
                self.assertEqual(seconds, .5)
                now += .25  # pause interrupts halfway through the first wait
                self.assertTrue(worker.toggle_pause())
            else:
                now += seconds
            return False

        def send(text, **kwargs):
            self.assertFalse(worker.is_paused)
            sent.append((text, round(now, 2)))
            return "#mock"

        rules = [ChatRule(messages=[f"{name}{{count}}"], interval_sec=1, jitter_sec=0, max_count=2)
                 for name in ("A", "B")]
        with (patch.object(chat, "monotonic", side_effect=lambda: now),
              patch("core.duration.time.monotonic", side_effect=lambda: now),
              patch.object(worker._stop_event, "wait", side_effect=wait),
              patch.object(chat, "send_vesktop_message", side_effect=send)):
            duration = chat.Duration(1)
            with patch.object(chat, "Duration", return_value=duration):
                worker._run_loop(ChatConfig(rules=rules, max_duration_min=1))

        self.assertEqual(pause_waits, 2)
        self.assertEqual(duration.end, 140.)
        self.assertEqual(sent, [("A1", 0.), ("B1", 80.5), ("A2", 81.), ("B2", 81.5)])
        self.assertEqual([value for kind, value in events if kind == "paused"], [True, False])
        before_pause = events[0][1]
        after_resume = events[events.index(("paused", False)) + 1][1]
        for snapshot in (before_pause, after_resume):
            self.assertEqual(snapshot["total"], 1)
            self.assertEqual([r["sent_count"] for r in snapshot["rules"]], [1, 0])
        self.assertEqual([r["next_in_sec"] for r in after_resume["rules"]], [.75, .25])
        status.assert_any_call("Tạm dừng", 1)
        status.assert_any_call("Đang chạy", 1)
        log.assert_any_call("[AutoChat] Đã tạm dừng.")
        log.assert_any_call("[AutoChat] Đã tiếp tục.")
        self.assertEqual(worker.count, 4)
        self.assertEqual(events[-1], ("complete", "count"))

    def test_stop_while_paused_preserves_counts_without_completing(self):
        events = []
        worker = chat.AutoChatWorker(on_event=lambda k, v: events.append((k, v)))
        worker._thread = Mock()
        worker._thread.is_alive.return_value = True

        def on_wait(_seconds):
            if worker.is_paused:
                worker.stop()
                return True
            worker.pause()
            return False

        with (patch.object(worker._stop_event, "wait", side_effect=on_wait),
              patch.object(chat, "send_vesktop_message", return_value="#mock") as send):
            worker._run_loop(ChatConfig(rules=[ChatRule(messages=["A{count}"], max_count=2)]))
        send.assert_called_once()
        self.assertEqual(worker.count, 1)
        self.assertEqual(events[0][1]["rules"][0]["sent_count"], 1)
        self.assertEqual(events[-1], ("paused", True))
        self.assertFalse(worker.is_paused)

    def test_single_rule_test(self):
        with patch.object(chat, "send_vesktop_message") as send:
            chat.send_rule_test(ChatRule(messages=[" ", "Chào {count}"]), "localhost", 9999)
            send.assert_called_once_with("Chào 1", host="localhost", port=9999)

    def test_channel_lock_retries_each_rule_without_counting_as_failure(self):
        now = 0.
        attempts, events, logs = [], [], []
        worker = chat.AutoChatWorker(on_event=lambda k, v: events.append((k, v)), on_log=logs.append)
        mismatch = chat.ChannelMismatchError("Waiting for #target (current: #other)")

        def wait(seconds):
            nonlocal now
            now += seconds
            return now > 8

        def send(text, *, host, port, expected_channel):
            self.assertEqual((host, port, expected_channel), ("127.0.0.1", 9222, "#target"))
            attempts.append((text, round(now, 2), worker.count))
            if len(attempts) not in (4, 6):
                raise mismatch
            return "#target"

        rules = [ChatRule(messages=[text], max_count=1) for text in ("A{count}", "B{count}")]
        with (
            patch.object(chat, "monotonic", side_effect=lambda: now),
            patch.object(worker._stop_event, "wait", side_effect=wait),
            patch.object(chat, "send_vesktop_message", side_effect=send),
        ):
            worker._run_loop(ChatConfig(rules=rules, target_channel_lock="#target"))

        self.assertEqual(attempts, [
            ("A1", 0., 0), ("B1", .5, 0), ("A1", 2., 0),
            ("B1", 2.5, 0), ("A1", 4., 1), ("A1", 6., 1),
        ])
        lock_events = [value for kind, value in events if kind in ("channel_locked", "channel")]
        locked = {"expected": "#target", "detail": str(mismatch)}
        self.assertEqual(lock_events, [locked, locked, locked, "#target", locked, "#target"])
        self.assertNotIn("failure", [kind for kind, _ in events])
        self.assertEqual(sum(str(mismatch) in line for line in logs), 2)
        self.assertEqual(worker.count, 2)
        self.assertEqual(events[-1], ("complete", "count"))

    def test_bridge(self):
        cfg = AppConfig()
        cfg.chat.rules.append(ChatRule(id="two"))
        edit(cfg, "chat", "messages", "A\nB", "two")
        edit(cfg, "gdrive", "scale_factor", 1)
        payload = json.loads(script("form", form_state(cfg)).removeprefix('window.receive("form", ')[:-1])
        self.assertEqual(payload["chat"]["rules"][1]["messages"], ["A", "B"])
        self.assertEqual(payload["gdrive"]["scale_factor"], 1)
        self.assertNotEqual(cfg.chat.messages, ["A", "B"])

    def test_channel_lock_config_roundtrip_and_bridge(self):
        lock = "#" + "à" * 119
        padded = f"  {lock}extra\t"
        self.assertEqual(ChatConfig(target_channel_lock=padded).target_channel_lock, lock)
        cfg = AppConfig()
        edit(cfg, "chat", "target_channel_lock", padded)
        self.assertEqual(cfg.chat.target_channel_lock, lock)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(cfg, path)
            loaded = load_config(path)
        self.assertEqual(form_state(loaded)["chat"]["target_channel_lock"], lock)
        edit(loaded, "chat", "target_channel_lock", "  ")
        self.assertEqual(loaded.chat.target_channel_lock, "")

    def test_match_stop_keyword(self):
        self.assertEqual(chat.match_stop_keyword("  Please   solve  CAPTCHA now ", ["", "captcha", "verify"]), "captcha")
        self.assertEqual(
            chat.match_stop_keyword("Pl\u200bease comp\u200blete y\u200bour cap\u200btcha", ["captcha"]),
            "captcha",
        )
        self.assertEqual(chat.match_stop_keyword("Yêu cầu Xác Minh  nhân phẩm", ["xác minh"]), "xác minh")
        self.assertIsNone(chat.match_stop_keyword("Normal chat message", ["   ", "captcha"]))
        self.assertIsNone(chat.match_stop_keyword("", ["captcha"]))

    def test_guard_config_roundtrip_and_bridge(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = AppConfig()
            edit(cfg, "chat", "stop_guard_enabled", True)
            edit(cfg, "chat", "stop_keywords", "captcha\nxác minh\nverify")
            save_config(cfg, path)
            loaded = load_config(path)
            self.assertTrue(loaded.chat.stop_guard_enabled)
            self.assertEqual(loaded.chat.stop_keywords, ["captcha", "xác minh", "verify"])
            self.assertEqual(loaded.chat.active_stop_keywords(), ["captcha", "xác minh", "verify"])
            payload = form_state(loaded)
            self.assertTrue(payload["chat"]["stop_guard_enabled"])
            self.assertEqual(payload["chat"]["stop_keywords"], ["captcha", "xác minh", "verify"])

    def test_parse_stop_regex(self):
        self.assertEqual(chat.parse_stop_regex("  Re:code [0-9]+  "), ("code [0-9]+", re.IGNORECASE))
        self.assertEqual(chat.parse_stop_regex("/Pattern/"), ("Pattern", 0))
        self.assertEqual(chat.parse_stop_regex("/a/b/ims"), ("a/b", re.I | re.M | re.S))
        self.assertEqual(chat.parse_stop_regex("re:" + "x" * 200), ("x" * 200, re.I))
        for pattern in ("captcha", "re:  ", "//i", "/foo", "/foo/xyz", "re:" + "x" * 201):
            with self.subTest(pattern=pattern):
                self.assertIsNone(chat.parse_stop_regex(pattern))

    def test_find_invalid_stop_patterns(self):
        invalid = ["re:[", "/foo/xyz", "//i", "/missing", "RE:", "/" + "x" * 201 + "/"]
        keywords = ["captcha", "re:verify", "/Pattern/", *[f" {pattern} " for pattern in invalid]]
        self.assertEqual(chat.find_invalid_stop_patterns(keywords), invalid)

    def test_match_stop_regex(self):
        self.assertEqual(chat.match_stop_keyword("CODE 123", [r" re:code \d+ "]), r"re:code \d+")
        self.assertEqual(chat.match_stop_keyword("CAP\u200bTCHA", ["/captcha/i"]), "/captcha/i")
        self.assertIsNone(chat.match_stop_keyword("pattern", ["/Pattern/"]))
        self.assertEqual(chat.match_stop_keyword("Pattern", ["/Pattern/"]), "/Pattern/")
        self.assertEqual(chat.match_stop_keyword("header\nFirst\nSecond", ["/^first.second$/ims"]), "/^first.second$/ims")
        self.assertIsNone(chat.match_stop_keyword(" \u200b ", ["/.*/"]))
        self.assertEqual(chat.match_stop_keyword("verify", ["re:[", "/foo/xyz", "/(/", "verify"]), "verify")
        self.assertIsNone(chat.match_stop_keyword("/foo/xyz", ["/foo/xyz"]))

    def test_guard_stops_on_regex_match(self):
        events = []
        worker = chat.AutoChatWorker(on_event=lambda k, v: events.append((k, v)))
        pattern = r"/verify account \d+/i"
        cfg = ChatConfig(
            rules=[ChatRule(messages=["ping"], max_count=1)],
            stop_guard_enabled=True,
            stop_keywords=[pattern],
        )
        with (
            patch.object(chat, "read_vesktop_recent_messages", side_effect=[
                ("#bot", [(10, "Old message")]),
                ("#bot", [(11, "Please VERIFY ACCOUNT 123")]),
            ]),
            patch.object(chat, "send_vesktop_message") as send,
        ):
            worker._run_loop(cfg)

        send.assert_not_called()
        self.assertEqual([v for k, v in events if k == "guard_stop"], [
            {"keyword": pattern, "snippet": "Please VERIFY ACCOUNT 123", "channel": "#bot"},
        ])

    def test_guard_ignores_existing_and_stops_on_new_before_send(self):
        now = 0.0
        sent, events = [], []
        worker = chat.AutoChatWorker(on_event=lambda k, v: events.append((k, v)))
        reads = iter([
            ("#bot", [(10, "Old captcha message already in channel")]),
            ("#bot", [(10, "Old captcha message already in channel")]),
            ("#bot", [(10, "Old captcha"), (11, "Beep! Please complete CAPTCHA verification")]),
        ])

        def wait(seconds):
            nonlocal now
            now += seconds
            return False

        def send(text, **kwargs):
            sent.append(text)
            return "#bot"

        cfg = ChatConfig(
            rules=[ChatRule(messages=["ping {count}"], interval_sec=1.0, jitter_sec=0.0, max_count=3)],
            stop_guard_enabled=True,
            stop_keywords=["captcha", "verify"],
        )
        with (
            patch.object(chat, "monotonic", side_effect=lambda: now),
            patch.object(worker._stop_event, "wait", side_effect=wait),
            patch.object(chat, "read_vesktop_recent_messages", side_effect=lambda **kw: next(reads)),
            patch.object(chat, "send_vesktop_message", side_effect=send),
        ):
            worker._run_loop(cfg)

        self.assertEqual(sent, ["ping 1"])
        guard_events = [v for k, v in events if k == "guard_stop"]
        self.assertEqual(len(guard_events), 1)
        self.assertEqual(guard_events[0]["keyword"], "captcha")
        self.assertEqual(guard_events[0]["channel"], "#bot")
        self.assertFalse(any(k == "complete" for k, _ in events))

    def test_guard_stops_during_wait_interval(self):
        now = 0.0
        sent, events = [], []
        worker = chat.AutoChatWorker(on_event=lambda k, v: events.append((k, v)))
        step = {"n": 0}

        def read_msgs(**kwargs):
            step["n"] += 1
            if step["n"] < 3:
                return "#bot", [(20, "All quiet")]
            return "#bot", [(20, "All quiet"), (21, "Bot: Are you human?")]

        def wait(seconds):
            nonlocal now
            now += seconds
            return False

        cfg = ChatConfig(
            rules=[ChatRule(messages=["hello"], interval_sec=10.0, jitter_sec=0.0, max_count=5)],
            stop_guard_enabled=True,
            stop_keywords=["are you human"],
        )
        with (
            patch.object(chat, "monotonic", side_effect=lambda: now),
            patch.object(worker._stop_event, "wait", side_effect=wait),
            patch.object(chat, "read_vesktop_recent_messages", side_effect=read_msgs),
            patch.object(chat, "send_vesktop_message", side_effect=lambda msg, **kw: (sent.append(msg), "#bot")[1]),
        ):
            worker._run_loop(cfg)

        self.assertEqual(sent, ["hello"])
        self.assertLess(now, 5.0)
        guard_events = [v for k, v in events if k == "guard_stop"]
        self.assertEqual(len(guard_events), 1)
        self.assertEqual(guard_events[0]["keyword"], "are you human")
        self.assertFalse(any(k == "complete" for k, _ in events))

    def test_guard_disabled_never_reads(self):
        events = []
        worker = chat.AutoChatWorker(on_event=lambda k, v: events.append((k, v)))
        cfg = ChatConfig(
            rules=[ChatRule(messages=["hi"], interval_sec=1.0, jitter_sec=0.0, max_count=1)],
            stop_guard_enabled=False,
            stop_keywords=["captcha"],
        )
        with (
            patch.object(chat, "read_vesktop_recent_messages") as reader,
            patch.object(chat, "send_vesktop_message", return_value="#bot"),
        ):
            worker._run_loop(cfg)
        reader.assert_not_called()
        self.assertEqual(events[-1], ("complete", "count"))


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
        with io.BytesIO() as buffer, Image.new("RGB", (20, 30), "white") as sample:
            sample.save(buffer, "JPEG")
            self.page.evaluate.return_value = base64.b64encode(buffer.getvalue()).decode()
        pages = MagicMock()
        pages.first.wait_for = AsyncMock()
        pages.nth.return_value.scroll_into_view_if_needed = AsyncMock()
        pages.count = AsyncMock(return_value=2)
        pages.evaluate_all = AsyncMock(return_value=0)
        self.page.locator = Mock(return_value=pages)
        self.factory = factory
        self.enterContext(patch.object(drive, "dependencies", return_value=(factory, Image)))

    def test_download(self):
        (self.folder / "Bài học.pdf").write_bytes(b"keep")
        converted = []
        convert = Image.Image.convert

        def track_conversion(source, mode):
            if converted:
                with self.assertRaises(ValueError):
                    converted[-1].getpixel((0, 0))
            rgb = convert(source, mode)
            converted.append(rgb)
            return rgb

        merge = drive._run

        def verify_merge(*args):
            self.browser.close.assert_awaited_once()
            self.factory.return_value.__aexit__.assert_awaited_once()
            with self.assertRaises(ValueError):
                converted[-1].getpixel((0, 0))
            merge(*args)

        with patch.object(Image.Image, "convert", track_conversion), patch.object(drive, "_run", verify_merge):
            self.worker._run("mock", self.cfg, "")
        self.assertEqual(len(converted), 2)
        self.assertEqual(self.page.evaluate.await_args.args[1], [drive.PAGE, 1])
        self.assertEqual([v["current_page"] for k, v in self.events if k == "progress"], [0, 1, 2])
        event, result = self.events[-1]
        self.assertEqual(event, "complete", result)
        self.assertEqual(result["name"], "Bài học (1).pdf")
        self.assertEqual((self.folder / "Bài học.pdf").read_bytes(), b"keep")

    def test_late_page_batches_and_final_image_growth(self):
        pages = self.page.locator.return_value
        counts = iter([1] * 6 + [2] * 9)
        pages.count.side_effect = lambda: next(counts, 4)
        with patch.object(drive.asyncio, "sleep", new_callable=AsyncMock):
            self.worker._run("mock", self.cfg, "late")
        event, result = self.events[-1]
        self.assertEqual(event, "complete", result)
        self.assertEqual(result["pages"], 4)
        self.assertEqual(self.page.evaluate.await_args_list,
                         [call(drive.EXTRACT, [drive.PAGE, i]) for i in range(4)])
        self.assertRegex(subprocess.check_output(["pdfinfo", result["path"]], text=True), r"Pages:\s+4\b")

    def test_missing_advertised_pages_never_publish(self):
        pages = self.page.locator.return_value
        pages.evaluate_all.return_value = 5
        with patch.object(drive.asyncio, "sleep", new_callable=AsyncMock):
            self.worker._run("mock", self.cfg, "missing")
        self.assertEqual(self.events[-1][0], "error")
        self.assertFalse(list(self.folder.iterdir()))

    def test_chunked_merge(self):
        self.page.locator.return_value.count.return_value = 5
        with patch.object(drive, "MERGE_CHUNK_SIZE", 2), patch.object(drive, "_run", wraps=drive._run) as merge:
            self.worker._run("mock", self.cfg, "")
        event, result = self.events[-1]
        self.assertEqual(event, "complete", result)
        self.assertEqual(len(list(self.folder.iterdir())), 1)
        self.assertEqual(merge.call_count, 4)
        for call in merge.call_args_list:
            self.assertEqual(len(call.args), 4)
        info = subprocess.check_output(["pdfinfo", result["path"]], text=True)
        self.assertRegex(info, r"Pages:\s+5\b")

    def test_cancel_during_merge(self):
        merge = drive._run

        def cancel(*args):
            merge(*args)
            self.worker.stop()

        with patch.object(drive, "_run", cancel):
            self.worker._run("mock", self.cfg, "")
        self.assertEqual(self.events[-1][0], "cancelled")
        self.assertFalse(list(self.folder.iterdir()))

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

    def test_parse_page_range(self):
        self.assertEqual(drive.parse_page_range(" \t", 4), [0, 1, 2, 3])
        self.assertEqual(drive.parse_page_range("8-4, 2;2-3\n12", 5), [1, 2, 3, 4])
        for spec in ("0", "2-0", "1 - 3", "1-2-3", "a", "1.5", "9,2-0"):
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "Khoảng trang không hợp lệ"):
                drive.parse_page_range(spec, 5)
        for spec in ("6, 7-9", ",;"):
            with self.subTest(spec=spec), self.assertRaisesRegex(ValueError, "Không có trang nào"):
                drive.parse_page_range(spec, 5)

    def test_extract_gdrive_queue(self):
        first, second, third = "document_001", "document_002", "document_003"
        url = f"https://drive.google.com/file/d/{first}/view"
        user_url = f"https://drive.google.com/u/0/file/d/{second}/edit?usp=sharing"
        query_url = f"https://drive.google.com/open?id={second}"
        self.assertEqual(drive.extract_gdrive_queue(f"{url}\n{user_url}\n{query_url}, {first}\t{third}"),
                         [first, second, third])
        for raw in (" , \n", f"{first} bad", f"{first},https://[bad"):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "ID Google Drive không hợp lệ"):
                drive.extract_gdrive_queue(raw)

    def test_page_retry_recovers_after_transient_failures(self):
        pages = self.page.locator.return_value
        scroll = pages.nth.return_value.scroll_into_view_if_needed
        scroll.side_effect = [TimeoutError(), None, None]
        self.page.evaluate.side_effect = [RuntimeError("Transient render error"), self.page.evaluate.return_value]
        with patch.object(drive.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            self.worker._run("mock", self.cfg, "", page_range="1")

        self.assertEqual(scroll.await_count, 3)
        self.assertEqual(sleep.await_args_list, [call(.25)] * 8 + [call(.5), call(1)])
        self.assertEqual(sum("thử lại" in v for k, v in self.events if k == "stage"), 2)
        self.assertEqual(self.events[-1][0], "complete")
        self.assertEqual(self.events[-1][1]["pages"], 1)

    def test_page_cancel_skips_retries(self):
        self.page.evaluate.side_effect = asyncio.CancelledError()
        with patch.object(drive.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            self.worker._run("mock", self.cfg, "")
        self.page.evaluate.assert_awaited_once()
        self.assertEqual(sleep.await_args_list, [call(.25)] * 8)
        self.assertEqual(self.events[-1], ("cancelled", None))
        self.assertFalse(list(self.folder.iterdir()))

    def test_download_only_selected_pages(self):
        self.page.locator.return_value.count.return_value = 6
        self.worker._run("mock", self.cfg, "Selected", page_range="6,4-3,4")
        self.assertEqual(self.page.evaluate.await_args_list,
                         [call(drive.EXTRACT, [drive.PAGE, i]) for i in (2, 3, 5)])
        progress = [(v["current_page"], v["total_pages"]) for k, v in self.events if k == "progress"]
        self.assertEqual(progress, [(0, 3), (1, 3), (2, 3), (3, 3)])
        event, result = self.events[-1]
        self.assertEqual(event, "complete", result)
        self.assertEqual(set(result), {"path", "name", "pages", "size_mb", "timestamp"})
        info = subprocess.check_output(["pdfinfo", result["path"]], text=True)
        self.assertRegex(info, r"Pages:\s+3\b")

    def test_mixed_offline_workflow(self):
        """Use the fake browser from setUp. Never connect to desktop input or Chat."""
        import urllib.request
        from concurrent.futures import ThreadPoolExecutor
        from core import autoclick, media_studio, screen_ocr, pdf_studio
        from core.config import ClickConfig
        from core.local_drop import LocalDropServer
        from core.clipboard_vault import ClipboardVault
        from core.resources import budget
        from PIL import ImageDraw

        self.addCleanup(budget.configure, "balanced")
        image = self.folder / "mixed.png"
        with Image.new("RGB", (1920, 1080), "white") as sample:
            ImageDraw.Draw(sample).text((160, 180), "Niri 2026", fill="black", font_size=96)
            sample.save(image)
        pages = pdf_studio.inspect_and_load_files([image])
        vault = ClipboardVault(self.folder / "history.json", max_items=500, on_write=lambda ok: None)
        self.addCleanup(vault.close)
        server = LocalDropServer(self.folder / "uploads")
        self.addCleanup(server.stop)
        self.enterContext(patch("core.local_drop.list_lan_ips", return_value=[]))
        address = server.start("127.0.0.1")["url"]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor())
        with opener.open(address, timeout=3) as response:
            response.read()
        sent = self.enterContext(patch.object(chat, "send_vesktop_message", return_value="#local"))
        clicks = self.enterContext(patch.object(autoclick, "emit_single_click"))
        self.enterContext(patch.object(autoclick.Reader, "focused", return_value={"app_id": "fixture"}))
        self.enterContext(patch.dict("os.environ", NIRI_SOCKET=str(self.folder / "isolated")))
        with ThreadPoolExecutor(5) as pool:
            media = pool.submit(media_studio.batch_process_images, [image] * 6, self.folder / "media",
                                media_studio.ImageOptions(max_width=800))
            pdf = pool.submit(pdf_studio.export_pages_to_images, pages * 6, self.folder / "pages",
                              scan_filter="clean_scan")
            ocr = pool.submit(screen_ocr.run_ocr_image, image, screen_ocr.OcrOptions(lang="eng", psm=6))
            run = pool.submit(chat.AutoChatWorker()._run_loop,
                              ChatConfig(rules=[ChatRule(messages=["mock"], max_count=1)]))
            click = pool.submit(autoclick.AutoClickWorker()._run_loop,
                                ClickConfig(start_delay_sec=0, interval_ms=20, max_clicks=3,
                                            window_lock_enabled=True, window_lock_app_id="fixture"), "ydotool")
            self.worker.start("document_001\ndocument_002", self.cfg, "")
            request = urllib.request.Request(f"http://127.0.0.1:{server.port}/api/upload",
                                             data=image.read_bytes(), headers={"X-File-Name": "mixed.png"})
            with opener.open(request, timeout=5) as response:
                response.read()
            for i in range(500):
                if i % 10 == 0:
                    budget.configure(("eco", "performance", "balanced")[i // 10 % 3])
                vault.add_clip(str(i).ljust(32760, "a"), allow_sensitive=True)
            run.result(5)
            click.result(5)
            self.assertIn("2026", ocr.result(20)["text"])
            self.assertEqual(pdf.result(20)["count"], 6)
            self.assertEqual(len(media.result(20)["items"]), 6)
        self.worker._thread.join(10)
        self.assertEqual(self.events[-1][1]["saved"], 2)
        self.browser.close.assert_awaited_once()
        self.assertEqual((sent.call_count, clicks.call_count), (1, 3))
        self.assertEqual((self.folder / "uploads" / image.name).read_bytes(), image.read_bytes())
        vault.close()
        self.assertEqual(len(ClipboardVault(vault.path, max_items=500).history), 500)
        self.assertEqual((budget._active, budget._reserved, len(budget._queue)), (0, 0, 0))

    def test_queue_continues_after_item_failure(self):
        file_ids = ["document_001", "document_002", "document_003"]
        self.page.goto.side_effect = [None, RuntimeError("Preview unavailable"), None]
        self.worker.start("\n".join(file_ids), self.cfg, "Custom", page_range="2")
        self.worker._thread.join()

        self.factory.return_value.__aenter__.return_value.chromium.launch.assert_awaited_once()
        self.browser.close.assert_awaited_once()
        self.assertEqual(self.page.close.await_count, 3)
        self.assertEqual([c.args[0] for c in self.page.goto.await_args_list],
                         [f"https://drive.google.com/file/d/{file_id}/preview" for file_id in file_ids])
        errors = [v for k, v in self.events if k == "item_error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("#2/3", errors[0])
        self.assertIn("Preview unavailable", errors[0])
        items = [v for k, v in self.events if k == "item_complete"]
        self.assertEqual([item["name"] for item in items], ["Bài học.pdf", "Bài học (1).pdf"])
        self.assertTrue(all(item["pages"] == 1 and Path(item["path"]).is_file() for item in items))
        completed_pages = [v for k, v in self.events if k == "progress" and v["current_page"] == 1]
        self.assertEqual([(v["queue_index"], v["queue_total"], v["queue_failed"], v["total_pages"])
                          for v in completed_pages], [(1, 3, 0, 1), (3, 3, 1, 1)])
        self.assertEqual(self.events[-1], ("complete", dict(queue_total=3, saved=2, failed=1,
                                                           items=items, name="2/3 PDF")))

    def test_browser_context_shutdown_resilience(self):
        self.browser.close.side_effect = RuntimeError("close failed")

        async def run_cases():
            # Body exception must not be masked by a secondary browser.close failure.
            with self.assertRaisesRegex(ValueError, "primary boom"):
                async with self.worker._browser():
                    raise ValueError("primary boom")

            # Cancelled exit suppresses transient close errors.
            async with self.worker._browser():
                self.worker.stop()

            # Clean non-cancelled exit still surfaces unexpected close errors.
            self.worker._stop.clear()
            with self.assertRaisesRegex(RuntimeError, "close failed"):
                async with self.worker._browser():
                    pass

        asyncio.run(run_cases())
        self.assertEqual(self.browser.close.await_count, 3)
