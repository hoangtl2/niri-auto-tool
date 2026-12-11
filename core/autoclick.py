"""Focused Auto Click engine for Fedora Linux + Niri (Wayland).

Uses ydotool (preferred) or dotool to emit virtual mouse clicks at the current pointer position.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import threading
import time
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


def _niri_query(command: str, timeout: float):
    try:
        result = subprocess.run(
            ["niri", "msg", "-j", command],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
        return json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def query_niri_focused_window(timeout: float = 0.5) -> dict | None:
    focused = _niri_query("focused-window", timeout)
    return focused if isinstance(focused, dict) else None


def list_niri_windows(timeout: float = 1.0) -> list[dict]:
    windows = _niri_query("windows", timeout)
    if not isinstance(windows, list) or not all(isinstance(item, dict) for item in windows):
        return []
    items = [
        {
            "id": item.get("id"),
            "app_id": str(item.get("app_id") or ""),
            "title": str(item.get("title") or ""),
            "is_focused": bool(item.get("is_focused")),
        }
        for item in windows
    ]
    return sorted(items, key=lambda item: (not item["is_focused"], not item["app_id"]))


def window_matches_lock(focused: dict | None, lock_target: str) -> bool:
    target = lock_target.strip().casefold()
    if not target:
        return True
    if not isinstance(focused, dict):
        return False
    return any(target in str(focused.get(key) or "").casefold() for key in ("app_id", "title"))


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


def build_click_command(
    backend: str, button: str, repeat: int = 1, next_delay_ms: int = 0
) -> tuple[list[str], str | None]:
    """Return (argv, stdin_text) for emitting clicks."""
    if backend == "ydotool":
        code = YDOTOOL_BUTTON_CODES.get(button, "0xC0")
        if repeat > 1:
            return ([
                "ydotool", "click", "--repeat", str(int(repeat)),
                "--next-delay", str(max(10, int(next_delay_ms))), code,
            ], None)
        return (["ydotool", "click", code], None)
    if backend == "dotool":
        btn = DOTOOL_BUTTON_NAMES.get(button, "left")
        return (["dotool"], f"click {btn}\n")
    raise ValueError(f"Unsupported backend: {backend}")


def compute_ydotool_batch(
    interval_ms: int, jitter_ms: int, remaining_clicks: int = 0, remaining_sec: float | None = None
) -> int:
    """Size a batch for a fixed interval within the remaining click and time budgets."""
    if jitter_ms > 0 or interval_ms >= 250:
        return 1
    interval = max(10, int(interval_ms))
    batch = max(1, min(10, 300 // interval))
    if remaining_clicks > 0:
        batch = min(batch, remaining_clicks)
    if remaining_sec is not None:
        batch = min(batch, max(1, int(remaining_sec * 1000 // interval)))
    return batch


_click_local = threading.local()


class _ClickSession:
    def __init__(self, backend):
        self.backend = backend
        self.proc = None
        self.ydotool_path = (shutil.which("ydotool") or "ydotool") if backend == "ydotool" else "ydotool"
        self.batch_supported = True

    def __enter__(self):
        self.previous = getattr(_click_local, "session", None)
        _click_local.session = self
        return self

    def run_ydotool(
        self, argv: list[str], stop_event: threading.Event | None = None
    ) -> tuple[int, str, bool]:
        if argv[0] == "ydotool":
            argv = [self.ydotool_path, *argv[1:]]
        repeat_count = int(argv[argv.index("--repeat") + 1]) if "--repeat" in argv else 1
        next_delay_sec = int(argv[argv.index("--next-delay") + 1]) / 1000 if "--next-delay" in argv else 0
        timeout = max(3.0, repeat_count * next_delay_sec + 3.0)
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + timeout
        while True:
            try:
                # Drain both pipes while waiting so a full pipe cannot block the child.
                remaining = max(0.0, deadline - time.monotonic())
                stdout, stderr = proc.communicate(timeout=min(0.05, remaining))
                return proc.returncode, (stderr or stdout or "").strip(), False
            except subprocess.TimeoutExpired:
                cancelled = stop_event is not None and stop_event.is_set()
                if cancelled or time.monotonic() >= deadline:
                    break

        proc.terminate()
        try:
            proc.communicate(timeout=0.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
        if cancelled:
            return 0, "", True
        raise subprocess.TimeoutExpired(argv, timeout)

    def write(self, command):
        if self.proc is None:
            self.proc = subprocess.Popen(["dotool"], stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        proc = self.proc
        if proc.poll() is None:
            try:
                proc.stdin.write(command)
                proc.stdin.flush()
                return
            except BrokenPipeError as exc:
                if proc.poll() is None:
                    raise RuntimeError("dotool: đường ống đã đóng.") from exc
        raise RuntimeError(f"dotool trả về mã {proc.returncode}: {proc.stderr.read().strip()}")

    def __exit__(self, *_):
        _click_local.session = self.previous
        proc = self.proc
        if proc is None:
            return
        try:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        finally:
            proc.stderr.close()


def emit_single_click(backend: str, button: str) -> None:
    """Emit one mouse click using the detected backend."""
    argv, stdin_text = build_click_command(backend, button)
    session = getattr(_click_local, "session", None)
    if backend == "dotool" and session and session.backend == backend:
        session.write(stdin_text)
        return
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


def emit_click_batch(
    backend: str, button: str, count: int = 1, interval_ms: int = 0,
    stop_event: threading.Event | None = None,
) -> int:
    """Emit a batch and return the number of clicks that can be counted."""
    if count <= 1 or backend != "ydotool":
        emit_single_click(backend, button)
        return 1

    session = getattr(_click_local, "session", None)
    if session is None or session.backend != backend:
        session = _ClickSession(backend)
    if session.batch_supported:
        argv, _ = build_click_command(backend, button, repeat=count, next_delay_ms=interval_ms)
        rc, err, cancelled = session.run_ydotool(argv, stop_event)
        if cancelled:
            return 0
        if rc == 0:
            return count
        unsupported_diagnostics = ("unknown option", "unrecognized", "invalid option", "usage:")
        if not any(diagnostic in err.lower() for diagnostic in unsupported_diagnostics):
            raise RuntimeError(f"{backend} trả về mã {rc}: {err}")
        session.batch_supported = False

    interval_sec = interval_ms / 1000.0
    emitted = 0
    while emitted < count and (stop_event is None or not stop_event.is_set()):
        emit_single_click(backend, button)
        emitted += 1
        if emitted < count:
            if stop_event is None:
                time.sleep(interval_sec)
            elif stop_event.wait(interval_sec):
                break
    return emitted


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
        lock_target = cfg.window_lock_app_id.strip() if cfg.window_lock_enabled else ""
        last_focus_check = float("-inf")
        cached_focus = None
        window_paused = False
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
            with _ClickSession(backend) as session:
                while not self._stop_event.is_set() and not duration.expired():
                    if cfg.max_clicks > 0 and self._click_count >= cfg.max_clicks:
                        self._on_log(f"[AutoClick] Đã đạt giới hạn {cfg.max_clicks} lần click.")
                        break
                    resumed = False
                    if lock_target:
                        if time.monotonic() - last_focus_check >= 0.2:
                            cached_focus = query_niri_focused_window()
                            last_focus_check = time.monotonic()
                            if self._stop_event.is_set() or duration.expired():
                                break
                        if not window_matches_lock(cached_focus, lock_target):
                            if not window_paused:
                                window_paused = True
                                self._event("window_paused", True)
                                self._on_status(f"Đang chờ cửa sổ ({lock_target})...", self._click_count)
                                self._on_log(f"[AutoClick] Tạm dừng — chờ focus vào {lock_target}.")
                            duration.wait(self._stop_event, 0.2)
                            continue
                        if window_paused:
                            window_paused = False
                            resumed = True
                            self._event("window_paused", False)
                            self._on_log(f"[AutoClick] Đã tìm thấy {lock_target}, tiếp tục click.")
                    try:
                        batch = 1
                        if not lock_target and backend == "ydotool" and session.batch_supported:
                            remaining_clicks = max(0, cfg.max_clicks - self._click_count)
                            remaining_sec = (
                                None if duration.end == float("inf")
                                else max(0.0, duration.end - time.monotonic())
                            )
                            batch = compute_ydotool_batch(
                                cfg.interval_ms, cfg.jitter_ms, remaining_clicks, remaining_sec
                            )
                        if batch == 1:
                            emit_single_click(backend, cfg.button)
                            emitted = 1
                        else:
                            emitted = emit_click_batch(backend, cfg.button, batch, cfg.interval_ms, self._stop_event)
                        if emitted == 0:
                            break
                        previous_count = self._click_count
                        self._click_count += emitted
                        if (
                            resumed or previous_count == 0
                            or self._click_count // 5 > previous_count // 5
                            or cfg.interval_ms >= 250
                        ):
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
