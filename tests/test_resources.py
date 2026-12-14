import threading
import unittest
from concurrent.futures import CancelledError, ThreadPoolExecutor
from unittest.mock import patch

from core.resources import WorkBudget, decoded_mib, page_mib


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.budget = WorkBudget()
        self.enterContext(patch("core.resources.os.process_cpu_count", return_value=8))
        self.memory = self.enterContext(patch("core.resources.memory_headroom", return_value=8192))

    def test_policy(self):
        for profile, count in (("eco", 1), ("balanced", 2), ("performance", 4)):
            self.budget.configure(profile)
            self.assertEqual(self.budget.workers(500), count)
        self.budget.configure("eco", 2)
        self.assertEqual(self.budget.workers(500), 2)
        with patch("core.resources.os.process_cpu_count", return_value=1):
            self.assertEqual(self.budget.workers(500, 4), 1)
        for bad in (True, -1, 3, "4"):
            with self.assertRaises(ValueError):
                self.budget.configure("balanced", bad)

    def test_cost_accounts_for_dimensions_and_stages(self):
        self.assertGreater(decoded_mib((4000, 3000)), decoded_mib((400, 300)))
        self.assertGreater(page_mib(300), page_mib(150))
        self.assertGreater(page_mib(300, "clean_scan"), page_mib(300))

    def test_waiter_cancel_and_exception_release(self):
        cancel = threading.Event()
        waiting = threading.Event()

        def attempt():
            waiting.set()
            with self.budget.reserve(150, cancel):
                self.fail("insufficient headroom")

        self.memory.return_value = 512
        with ThreadPoolExecutor(1) as executor, self.budget.reserve(120):
            pending = executor.submit(attempt)
            self.assertTrue(waiting.wait(2))
            self.assertFalse(pending.done())
            cancel.set()
            with self.assertRaises(CancelledError):
                pending.result(2)
        with self.assertRaisesRegex(ValueError, "decode"):
            with self.budget.reserve(1024):
                raise ValueError("decode")
        self.assertEqual((self.budget._active, self.budget._reserved), (0, 0))
        self.assertFalse(self.budget._queue)

    def test_combined_tools_share_one_limit_and_serve_in_order(self):
        self.budget.configure("eco")
        order = []

        def reserve(tool):
            with self.budget.reserve(120):
                order.append(tool)

        with ThreadPoolExecutor(3) as executor:
            with self.budget.reserve(100):
                for i, tool in enumerate(("pdf", "media", "ocr"), 1):
                    executor.submit(reserve, tool)
                    for _ in range(100):
                        with self.budget._condition:
                            if len(self.budget._queue) == i:
                                break
                        threading.Event().wait(.005)
                    self.assertEqual(len(self.budget._queue), i)
                self.assertEqual(order, [])
        self.assertEqual(order, ["pdf", "media", "ocr"])

    def test_live_policy_change_preserves_inflight_work(self):
        self.budget.configure("eco")
        waiting = threading.Event()

        def work():
            waiting.set()
            with self.budget.reserve(128):
                return self.budget._active

        with ThreadPoolExecutor(1) as executor, self.budget.reserve(128):
            future = executor.submit(work)
            self.assertTrue(waiting.wait(2))
            self.assertFalse(future.done())
            self.budget.configure("performance")
            self.assertEqual(future.result(2), 2)
