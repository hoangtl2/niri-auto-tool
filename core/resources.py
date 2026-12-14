"""Shared, FIFO admission control for memory-intensive desktop jobs."""
from collections import deque
from concurrent.futures import CancelledError
from contextlib import contextmanager
import os
from pathlib import Path
from threading import Condition

MIB = 1024 ** 2
PROFILES = {"eco": 1, "balanced": 2, "performance": 4}


def memory_headroom():
    """Available MiB, including reclaimable cache. Reduce on sustained stalls."""
    try:
        with open("/proc/meminfo", encoding="ascii") as info:
            available = next(int(row.split()[1]) // 1024 for row in info if row.startswith("MemAvailable:"))
    except (OSError, ValueError, IndexError, StopIteration):
        available = 512
    try:
        # In a container, /proc may show much more memory than we can use.
        path = Path("/sys/fs/cgroup")
        maximum = (path / "memory.max").read_text().strip()
        if maximum != "max":
            used = int((path / "memory.current").read_text())
            available = min(available, max(0, int(maximum) - used) // MIB)
    except (OSError, ValueError):
        pass
    try:
        with open("/proc/pressure/memory", encoding="ascii") as info:
            if float(info.readline().split("avg10=")[1].split()[0]) >= 5:
                available = min(available, 384)
    except (OSError, ValueError, IndexError):
        pass
    return available


def decoded_mib(size, bytes_per_pixel=12):
    # Pillow RGB typically occupies four bytes per pixel. Allow for
    # simultaneous source, transformed and output buffers plus codec overhead.
    width, height = size
    return 16 + (width * height * bytes_per_pixel + MIB - 1) // MIB


def page_mib(dpi, scan_filter="none"):
    return decoded_mib((round(8.27 * dpi), round(11.69 * dpi)),
                       16 if scan_filter == "clean_scan" else 12)


class WorkBudget:
    def __init__(self):
        self._condition = Condition()
        self._queue = deque()
        self._active = self._reserved = 0
        self.configure("balanced")

    def configure(self, profile, workers=0):
        if profile not in PROFILES or type(workers) is not int or workers not in (0, 1, 2, 4):
            raise ValueError("Invalid worker policy")
        with self._condition:
            self._limit = workers or PROFILES[profile]
            self._condition.notify_all()

    def workers(self, total, requested=None):
        # Public batch APIs also accept a one-off upper bound. Explicit
        # overrides still participate in the same memory and CPU budget.
        with self._condition:
            return min(total, requested or self._limit, 4, os.process_cpu_count() or 1)

    def _fits(self, cost, requested):
        if not self._active:
            return True  # A single large item must be able to make progress.
        if self._active >= self.workers(4, requested):
            return False
        return self._reserved + cost <= memory_headroom() // 3

    @contextmanager
    def reserve(self, cost, cancel=None, *, requested=None):
        """Use on a worker thread around decoding through final buffer release."""
        ticket = object()
        with self._condition:
            self._queue.append(ticket)
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise CancelledError
                    if self._queue[0] is ticket and self._fits(cost, requested):
                        self._active += 1
                        self._reserved += cost
                        break
                    self._condition.wait(.1 if cancel is not None else None)
            finally:
                self._queue.remove(ticket)
                self._condition.notify_all()
        try:
            yield
        finally:
            with self._condition:
                self._reserved -= cost
                self._active -= 1
                self._condition.notify_all()


budget = WorkBudget()
