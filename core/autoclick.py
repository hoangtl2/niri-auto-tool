"""Focused Auto Click engine for Fedora Linux + Niri (Wayland).

Uses ydotool (preferred) or dotool to emit virtual mouse clicks at the current pointer position.
"""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import threading
from dataclasses import dataclass
from typing import Callable

from .duration import Duration
from .config import ClickConfig

# ydotool click hex codes:
# 0xC0 = click (down+up) + button code (0=left, 1=right, 2=middle)
YDOTOOL_BUTTON_CODES = {
    "left": "0xC0",
    "right": "0xC1",
    "middle": "0xC2",
}

DOTOOL_BUTTON_NAMES = {
    "left": "left",
    "right": "right",
    "middle": "middle",
}


@dataclass
class ClickBackendInfo:
    backend: str | None  # "ydotool" | "dotool" | None
    available: bool
    detail: str


def detect_click_backend() -> ClickBackendInfo:
    """Detect available Wayland/uinput click tool on the system."""
    ydotool_path = shutil.which("ydotool")
    if ydotool_path:
        # Check whether ydotoold socket exists (common paths on Fedora/systemd)
        uid = os.getuid()
        socket_candidates = [
            os.environ.get("YDOTOOL_SOCKET", ""),
            f"/run/user/{uid}/.ydotool_socket",
            "/tmp/.ydotool_socket",
        ]
        socket_ok = any(p and os.path.exists(p) for p in socket_candidates)
        if socket_ok:
            return ClickBackendInfo(
                backend="ydotool",
                available=True,
                detail=f"Sẵn sàng ({ydotool_path}, ydotoold đang chạy)",
            )
        return ClickBackendInfo(
            backend="ydotool",
            available=False,
            detail="Đã cài ydotool nhưng dịch vụ ydotoold chưa chạy (chạy: systemctl --user start ydotool).",
        )

    dotool_path = shutil.which("dotool")
    if dotool_path:
        return ClickBackendInfo(
            backend="dotool",
            available=True,
            detail=f"Sẵn sàng ({dotool_path})",
        )

    return ClickBackendInfo(
        backend=None,
        available=False,
        detail="Chưa cài ydotool. Chạy script setup-autoclick.sh để cài nhanh trên Fedora.",
    )


def build_click_command(backend: str, button: str) -> tuple[list[str], str | None]:
    """Return (argv, stdin_text) for emitting a single click."""
    if backend == "ydotool":
        code = YDOTOOL_BUTTON_CODES.get(button, "0xC0")
        return (["ydotool", "click", code], None)
    if backend == "dotool":
        btn = DOTOOL_BUTTON_NAMES.get(button, "left")
        return (["dotool"], f"click {btn}\n")
    raise ValueError(f"Unsupported backend: {backend}")


def emit_single_click(backend: str, button: str) -> None:
    """Emit one mouse click using the detected backend."""
    argv, stdin_text = build_click_command(backend, button)
    proc = subprocess.run(
        argv,
        input=stdin_text,
        text=True,
        capture_output=True,
        timeout=3.0,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"{backend} trả về mã {proc.returncode}: {err}")


def compute_click_delay_sec(interval_ms: int, jitter_ms: int) -> float:
    """Compute click delay in seconds with optional random jitter, minimum 10ms."""
    base = max(10, int(interval_ms))
    jitter = max(0, int(jitter_ms))
    if jitter == 0:
        return base / 1000.0
    return max(10, base + random.randint(-jitter, jitter)) / 1000.0


class AutoClickWorker:
    """Background thread worker for focused auto-clicking."""

    def __init__(
        self,
        on_log: Callable[[str], None] | None = None,
        on_status: Callable[[str, int], None] | None = None,
        on_stopped: Callable[[], None] | None = None,
        on_event: Callable[[str, object], None] | None = None,
    ) -> None:
        self._on_log = on_log or (lambda _msg: None)
        self._on_status = on_status or (lambda _state, _count: None)
        self._event = on_event or (lambda name, value: None)
        self._on_stopped = on_stopped or (lambda: None)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._click_count = 0

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def count(self) -> int:
        return self._click_count

    def start(self, cfg: ClickConfig) -> None:
        if self.is_running:
            return
        info = detect_click_backend()
        if not info.available or not info.backend:
            raise RuntimeError(info.detail)
        self._stop_event.clear()
        self._click_count = 0
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(cfg, info.backend),
            name="niri-autoclick",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _run_loop(self, cfg: ClickConfig, backend: str) -> None:
        duration = Duration(cfg.max_duration_min)
        try:
            # Countdown so the user can focus the target window
            for sec in range(cfg.start_delay_sec, 0, -1):
                if self._stop_event.is_set():
                    return
                self._on_status(f"Chuyển chuột tới cửa sổ cần click... ({sec}s)", 0)
                if duration.wait(self._stop_event, 1.0):
                    return

            self._on_log(
                f"[AutoClick] Bắt đầu ({cfg.button}, {cfg.interval_ms}ms ± {cfg.jitter_ms}ms, backend={backend})."
            )
            while not self._stop_event.is_set() and not duration.expired():
                if cfg.max_clicks > 0 and self._click_count >= cfg.max_clicks:
                    self._on_log(f"[AutoClick] Đã đạt giới hạn {cfg.max_clicks} lần click.")
                    break
                try:
                    emit_single_click(backend, cfg.button)
                    self._click_count += 1
                    if self._click_count == 1 or self._click_count % 5 == 0 or cfg.interval_ms >= 250:
                        self._on_status(f"Đang click ({cfg.button})...", self._click_count)
                except Exception as exc:
                    self._event("error", str(exc))
                    self._on_log(f"[AutoClick] Lỗi: {exc}")
                    break

                if cfg.max_clicks and self.count >= cfg.max_clicks:
                    break
                delay = compute_click_delay_sec(cfg.interval_ms, cfg.jitter_ms)
                if duration.wait(self._stop_event, delay):
                    break
        finally:
            if not self._stop_event.is_set():
                if cfg.max_clicks and self.count >= cfg.max_clicks:
                    self._event("complete", "count")
                elif duration.reached:
                    self._event("complete", "duration")
            self._on_status("Đã dừng", self._click_count)
            self._on_stopped()
