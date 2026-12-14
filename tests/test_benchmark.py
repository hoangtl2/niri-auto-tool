"""No extra dependencies required by the application or ordinary test runs."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

from scripts import benchmark


class BenchmarkTests(unittest.TestCase):
    def test_report_statistics_and_order(self):
        self.assertEqual(benchmark.stats(range(1, 101)), dict(median=50.5, p95=95, peak=100))
        self.assertEqual(list(benchmark.schedule(["a", "b"], 3)), list("abbaab"))
        rows = [dict(seconds=i, label="test") for i in (1, 2, 3)]
        original = dict(mode="full", summary={"job": benchmark.summarize(rows)})
        new = dict(mode="full", summary={"job": benchmark.summarize(rows[:1])})
        self.assertEqual(benchmark.compare(original, new), {"job": {"seconds": -50.0}})
        with self.assertRaises(ValueError):
            benchmark.compare(original, dict(new, mode="smoke"))

    def test_local_only(self):
        with tempfile.TemporaryDirectory() as folder:
            env = benchmark.environment(Path(folder))
            self.assertEqual(env["HOME"], env["XDG_RUNTIME_DIR"])
            self.assertFalse(Path(env["NIRI_SOCKET"]).exists())
            for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "PYTHONPATH"):
                self.assertNotIn(key, env)
            (Path(folder) / "test").write_bytes(b"hello")
            self.assertEqual(benchmark.disk_size(folder), 5)

    @unittest.skipUnless(importlib.util.find_spec("psutil"), "optional observer")
    def test_tree(self):
        tree = benchmark.Tree(os.getpid())
        sample = tree.sample()
        self.assertGreater(sample["main"], 0)
        self.assertAlmostEqual(sample["pss"], sum(sample[k] for k in ("main", "web", "network", "other")))
        self.assertGreaterEqual(sample["rss"], sample["pss"])
        self.assertGreaterEqual(sample["pss"], sample["uss"])

    @unittest.skipUnless(importlib.util.find_spec("psutil"), "optional observer")
    def test_exit_during_proc_io_read(self):
        import psutil
        from unittest.mock import MagicMock, patch
        tree = benchmark.Tree(os.getpid())
        child = MagicMock()
        child.io_counters.side_effect = psutil.AccessDenied()
        child.is_running.return_value = True
        with patch.object(tree.root, "children", return_value=[child]):
            child.status.side_effect = ["running", psutil.NoSuchProcess(1)]
            self.assertEqual(tree.sample()["processes"], 1)
            child.status.side_effect = ["running", "running"]
            with self.assertRaises(psutil.AccessDenied):
                tree.sample()
