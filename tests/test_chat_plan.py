"""Offline tests for Auto Chat v3. No real messaging endpoint."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import chat_plan as plan, vesktop_cdp as chat
from core.config import AppConfig, ChatConfig, ChatRule, load_config, save_config
from ui.bridge import edit


def session(sequential=False):
    return ChatConfig(sequential=sequential, rules=[
        ChatRule(name=name, messages=[name + "{count}"], interval_sec=1, jitter_sec=0, max_count=2)
        for name in ("A", "B")])


class PlanTests(unittest.TestCase):
    def test_parallel_and_sequence(self):
        for seq, expected in [(False, ["A1", "B1", "A2", "B2"]), (True, ["A1", "A2", "B1", "B2"])]:
            cfg = session(seq)
            self.assertEqual([r["text"] for r in plan.simulate(cfg)], expected)
            self.assertEqual(self.run_clock(cfg), expected)

    def run_clock(self, cfg, paused=False):
        now = 100.
        worker = chat.AutoChatWorker()
        if paused:
            worker._pause_event.set()

        def wait(delta):
            nonlocal now
            now += delta
            self.assertLess(now, 120)
            return False

        with (patch.object(chat.time, "time", side_effect=lambda: now),
              patch.object(chat, "monotonic", side_effect=lambda: now),
              patch.object(worker._stop_event, "wait", side_effect=wait),
              patch.object(chat, "send_vesktop_message", return_value="#mock") as send):
            worker._run_schedule(cfg, None)
            return [c.args[0] for c in send.call_args_list]

    def test_scheduled_and_absolute_stop(self):
        cfg = session()
        cfg.start_at, cfg.stop_at = 103, 103.4
        self.assertEqual(self.run_clock(cfg), ["A1"])
        self.assertEqual(self.run_clock(cfg, paused=True), [])
        with patch.object(plan.time, "time", return_value=100):
            self.assertEqual([r["at"] for r in plan.simulate(cfg)], [103])

    def test_sleeping_start_waits_for_deadline_and_rechecks_clock(self):
        cfg = session()
        cfg.start_at = 160
        worker = chat.AutoChatWorker()
        waits = []

        def wait(delay):
            waits.append(delay)
            return len(waits) == 6

        with (patch.object(chat.time, "time", side_effect=lambda: 100 + 10 * len(waits)),
              patch.object(worker._stop_event, "wait", side_effect=wait),
              patch.object(chat, "send_vesktop_message") as send):
            worker._run_schedule(cfg, None)
            self.assertEqual(waits, [10] * 6)
            send.assert_not_called()

    def test_cancel_before_start(self):
        cfg = session()
        cfg.start_at = 105
        stopped = Mock()
        worker = chat.AutoChatWorker(on_stopped=stopped)
        worker.stop()
        with patch.object(chat.time, "time", return_value=100), patch.object(chat, "send_vesktop_message") as send:
            worker._run_schedule(cfg, None)
            send.assert_not_called()
            stopped.assert_called_once()

    def test_preflight(self):
        cfg = session(True)
        cfg.rules[0].max_count = 0
        with self.assertRaises(ValueError):
            plan.simulate(cfg)
        cfg.sequential = False
        self.assertEqual(len(plan.simulate(cfg)), 10)
        cfg.stop_guard_enabled = True
        cfg.stop_keywords = ["re:["]
        with self.assertRaises(ValueError):
            plan.validate(cfg)
        cfg.stop_guard_enabled = False
        cfg.start_at = 1
        with self.assertRaises(ValueError):
            plan.validate(cfg)

    def test_portable_rules(self):
        raw = plan.encode_rules(session().rules)
        self.assertNotIn("cdp_host", raw)
        self.assertNotIn('"id"', raw)
        self.assertEqual(plan.encode_rules(plan.decode_rules(raw)), raw)
        for field, bad in [("enabled", 1), ("max_count", -1), ("interval_sec", float("nan")),
                           ("messages", ["x\ny"]), ("cdp_host", "host")]:
            obj = json.loads(raw)
            obj["rules"][0][field] = bad
            with self.assertRaises(ValueError):
                plan.decode_rules(json.dumps(obj))

    def test_persistence(self):
        cfg = AppConfig()
        edit(cfg, "chat", "sequential", True)
        cfg.chat.start_at = 500
        cfg.chat.templates["Example"] = ["Hello"]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.json"
            save_config(cfg, path)
            loaded = load_config(path).chat
            self.assertEqual(loaded.templates, cfg.chat.templates)
            self.assertTrue(loaded.sequential)
            self.assertFalse(loaded.start_at)

    def test_controller(self):
        from ui.window import MainWindow
        window = Mock(cfg=AppConfig(chat=session()), workers={"chat": Mock(is_running=False)})
        rules = window.cfg.chat.rules
        def action(op, **kw):
            MainWindow.chat_plan_action(window, dict(op=op, id=rules[0].id, **kw))
        with patch("ui.window.save_config"):
            action("move", index=1)
            self.assertEqual(rules[0].name, "B")
            action("save", name="demo")
            action("insert", name="demo")
            self.assertFalse(rules[-1].enabled)
            self.assertEqual(rules[-1].messages, rules[0].messages)
            action("forget", name="demo")
            self.assertFalse(window.cfg.chat.templates)
            action("import", raw=plan.encode_rules(rules[:1]))
            self.assertFalse(rules[-1].enabled)
            self.assertEqual(len(rules), 4)
