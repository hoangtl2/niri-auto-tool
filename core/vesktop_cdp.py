"""Vesktop (Electron/Chromium) background Auto Chat via Chrome DevTools Protocol (CDP).

Sends Unicode/Vietnamese text and Enter directly into Discord's Slate.js editor
over CDP without stealing window focus or moving the user's pointer on Niri/Wayland.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

import websockets

from .duration import Duration
from .config import ChatConfig


def render_message_template(template: str, count: int, now: datetime | None = None) -> str:
    now = now or datetime.now()
    values = {"count": str(count), "time": now.strftime("%H:%M:%S"), "date": now.date().isoformat()}

    def replace(match: re.Match) -> str:
        options = match.group(2)
        return random.choice(options.split("|")) if options is not None else values[match.group(1)]

    return re.sub(r"\{(count|time|date|rand:([^{}]+))\}", replace, template)


@dataclass
class CdpTarget:
    target_id: str
    title: str
    url: str
    ws_url: str


class CdpError(RuntimeError):
    """Raised when CDP discovery or command execution fails."""


def discover_vesktop_target(host: str = "127.0.0.1", port: int = 9222, timeout: float = 3.0) -> CdpTarget:
    """Query the Chromium remote debugging endpoint and pick the Discord/Vesktop page."""
    url = f"http://{host}:{port}/json/list"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise CdpError(
            f"Không kết nối được Vesktop CDP tại {host}:{port}. "
            "Hãy mở Vesktop với cờ --remote-debugging-port=9222."
        ) from exc
    except Exception as exc:
        raise CdpError(f"Lỗi đọc danh sách tab CDP: {exc}") from exc

    pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    if not pages:
        raise CdpError("Đã kết nối cổng CDP nhưng không tìm thấy trang Vesktop nào đang mở.")

    # Prefer Discord web app page inside Vesktop
    def _score(t: dict) -> int:
        page_url = (t.get("url") or "").lower()
        title = (t.get("title") or "").lower()
        if "discord.com/channels" in page_url:
            return 100
        if "discord.com" in page_url:
            return 80
        if "discord" in title or "vesktop" in title:
            return 60
        return 10

    best = max(pages, key=_score)
    if _score(best) < 60:
        raise CdpError("Không tìm thấy trang Vesktop trên cổng CDP.")
    return CdpTarget(
        target_id=str(best.get("id", "")),
        title=str(best.get("title", "Vesktop")),
        url=str(best.get("url", "")),
        ws_url=str(best["webSocketDebuggerUrl"]),
    )


def restart_vesktop_with_cdp(port: int = 9222, wait_timeout: float = 15.0) -> CdpTarget:
    """Reuse a live endpoint or restart the installed local Vesktop instance."""
    if not 1024 <= port <= 65535:
        raise CdpError("Cổng CDP phải từ 1024 đến 65535.")
    try:
        return discover_vesktop_target(port=port)
    except CdpError:
        pass

    app = "dev.vencord.Vesktop"

    def run(*args):
        return subprocess.run(args, capture_output=True, text=True, timeout=3, check=False)

    try:
        flatpak = shutil.which("flatpak") and run("flatpak", "info", app).returncode == 0
        if flatpak:
            command = ["flatpak", "run", app]
            run("flatpak", "kill", app)

            def running():
                return app in run("flatpak", "ps", "--columns=application").stdout.split()
        elif shutil.which("vesktop"):
            command = ["vesktop"]
            names = ("vesktop.bin", "vesktop")
            for name in names:
                run("pkill", "-x", name)

            def running():
                return any(run("pgrep", "-x", name).returncode == 0 for name in names)
        else:
            raise CdpError("Không tìm thấy Vesktop. Hãy cài Vesktop trước.")
        deadline = time.monotonic() + 3
        while running():
            if time.monotonic() >= deadline:
                raise CdpError("Vesktop chưa thoát. Hãy thoát hẳn rồi thử lại.")
            time.sleep(0.1)
        proc = subprocess.Popen(
            [*command, f"--remote-debugging-port={port}"], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=proc.wait, daemon=True).start()
    except (OSError, subprocess.SubprocessError) as exc:
        raise CdpError(f"Không thể khởi động lại Vesktop: {exc}") from exc

    deadline = time.monotonic() + wait_timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            return discover_vesktop_target(port=port, timeout=min(remaining, 1))
        except CdpError:
            time.sleep(max(0, min(0.5, deadline - time.monotonic())))
    raise CdpError(f"Vesktop chưa sẵn sàng trên cổng {port} sau {wait_timeout:g} giây.")


class _CdpSession:
    """Minimal async JSON-RPC client for Chrome DevTools Protocol."""

    def __init__(self, ws_url: str) -> None:
        self._ws_url = ws_url
        self._msg_id = 0
        self._ws = None

    async def __aenter__(self) -> "_CdpSession":
        self._ws = await websockets.connect(self._ws_url, max_size=4 * 1024 * 1024)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._ws is not None:
            await self._ws.close()
            self._ws = None

    async def call(self, method: str, params: dict | None = None, timeout: float = 8.0) -> dict:
        if self._ws is None:
            raise CdpError("CDP session chưa được mở.")
        self._msg_id += 1
        req_id = self._msg_id
        payload = {"id": req_id, "method": method}
        if params:
            payload["params"] = params
        await self._ws.send(json.dumps(payload))

        async def _wait_response() -> dict:
            while True:
                raw = await self._ws.recv()
                data = json.loads(raw)
                if data.get("id") == req_id:
                    if "error" in data:
                        raise CdpError(f"CDP {method} lỗi: {data['error'].get('message', data['error'])}")
                    return data.get("result", {})

        return await asyncio.wait_for(_wait_response(), timeout=timeout)


_FOCUS_TEXTBOX_JS = r"""
(() => {
  const el =
    document.querySelector('[role="textbox"][data-slate-editor="true"]') ||
    document.querySelector('[role="textbox"][contenteditable="true"]');
  if (!el) {
    return { ok: false, reason: 'Không tìm thấy ô nhập chat. Hãy mở một kênh chat trong Vesktop.' };
  }
  el.focus();
  try {
    const range = document.createRange();
    range.selectNodeContents(el);
    range.collapse(false);
    const sel = window.getSelection();
    if (sel) {
      sel.removeAllRanges();
      sel.addRange(range);
    }
  } catch (e) {}
  return {
    ok: true,
    channel: document.title || '',
    beforeLen: (el.innerText || '').trim().length,
  };
})()
"""

_CHECK_AND_PASTE_FALLBACK_JS = r"""
((text) => {
  const el =
    document.querySelector('[role="textbox"][data-slate-editor="true"]') ||
    document.querySelector('[role="textbox"][contenteditable="true"]');
  if (!el) return { ok: false, fallbackUsed: false };
  const current = (el.innerText || '').trim();
  if (current.length > 0) {
    return { ok: true, fallbackUsed: false };
  }
  // Fallback for occluded Chromium windows: synthetic paste into Slate.js
  el.focus();
  const dt = new DataTransfer();
  dt.setData('text/plain', text);
  const ev = new ClipboardEvent('paste', {
    clipboardData: dt,
    bubbles: true,
    cancelable: true,
  });
  el.dispatchEvent(ev);
  return { ok: true, fallbackUsed: true };
})
"""


async def send_vesktop_message_async(
    message: str,
    host: str = "127.0.0.1",
    port: int = 9222,
) -> str:
    """Send a single chat message to the active Discord channel in Vesktop without stealing OS focus.

    Returns the channel/page title where the message was sent.
    """
    text = message.strip()
    if not text:
        raise CdpError("Nội dung tin nhắn đang trống.")

    target = discover_vesktop_target(host=host, port=port)
    async with _CdpSession(target.ws_url) as cdp:
        eval_res = await cdp.call(
            "Runtime.evaluate",
            {"expression": _FOCUS_TEXTBOX_JS, "returnByValue": True},
        )
        val = eval_res.get("result", {}).get("value") or {}
        if not val.get("ok"):
            raise CdpError(val.get("reason", "Không thể truy cập ô chat trong Vesktop."))

        # Primary method: native Chromium Input.insertText (handles Vietnamese Unicode cleanly)
        await cdp.call("Input.insertText", {"text": text})
        await asyncio.sleep(0.06)

        # Verify Slate.js received the text; if not, trigger paste fallback
        fallback_expr = f"({_CHECK_AND_PASTE_FALLBACK_JS})({json.dumps(text, ensure_ascii=False)})"
        await cdp.call("Runtime.evaluate", {"expression": fallback_expr, "returnByValue": True})
        await asyncio.sleep(0.06)

        # Press Enter (keyDown + keyUp) to submit the message
        await cdp.call(
            "Input.dispatchKeyEvent",
            {
                "type": "rawKeyDown",
                "key": "Enter",
                "code": "Enter",
                "windowsVirtualKeyCode": 13,
                "nativeVirtualKeyCode": 13,
            },
        )
        await cdp.call(
            "Input.dispatchKeyEvent",
            {
                "type": "keyUp",
                "key": "Enter",
                "code": "Enter",
                "windowsVirtualKeyCode": 13,
                "nativeVirtualKeyCode": 13,
            },
        )
        return str(val.get("channel") or target.title)


def send_vesktop_message(message: str, host: str = "127.0.0.1", port: int = 9222) -> str:
    """Synchronous wrapper around send_vesktop_message_async."""
    return asyncio.run(send_vesktop_message_async(message=message, host=host, port=port))


def compute_next_delay(interval_sec: float, jitter_sec: float) -> float:
    """Compute next sleep delay in seconds with symmetric jitter, clamped to >= 1.0s."""
    base = max(1.0, float(interval_sec))
    jitter = max(0.0, float(jitter_sec))
    if jitter == 0.0:
        return base
    return max(1.0, base + random.uniform(-jitter, jitter))


class AutoChatWorker:
    """Background thread worker that sends messages on schedule via Vesktop CDP."""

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
        self._sent_count = 0

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def count(self) -> int:
        return self._sent_count

    def start(self, cfg: ChatConfig) -> None:
        if self.is_running:
            return
        messages = [m.strip() for m in cfg.messages if m.strip()]
        if not messages:
            raise ValueError("Hãy nhập ít nhất 1 dòng nội dung chat.")
        self._stop_event.clear()
        self._sent_count = 0
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(cfg, messages),
            name="vesktop-autochat",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _run_loop(self, cfg: ChatConfig, messages: list[str]) -> None:
        duration = Duration(cfg.max_duration_min)
        failures = 0
        self._on_log(
            f"[AutoChat] Bắt đầu (chu kỳ {cfg.interval_sec:.1f}s ± {cfg.jitter_sec:.1f}s, "
            f"{len(messages)} câu, cổng {cfg.cdp_port})."
        )
        try:
            while not self._stop_event.is_set() and not duration.expired():
                if cfg.max_count > 0 and self._sent_count >= cfg.max_count:
                    self._on_log(f"[AutoChat] Đã đạt giới hạn {cfg.max_count} tin. Tự động dừng.")
                    break

                if cfg.random_order:
                    msg = random.choice(messages)
                else:
                    msg = messages[self._sent_count % len(messages)]
                msg = render_message_template(msg, self._sent_count + 1)

                try:
                    channel = send_vesktop_message(msg, host=cfg.cdp_host, port=cfg.cdp_port)
                    if failures:
                        self._on_log(f"[AutoChat] Đã kết nối lại sau {failures} lần lỗi.")
                    failures = 0
                    self._sent_count += 1
                    self._event("channel", channel)
                    preview = msg if len(msg) <= 45 else msg[:42] + "..."
                    self._on_log(f"[AutoChat] #{self._sent_count} -> ({channel}): {preview}")
                except Exception as exc:
                    failures += 1
                    self._event("failure", failures)
                    self._on_log(f"[AutoChat] Lỗi liên tiếp {failures}: {exc}. Sẽ thử lại.")

                if cfg.max_count > 0 and self._sent_count >= cfg.max_count:
                    self._on_log(f"[AutoChat] Hoàn thành {cfg.max_count} tin.")
                    break

                delay = compute_next_delay(cfg.interval_sec, cfg.jitter_sec)
                self._event("interval", delay)
                remaining = delay
                while remaining > 0 and not self._stop_event.is_set():
                    self._on_status(f"Chờ {remaining:.1f}s trước tin tiếp theo", self._sent_count)
                    step = min(0.25, remaining)
                    if duration.wait(self._stop_event, step):
                        break
                    remaining -= step
        finally:
            if not self._stop_event.is_set():
                if cfg.max_count and self.count >= cfg.max_count:
                    self._event("complete", "count")
                elif duration.reached:
                    self._event("complete", "duration")
            self._on_status("Đã dừng", self._sent_count)
            self._on_stopped()
