"""A monotonic time budget shared by both worker loops."""

import time
from threading import Event


class Duration:
    def __init__(self, minutes: int):
        self.reached = False
        self.end = time.monotonic() + minutes * 60 if minutes > 0 else float("inf")

    def expired(self) -> bool:
        self.reached = self.reached or time.monotonic() >= self.end
        return self.reached

    def wait(self, stop: Event, seconds: float) -> bool:
        remaining = self.end - time.monotonic()
        if remaining <= 0:
            self.reached = True
            return True
        return stop.wait(min(seconds, remaining)) or self.expired()
